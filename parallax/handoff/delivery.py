"""Authorize and prepare hook/CLI/MCP output; never transmit or call a model.

Approval is supplied afresh for each call and is scoped to an exact destination.
Adapters are trusted local formatters. Only the filtered payload reaches them.
"""

from __future__ import annotations

import fnmatch
import re
import unicodedata
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from enum import Enum
from typing import Literal, Protocol

from parallax.contracts import clock, ids
from parallax.contracts.adapters import Adapter, CapabilityManifest
from parallax.contracts.digest import sha256_hex
from parallax.contracts.policy import DEFAULT_EXCLUDE_GLOBS
from parallax.handoff.render import FRAMING, RenderBudgetError, _literal


class Field(str, Enum):
    TASK = "task"
    CHECKPOINT = "checkpoint"
    GOAL = "goal"
    REQUESTS = "requests"
    PLAN = "plan"
    ACTIONS = "actions"
    TESTS = "tests"
    CAPTURE = "capture"
    PATHS = "paths"
    COMPARISON = "comparison"  # aggregates can reveal hidden-content changes
    LABELS = "labels"  # derived state, separately approved from underlying text
    ACTIVITY = "activity"
    UNDERSTANDING = "understanding"  # agent-authored task understanding (roadmap v6 R1)
    REASONING = "reasoning"  # captured app-log reasoning digest (roadmap v6 step 2)
    NOTES = "notes"  # D19: agents' stated working notes; free text, approve deliberately


@dataclass(frozen=True, slots=True)
class Destination:
    adapter: str
    provider: str
    point: Literal["session_start", "prompt", "post_tool", "cli", "mcp", "http"]
    adapter_version: str

    def __post_init__(self) -> None:
        if self.point not in {"session_start", "prompt", "post_tool", "cli", "mcp", "http"} or any(
            re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_.:/-]{0,127}", s) is None
            for s in (self.adapter, self.provider, self.adapter_version)
        ):
            raise ValueError("invalid destination identifier")


@dataclass(frozen=True, slots=True)
class Approval:
    destination: Destination
    fields: frozenset[Field] = frozenset()

    def __post_init__(self) -> None:
        if any(not isinstance(f, Field) for f in self.fields):
            raise ValueError("approval requires known fields")
        object.__setattr__(self, "fields", frozenset(self.fields))


@dataclass(frozen=True, slots=True)
class DeliveryBlock:
    field: Field
    text: str
    paths: tuple[str, ...] = ()  # dependencies: exclusion suppresses the whole block
    required: bool = False  # tests, failures and warnings survive budget reduction

    def __post_init__(self) -> None:
        if (
            not isinstance(self.field, Field)
            or not isinstance(self.text, str)
            or not isinstance(self.paths, (tuple, list))
            or any(not isinstance(p, str) for p in self.paths)
            or not isinstance(self.required, bool)
        ):
            raise ValueError("block requires a known field and string data")
        object.__setattr__(self, "paths", tuple(self.paths))


@dataclass(frozen=True, slots=True)
class ResumeNotice:
    task_id: str
    checkpoint_seq: int

    def __post_init__(self) -> None:
        if (
            not ids.is_id(self.task_id)
            or len(self.task_id) != 36
            or not isinstance(self.checkpoint_seq, int)
            or isinstance(self.checkpoint_seq, bool)
            or self.checkpoint_seq < 1
        ):
            raise ValueError("notice requires a task ID and positive checkpoint sequence")


Route = Literal["hook", "cli", "mcp", "http"]


@dataclass(frozen=True, slots=True)
class DeliveryRecord:
    destination: Destination
    packet_digest: str  # sanitized payload, never a hash of withheld source content
    output_digest: str  # includes hook wrapper when present
    prepared_at: str
    token_estimate: int
    route: Route
    reason: str
    status: Literal["prepared"] = "prepared"  # not an acknowledgement of receipt


class Recorder(Protocol):
    def record(self, record: DeliveryRecord) -> None: ...


@dataclass(frozen=True, slots=True)
class DeliveryResult:
    output: str
    payload: str
    record: DeliveryRecord


WARNING = (
    "Policy-filtered excerpt; missing or withheld evidence is unknown. "
    "Retrieve the full local handoff before acting. Atomic takeover validation is still required."
)


def _privacy_text(value: str) -> str:
    # Normalize only the matching projection; never rewrite rendered filenames.
    value = unicodedata.normalize("NFC", value).replace("\\", "/").casefold()
    return re.sub(r"/+", "/", value)


