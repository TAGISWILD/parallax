from __future__ import annotations

from dataclasses import replace

import pytest

from parallax.contracts import clock, ids
from parallax.contracts.digest import sha256_hex
from parallax.contracts.records import (
    Area,
    Comparison,
    EntryStatus,
    FsStability,
    ObservedEntry,
    WorktreeObservation,
)
from parallax.handoff.compare import compare

BODY = sha256_hex("body")


def entry(
    path: str | None = "app.py",
    *,
    area: Area = Area.UNSTAGED,
    status: EntryStatus = EntryStatus.INCLUDED,
    digest: str | None = BODY,
) -> ObservedEntry:
    return ObservedEntry(
        path,
        "private-token" if path is None else None,
        area,
        status,
        digest if status is EntryStatus.INCLUDED else None,
        None,
    )


def observation(*entries: ObservedEntry) -> WorktreeObservation:
    return WorktreeObservation(
        ids.new_id(),
        "worktree",
        clock.now(),
        clock.now(),
        "commit",
        "commit",
        sha256_hex("index"),
        sha256_hex(repr(tuple((e.path, e.area.value, e.status.value, e.digest) for e in entries))),
        entries,
        FsStability.STABLE,
        0,
    )


@pytest.mark.parametrize("area", list(Area))
@pytest.mark.parametrize(
    "before,after,expected",
    [
        (EntryStatus.INCLUDED, EntryStatus.INCLUDED, Comparison.SAME),
        (EntryStatus.INCLUDED, EntryStatus.MISSING, Comparison.MISSING_IN_DESTINATION),
        (EntryStatus.MISSING, EntryStatus.INCLUDED, Comparison.NEW_IN_DESTINATION),
        (EntryStatus.MISSING, EntryStatus.MISSING, Comparison.SAME),
    ],
)
def test_explicit_content_and_absence_per_area(
    area: Area, before: EntryStatus, after: EntryStatus, expected: Comparison
) -> None:
    report = compare(
        observation(entry(area=area, status=before)), observation(entry(area=area, status=after))
    )
    assert report.paths[0].result is expected
    assert report.paths[0].area is area
    assert report.paths[0].attribution == "unknown"
    assert not report.has_unknowns


def test_same_worktree_keeps_staged_and_working_changes_independent() -> None:
    source = observation(entry(area=Area.STAGED), entry(area=Area.UNSTAGED))
    destination = replace(
        source,
        observation_id="destination",
        entries=(
            entry(area=Area.STAGED, digest=sha256_hex("restaged")),
            entry(area=Area.UNSTAGED),
            entry("new.txt", area=Area.UNTRACKED),
        ),
    )
    report = compare(source, destination)
    assert report.same_worktree
    assert [(r.path, r.area, r.result) for r in report.paths] == [
        ("app.py", Area.STAGED, Comparison.CHANGED),
        ("app.py", Area.UNSTAGED, Comparison.SAME),
        ("new.txt", Area.UNTRACKED, Comparison.UNKNOWN),
    ]
    assert report.has_changes and report.has_unknowns
    assert source.entries[0].digest == BODY  # source observation remains immutable


@pytest.mark.parametrize(
    "stability", [FsStability.PARTIAL, FsStability.UNSTABLE, FsStability.UNAVAILABLE]
)
@pytest.mark.parametrize("source_bad", [False, True])
def test_unreliable_observation_never_reports_same(
    stability: FsStability, source_bad: bool
) -> None:
    good = observation(entry())
    bad = replace(good, stability=stability)
    report = compare(bad, good) if source_bad else compare(good, bad)
    assert report.has_unknowns
    assert all(r.result is Comparison.UNKNOWN for r in report.paths)
    assert (
        report.head is report.index_fingerprint is report.working_fingerprint is Comparison.UNKNOWN
    )


@pytest.mark.parametrize(
    "status",
    [
        EntryStatus.EXCLUDED,
        EntryStatus.UNREADABLE,
        EntryStatus.OVERSIZED,
        EntryStatus.UNSTABLE,
        EntryStatus.UNSUPPORTED,
    ],
)
@pytest.mark.parametrize("source_bad", [False, True])
def test_unusable_entry_never_matches_content(status: EntryStatus, source_bad: bool) -> None:
    good, bad = observation(entry()), observation(entry(status=status))
    report = compare(bad, good) if source_bad else compare(good, bad)
    assert report.paths[0].result is Comparison.UNKNOWN
    assert report.has_unknowns
    if status is EntryStatus.EXCLUDED:
        assert report.paths[0].path is None
        assert "app.py" not in repr(report)


@pytest.mark.parametrize("source_present", [False, True])
def test_absent_sparse_entry_is_not_a_missing_file(source_present: bool) -> None:
    with_entry, empty = observation(entry()), observation()
    report = compare(with_entry, empty) if source_present else compare(empty, with_entry)
    assert report.paths[0].result is Comparison.UNKNOWN
    assert report.paths[0].reason == "entry_not_observed"
    assert report.has_unknowns


