"""Normalize explicit delivery receipt components without budget classification."""

import json
from datetime import datetime
from decimal import Decimal
from hashlib import sha256
from typing import Any

from .contract import amount, digest, validate_candidate
from .marketplace import ReceiptHTML, _array, _money, _name, _string

PROVIDERS = {"rappi", "pedidosya"}
VERSION = "delivery-1.0"
KINDS = {"item", "discount", "shipping", "service", "tip", "tax", "unknown"}


def reconcile(lines: list[dict[str, Any]], total: str | None) -> dict[str, Any]:
    values = [line["total"] for line in lines if line["included"] is True]
    if (
        not lines
        or total is None
        or None in values
        or any(line["included"] is None for line in lines)
    ):
        return {"state": "incomplete", "difference": None}
    difference = amount(total) - sum((amount(value) for value in values), Decimal(0))
    return {
        "state": "balanced" if difference == 0 else "discrepancy",
        "difference": format(difference, "f"),
    }


def extract_delivery(
    reference: dict[str, Any], data: bytes, *, provider: str, retrieved_at: datetime
) -> dict[str, Any] | None:
    if provider not in PROVIDERS or retrieved_at.tzinfo is None:
        raise ValueError("invalid delivery context")
    if reference["mime_type"] != "text/html":
        return None
    parser = ReceiptHTML()
    parser.feed(data.decode("utf-8", errors="replace"))
    parser.close()
    nodes: list[dict[str, Any]] = []
    for block in parser.blocks:
        try:
            document = json.loads(block)
        except ValueError:
            continue
        for node in _array(document):
            if isinstance(node, dict):
                nodes.extend(
                    item
                    for item in _array(node.get("@graph", node))
                    if isinstance(item, dict) and item.get("@type") == "Order"
                )
    if len(nodes) != 1:
        return None
    node = nodes[0]
    lines = []
    limitations = set()
    for item in _array(node.get("acceptedOffer")):
        if not isinstance(item, dict):
            limitations.add("unknown_product")
            lines.append(
                {
                    "kind": "item",
                    "description": "Unknown product",
                    "quantity": None,
                    "substitution": None,
                    "total": None,
                    "included": True,
                }
            )
            continue
        description = _name(item.get("itemOffered"))
        if not description:
            limitations.add("unknown_product")
            lines.append(
                {
                    "kind": "item",
                    "description": "Unknown product",
                    "quantity": None,
                    "substitution": None,
                    "total": None,
                    "included": True,
                }
            )
            continue
        lines.append(
            {
                "kind": "item",
                "description": description,
                "quantity": _money(item.get("quantity")),
                "substitution": _name(item.get("substitutes")),
                "total": _money(item.get("totalPrice")),
                "included": True,
            }
        )
    for component in _array(node.get("receiptComponent")):
        if not isinstance(component, dict) or component.get("kind") not in KINDS - {
            "item"
        }:
            limitations.add("unknown_component")
            lines.append(
                {
                    "kind": "unknown",
                    "description": "Unknown component",
                    "quantity": None,
                    "substitution": None,
                    "total": None,
                    "included": None,
                }
            )
            continue
        included = component.get("includedInTotal")
        lines.append(
            {
                "kind": component["kind"],
                "description": component["kind"],
                "quantity": None,
                "substitution": None,
                "total": _money(component.get("amount")),
                "included": included if type(included) is bool else None,
            }
        )
    order = _string(node.get("orderNumber"))
    if not order and len(parser.references["order_id"]) == 1:
        order = next(iter(parser.references["order_id"]))
    if not order:
        limitations.add("missing_order_reference")
    elif parser.references["order_id"] and parser.references["order_id"] != {order}:
        limitations.add("conflicting_order_reference")
    stamp = _string(node.get("deliveryTimestamp"))
    day = None
    if stamp:
        try:
            timestamp = datetime.fromisoformat(stamp)
            if timestamp.tzinfo is None:
                raise ValueError
            day = timestamp.date().isoformat()
        except ValueError:
            limitations.add("unknown_delivery_timestamp")
    else:
        limitations.add("unknown_delivery_timestamp")
    total = _money(node.get("totalPrice"))
    balance = reconcile(lines, total)
    if balance["state"] != "balanced":
        limitations.add("receipt_" + balance["state"])
    if any(line["total"] is None for line in lines):
        limitations.add("unknown_component_amount")
    content_hash = sha256(data).hexdigest()
    if content_hash != reference.get("sha256"):
        raise ValueError("source digest mismatch")
    candidate = {
        "evidence_id": digest([provider, reference["part_ref"], content_hash, VERSION]),
        "provider": provider,
        "source_reference": reference["part_ref"],
        "content_sha256": content_hash,
        "retrieved_at": retrieved_at.isoformat(),
        "extractor_version": VERSION,
        "merchant": _name(node.get("seller")),
        "receipt_date": day,
        "currency": _string(node.get("priceCurrency")),
        "total": total,
        "limitations": sorted(limitations),
        "items": [
            {
                "description": line["description"],
                "total": line["total"],
                "kind": "fee"
                if line["kind"] in {"shipping", "service"}
                else line["kind"],
            }
            for line in lines
            if line["included"] is True
        ],
        "delivery": {
            "order_id": order,
            "delivery_timestamp": stamp,
            "lines": lines,
            "reconciliation": balance,
            "identity_state": "unresolved",
        },
    }
    validate_candidate(candidate)
    return candidate