def _exclusions(globs: tuple[str, ...]) -> tuple[re.Pattern[str], ...]:
    """Canonicalize each repo-relative glob, never an entire prose block."""
    expressions: list[re.Pattern[str]] = []
    for glob in globs:
        parts: list[str] = []
        for part in _privacy_text(glob).split("/"):
            if part in {"", "."}:
                continue  # leading / and ./ are repo-root markers
            if part == "..":
                if not parts or any(c in parts[-1] for c in "*?["):
                    raise ValueError("ambiguous parent traversal in exclusion glob")
                parts.pop()
            else:
                parts.append(part)
        if not parts:
            raise ValueError("empty normalized exclusion glob")
        pattern = "/".join(parts)
        # Capture-side parity (capture.policy.glob_match): a trailing /** also
        # matches the directory itself, so "build/**" hides a bare "build".
        directory = pattern.endswith("/**")
        if directory:
            pattern = pattern[:-3]
        # Capture treats brackets literally; fnmatch reads them as a character
        # class. Hide under both readings rather than choose one.
        forms = [pattern]
        if "[" in pattern:
            forms.append(pattern.replace("[", "[[]"))
        for form in forms:
            # fnmatch's **/ requires a slash; include zero directory levels too.
            expression = "(?s:.*/)?".join(fnmatch.translate(p)[:-2] for p in form.split("**/"))
            if directory:
                expression += "(?s:/.*)?"
            expressions.append(re.compile(expression))
    return tuple(expressions)


# Prose is split into path-like tokens at whitespace, quotes and separators that
# cannot appear unescaped in a reported path. Brackets stay inside tokens because
# capture treats them as literal filename characters.
_TOKEN_SPLIT = re.compile(r"[\s\"'`(){}<>,;|=]+")
_TOKEN_TRIM = "[]*.:!?"


def _path_candidates(value: str) -> set[str]:
    """Every path-like token, plus each tail that starts after a ``/``, so a
    pattern matches at any directory depth but never inside a word."""
    out: set[str] = set()
    for raw in _TOKEN_SPLIT.split(value):
        for token in {raw, raw.strip(_TOKEN_TRIM)}:
            if not token:
                continue
            out.add(token)
            start = token.find("/")
            while start != -1:
                if token[start + 1 :]:
                    out.add(token[start + 1 :])
                start = token.find("/", start + 1)
    return out


def _spans_whitespace(pattern: re.Pattern[str]) -> bool:
    # A glob containing whitespace cannot be matched token by token; fall back to
    # substring search for it, which over-hides.
    return re.search(r"\s", pattern.pattern) is not None


def _excluded(value: str, patterns: tuple[re.Pattern[str], ...]) -> bool:
    # Search inside prose too: dropping an entire block is safer than emitting a
    # target through its plan, scope or summary. Patterns match whole path-like
    # tokens (or their tails after a "/"), not arbitrary substrings, so prose such
    # as "valid_cursor" or "process.env" is not mistaken for "**/id_*" or ".env".
    # This is not secret detection or decoding obfuscated text.
    value = _privacy_text(value)
    # Path boundaries in prose/serialized structures are ambiguous, especially
    # with spaces. Never let a later ../ erase an earlier item: withhold such
    # blocks entirely, even when the traversal might refer to a public path.
    if "../" in value or "/.." in value:
        return True
    while "/./" in value:
        value = value.replace("/./", "/")
    candidates: set[str] | None = None
    for pattern in patterns:
        if _spans_whitespace(pattern):
            if pattern.search(value):
                return True
            continue
        if candidates is None:
            candidates = _path_candidates(value)
        if any(pattern.fullmatch(c) for c in candidates):
            return True
    return False


def is_excluded(value: str, exclude_globs: tuple[str, ...] = ()) -> bool:
    """Whether ``value`` (prose or a path) would be withheld by the capture defaults
    plus ``exclude_globs``. Same matching as delivery, for checks before persistence."""
    return _excluded(value, _exclusions(DEFAULT_EXCLUDE_GLOBS + tuple(exclude_globs)))


def _counter(counter: Callable[[str], int] | None) -> Callable[[str], int]:
    def count(text: str) -> int:
        value = counter(text) if counter else len(text.encode("utf-8"))
        if not isinstance(value, int) or isinstance(value, bool) or value < 0:
            raise ValueError("token counter must return a nonnegative integer")
        return value

    return count


def _manifest(adapter: Adapter | None, destination: Destination) -> CapabilityManifest | None:
    if adapter is None or adapter.name != destination.adapter:
        return None
    try:
        manifest = adapter.manifest(destination.adapter_version)
    except Exception:
        return None
    if (
        manifest is None
        or (manifest.adapter, manifest.version)
        != (destination.adapter, destination.adapter_version)
        or manifest.delivery.get(destination.point) != "yes"
    ):
        return None
    return manifest


