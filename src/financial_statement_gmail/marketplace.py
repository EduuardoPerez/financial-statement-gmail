"""Structured marketplace and wallet receipt evidence; never confirms identity."""

import json
import re
from datetime import date, datetime
from hashlib import sha256
from html.parser import HTMLParser
from typing import Any

from .contract import amount, digest, validate_candidate, validate_response

VERSION = "marketplace-1.0"
PROVIDERS = {"mercado_libre", "mercado_pago"}


class ReceiptHTML(HTMLParser):
    """Collect inert JSON-LD, hidden reference attributes and visible text."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.blocks: list[str] = []
        self.lines: list[str] = []
        self.references: dict[str, set[str]] = {
            "order_id": set(),
            "operation_id": set(),
        }
        self.script: str | None = None
        self.hidden = False

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        attributes = dict(attrs)
        for name in self.references:
            value = attributes.get("data-" + name.replace("_", "-"))
            if (
                tag == "meta"
                and attributes.get("itemprop")
                == {"order_id": "orderNumber", "operation_id": "operationId"}[name]
            ):
                value = attributes.get("content")
            if value and re.fullmatch(r"[A-Za-z0-9_-]{1,100}", value):
                self.references[name].add(value)
        if tag == "script":
            self.hidden = True
            if attributes.get("type") == "application/ld+json":
                self.script = ""
        elif tag == "style":
            self.hidden = True
        elif tag in {"br", "p", "div", "tr", "li"}:
            self.lines.append("\n")

    def handle_endtag(self, tag: str) -> None:
        if tag == "script":
            if self.script is not None:
                self.blocks.append(self.script)
                self.script = None
            self.hidden = False
        elif tag == "style":
            self.hidden = False

    def handle_data(self, data: str) -> None:
        if self.script is not None:
            self.script += data
        elif not self.hidden:
            self.lines.append(data)


def _string(value: Any) -> str | None:
    return value.strip() if isinstance(value, str) and value.strip() else None


def _money(value: Any) -> str | None:
    if not isinstance(value, str) or not re.fullmatch(r"-?\d+(?:\.\d+)?", value):
        return None
    return format(amount(value), "f")


def _name(value: Any) -> str | None:
    return _string(value.get("name")) if isinstance(value, dict) else _string(value)


def _array(value: Any) -> list[Any]:
    return value if isinstance(value, list) else [value] if value is not None else []


def _record(node: dict[str, Any]) -> dict[str, Any] | None:
    raw_type = _string(node.get("@type"))
    if raw_type is None:
        return None
    kind = raw_type.rsplit("/", 1)[-1]
    if kind not in {"Order", "PaymentReceipt", "PaymentNotice", "RefundNotice"}:
        return None
    products = []
    for offer in _array(node.get("acceptedOffer")):
        if not isinstance(offer, dict):
            continue
        product = offer.get("itemOffered", {})
        description = _name(product)
        if description is None:
            continue
        products.append(
            {
                "description": description,
                "total": _money(offer.get("totalPrice")),
                "vendor": _name(offer.get("seller")),
                "shipment_id": _string(offer.get("shipmentId")),
            }
        )
    funding = []
    for source in _array(node.get("paymentSource")):
        if not isinstance(source, dict):
            continue
        funding.append(
            {
                "instrument": _string(source.get("instrument")),
                "amount": _money(source.get("amount")),
                "currency": _string(source.get("currency")),
            }
        )
    return {
        "kind": "order"
        if kind == "Order"
        else "refund"
        if kind == "RefundNotice"
        else "payment",
        "order_id": _string(node.get("orderNumber")),
        "operation_id": _string(node.get("operationId")),
        "merchant": _name(node.get("seller")) or _name(node.get("merchant")),
        "date": _string(node.get("orderDate") or node.get("paymentDate")),
        "currency": _string(node.get("priceCurrency")),
        "total": _money(node.get("totalPrice") or node.get("amount")),
        "fulfillment_status": _string(node.get("orderStatus")),
        "payment_status": _string(node.get("paymentStatus")),
        "products": products,
        "shipments": [
            shipment
            for value in _array(node.get("shipmentId"))
            if (shipment := _string(value)) is not None
        ],
        "funding": funding,
    }


def extract_marketplace(
    reference: dict[str, Any], data: bytes, *, provider: str, retrieved_at: datetime
) -> dict[str, Any] | None:
    if provider not in PROVIDERS or retrieved_at.tzinfo is None:
        raise ValueError("invalid marketplace extractor context")
    if reference["mime_type"] not in {"text/plain", "text/html"}:
        return None
    parser = ReceiptHTML()
    source = data.decode("utf-8", errors="replace")
    if reference["mime_type"] == "text/html":
        parser.feed(source)
        parser.close()
    else:
        parser.lines.append(source)
    records = []
    limitations: set[str] = set()
    for block in parser.blocks:
        try:
            document = json.loads(block)
        except ValueError:
            limitations.add("invalid_structured_data")
            continue
        for node in _array(document):
            if isinstance(node, dict):
                for record in _array(node.get("@graph", node)):
                    if (
                        isinstance(record, dict)
                        and (parsed := _record(record)) is not None
                    ):
                        records.append(parsed)
    visible = "".join(parser.lines)
    for label, field in (
        ("(?:número de compra|orden|pedido)", "order_id"),
        ("(?:número de operación|operación|comprobante)", "operation_id"),
    ):
        parser.references[field].update(
            re.findall(
                rf"(?im)^\s*{label}\s*[:#]\s*([A-Za-z0-9_-]{{1,100}})\s*$", visible
            )
        )
    if not records and any(parser.references.values()):
        total_match = re.search(
            r"(?im)^\s*(?:total|importe pagado|importe devuelto)"
            r"\s*:\s*(ARS|USD)\s+(-?\d+(?:[.,]\d+)?)\s*$",
            visible,
        )
        kind = "unknown"
        if re.search(r"(?im)^\s*(?:pago aprobado|pago realizado)\s*$", visible):
            kind = "payment"
        elif re.search(
            r"(?im)^\s*(?:devolución realizada|reembolso realizado)\s*$", visible
        ):
            kind = "refund"
        elif re.search(
            r"(?im)^\s*(?:compra confirmada|pedido confirmado)\s*$", visible
        ):
            kind = "order"
        records.append(
            {
                "kind": kind,
                "order_id": None,
                "operation_id": None,
                "merchant": None,
                "date": None,
                "currency": total_match[1] if total_match else None,
                "total": _money(total_match[2].replace(",", "."))
                if total_match
                else None,
                "fulfillment_status": None,
                "payment_status": None,
                "products": [],
                "shipments": [],
                "funding": [],
            }
        )
        limitations.add("partial_text_layout")
    if not records:
        return None
    if len(records) == 1:
        for field, refs in parser.references.items():
            if refs and records[0][field] is not None and records[0][field] not in refs:
                limitations.add("conflicting_references")
            elif records[0][field] is None and len(refs) == 1:
                records[0][field] = next(iter(refs))
            if len(refs) > 1:
                limitations.add("ambiguous_references")
    else:
        limitations.add("multiple_records")
    for record in records:
        if not record["order_id"] and not record["operation_id"]:
            limitations.add("missing_identity")
        if record["total"] is None or record["currency"] is None:
            limitations.add("missing_total_or_currency")
        if record["kind"] == "order" and (
            not record["products"]
            or any(p["total"] is None for p in record["products"])
        ):
            limitations.add("incomplete_item_details")
    single = records[0] if len(records) == 1 else {}
    raw_date = single.get("date")
    day = None
    if raw_date:
        try:
            day = date.fromisoformat(raw_date[:10]).isoformat()
        except ValueError:
            limitations.add("unknown_receipt_date")
    content_hash = sha256(data).hexdigest()
    if reference.get("sha256") != content_hash:
        raise ValueError("source digest mismatch")
    candidate = {
        "evidence_id": digest([provider, reference["part_ref"], content_hash, VERSION]),
        "provider": provider,
        "source_reference": reference["part_ref"],
        "content_sha256": content_hash,
        "retrieved_at": retrieved_at.isoformat(),
        "extractor_version": VERSION,
        "merchant": single.get("merchant"),
        "receipt_date": day,
        "currency": single.get("currency"),
        "total": single.get("total"),
        "items": [
            {"description": p["description"], "total": p["total"], "kind": "item"}
            for p in single.get("products", [])
        ],
        "limitations": sorted(limitations),
        "commerce": {"records": records, "identity_state": "unresolved"},
    }

    validate_candidate(candidate)
    return candidate


def group_payment_notices(candidates: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Group exact wallet operation references, preserve all evidence and conflicts."""
    groups: dict[tuple[str, str, str], list[dict[str, Any]]] = {}
    for candidate in candidates:
        validate_candidate(candidate)
        for record in candidate.get("commerce", {}).get("records", []):
            if record["kind"] not in {"payment", "refund"}:
                continue
            operation = record["operation_id"]
            key = (
                candidate["provider"],
                record["kind"],
                operation or candidate["evidence_id"],
            )
            group = groups.setdefault(key, [])
            entry = {"evidence_id": candidate["evidence_id"], "record": record}
            if entry not in group:
                group.append(entry)
    return [
        {
            "provider": provider,
            "kind": kind,
            "operation_id": entries[0]["record"]["operation_id"],
            "evidence": entries,
            "state": "conflicting"
            if len(
                {
                    (
                        entry["record"]["total"],
                        entry["record"]["currency"],
                        entry["record"]["payment_status"],
                    )
                    for entry in entries
                }
            )
            > 1
            else "unresolved",
        }
        for (provider, kind, _), entries in sorted(groups.items())
    ]


