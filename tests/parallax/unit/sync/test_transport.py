from __future__ import annotations

import pytest

from parallax.sync.transport import Receipt, SyncReadError, TandemTransport


@pytest.mark.parametrize(
    ("body", "expected"),
    [
        ({"operation_id": "ticket", "receipt": None}, None),
        (
            {"operation_id": "ticket", "receipt": {"result": "applied", "object_version": 3}},
            Receipt("applied", 3),
        ),
        (
            {"operation_id": "ticket", "receipt": {"result": "conflict", "object_version": 4}},
            Receipt("conflict", 4),
        ),
        (
            {"operation_id": "ticket", "receipt": {"result": "conflict", "object_version": None}},
            Receipt("conflict"),
        ),
    ],
)
def test_operation_receipt_sends_only_identifiers(
    monkeypatch: pytest.MonkeyPatch, body: dict[str, object], expected: Receipt | None
) -> None:
    transport = TandemTransport("http://127.0.0.1", "publisher")

    def request(path: str, request_body: dict[str, object]) -> tuple[int, dict[str, object]]:
        assert path == "ops/receipt"
        assert request_body == {"scope": "repo", "operation_id": "ticket"}
        return 200, body

    monkeypatch.setattr(transport, "_request", request)
    assert transport.operation_receipt("repo", "ticket") == expected


@pytest.mark.parametrize(
    ("status", "body"),
    [
        (404, {}),
        (200, {"operation_id": "other", "receipt": None}),
        (200, {"operation_id": "ticket"}),
        (200, {"operation_id": "ticket", "receipt": {"result": "applied", "object_version": True}}),
    ],
)
def test_operation_receipt_requires_a_verified_response(
    monkeypatch: pytest.MonkeyPatch, status: int, body: dict[str, object]
) -> None:
    transport = TandemTransport("http://127.0.0.1", "publisher")
    monkeypatch.setattr(transport, "_request", lambda _path, _body: (status, body))
    with pytest.raises(SyncReadError, match="operation receipt"):
        transport.operation_receipt("repo", "ticket")
