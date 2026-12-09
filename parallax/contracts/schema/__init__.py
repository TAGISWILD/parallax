"""Packaged SQL schema files for the local store."""

from __future__ import annotations

from importlib import resources

SCHEMA_FILES: tuple[str, ...] = (
    "local_v1.sql",
    "002_checkpoint_ownership.sql",
    "003_cards.sql",
    "004_jobs.sql",
    "005_distilled_cards.sql",
    "006_working_notes.sql",
    "007_understanding.sql",
    "008_transcripts.sql",
    "009_transcript_integrity.sql",
    "010_sync.sql",
    "011_projection_cache_expiry.sql",
    "012_sync_intents.sql",
    "013_sync_delivery.sql",
    "014_sync_intent_origin.sql",
    "015_note_anchor.sql",
)


def load_schema(name: str = "local_v1.sql") -> str:
    """Return the text of a packaged schema file."""
    if name not in SCHEMA_FILES:
        raise KeyError(f"unknown schema file: {name}")
    return resources.files(__name__).joinpath(name).read_text(encoding="utf-8")
