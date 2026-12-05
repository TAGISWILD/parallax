"""The single source of record timestamps (01-contracts §1 rule 2).

Every timestamp is a UTC ISO 8601 string with milliseconds and a ``Z`` suffix, for
example ``2026-12-05T10:15:30.123Z``. Such strings sort chronologically as text.
Tests swap the clock with :func:`set_clock` or :func:`use_clock`.
"""

from __future__ import annotations

import threading
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone

ClockFn = Callable[[], datetime]


def format_time(moment: datetime) -> str:
    if moment.tzinfo is None:
        raise ValueError("timestamps must be timezone-aware")
    utc = moment.astimezone(timezone.utc)
    return utc.strftime("%Y-%m-%dT%H:%M:%S.") + f"{utc.microsecond // 1000:03d}Z"


def parse_time(text: str) -> datetime:
    """Parse a timestamp produced by :func:`format_time`."""
    if not text.endswith("Z"):
        raise ValueError(f"not a Parallax UTC timestamp: {text!r}")
    return datetime.strptime(text, "%Y-%m-%dT%H:%M:%S.%fZ").replace(tzinfo=timezone.utc)


def system_clock() -> datetime:
    return datetime.now(timezone.utc)


_lock = threading.Lock()
_clock: ClockFn = system_clock


def now() -> str:
    """Current time as a Parallax timestamp."""
    return format_time(_clock())


def set_clock(clock: ClockFn) -> ClockFn:
    """Install ``clock`` and return the previous one."""
    global _clock
    with _lock:
        previous = _clock
        _clock = clock
    return previous


@contextmanager
def use_clock(clock: ClockFn) -> Iterator[ClockFn]:
    previous = set_clock(clock)
    try:
        yield clock
    finally:
        set_clock(previous)


class FakeClock:
    """Deterministic clock for tests: each read returns the current time, then steps."""

    def __init__(
        self,
        start: datetime | None = None,
        step: timedelta = timedelta(milliseconds=1),
    ) -> None:
        self._now = start or datetime(2026, 1, 1, tzinfo=timezone.utc)
        if self._now.tzinfo is None:
            raise ValueError("FakeClock start must be timezone-aware")
        self._step = step
        self._lock = threading.Lock()

    def __call__(self) -> datetime:
        with self._lock:
            current = self._now
            self._now = current + self._step
        return current

    def advance(self, delta: timedelta) -> None:
        with self._lock:
            self._now += delta

    def peek(self) -> datetime:
        with self._lock:
            return self._now
