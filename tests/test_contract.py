from copy import deepcopy

import pytest

from financial_statement_gmail.contract import SyntheticProvider, consume, lookup

REQUEST = {
    "schema_version": "1.0",
    "start": "2026-01-01",
    "end": "2026-01-31",
    "merchant_aliases": ["Example Shop"],
    "references": ["synthetic-order"],
    "amount": "12.30",
    "currency": "ARS",
    "provider": "synthetic",
}
CANDIDATE = {
    "evidence_id": "synthetic-1",
    "provider": "synthetic",
    "source_reference": "synthetic-order",
    "content_sha256": "a" * 64,
    "retrieved_at": "2026-02-01T00:00:00+00:00",
    "extractor_version": "1.0",
    "merchant": "Example Shop",
    "receipt_date": "2026-01-12",
    "currency": "ARS",
    "total": "12.30",
    "items": [{"description": "Example item", "total": "12.30", "kind": "item"}],
    "limitations": [],
}


def test_offline_consumer_preserves_candidate_and_request():
    response = {"status": "available", "candidates": [CANDIDATE], "limitations": []}
    artifact = lookup(REQUEST, SyntheticProvider(response))
    assert consume(REQUEST, artifact) == response
    with pytest.raises(ValueError, match="does not match"):
        consume({**REQUEST, "amount": "12.31"}, artifact)


@pytest.mark.parametrize(
    "status", ["unavailable", "partial", "conflicting", "no_match"]
)
def test_explicit_outcomes(status):
    response = {"status": status, "candidates": [], "limitations": ["synthetic reason"]}
    assert consume(REQUEST, lookup(REQUEST, SyntheticProvider(response))) == response


def test_no_credentials():
    assert consume(REQUEST, lookup(REQUEST))["status"] == "unavailable"


def test_invalid_evidence_rejected():
    candidate = deepcopy(CANDIDATE)
    candidate["total"] = 12.3
    with pytest.raises(ValueError, match="decimal text"):
        lookup(
            REQUEST,
            SyntheticProvider(
                {"status": "available", "candidates": [candidate], "limitations": []}
            ),
        )