@pytest.mark.parametrize(
    "source_present,destination_present", [(False, True), (True, False), (False, False)]
)
def test_missing_observation_is_not_clean_checkout(
    source_present: bool, destination_present: bool
) -> None:
    obs = observation(entry())
    report = compare(obs if source_present else None, obs if destination_present else None)
    assert report.same_worktree is None
    assert report.has_unknowns
    assert report.head is Comparison.UNKNOWN
    assert all(r.result is Comparison.UNKNOWN for r in report.paths)


@pytest.mark.parametrize("digest", [None, "", "withheld", "sha256:short", "md5:" + "a" * 32])
def test_missing_or_incompatible_digest_is_unknown(digest: str | None) -> None:
    report = compare(observation(entry(digest=digest)), observation(entry(digest=digest)))
    assert report.paths[0].result is Comparison.UNKNOWN
    assert report.paths[0].reason == "digest_unavailable"


def test_head_change_and_index_change_remain_visible_with_matching_content() -> None:
    source = observation(entry())
    destination = replace(
        source,
        observation_id=ids.new_id(),
        head_start="other",
        head_end="other",
        index_fingerprint=sha256_hex("changed index mode"),
    )
    report = compare(source, destination)
    assert report.paths[0].result is Comparison.SAME
    assert report.head is report.index_fingerprint is Comparison.CHANGED
    assert report.working_fingerprint is Comparison.UNKNOWN
    assert report.has_changes


@pytest.mark.parametrize("bad_source", [True, False])
def test_omissions_invalidate_unmapped_area_completeness(bad_source: bool) -> None:
    good = observation(entry())
    bad = replace(
        good, omitted_count=1
    )  # even a contradictory STABLE flag cannot override omissions
    report = compare(bad, good) if bad_source else compare(good, bad)
    assert report.paths[0].result is Comparison.UNKNOWN
    assert report.has_unknowns


def test_head_changed_during_capture_invalidates_stable_flag() -> None:
    source = observation(entry())
    report = compare(source, replace(source, head_end="other"))
    assert report.head is Comparison.UNKNOWN
    assert report.paths[0].result is Comparison.UNKNOWN
    assert "destination_head_changed_during_capture" in report.limitations


def test_duplicate_path_area_is_ambiguous_not_last_writer_wins() -> None:
    report = compare(
        observation(entry(), entry(digest=sha256_hex("different"))), observation(entry())
    )
    assert len(report.paths) == 1
    assert report.paths[0].result is Comparison.UNKNOWN
    assert report.paths[0].reason == "ambiguous_entry"


def test_hidden_tokens_never_become_path_or_digest_equality_evidence() -> None:
    hidden = observation(entry(None))
    report = compare(hidden, replace(hidden, worktree_id="different-worktree"))
    assert not report.same_worktree
    assert len(report.paths) == 2
    assert all(r.path is None and r.result is Comparison.UNKNOWN for r in report.paths)
    assert "private-token" not in repr(report)
    assert BODY not in repr(report)


def test_case_is_preserved_without_filesystem_assumptions() -> None:
    report = compare(observation(entry("App.py")), observation(entry("app.py")))
    assert [r.path for r in report.paths] == ["App.py", "app.py"]
    assert all(r.result is Comparison.UNKNOWN for r in report.paths)


def test_empty_inventories_compare_only_supplied_aggregate_scopes() -> None:
    report = compare(observation(), observation())
    assert report.paths == ()
    assert report.head is report.index_fingerprint is report.working_fingerprint is Comparison.SAME
    assert not report.has_unknowns
    assert not report.has_changes
    unknown_head = replace(observation(), head_start=None, head_end=None)
    assert compare(unknown_head, unknown_head).head is Comparison.UNKNOWN


def test_invalid_aggregate_fingerprints_never_report_same() -> None:
    obs = replace(observation(), index_fingerprint=None, working_fingerprint="withheld")
    report = compare(obs, obs)
    assert report.index_fingerprint is report.working_fingerprint is Comparison.UNKNOWN
    assert report.has_unknowns


def test_matching_hash_with_contradictory_byte_counts_is_unknown() -> None:
    source = observation(replace(entry(), size=4))
    destination = observation(replace(entry(), size=5))
    report = compare(source, destination)
    assert report.paths[0].result is Comparison.UNKNOWN
    assert report.paths[0].reason == "inconsistent_size"


def test_clean_checkouts_on_different_indexes_do_not_prove_same_working_files() -> None:
    source = observation()
    destination = replace(
        observation(),
        head_start="other",
        head_end="other",
        index_fingerprint=sha256_hex("different committed content"),
    )
    report = compare(source, destination)
    assert report.head is report.index_fingerprint is Comparison.CHANGED
    assert report.working_fingerprint is Comparison.UNKNOWN


@pytest.mark.parametrize(
    "status",
    [
        EntryStatus.UNREADABLE,
        EntryStatus.OVERSIZED,
        EntryStatus.EXCLUDED,
        EntryStatus.UNSTABLE,
        EntryStatus.UNSUPPORTED,
    ],
)
def test_uncovered_content_cannot_prove_equal_working_files(status: EntryStatus) -> None:
    report = compare(observation(entry(status=status)), observation(entry(status=status)))
    assert report.paths[0].result is Comparison.UNKNOWN
    assert report.working_fingerprint is Comparison.UNKNOWN


