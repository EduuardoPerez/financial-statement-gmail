"""Versioned, credential-free receipt lookup boundary."""

import json
import re
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from hashlib import sha256
from typing import Any, Protocol


def digest(value: Any) -> str:
    return sha256(
        json.dumps(
            value, sort_keys=True, separators=(",", ":"), ensure_ascii=False
        ).encode()
    ).hexdigest()


def amount(value: Any) -> Decimal:
    if not isinstance(value, str):
        raise ValueError("amount must be decimal text")
    try:
        parsed = Decimal(value)
    except InvalidOperation as exc:
        raise ValueError("invalid amount") from exc
    if not parsed.is_finite():
        raise ValueError("invalid amount")
    return parsed


def validate_request(request: dict[str, Any]) -> None:
    if request.get("schema_version") != "1.0":
        raise ValueError("unsupported request version")
    if date.fromisoformat(request["start"]) > date.fromisoformat(request["end"]):
        raise ValueError("invalid period")
    for field in ("merchant_aliases", "references"):
        values = request[field]
        if not isinstance(values, list) or any(
            not isinstance(value, str) or not value.strip() for value in values
        ):
            raise ValueError(f"invalid {field}")
    if not request["merchant_aliases"] and not request["references"]:
        raise ValueError("targeted lookup requires merchant or reference")
    amount(request["amount"])
    if (
        not isinstance(request["currency"], str)
        or len(request["currency"]) != 3
        or not request["currency"].isupper()
    ):
        raise ValueError("invalid currency")
    if not isinstance(request["provider"], str) or not request["provider"].strip():
        raise ValueError("invalid provider")


class Provider(Protocol):
    def lookup(self, request: dict[str, Any]) -> dict[str, Any]: ...


def text(value: Any, field: str) -> None:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"invalid {field}")


def validate_candidate(candidate: dict[str, Any]) -> None:
    required = {
        "evidence_id",
        "provider",
        "source_reference",
        "content_sha256",
        "retrieved_at",
        "extractor_version",
        "merchant",
        "receipt_date",
        "currency",
        "total",
        "items",
        "limitations",
    }
    if (
        not required
        <= candidate.keys()
        <= required | {"commerce", "delivery", "pharmacy"}
    ):
        raise ValueError("invalid evidence fields")
    for field in ("evidence_id", "provider", "source_reference", "extractor_version"):
        text(candidate[field], field)
    if not re.fullmatch(r"[0-9a-f]{64}", candidate["content_sha256"]):
        raise ValueError("invalid source digest")
    if datetime.fromisoformat(candidate["retrieved_at"]).tzinfo is None:
        raise ValueError("retrieval timestamp requires timezone")
    if candidate["receipt_date"] is not None:
        date.fromisoformat(candidate["receipt_date"])
    if candidate["merchant"] is not None:
        text(candidate["merchant"], "merchant")
    if candidate["total"] is not None:
        amount(candidate["total"])
    if candidate["currency"] is not None and not re.fullmatch(
        r"[A-Z]{3}", candidate["currency"]
    ):
        raise ValueError("invalid evidence currency")
    for item in candidate["items"]:
        if item.keys() != {"description", "total", "kind"}:
            raise ValueError("invalid receipt item")
        text(item["description"], "description")
        if item["kind"] not in {"item", "discount", "tip", "tax", "fee", "unknown"}:
            raise ValueError("invalid item kind")
        if item["total"] is not None:
            amount(item["total"])
    validate_limitations(candidate["limitations"])
    if "pharmacy" in candidate:
        from .pharmacy import reconcile as reconcile_invoice

        invoice = candidate["pharmacy"]
        if (
            invoice.keys()
            != {
                "coupon",
                "payment_method",
                "lines",
                "invoice_adjustments",
                "identity_state",
                "reconciliation",
            }
            or invoice["identity_state"] != "unresolved"
        ):
            raise ValueError("invalid invoice evidence")
        if invoice["invoice_adjustments"].keys() != {"promotion", "coverage"}:
            raise ValueError("invalid invoice adjustments")
        for line in invoice["lines"]:
            if line.keys() != {"quantity", "retail", "promotion", "charged"}:
                raise ValueError("invalid invoice line")
            for value in line.values():
                if value is not None:
                    amount(value)
        for value in invoice["invoice_adjustments"].values():
            if value is not None:
                amount(value)
        if invoice["reconciliation"] != reconcile_invoice(invoice, candidate["total"]):
            raise ValueError("invalid invoice reconciliation")
    if "delivery" in candidate:
        from .delivery import KINDS, reconcile

        delivery = candidate["delivery"]
        if (
            delivery.keys()
            != {
                "order_id",
                "delivery_timestamp",
                "lines",
                "reconciliation",
                "identity_state",
            }
            or delivery["identity_state"] != "unresolved"
        ):
            raise ValueError("invalid delivery evidence")
        for field in ("order_id", "delivery_timestamp"):
            if delivery[field] is not None:
                text(delivery[field], field)
        for line in delivery["lines"]:
            if (
                line.keys()
                != {
                    "kind",
                    "description",
                    "quantity",
                    "substitution",
                    "total",
                    "included",
                }
                or line["kind"] not in KINDS
            ):
                raise ValueError("invalid delivery component")
            text(line["description"], "description")
            if line["substitution"] is not None:
                text(line["substitution"], "substitution")
            if line["included"] is not None and type(line["included"]) is not bool:
                raise ValueError("invalid inclusion state")
            for field in ("quantity", "total"):
                if line[field] is not None:
                    amount(line[field])
        if delivery["reconciliation"] != reconcile(
            delivery["lines"], candidate["total"]
        ):
            raise ValueError("invalid delivery reconciliation")
    if "commerce" in candidate:
        validate_commerce(candidate["commerce"])


