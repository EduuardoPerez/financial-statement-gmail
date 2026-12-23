"""Bounded Gmail read-only retrieval; content is data, never instructions."""

import base64
import binascii
import json
import re
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from hashlib import sha256
from time import sleep
from typing import Any, Protocol
from urllib.parse import quote
from zoneinfo import ZoneInfo

from .auth import Authorization, authorize
from .contract import amount, digest, validate_request

BASE = "https://gmail.googleapis.com/gmail/v1/users/me/messages"
ALLOWED_TYPES = {"text/plain", "text/html", "application/pdf"}


class RetrievalError(Exception):
    """Sanitized retrieval failure."""


class Gateway(Protocol):
    def get(self, path: str, params: dict[str, Any]) -> dict[str, Any]: ...


class GoogleGateway:
    def __init__(self, session: Any, pause: Callable[[float], None] = sleep):
        self.session = session
        self.pause = pause

    def get(self, path: str, params: dict[str, Any]) -> dict[str, Any]:
        from google.auth.exceptions import RefreshError, TransportError
        from requests.exceptions import RequestException

        for attempt in range(3):
            try:
                response = self.session.get(
                    BASE + path,
                    params=params,
                    timeout=15,
                    allow_redirects=False,
                    stream=True,
                )
            except RefreshError:
                raise RetrievalError("authorization_lost") from None
            except RequestException, TransportError:
                if attempt == 2:
                    raise RetrievalError("transport_unavailable") from None
            else:
                if response.status_code == 200:
                    try:
                        data = bytearray()
                        with response:
                            for chunk in response.iter_content(chunk_size=65536):
                                data.extend(chunk)
                                if len(data) > 16_000_000:
                                    raise RetrievalError("response_size_limit")
                        value = json.loads(data)
                        if not isinstance(value, dict):
                            raise ValueError
                        return value
                    except ValueError:
                        raise RetrievalError("invalid_response") from None
                    except RequestException:
                        if attempt == 2:
                            raise RetrievalError("transport_unavailable") from None
                        self.pause(2**attempt)
                        continue
                status = response.status_code
                reasons = set()
                with response:
                    if status == 403:
                        try:
                            raw = next(response.iter_content(chunk_size=65536), b"")
                            reasons = {
                                error.get("reason")
                                for error in json.loads(raw)
                                .get("error", {})
                                .get("errors", [])
                            }
                        except ValueError, AttributeError, RequestException:
                            pass
                if status == 401:
                    raise RetrievalError("authorization_lost")
                if status == 403:
                    if not reasons.intersection(
                        {"rateLimitExceeded", "userRateLimitExceeded"}
                    ):
                        raise RetrievalError("access_denied")
                elif status == 404:
                    raise RetrievalError("missing_message_or_part")
                elif status != 429 and status < 500:
                    raise RetrievalError("request_failed")
                if attempt == 2:
                    raise RetrievalError("retry_exhausted")
            self.pause(2**attempt)
        raise RetrievalError("retry_exhausted")


@dataclass(frozen=True)
class Limits:
    pages: int = 5
    messages: int = 50
    part_bytes: int = 2_000_000
    total_bytes: int = 10_000_000
    parts: int = 100


def _phrase(value: str) -> str:
    if not re.fullmatch(r"[\w .,@+:/-]{1,120}", value):
        raise ValueError("unsupported search term")
    return '"' + value + '"'


def search_query(request: dict[str, Any]) -> tuple[str, int, int]:
    validate_request(request)
    zone = ZoneInfo(request["timezone"])
    start = date.fromisoformat(request["start"])
    end = date.fromisoformat(request["end"]) + timedelta(days=1)
    if (end - start).days > 31:
        raise ValueError("lookup period exceeds 31 days")
    first = int(datetime.combine(start, time.min, zone).timestamp())
    last = int(datetime.combine(end, time.min, zone).timestamp())
    terms = request["merchant_aliases"] + request["references"]
    if len(terms) > 20:
        raise ValueError("too many search terms")

    anchors = " ".join(_phrase(term) for term in dict.fromkeys(terms))
    variants = {format(abs(amount(request["amount"])), "f")}
    for value in list(variants):
        variants.add(value.replace(".", ","))
        if Decimal(value) == Decimal(value).to_integral_value():
            variants.add(str(int(Decimal(value))))
    figures = " ".join(_phrase(value) for value in sorted(variants))
    # Search anchors are mandatory; amounts are alternative evidence, not identity.
    query = f"after:{first - 1} before:{last} {{{anchors}}}"
    if request["provider"] != "gmail":
        query += " " + _phrase(
            {"mercado_libre": "Mercado Libre", "mercado_pago": "Mercado Pago"}.get(
                request["provider"], request["provider"]
            )
        )
    if request.get("require_amount_text", False):
        query += f" {{{figures}}}"
    return query, first * 1000, last * 1000