def test_hidden_rows_do_not_retain_alphabetical_positions() -> None:
    entries = (
        entry("scripts/run.sh"),
        entry("secrets/prod.env", status=EntryStatus.EXCLUDED),
        entry("src/app.py"),
    )
    report = compare(observation(*entries), observation(*entries))
    assert [r.path for r in report.paths] == ["scripts/run.sh", "src/app.py", None]


def test_excluded_path_is_hidden_in_all_areas_on_both_sides() -> None:
    secret = "secrets/prod.env"
    source = observation(entry(secret, area=Area.STAGED, status=EntryStatus.EXCLUDED))
    destination = observation(entry(secret, area=Area.UNSTAGED), entry(secret, area=Area.UNTRACKED))
    report = compare(source, destination)
    assert all(r.path is None and r.result is Comparison.UNKNOWN for r in report.paths)
    assert secret not in repr(report)


def test_reused_source_observation_is_flagged_as_not_fresh() -> None:
    obs = observation(entry())
    # A separately loaded copy with the same ID is still the same capture.
    report = compare(obs, replace(obs))
    assert "same_observation" in report.limitations
    assert report.has_unknowns
    assert (
        report.head is report.index_fingerprint is report.working_fingerprint is Comparison.UNKNOWN
    )
    assert report.paths
    assert all(row.result is Comparison.UNKNOWN for row in report.paths)


def test_older_destination_is_a_clock_sanity_warning_not_content_proof() -> None:
    source = observation(entry())
    destination = replace(
        observation(entry()),
        started_at="2025-12-31T00:00:00.000Z",
        ended_at="2025-12-31T00:00:00.001Z",
    )
    report = compare(source, destination)
    assert "destination_predates_source" in report.limitations
    assert report.has_unknowns
    assert report.paths[0].result is Comparison.SAME


@pytest.mark.parametrize("paired", [False, True])
def test_equal_working_aggregate_does_not_override_inconsistent_inventory(paired: bool) -> None:
    source = observation(entry())
    destination = replace(
        observation(entry(digest=sha256_hex("different"))) if paired else observation(),
        working_fingerprint=source.working_fingerprint,
    )
    report = compare(source, destination)
    assert report.working_fingerprint is Comparison.UNKNOWN


def test_overlapping_captures_are_a_sanity_warning_only() -> None:
    source = replace(
        observation(entry()),
        started_at="2026-01-01T00:00:00.000Z",
        ended_at="2026-01-01T00:00:00.010Z",
    )
    destination = replace(
        observation(entry()),
        started_at="2026-01-01T00:00:00.005Z",
        ended_at="2026-01-01T00:00:00.015Z",
    )
    report = compare(source, destination)
    assert "observations_overlap" in report.limitations
    assert report.has_unknowns
    assert report.paths[0].result is Comparison.SAME


def test_case_variant_exclusion_hides_both_spellings_without_merging_content_paths() -> None:
    source = observation(entry("Secrets/prod.env", status=EntryStatus.EXCLUDED))
    destination = observation(entry("secrets/prod.env", area=Area.STAGED))
    report = compare(source, destination)
    assert all(row.path is None and row.result is Comparison.UNKNOWN for row in report.paths)
    assert "Secrets/prod.env" not in repr(report)
    assert "secrets/prod.env" not in repr(report)


@pytest.mark.parametrize("token_on_source", [True, False])
def test_opaque_exclusion_withholds_names_seen_only_on_other_side(token_on_source: bool) -> None:
    # One side hides an excluded path behind a token; the other side (e.g. after a
    # policy change) lists the same file in plaintext. The name must not escape.
    token_side = observation(
        entry(None, status=EntryStatus.EXCLUDED), entry("shared.py"), entry("secret.env")
    )
    token_side = replace(token_side, entries=token_side.entries[:2])
    plain_side = replace(
        observation(entry("shared.py"), entry("secret.env", digest=sha256_hex("key"))),
        observation_id="other",
    )
    report = compare(token_side, plain_side) if token_on_source else compare(plain_side, token_side)
    assert "secret.env" not in repr(report)
    assert "hidden_paths_unresolved" in report.limitations
    assert any(r.path is None and r.reason == "exclusion_unresolved" for r in report.paths)
    # A name both sides disclosed is not withheld.
    shared = [r for r in report.paths if r.path == "shared.py"]
    assert len(shared) == 1 and shared[0].result is Comparison.SAME
    assert report.has_unknowns


@pytest.mark.parametrize("missing_on_source", [True, False])
@pytest.mark.parametrize("digest", [None, "withheld", "md5:" + "a" * 32, "0" * 40])
def test_one_sided_absence_needs_a_valid_present_digest(
    missing_on_source: bool, digest: str | None
) -> None:
    missing = observation(entry(status=EntryStatus.MISSING))
    present = replace(observation(entry(digest=digest)), observation_id="other")
    report = compare(missing, present) if missing_on_source else compare(present, missing)
    assert report.paths[0].result is Comparison.UNKNOWN
    assert report.paths[0].reason == "digest_unavailable"
