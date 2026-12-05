"""Transmission-start boundary. Only literal loopback; no DNS, proxy or redirect."""

from __future__ import annotations

import http.client
import json
from collections.abc import Callable
from dataclasses import dataclass
from typing import Protocol
from urllib.parse import urlsplit

from parallax.contracts.jobs import MAX_PAYLOAD_BYTES
from parallax.distill.minimise import encode

Authorize = Callable[[], bool]


class TransportError(Exception):
    def __init__(self, initiated: bool) -> None:
        super().__init__("local model request failed; content omitted")
        self.initiated = initiated


class Pending(Protocol):
    def finish(self) -> bytes: ...


class Transport(Protocol):
    provider: str

    def prepare(self, payload: bytes) -> bytes: ...
    def begin(self, payload: bytes, authorize: Authorize) -> Pending: ...


@dataclass
class RecordedPending:
    response: bytes
    during: Callable[[], None] | None = None
    fail: bool = False

    def finish(self) -> bytes:
        if self.during:
            self.during()
        if self.fail:
            raise TransportError(True)
        return self.response


class RecordingTransport:
    def __init__(
        self,
        provider: str,
        response: bytes,
        *,
        before: Callable[[], None] | None = None,
        during: Callable[[], None] | None = None,
        fail: bool = False,
    ) -> None:
        self.provider, self.response = provider, response
        self.before, self.during, self.fail = before, during, fail
        self.started: list[bytes] = []

    def prepare(self, payload: bytes) -> bytes:
        if self.before:
            self.before()
        return payload

    def begin(self, payload: bytes, authorize: Authorize) -> Pending:
        if not authorize():
            raise TransportError(False)
        self.started.append(payload)  # Exact simulated transmission-start point.
        return RecordedPending(self.response, self.during, self.fail)


@dataclass
class HttpPending:
    connection: http.client.HTTPConnection

    def finish(self) -> bytes:
        try:
            response = self.connection.getresponse()
            raw = response.read(MAX_PAYLOAD_BYTES + 1)
            if response.status != 200 or len(raw) > MAX_PAYLOAD_BYTES:
                raise TransportError(True)
            result = json.loads(raw)
            if (
                not isinstance(result, dict)
                or result.get("done") is not True
                or not isinstance(result.get("response"), str)
            ):
                raise TransportError(True)
            content: bytes = str(result["response"]).encode("utf-8")
            if len(content) > MAX_PAYLOAD_BYTES:
                raise TransportError(True)
            return content
        except (OSError, ValueError, http.client.HTTPException) as exc:
            raise TransportError(True) from exc
        finally:
            self.connection.close()


class LoopbackTransport:
    def __init__(self, endpoint: str, model: str, *, local_only_server: bool = False) -> None:
        if not local_only_server or "cloud" in model.casefold():
            raise ValueError(
                "Configure the trusted local daemon with cloud disabled, then explicitly confirm local_only_server"
            )
        url = urlsplit(endpoint)
        if (
            url.scheme != "http"
            or url.hostname not in {"127.0.0.1", "::1"}
            or url.username is not None
            or url.password is not None
            or url.path != "/api/generate"
            or url.query
            or url.fragment
            or not model
            or len(model) > 100
            or any(ord(c) < 32 for c in model)
        ):
            raise ValueError(
                "use a literal-loopback http://127.0.0.1:PORT/api/generate endpoint and a local model"
            )
        self.host, self.port = url.hostname, url.port or 11434
        self.model = model
        self.provider = f"ollama:{endpoint}:{model}"

    def prepare(self, payload: bytes) -> bytes:
        source = json.loads(payload)
        schema = {
            "type": "object",
            "additionalProperties": False,
            "required": ["question", "proposed_conclusion", "rejected_options", "evidence_refs"],
            "properties": {
                "question": {"type": "string", "minLength": 1, "maxLength": 160},
                "proposed_conclusion": {"type": "string", "minLength": 1, "maxLength": 400},
                "rejected_options": {
                    "type": "array",
                    "maxItems": 4,
                    "items": {"type": "string", "maxLength": 80},
                },
                "evidence_refs": {
                    "type": "array",
                    "maxItems": 1,
                    "items": {"type": "string", "enum": source["evidence_refs"]},
                },
            },
        }
        data = encode(
            {
                "model": self.model,
                "prompt": payload.decode("utf-8"),
                "stream": False,
                "keep_alive": 0,
                "format": schema,
                "think": False,
                "system": "Propose only an unverified draft from these outcome categories. Return JSON with question, proposed_conclusion, rejected_options (strings), evidence_refs (only the supplied IDs). Do not invent evidence or claim verification.",
                "options": {"num_predict": 512},
            }
        )
        if len(data) > MAX_PAYLOAD_BYTES:
            raise TransportError(False)
        return data

    def begin(self, payload: bytes, authorize: Authorize) -> Pending:
        connection = http.client.HTTPConnection(self.host, self.port, timeout=2)
        initiated = False
        handed_off = False
        try:
            connection.connect()  # Literal IP only. No proxy/DNS or HTTP redirect.
            if not authorize():
                raise TransportError(False)
            initiated = True
            connection.request(
                "POST", "/api/generate", body=payload, headers={"Content-Type": "application/json"}
            )
            if connection.sock:
                connection.sock.settimeout(30)
            handed_off = True
            return HttpPending(connection)
        except (OSError, http.client.HTTPException, TransportError) as exc:
            raise TransportError(initiated) from exc
        finally:
            if not handed_off:
                connection.close()