def validate_commerce(commerce: dict[str, Any]) -> None:
    if (
        commerce.keys() != {"records", "identity_state"}
        or commerce["identity_state"] != "unresolved"
    ):
        raise ValueError("invalid commercial evidence")
    if not isinstance(commerce["records"], list) or not commerce["records"]:
        raise ValueError("missing commercial records")
    for record in commerce["records"]:
        if record.keys() != {
            "kind",
            "order_id",
            "operation_id",
            "merchant",
            "date",
            "currency",
            "total",
            "fulfillment_status",
            "payment_status",
            "products",
            "shipments",
            "funding",
        } or record["kind"] not in {"order", "payment", "refund", "unknown"}:
            raise ValueError("invalid commercial record")
        for field in (
            "order_id",
            "operation_id",
            "merchant",
            "date",
            "currency",
            "fulfillment_status",
            "payment_status",
        ):
            if record[field] is not None:
                text(record[field], field)
        if record["total"] is not None:
            amount(record["total"])
        for product in record["products"]:
            if product.keys() != {"description", "total", "vendor", "shipment_id"}:
                raise ValueError("invalid commercial product")
            text(product["description"], "description")
            if product["total"] is not None:
                amount(product["total"])
            for field in ("vendor", "shipment_id"):
                if product[field] is not None:
                    text(product[field], field)
        for shipment in record["shipments"]:
            text(shipment, "shipment")
        for source in record["funding"]:
            if source.keys() != {"instrument", "amount", "currency"}:
                raise ValueError("invalid funding source")
            for field in ("instrument", "currency"):
                if source[field] is not None:
                    text(source[field], field)
            if source["amount"] is not None:
                amount(source["amount"])


def validate_limitations(values: Any) -> None:
    if not isinstance(values, list):
        raise ValueError("limitations must be an array")
    for value in values:
        text(value, "limitation")


def validate_response(result: dict[str, Any]) -> None:
    required = {"status", "candidates", "limitations"}
    if not required <= result.keys() <= required | {"payment_notice_groups"}:
        raise ValueError("invalid response fields")
    status = result["status"]
    if status not in {"available", "unavailable", "partial", "conflicting", "no_match"}:
        raise ValueError("invalid response status")
    candidates = result["candidates"]
    if not isinstance(candidates, list):
        raise ValueError("candidates must be an array")
    validate_limitations(result["limitations"])
    if status in {"unavailable", "no_match"} and candidates:
        raise ValueError("unavailable or no-match response has candidates")
    if status == "available" and not candidates:
        raise ValueError("available response requires candidates")
    if (
        status in {"partial", "unavailable", "conflicting"}
        and not result["limitations"]
    ):
        raise ValueError("uncertain response requires limitations")
    for candidate in candidates:
        validate_candidate(candidate)
    if len({candidate["evidence_id"] for candidate in candidates}) != len(candidates):
        raise ValueError("duplicate evidence identity")
    if "payment_notice_groups" in result:
        from .marketplace import group_payment_notices

        if result["payment_notice_groups"] != group_payment_notices(candidates):
            raise ValueError("payment notice group mismatch")


def lookup(request: dict[str, Any], provider: Provider | None = None) -> dict[str, Any]:
    validate_request(request)
    result = (
        provider.lookup(request)
        if provider
        else {
            "status": "unavailable",
            "candidates": [],
            "limitations": ["provider_unconfigured"],
        }
    )
    validate_response(result)
    return {
        "schema_version": "1.0",
        "artifact_kind": "receipt_candidates",
        "owner": "gmail",
        "request_sha256": digest(request),
        **result,
    }


def consume(request: dict[str, Any], artifact: dict[str, Any]) -> dict[str, Any]:
    """Validate a pinned artifact at the offline consumer boundary."""
    validate_request(request)
    if (
        artifact.get("schema_version") != "1.0"
        or artifact.get("artifact_kind") != "receipt_candidates"
        or artifact.get("owner") != "gmail"
        or artifact.get("request_sha256") != digest(request)
    ):
        raise ValueError("receipt artifact does not match request")
    result = {
        key: value
        for key, value in artifact.items()
        if key not in {"schema_version", "artifact_kind", "owner", "request_sha256"}
    }
    validate_response(result)
    return result


class SyntheticProvider:
    """Deterministic offline provider for contract consumers."""

    def __init__(self, response: dict[str, Any]):
        self.response = response

    def lookup(self, request: dict[str, Any]) -> dict[str, Any]:
        return self.response
