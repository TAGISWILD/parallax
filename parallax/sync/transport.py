"""Tandem's viewer-bound pull and snapshot wire format."""

from __future__ import annotations

import hashlib
import ipaddress
import json
import math
from dataclasses import dataclass
from typing import Protocol
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode, urlsplit
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener

Scalar = str | int | float | bool | None


class SyncReadError(Exception):
    """Current publication content could not be verified."""


class RebuildRequired(SyncReadError):
    """The saved cursor has expired or its authorization changed."""


@dataclass(frozen=True, slots=True)
class Projection:
    publication_id: str
    revision_id: str
    fields: dict[str, Scalar]


@dataclass(frozen=True, slots=True)
class Tombstone:
    publication_id: str


@dataclass(frozen=True, slots=True)
class Snapshot:
    watermark: str
    access_generation: str
    projections: tuple[Projection, ...]


@dataclass(frozen=True, slots=True)
class FeedPage:
    cursor: str
    access_generation: str
    entries: tuple[Projection | Tombstone, ...]
    has_more: bool


class SyncTransport(Protocol):
    @property
    def scope(self) -> str: ...

    def snapshot(self) -> Snapshot: ...

    def pull(self, cursor: str) -> FeedPage: ...


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(
        self, req: Request, fp: object, code: int, msg: str, headers: object, newurl: str
    ) -> None:
        return None


def _object(value: object) -> dict[str, object]:
    if not isinstance(value, dict) or any(not isinstance(key, str) for key in value):
        raise SyncReadError("Invalid Tandem object.")
    return value


def _text(value: object) -> str:
    if not isinstance(value, str) or not value:
        raise SyncReadError("Invalid Tandem identifier.")
    return value


def _items(value: object) -> list[object]:
    if not isinstance(value, list):
        raise SyncReadError("Invalid Tandem page.")
    return value


def _projection(value: dict[str, object]) -> Projection:
    fields: dict[str, Scalar] = {}
    for key, field in _object(value.get("fields")).items():
        if field is not None and not isinstance(field, (str, int, float, bool)):
            raise SyncReadError("Invalid Tandem projection field.")
        if isinstance(field, float) and not math.isfinite(field):
            raise SyncReadError("Invalid Tandem projection number.")
        fields[key] = field
    return Projection(_text(value.get("publication_id")), _text(value.get("revision_id")), fields)


class TandemTransport:
    """Use the caller's CLI bearer token without storing it in SQLite."""

    def __init__(
        self, origin: str, token: str, *, timeout: float = 15, page_size: int = 100
    ) -> None:
        parts = urlsplit(origin)
        if (
            not parts.hostname
            or parts.username is not None
            or parts.password is not None
            or parts.path not in ("", "/")
            or parts.query
            or parts.fragment
        ):
            raise ValueError("Use a Tandem origin without a path or credentials.")
        if parts.scheme == "http":
            try:
                loopback = ipaddress.ip_address(parts.hostname).is_loopback
            except ValueError:
                loopback = False
            if not loopback:
                raise ValueError("Tandem HTTP is restricted to literal loopback addresses.")
        elif parts.scheme != "https":
            raise ValueError("Use HTTPS for Tandem sync.")
        if not token or any(char.isspace() or ord(char) < 32 for char in token):
            raise ValueError("A Tandem CLI bearer token is required.")
        if not 1 <= page_size <= 100:
            raise ValueError("Tandem feed page size must be between 1 and 100.")
        base = f"{parts.scheme}://{parts.netloc.lower()}"
        self._base = base + "/api/parallax/v1/"
        self._token = token
        self._scope = hashlib.sha256((base + "\0" + token).encode()).hexdigest()
        self._timeout = timeout
        self._page_size = page_size
        self._opener = build_opener(ProxyHandler({}), _NoRedirect())

    @property
    def scope(self) -> str:
        return self._scope

    def _read(self, path: str) -> dict[str, object]:
        request = Request(self._base + path, headers={"Authorization": f"Bearer {self._token}"})
        try:
            with self._opener.open(request, timeout=self._timeout) as response:
                return _object(json.load(response))
        except HTTPError as exc:
            exc.close()
            if exc.code in (409, 410):
                raise RebuildRequired("Tandem requires a fresh snapshot.") from None
            raise SyncReadError(f"Tandem sync returned HTTP {exc.code}.") from None
        except (URLError, OSError, ValueError):
            raise SyncReadError("Could not read a current Tandem projection.") from None

    def snapshot(self) -> Snapshot:
        page = self._read("snapshot")
        return Snapshot(
            _text(page.get("watermark")),
            _text(page.get("access_generation")),
            tuple(_projection(_object(item)) for item in _items(page.get("projections"))),
        )

    def pull(self, cursor: str) -> FeedPage:
        page = self._read("feed?" + urlencode({"cursor": cursor, "limit": self._page_size}))
        entries: list[Projection | Tombstone] = []
        for item in _items(page.get("entries")):
            entry = _object(item)
            if entry.get("kind") == "projection":
                entries.append(_projection(entry))
            elif entry.get("kind") == "tombstone":
                entries.append(Tombstone(_text(entry.get("publication_id"))))
            else:
                raise SyncReadError("Invalid Tandem feed entry.")
        more = page.get("has_more")
        if not isinstance(more, bool):
            raise SyncReadError("Invalid Tandem feed continuation.")
        return FeedPage(
            _text(page.get("cursor")), _text(page.get("access_generation")), tuple(entries), more
        )
