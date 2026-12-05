"""Hosted distillation jobs (01-contracts §4.2). Shapes frozen in P0; P5 extends."""

from __future__ import annotations

from dataclasses import dataclass

MAX_PAYLOAD_BYTES = 8 * 1024
JOB_TTL_HOURS = 24


@dataclass(frozen=True, slots=True)
class ConsentGeneration:
    provider: str
    generation: int
    granted_at: str
    withdrawn_at: str | None
    payload_classes: frozenset[str]

    @property
    def active(self) -> bool:
        return self.withdrawn_at is None


@dataclass(frozen=True, slots=True)
class HostedJob:
    job_id: str
    provider: str
    consent_generation: int
    source_session_id: str
    source_range: tuple[str | None, str | None]
    payload: bytes  # at most 8 KiB UTF-8, minimised
    byte_count: int
    created_at: str
    expires_at: str  # created_at + 24 h
    source_deletion_generation: int

    def __post_init__(self) -> None:
        if len(self.payload) > MAX_PAYLOAD_BYTES:
            raise ValueError(f"hosted payload exceeds {MAX_PAYLOAD_BYTES} bytes")
        if self.byte_count != len(self.payload):
            raise ValueError("byte_count must equal the payload length")