def _part_data(
    gateway: Gateway, message_id: str, body: dict[str, Any], limit: int
) -> bytes:
    size = body.get("size")
    if type(size) is not int or size < 0 or size > limit:
        raise RetrievalError("part_size_limit")
    attachment = body.get("attachmentId")
    if attachment:
        body = gateway.get(
            "/"
            + quote(message_id, safe="")
            + "/attachments/"
            + quote(attachment, safe=""),
            {},
        )
    raw = body.get("data")
    if not isinstance(raw, str) or len(raw) > 4 * ((limit + 2) // 3):
        raise RetrievalError("missing_or_oversize_part")
    try:
        decoded = base64.b64decode(
            raw + "=" * (-len(raw) % 4), altchars=b"-_", validate=True
        )
    except ValueError, binascii.Error:
        raise RetrievalError("invalid_part_encoding") from None
    if len(decoded) != size or len(decoded) > limit:
        raise RetrievalError("part_size_mismatch")
    return decoded


def retrieve(
    request: dict[str, Any], gateway: Gateway, limits: Limits = Limits()
) -> tuple[dict[str, Any], dict[str, bytes]]:
    """Return minimal references and transient supported part bytes."""
    query, start, end = search_query(request)
    messages: list[dict[str, Any]] = []
    content: dict[str, bytes] = {}
    limitations: set[str] = set()
    seen: set[str] = set()
    tokens: set[str] = set()
    page_token = None
    used = 0
    part_count = 0
    try:
        for _ in range(limits.pages):
            params = {
                "q": query,
                "maxResults": min(limits.messages, 50),
                "includeSpamTrash": False,
            }
            if page_token:
                params["pageToken"] = page_token
            page = gateway.get("", params)
            for summary in page.get("messages", []):
                message_id = summary["id"]
                if message_id in seen:
                    continue
                if len(seen) >= limits.messages:
                    raise RetrievalError("message_limit")
                seen.add(message_id)
                message = gateway.get(
                    "/" + quote(message_id, safe=""), {"format": "full"}
                )
                if message.get("id") != message_id:
                    raise RetrievalError("message_identity_mismatch")
                stamp = int(message["internalDate"])
                if not start <= stamp < end:
                    continue
                parts = []
                stack = [message["payload"]]
                while stack:
                    part = stack.pop()
                    part_count += 1
                    if part_count > limits.parts:
                        raise RetrievalError("part_limit")
                    stack.extend(reversed(part.get("parts", [])))
                    mime = part.get("mimeType")
                    if mime not in ALLOWED_TYPES and not (
                        mime == "application/octet-stream"
                        and request["provider"] == "farmacity"
                    ):
                        if part.get("filename"):
                            limitations.add("unsupported_attachment")
                        continue
                    try:
                        data = _part_data(
                            gateway,
                            message_id,
                            part.get("body", {}),
                            min(limits.part_bytes, limits.total_bytes - used),
                        )
                    except RetrievalError as exc:
                        if str(exc) in {
                            "authorization_lost",
                            "access_denied",
                            "retry_exhausted",
                        }:
                            raise
                        limitations.add(str(exc))
                        continue
                    if mime == "application/octet-stream" and not data.startswith(
                        b"%PDF-"
                    ):
                        limitations.add("unsupported_attachment")
                        continue
                    used += len(data)
                    part_id = str(part.get("partId", ""))
                    ref = digest([message_id, part_id])
                    if ref in content:
                        limitations.add("duplicate_part_reference")
                        continue
                    content[ref] = data
                    parts.append(
                        {
                            "part_ref": ref,
                            "mime_type": mime,
                            "sha256": sha256(data).hexdigest(),
                            "size": len(data),
                        }
                    )
                if not parts:
                    limitations.add("missing_supported_parts")
                messages.append(
                    {
                        "message_id": message_id,
                        "internal_date_ms": stamp,
                        "parts": parts,
                    }
                )
            page_token = page.get("nextPageToken")
            if not page_token:
                break
            if page_token in tokens:
                raise RetrievalError("repeated_page_token")
            tokens.add(page_token)
        else:
            if page_token:
                limitations.add("page_limit")
    except RetrievalError as exc:
        limitations.add(str(exc))
    except KeyError, TypeError, ValueError:
        limitations.add("invalid_response")
    retained = {part["part_ref"] for message in messages for part in message["parts"]}
    content = {ref: data for ref, data in content.items() if ref in retained}
    status = (
        "partial"
        if limitations and messages
        else "unavailable"
        if limitations
        else "available"
        if messages
        else "no_match"
    )
    return {
        "schema_version": "1.0",
        "artifact_kind": "retrieved_receipts",
        "owner": "gmail",
        "request_sha256": digest(request),
        "status": status,
        "messages": messages,
        "limitations": sorted(limitations),
    }, content


def retrieve_authorized(
    request: dict[str, Any], authorization: Authorization | None = None
) -> tuple[dict[str, Any], dict[str, bytes]]:
    search_query(request)
    authorization = authorization or authorize(enabled=True)
    if authorization.status != "authorized":
        return {
            "schema_version": "1.0",
            "artifact_kind": "retrieved_receipts",
            "owner": "gmail",
            "request_sha256": digest(request),
            "status": "unavailable",
            "messages": [],
            "limitations": [authorization.status],
        }, {}
    from google.auth.transport.requests import AuthorizedSession

    with AuthorizedSession(authorization.credentials) as session:
        return retrieve(request, GoogleGateway(session))
