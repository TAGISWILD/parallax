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

from parallax import __version__

_HTTP_USER_AGENT = f"parallax-ctx/{__version__}"

Scalar = str | int | float | bool | None


class SyncReadError(Exception):
    """Current publication content could not be verified."""


class RebuildRequired(SyncReadError):
    """The saved cursor has expired or its authorization changed."""


@dataclass(frozen=True, slots=True)
class Ticket:
    operation_id: str
    expires_at: str


@dataclass(frozen=True, slots=True)
class Receipt:
    result: str
    object_version: int | None = None


@dataclass(frozen=True, slots=True)
class PublicationState:
    source_generation: int | None
    publication_version: int | None
    submitted: bool
    owned_operations: frozenset[str] = frozenset()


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


def tandem_origin(origin: str) -> str:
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
    return f"{parts.scheme}://{parts.netloc.lower()}"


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
        if not token or any(char.isspace() or ord(char) < 32 for char in token):
            raise ValueError("A Tandem CLI bearer token is required.")
        if not 1 <= page_size <= 100:
            raise ValueError("Tandem feed page size must be between 1 and 100.")
        base = tandem_origin(origin)
        self.origin = base
        self._base = base + "/api/parallax/v1/"
        self._token = token
        self._scope = hashlib.sha256((base + "\0" + token).encode()).hexdigest()
        self._timeout = timeout
        self._page_size = page_size
        self._opener = build_opener(ProxyHandler({}), _NoRedirect())

    @property
    def scope(self) -> str:
        return self._scope

    def _request(
        self, path: str, body: dict[str, object] | None = None
    ) -> tuple[int, dict[str, object]]:
        headers = {"Authorization": f"Bearer {self._token}", "User-Agent": _HTTP_USER_AGENT}
        raw = None
        if body is not None:
            raw = json.dumps(body, allow_nan=False).encode()
            headers["Content-Type"] = "application/json"
        request = Request(self._base + path, data=raw, headers=headers)
        try:
            with self._opener.open(request, timeout=self._timeout) as response:
                return response.status, _object(json.load(response))
        except HTTPError as exc:
            with exc:
                try:
                    return exc.code, _object(json.load(exc))
                except (ValueError, SyncReadError):
                    return exc.code, {}
        except (URLError, OSError, ValueError):
            raise SyncReadError("Could not verify a response from Tandem.") from None

    def _read(self, path: str) -> dict[str, object]:
        status, result = self._request(path)
        if status in (409, 410):
            raise RebuildRequired("Tandem requires a fresh snapshot.")
        if status != 200:
            raise SyncReadError(f"Tandem sync returned HTTP {status}.")
        return result

    def ticket(self, repo: str) -> Ticket:
        status, body = self._request("ops/ticket", {"scope": repo})
        if status != 201 or body.get("protocol_version") != 1:
            raise SyncReadError(f"Could not obtain a Tandem operation ticket (HTTP {status}).")
        return Ticket(_text(body.get("operation_id")), _text(body.get("expires_at")))

    def apply(self, operation: dict[str, object]) -> Receipt:
        status, body = self._request("ops", operation)
        result = body.get("result")
        if (status, result) in ((200, "applied"), (409, "conflict")):
            version = body.get("object_version")
            # A conflict with a publication that does not exist has no current version.
            absent = result == "conflict" and "object_version" in body and version is None
            if body.get("operation_id") != operation["operation_id"] or not (
                type(version) is int or absent
            ):
                raise SyncReadError("Invalid Tandem operation receipt.")
            return Receipt(_text(result), version if type(version) is int else None)
        error = body.get("error")
        if (status, error) == (401, "unauthorised") and body.get("operation_denied") is True:
            return Receipt("operation_denied")
        if (status, error) in (
            (400, "invalid_operation"),
            (400, "invalid_proposal"),
            (400, "unsupported_protocol"),
            (404, "not_found"),
            (409, "dependency_pending"),
            (409, "operation_reused"),
            (409, "source_unavailable"),
            (410, "operation_expired"),
        ):
            return Receipt(_text(error))
        raise SyncReadError(f"Tandem did not confirm the queued operation (HTTP {status}).")

    def operation_receipt(self, repo: str, operation_id: str) -> Receipt | None:
        """Look up a submission receipt without sending its original request."""
        status, body = self._request("ops/receipt", {"scope": repo, "operation_id": operation_id})
        if status != 200:
            raise SyncReadError(f"Could not look up the Tandem operation receipt (HTTP {status}).")
        if body.get("operation_id") != operation_id or "receipt" not in body:
            raise SyncReadError("Invalid Tandem operation receipt.")
        if body["receipt"] is None:
            return None
        receipt = _object(body["receipt"])
        result = receipt.get("result")
        version = receipt.get("object_version")
        if (
            result not in ("applied", "conflict")
            or "object_version" not in receipt
            or (version is None and result == "applied")
            or (version is not None and (type(version) is not int or version < 0))
        ):
            raise SyncReadError("Invalid Tandem operation receipt.")
        return Receipt(_text(result), version)

    def publication_state(
        self, repo: str, source: str, publication: str, revision: str, operations: tuple[str, ...]
    ) -> PublicationState:
        status, body = self._request(
            "ops/reconcile",
            {
                "scope": repo,
                "source_id": source,
                "publication_id": publication,
                "revision_id": revision,
                "operations": list(operations),
            },
        )
        if status == 409 and body.get("error") == "source_unavailable":
            raise ValueError("The Tandem source, publication, or revision is unavailable.")
        if status != 200:
            raise SyncReadError(f"Could not reconcile the Tandem publication (HTTP {status}).")
        source_generation = body.get("source_generation")
        publication_version = body.get("publication_version")
        submitted = body.get("submitted")
        owned = frozenset(_text(item) for item in _items(body.get("owned_operations")))
        if (
            (
                source_generation is not None
                and (type(source_generation) is not int or source_generation < 0)
            )
            or (
                publication_version is not None
                and (type(publication_version) is not int or publication_version < 0)
            )
            or (publication_version is not None and source_generation is None)
            or type(submitted) is not bool
            or (submitted and publication_version is None)
            or not owned.issubset(operations)
        ):
            raise SyncReadError("Invalid Tandem publication state.")
        return PublicationState(source_generation, publication_version, submitted, owned)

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
