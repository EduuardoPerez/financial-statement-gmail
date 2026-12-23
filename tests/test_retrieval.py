import base64
from copy import deepcopy

import pytest

from financial_statement_gmail.auth import Authorization
from financial_statement_gmail.retrieval import (
    GoogleGateway,
    Limits,
    RetrievalError,
    retrieve,
    retrieve_authorized,
    search_query,
)

REQUEST = {
    "schema_version": "1.0",
    "start": "2026-01-12",
    "end": "2026-01-12",
    "timezone": "America/Argentina/Buenos_Aires",
    "merchant_aliases": ["Example Store"],
    "references": ["order-123"],
    "amount": "12.30",
    "currency": "ARS",
    "provider": "gmail",
}


def part(data=b"synthetic", mime="text/plain", part_id="1"):
    return {
        "mimeType": mime,
        "partId": part_id,
        "body": {"size": len(data), "data": base64.urlsafe_b64encode(data).decode()},
    }


def message(message_id, stamp, parts):
    return {
        "id": message_id,
        "internalDate": str(stamp),
        "payload": {"mimeType": "multipart/mixed", "parts": parts},
        "snippet": "unrelated data should never be returned",
    }


class Fake:
    def __init__(self, pages, messages):
        self.pages = iter(pages)
        self.messages = messages
        self.calls = []

    def get(self, path, params):
        self.calls.append((path, params))
        if not path:
            return next(self.pages)
        value = self.messages[path]
        if isinstance(value, Exception):
            raise value
        return deepcopy(value)


def test_local_midnight_and_pagination():
    query, start, end = search_query(REQUEST)
    assert start == 1768186800000
    assert end - start == 86400000
    gateway = Fake(
        [
            {"messages": [{"id": "a"}, {"id": "old"}], "nextPageToken": "next"},
            {"messages": [{"id": "a"}, {"id": "b"}, {"id": "future"}]},
        ],
        {
            "/a": message("a", start, [part()]),
            "/b": message("b", end - 1, [part(b"other")]),
            "/old": message("old", start - 1, [part()]),
            "/future": message("future", end, [part()]),
        },
    )
    artifact, data = retrieve(REQUEST, gateway)
    assert artifact["status"] == "available"
    assert [item["message_id"] for item in artifact["messages"]] == ["a", "b"]
    assert list(data.values()) == [b"synthetic", b"other"]
    assert [p for p, _ in gateway.calls].count("/a") == 1
    assert gateway.calls[0][1]["q"] == query
    assert gateway.calls[3][1]["pageToken"] == "next"
    assert "unrelated data" not in str(artifact)


def test_pdf_attachment_and_unsupported_part():
    _, start, _ = search_query(REQUEST)
    pdf = part(b"pdf", "application/pdf", "2")
    pdf["body"] = {"size": 3, "attachmentId": "att"}
    zip_part = {"mimeType": "application/zip", "filename": "file.zip"}
    gateway = Fake(
        [{"messages": [{"id": "a"}]}],
        {
            "/a": message("a", start, [pdf, zip_part]),
            "/a/attachments/att": {"size": 3, "data": "cGRm"},
        },
    )
    artifact, data = retrieve(REQUEST, gateway)
    assert artifact["status"] == "partial"
    assert artifact["limitations"] == ["unsupported_attachment"]
    assert list(data.values()) == [b"pdf"]


def test_missing_part_and_access_loss():
    _, start, _ = search_query(REQUEST)
    missing = part()
    missing["body"].pop("data")
    gateway = Fake(
        [{"messages": [{"id": "a"}, {"id": "b"}]}],
        {
            "/a": message("a", start, [missing]),
            "/b": RetrievalError("authorization_lost"),
        },
    )
    artifact, data = retrieve(REQUEST, gateway)
    assert artifact["status"] == "partial"
    assert "authorization_lost" in artifact["limitations"]
    assert "missing_or_oversize_part" in artifact["limitations"]
    assert data == {}


def test_no_match_and_truncated_search():
    assert retrieve(REQUEST, Fake([{}], {}))[0]["status"] == "no_match"
    artifact, _ = retrieve(
        REQUEST, Fake([{"nextPageToken": "next"}], {}), Limits(pages=1)
    )
    assert artifact["status"] == "unavailable"
    assert artifact["limitations"] == ["page_limit"]


def test_oversize_attachment_not_downloaded():
    _, start, _ = search_query(REQUEST)
    pdf = {"mimeType": "application/pdf", "body": {"size": 999, "attachmentId": "att"}}
    gateway = Fake([{"messages": [{"id": "a"}]}], {"/a": message("a", start, [pdf])})
    artifact, data = retrieve(REQUEST, gateway, Limits(part_bytes=10))
    assert artifact["status"] == "partial"
    assert "part_size_limit" in artifact["limitations"]
    assert len(gateway.calls) == 2
    assert not data


def test_unavailable_authorization_no_network():
    artifact, data = retrieve_authorized(REQUEST, Authorization("disabled"))
    assert artifact["status"] == "unavailable"
    assert not data


class Response:
    def __init__(self, status):
        self.status_code = status

    def json(self):
        return {}

    def iter_content(self, chunk_size):
        yield b"{}"

    def close(self):
        pass

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.close()


class Session:
    def __init__(self, statuses):
        self.statuses = iter(statuses)
        self.calls = []

    def get(self, url, **kwargs):
        self.calls.append(url)
        return Response(next(self.statuses))


def test_retry_and_access_denied():
    pytest.importorskip("google.auth")
    session = Session([429, 503, 200])
    pauses = []
    assert GoogleGateway(session, pauses.append).get("", {}) == {}
    assert pauses == [1, 2]
    session = Session([403])
    with pytest.raises(RetrievalError, match="access_denied"):
        GoogleGateway(session, pauses.append).get("", {})
    assert len(session.calls) == 1
