import json
from datetime import UTC, datetime
from hashlib import sha256

import pytest

from financial_statement_gmail.contract import consume, digest
from financial_statement_gmail.delivery import extract_delivery
from financial_statement_gmail.marketplace import normalize_retrieval

NOW = datetime(2026, 2, 1, tzinfo=UTC)
ORDER = {
    "@type": "Order",
    "orderNumber": "0001",
    "seller": {"name": "Example Store"},
    "deliveryTimestamp": "2026-01-12T23:50:00-03:00",
    "priceCurrency": "ARS",
    "totalPrice": "100.01",
    "acceptedOffer": [
        {"itemOffered": {"name": "Groceries"}, "quantity": "2", "totalPrice": "70.00"},
        {
            "itemOffered": {"name": "Household"},
            "quantity": "1",
            "substitutes": {"name": "Original household"},
            "totalPrice": "30.00",
        },
    ],
    "receiptComponent": [
        {"kind": "discount", "amount": "-10.00", "includedInTotal": True},
        {"kind": "shipping", "amount": "5.00", "includedInTotal": True},
        {"kind": "service", "amount": "3.01", "includedInTotal": True},
        {"kind": "tip", "amount": "2.00", "includedInTotal": True},
        {"kind": "tip", "amount": "4.00", "includedInTotal": False},
    ],
}


def fixture(node, ref):
    data = (
        '<script type="application/ld+json">' + json.dumps(node) + "</script>"
    ).encode()
    return {
        "part_ref": ref,
        "mime_type": "text/html",
        "sha256": sha256(data).hexdigest(),
    }, data


@pytest.mark.parametrize("provider", ["rappi", "pedidosya"])
def test_balanced_mixed_order(provider):
    reference, data = fixture(ORDER, "part-1")
    candidate = extract_delivery(reference, data, provider=provider, retrieved_at=NOW)
    assert candidate["delivery"]["reconciliation"] == {
        "state": "balanced",
        "difference": "0.00",
    }
    lines = candidate["delivery"]["lines"]
    assert lines[1]["substitution"] == "Original household"
    assert lines[0]["quantity"] == "2"
    assert lines[-1]["included"] is False
    assert candidate["receipt_date"] == "2026-01-12"
    assert len(candidate["items"]) == 6


def test_discrepancy_and_missing_component():
    reference, data = fixture({**ORDER, "totalPrice": "100.02"}, "part-2")
    candidate = extract_delivery(reference, data, provider="rappi", retrieved_at=NOW)
    assert candidate["delivery"]["reconciliation"]["difference"] == "0.01"
    changed = {**ORDER, "receiptComponent": [{"kind": "tip", "amount": "4.00"}]}
    reference, data = fixture(changed, "part-3")
    candidate = extract_delivery(reference, data, provider="rappi", retrieved_at=NOW)
    assert candidate["delivery"]["reconciliation"]["state"] == "incomplete"


def test_duplicate_and_distinct_orders_through_consumer():
    request = {
        "schema_version": "1.0",
        "start": "2026-01-01",
        "end": "2026-01-31",
        "merchant_aliases": ["Example Store"],
        "references": [],
        "provider": "pedidosya",
        "amount": "100.01",
        "currency": "ARS",
    }
    pairs = [
        fixture(ORDER, "part-a"),
        fixture(ORDER, "part-b"),
        fixture({**ORDER, "orderNumber": "0002"}, "part-c"),
    ]
    artifact = {
        "schema_version": "1.0",
        "artifact_kind": "retrieved_receipts",
        "owner": "gmail",
        "request_sha256": digest(request),
        "status": "available",
        "limitations": [],
        "messages": [{"parts": [part]} for part, _ in pairs],
    }
    content = {part["part_ref"]: data for part, data in pairs}
    result = consume(
        request, normalize_retrieval(request, artifact, content, retrieved_at=NOW)
    )
    assert [c["delivery"]["order_id"] for c in result["candidates"]] == [
        "0001",
        "0001",
        "0002",
    ]
    assert len({c["evidence_id"] for c in result["candidates"]}) == 3
    assert all(
        c["delivery"]["identity_state"] == "unresolved" for c in result["candidates"]
    )
