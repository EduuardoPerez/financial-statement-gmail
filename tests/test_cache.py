from datetime import UTC, datetime, timedelta
from hashlib import sha256

import pytest

from financial_statement_gmail.cache import ReceiptCache
from financial_statement_gmail.contract import digest
from financial_statement_gmail.retrieval import search_query

NOW = datetime(2026, 2, 1, tzinfo=UTC)
REQUEST = {
    "schema_version": "1.0",
    "start": "2026-01-01",
    "end": "2026-01-12",
    "timezone": "UTC",
    "merchant_aliases": ["Example Shop"],
    "references": [],
    "amount": "12.30",
    "currency": "ARS",
    "provider": "gmail",
}


class Synthetic:
    def __init__(self):
        self.data = b"synthetic raw source should not be persisted"
        self.status = "available"
        self.requests = []
        self.extractions = 0
        self.fail = False

    def retrieve(self, request):
        self.requests.append(request)
        part = {
            "part_ref": "part-1",
            "mime_type": "text/plain",
            "sha256": sha256(self.data).hexdigest(),
            "size": len(self.data),
        }
        return {
            "schema_version": "1.0",
            "artifact_kind": "retrieved_receipts",
            "owner": "gmail",
            "request_sha256": digest(request),
            "status": self.status,
            "messages": [
                {
                    "message_id": "message-1",
                    "internal_date_ms": search_query(request)[1],
                    "parts": [part],
                }
            ],
            "limitations": [] if self.status == "available" else ["interrupted"],
        }, {"part-1": self.data}

    def extract(self, part, data):
        self.extractions += 1
        if self.fail:
            raise RuntimeError("synthetic interruption")
        return None


def refresh(
    cache, fake, *, request=REQUEST, account="account-a", version="v1", now=NOW
):
    return cache.refresh(
        request,
        account=account,
        extractor_version=version,
        now=now,
        retention_days=10,
        retrieve=fake.retrieve,
        extract=fake.extract,
    )


def test_refresh_overlap_revision_and_account_isolation(tmp_path):
    tmp_path.chmod(0o700)
    path = tmp_path / "cache.sqlite"
    fake = Synthetic()
    with ReceiptCache(path) as cache:
        assert refresh(cache, fake)["processed"] == 1
        assert refresh(cache, fake)["skipped"] == 1
        assert (
            refresh(cache, fake, request={**REQUEST, "end": "2026-01-20"})[
                "searched_from"
            ]
            == "2026-01-11"
        )
        assert fake.extractions == 1
        fake.data = b"revision"
        assert (
            refresh(cache, fake, request={**REQUEST, "end": "2026-01-20"})["processed"]
            == 1
        )
        assert (
            refresh(cache, fake, request={**REQUEST, "end": "2026-01-20"})["skipped"]
            == 1
        )
        rows = cache.inventory("account-a", "gmail", now=NOW, extractor_version="v1")
        assert len(rows) == 2
        assert sum(row["stale"] for row in rows) == 1
        assert refresh(cache, fake, account="account-b")["processed"] == 1
        assert refresh(cache, fake, version="v2")["processed"] == 1
        assert (
            sum(
                not row["stale"]
                for row in cache.inventory(
                    "account-a", "gmail", now=NOW, extractor_version="v2"
                )
            )
            == 1
        )
    assert b"synthetic raw source should not be persisted" not in path.read_bytes()


def test_interruption_and_invalid_cursor(tmp_path):
    tmp_path.chmod(0o700)
    fake = Synthetic()
    with ReceiptCache(tmp_path / "cache.sqlite") as cache:
        fake.fail = True
        with pytest.raises(RuntimeError):
            refresh(cache, fake)
        assert not cache.inventory(
            "account-a", "gmail", now=NOW, extractor_version="v1"
        )
        assert (
            cache.connection.execute("SELECT COUNT(*) FROM cursor").fetchone()[0] == 0
        )
        fake.fail = False
        assert refresh(cache, fake)["processed"] == 1
        with cache.connection:
            cache.connection.execute("UPDATE cursor SET covered_through='invalid'")
        assert refresh(cache, fake)["searched_from"] == REQUEST["start"]
        fake.status = "partial"
        result = refresh(cache, fake, request={**REQUEST, "end": "2026-01-20"})
        assert result["status"] == "partial"
        assert (
            cache.connection.execute("SELECT covered_through FROM cursor").fetchone()[0]
            == REQUEST["end"]
        )


def test_backup_expiration_and_explicit_delete(tmp_path):
    tmp_path.chmod(0o700)
    fake = Synthetic()
    backup = tmp_path / "backup.sqlite"
    with ReceiptCache(tmp_path / "cache.sqlite") as cache:
        refresh(cache, fake)
        cache.backup(backup)
        with pytest.raises(FileExistsError):
            cache.backup(backup)
        later = NOW + timedelta(days=11)
        rows = cache.inventory("account-a", "gmail", now=later, extractor_version="v1")
        assert rows[0]["stale"]
        key = (
            rows[0]["part_ref"],
            rows[0]["content_sha256"],
            rows[0]["extractor_version"],
        )
        assert (
            cache.delete_expired("account-a", "gmail", now=NOW, approved_keys={key})
            == 0
        )
        assert (
            cache.delete_expired("account-a", "gmail", now=later, approved_keys=set())
            == 0
        )
        assert (
            cache.delete_expired("account-a", "gmail", now=later, approved_keys={key})
            == 1
        )
        assert not cache.inventory(
            "account-a", "gmail", now=later, extractor_version="v1"
        )
    with ReceiptCache(backup) as restored:
        assert (
            len(
                restored.inventory(
                    "account-a", "gmail", now=NOW, extractor_version="v1"
                )
            )
            == 1
        )


def test_real_retrieval_contract_normalized_candidate(tmp_path):
    from test_retrieval import Fake, message, part

    from financial_statement_gmail.retrieval import retrieve

    tmp_path.chmod(0o700)
    count = 0

    def get(request):
        start = search_query(request)[1]
        gateway = Fake(
            [{"messages": [{"id": "a"}]}],
            {"/a": message("a", start, [part(b"receipt fixture")])},
        )
        return retrieve(request, gateway)

    def extract(reference, data):
        nonlocal count
        count += 1
        return {
            "evidence_id": "candidate-a",
            "provider": "gmail",
            "source_reference": reference["part_ref"],
            "content_sha256": sha256(data).hexdigest(),
            "retrieved_at": NOW.isoformat(),
            "extractor_version": "v1",
            "merchant": "Example Shop",
            "receipt_date": "2026-01-12",
            "currency": "ARS",
            "total": "12.30",
            "items": [],
            "limitations": [],
        }

    with ReceiptCache(tmp_path / "receipt.sqlite") as cache:
        for _ in range(2):
            cache.refresh(
                REQUEST,
                account="account-a",
                extractor_version="v1",
                now=NOW,
                retention_days=10,
                retrieve=get,
                extract=extract,
            )
        assert count == 1
        rows = cache.inventory("account-a", "gmail", now=NOW, extractor_version="v1")
        assert len(rows) == 1
        assert '"total": "12.30"' in rows[0]["normalized_json"]
