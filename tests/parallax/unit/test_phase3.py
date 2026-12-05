from __future__ import annotations

import re
import subprocess
import sys
from pathlib import Path

import pytest

from parallax.adapters import registry
from tests.benchmarks.parallax.gate import ROOT
from tests.benchmarks.parallax.gate import registry as scenarios_from_registry
from tests.benchmarks.parallax.run import (
    METRICS,
    collect,
    evaluate,
    prepare_arm,
    schedule,
    usage,
    workload_overlap,
)
from tests.benchmarks.parallax.scoring import Row
from tests.parallax.fixtures import replay
from tests.parallax.gitrepo import GitRepo


def test_registry_matches_design() -> None:
    design = ROOT.parents[2] / "build docs/design/parallax-design-v5.md"
    scenarios = set(
        re.findall(r"^\| ([ABC][ABCD2/]* · [^|]+?) \|", design.read_text(encoding="utf-8"), re.M)
    )
    entries = scenarios_from_registry()
    assert {e["name"] for e in entries} == scenarios
    assert len({(e["name"], e["milestone"]) for e in entries}) == len(entries)


def test_milestone_rejects_skips_and_xfails(tmp_path: Path) -> None:
    module = tmp_path / "test_gate_example.py"
    module.write_text(
        "import pytest\ndef test_passes(): pass\n@pytest.mark.xfail\ndef test_unexpected_pass(): pass\n"
        "def test_skipped(): pytest.skip('missing')\n"
    )
    script = """
import sys
from pathlib import Path
import pytest
from tests.benchmarks.parallax.gate import RequiredTests
path=Path(sys.argv[1])
check=RequiredTests({path,path.with_name("absent.py")})
pytest.main(["-q","-p","no:cacheprovider",str(path)],plugins=[check])
assert any("absent.py" in case for case in check.invalid)
assert any("test_skipped" in case for case in check.invalid)
assert any("test_unexpected_pass" in case for case in check.invalid)
assert all("test_passes" not in case for case in check.invalid | check.pending)
"""
    subprocess.run([sys.executable, "-c", script, str(module)], cwd=ROOT.parents[2], check=True)


def test_baseline_uses_both_git_states(git_repo: GitRepo) -> None:
    commit = git_repo.git("rev-parse", "HEAD")
    task = {"commit": commit, "prompt": "Resume the task"}
    run = {"commit": commit, "arm": "prompt_diff"}
    git_repo.write("probe.py", "staged_line\n")
    git_repo.git("add", "probe.py")
    git_repo.write("probe.py", "unstaged_line\n")
    text = prepare_arm(run, task, git_repo.path, None)
    assert text.startswith(task["prompt"]) and "+staged_line" in text and "+unstaged_line" in text
    with pytest.raises(ValueError, match="commit"):
        prepare_arm({**run, "commit": "wrong"}, task, git_repo.path, None)
    assert (
        usage(
            dict(
                total_input_processed=120,
                cached_input_tokens=90,
                output_tokens=3,
                model_turns=2,
                duration_seconds=5,
            )
        )["uncached_input"]
        == 30
    )


@pytest.mark.parametrize(("name", "version"), [("claude_code", "2.1.247"), ("codex", "0.141.0")])
def test_recorded_capabilities(name: str, version: str) -> None:
    base = ROOT.parent / "fixtures/adapters"
    runtime = ROOT.parents[2] / "parallax/adapters" / f"{name}.toml"
    assert (base / name / version / "manifest.toml").read_bytes() == runtime.read_bytes()
    manifest = registry.get(name).manifest(version)
    assert manifest and manifest.version == version
    for point, hook in (("session_start", "SessionStart"), ("prompt", "UserPromptSubmit")):
        adapter = registry.get(name)
        assert adapter.render_delivery(point, "qualification") == adapter.render_delivery(
            hook, "qualification"
        )
    demonstrated = {e.kind for f in manifest.fixtures for e in replay(name, version, Path(f).stem)}
    assert demonstrated == {kind for kind, status in manifest.events.items() if status == "yes"}
    if name == "claude_code":
        assert replay(name, version, "rate")[-1].fields["rate_limited"] is True


def test_paired_campaign_validation() -> None:
    tasks = [
        dict(
            id=str(i),
            repository=f"repo{i % 3}",
            family=f"family{i % 3}",
            commit="a" * 40,
            split="development" if i % 3 == 0 else "heldout",
            overlap=i % 2 == 0,
            switch=True,
            consent_ref="synthetic-test",
            size="small",
            prompt="p",
            verification="v",
            expected="e",
        )
        for i in range(12)
    ]
    runs = schedule(tasks, "A", "heldout")
    assert len(runs) == 8 * 3 * 3 * 2
    assert len({r["id"] for r in runs}) == len(runs)
    plan: Row = dict(runs=runs, stage="A", scorecard="test")
    metrics = [
        dict.fromkeys(METRICS, 1)
        | dict(
            id=r["id"], commit=r["commit"], status="ok", review_evidence="verification was recorded"
        )
        for r in runs
    ]
    with pytest.raises(ValueError, match="missing"):
        collect(plan, metrics[:-1])
    reviews = [
        dict(id=r["id"], verified=True, first_correct_s=1, relevant=0, delivered=0, harms=[])
        for r in runs
    ]
    result = evaluate(plan, metrics, reviews)
    assert result["workload"] is None
    with pytest.raises(ValueError, match="separate workload estimate"):
        evaluate({**plan, "stage": "B", "natural_overlap": 0.5}, metrics, reviews)

    retrieval_runs = schedule(tasks, "B", "heldout")
    workload = {"overlap": 0.1, "source": "workload survey", "sha256": "a" * 64}
    retrieval_plan = {**plan, "stage": "B", "runs": retrieval_runs, "workload": workload}
    retrieval_metrics = []
    for run, measurement in zip(retrieval_runs, metrics, strict=True):
        cost = 100
        if run["arm"] == "retrieval":
            cost = 80 if run["overlap"] else 109
        retrieval_metrics.append(
            dict(
                measurement,
                id=run["id"],
                uncached_input=cost,
                cached_input=0,
                output=0,
                distillation=0,
            )
        )
    retrieval_reviews = [
        {**review, "id": r["id"]} for r, review in zip(retrieval_runs, reviews, strict=True)
    ]
    report = evaluate(retrieval_plan, retrieval_metrics, retrieval_reviews)
    assert report["workload"] == workload
    assert report["estimates"]["cold/no_retrieval"]["weighted"]["estimate"] == pytest.approx(-0.061)
    assert len(result["checks"]) == 4 and not result["passes_statistical_checks"]
    tasks[0]["family"] = tasks[1]["family"]
    with pytest.raises(ValueError, match="family"):
        schedule(tasks, "A", "heldout")


@pytest.mark.parametrize("overlap", [True, -0.1, 1.1, "0.1", float("nan")])
def test_rejects_invalid_workload_overlap(overlap: object) -> None:
    with pytest.raises(ValueError, match="measurement source"):
        workload_overlap({"overlap": overlap, "source": "workload survey"})


def test_workload_requires_measured_source() -> None:
    assert workload_overlap({"overlap": 0.1, "source": "workload survey"}) == 0.1
    with pytest.raises(ValueError, match="measurement source"):
        workload_overlap({"overlap": 0.1, "source": " "})
