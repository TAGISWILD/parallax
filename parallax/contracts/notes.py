"""Working notes (contract v6; decision D19).

A working note is what an agent said about its own work: its approach, findings,
dead ends and next steps, in its own words. It carries the agent's *stated* thinking
across a handoff; hidden reasoning is never captured (v5 §4).

* ``AGENT_LAST_MESSAGE``: the agent's final message of a turn, taken from the hook
  payload (``last_assistant_message`` on ``Stop``/``StopFailure``). Captured only when
  ``parallax_notes`` is on.
* ``EXPLICIT``: written on purpose by a person or agent (CLI or MCP).

Notes are immutable, redacted before persistence, bounded in length, and delivered
only when the ``notes`` field is approved for the destination.
"""

from __future__ import annotations

from dataclasses import dataclass

from parallax.contracts._compat import StrEnum

MAX_NOTE_CHARS = 4000


class NoteSource(StrEnum):
    AGENT_LAST_MESSAGE = "agent_last_message"
    EXPLICIT = "explicit"


@dataclass(frozen=True, slots=True)
class WorkingNote:
    note_id: str
    task_id: str
    session_id: str | None  # None: explicit note not tied to an agent session
    source: NoteSource
    hook: str | None  # e.g. "Stop", "StopFailure"; None for explicit notes
    author: str  # adapter name for agent notes; person or "agent:<name>" for explicit
    text: str  # redacted, at most MAX_NOTE_CHARS
    original_chars: int  # length before redaction and truncation
    truncated: bool
    redactions: int  # how many secrets or paths were replaced
    recorded_at: str
    # Contract v15, assigned inside the note's write transaction, never by the caller.
    # ``checkpoint_id``: the session's latest checkpoint when the note was written.
    # All None: written before anchoring existed, or by no session. Not placeable.
    checkpoint_id: str | None = None
    holder_generation_at_commit: int | None = None
    holder_session_id_at_commit: str | None = None

    def __post_init__(self) -> None:
        if not self.text.strip():
            raise ValueError("a working note needs text")
        if len(self.text) > MAX_NOTE_CHARS:
            raise ValueError(f"a working note is at most {MAX_NOTE_CHARS} characters")
        if self.redactions < 0 or self.original_chars < 0:
            raise ValueError("counts cannot be negative")