def deliver(
    destination: Destination,
    blocks: Iterable[DeliveryBlock],
    budget: int,
    *,
    recorder: Recorder,
    approval: Approval | None = None,
    exclude_globs: tuple[str, ...] = (),
    explicit_resume: bool = False,
    notice: ResumeNotice | None = None,
    adapter: Adapter | None = None,
    fallback: Literal["cli", "mcp", "http"] = "cli",
    token_counter: Callable[[str], int] | None = None,
) -> DeliveryResult:
    """Prepare only approved fields; defaults to notice-only and no field access.

    Defaults cannot be weakened by caller exclusions: additions are unioned with
    the capture defaults. CLI/MCP fallback obeys exactly the same projection.
    The caller supplies current approval at invocation, not a cached payload.
    """
    if not isinstance(budget, int) or isinstance(budget, bool) or budget <= 0:
        raise ValueError("positive integer budget required")
    if fallback not in {"cli", "mcp", "http"}:
        raise ValueError("invalid fallback")
    if not isinstance(explicit_resume, bool):
        raise ValueError("explicit_resume must be a boolean")
    if isinstance(exclude_globs, (str, bytes)):
        raise ValueError("exclusion globs must be a collection of patterns")
    count = _counter(token_counter)
    globs = DEFAULT_EXCLUDE_GLOBS + tuple(exclude_globs)
    if any(not isinstance(g, str) or not g for g in globs):
        raise ValueError("empty or invalid exclusion glob")
    patterns = _exclusions(globs)
    allowed = approval.fields if approval and approval.destination == destination else frozenset()
    notice_only = not explicit_resume or destination.point == "session_start"
    if notice_only:
        identity = "A saved handoff is available"
        if (
            notice is not None
            and {Field.TASK, Field.CHECKPOINT} <= allowed
            and not _excluded(f"{notice.task_id} {notice.checkpoint_seq}", patterns)
        ):
            identity = f"Task {notice.task_id} has saved checkpoint {notice.checkpoint_seq}"
        payload = f"{FRAMING} {identity}; run `parallax resume` to review it.\n"
    else:
        visible = [
            b
            for b in blocks
            if b.field in allowed and not any(_excluded(s, patterns) for s in (b.text, *b.paths))
        ]
        omitted = False
        minimum: int | None = None
        while True:
            # JSON keeps data on one line and escapes control/bidi characters.
            lines = [
                FRAMING,
                WARNING,
                *[f"{b.field.value}: {_literal(b.text)}" for b in visible],
            ]
            if omitted:
                lines.append("Budget omitted approved fields; retrieve the full local handoff.")
            payload = "\n".join(lines) + "\n"
            size = count(payload)
            minimum = size if minimum is None else min(minimum, size)
            if size <= budget:
                break
            index = next(
                (
                    i
                    for i in reversed(range(len(visible)))
                    if not visible[i].required
                    and visible[i].field
                    not in {
                        Field.TESTS,
                        Field.CAPTURE,
                        Field.CHECKPOINT,
                        Field.REQUESTS,
                        Field.LABELS,
                    }
                ),
                None,
            )
            if index is None:
                raise RenderBudgetError(minimum, budget)
            visible.pop(index)
            omitted = True
    if count(payload) > budget:
        raise RenderBudgetError(count(payload), budget)
    output = payload
    route: Route = fallback
    reason = "unsupported_delivery"
    if destination.point in {"cli", "mcp", "http"}:
        route = (
            "http"
            if destination.point == "http"
            else "cli"
            if destination.point == "cli"
            else "mcp"
        )
        reason = "local_output"
    else:
        manifest = _manifest(adapter, destination)
        # Unknown limits cannot be guessed from prose. Qualifiers must supply one
        # of these exact units; test the final wrapper as well as the payload.
        limit = (
            re.fullmatch(r"([1-9][0-9]*) (bytes|chars|tokens)", manifest.payload_limit or "")
            if manifest
            else None
        )
        if limit and adapter is not None:
            try:
                wrapped = adapter.render_delivery(destination.point, payload)
            except Exception:
                wrapped = None
                reason = "formatter_error"
            if isinstance(wrapped, str) and wrapped:
                units = {
                    "bytes": len(wrapped.encode("utf-8")),
                    "chars": len(wrapped),
                    "tokens": count(wrapped),
                }
                if count(wrapped) <= budget and units[limit[2]] <= int(limit[1]):
                    output, route, reason = wrapped, "hook", "qualified_delivery"
                else:
                    reason = "wrapper_over_budget"
    record = DeliveryRecord(
        destination,
        sha256_hex(payload),
        sha256_hex(output),
        clock.now(),
        count(output),
        route,
        reason,
    )
    # A log failure returns no output for emission. Formatter calls above perform
    # no transmission; P1/S05 must emit only the returned result.output.
    recorder.record(record)
    return DeliveryResult(output, payload, record)