def normalize_retrieval(
    request: dict[str, Any],
    artifact: dict[str, Any],
    content: dict[str, bytes],
    *,
    retrieved_at: datetime,
) -> dict[str, Any]:
    """Normalize transient parts from a pinned request, with no persistent raw data."""
    if (
        artifact.get("request_sha256") != digest(request)
        or artifact.get("artifact_kind") != "retrieved_receipts"
        or artifact.get("owner") != "gmail"
        or artifact.get("schema_version") != "1.0"
    ):
        raise ValueError("retrieval artifact does not match request")
    from .delivery import PROVIDERS as DELIVERY_PROVIDERS
    from .delivery import extract_delivery

    extractor = (
        extract_delivery
        if request["provider"] in DELIVERY_PROVIDERS
        else extract_marketplace
    )
    from .pharmacy import compare_statement, extract_pharmacy

    if request["provider"] == "farmacity":
        extractor = extract_pharmacy
    candidates = []
    limitations = set(artifact["limitations"])
    for message in artifact["messages"]:
        for part in message["parts"]:
            try:
                candidate = extractor(
                    part,
                    content[part["part_ref"]],
                    provider=request["provider"],
                    retrieved_at=retrieved_at,
                )
            except ValueError, TypeError, KeyError, AttributeError, RecursionError:
                limitations.add("invalid_receipt_part")
                continue
            if candidate is not None:
                if request["provider"] == "farmacity":
                    difference = compare_statement(candidate, request)
                    if difference is None:
                        candidate["limitations"].append(
                            "statement_comparison_unavailable"
                        )
                    elif amount(difference) != 0:
                        candidate["limitations"].append("statement_amount_discrepancy")
                candidates.append(candidate)
                limitations.update(candidate["limitations"])
    if artifact["status"] == "unavailable":
        candidates = []
        limitations.add("retrieval_unavailable")
    if artifact["status"] == "partial" and not limitations:
        limitations.add("incomplete_retrieval")
    if artifact["messages"] and not candidates:
        limitations.add("no_supported_receipt_layout")
    groups = group_payment_notices(candidates)
    if any(group["state"] == "conflicting" for group in groups):
        status = "conflicting"
        limitations.add("conflicting_payment_notices")
    elif artifact["status"] == "unavailable":
        status = "unavailable"
    elif limitations or artifact["status"] == "partial":
        status = "partial"
    elif candidates:
        status = "available"
    else:
        status = "no_match"
    response = {
        "status": status,
        "candidates": candidates,
        "limitations": sorted(limitations),
        "payment_notice_groups": groups,
    }
    validate_response(response)
    return {
        "schema_version": "1.0",
        "artifact_kind": "receipt_candidates",
        "owner": "gmail",
        "request_sha256": digest(request),
        **response,
    }
