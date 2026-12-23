"""Owner-private, versioned receipt evidence cache.

Only references, content digests and validated normalized evidence are stored.
Retrieval bytes are transient and never persisted.
"""

import json
import os
import sqlite3
import stat
from collections.abc import Callable
from datetime import UTC, date, datetime, timedelta
from hashlib import sha256
from pathlib import Path
from typing import Any

from .contract import digest, validate_candidate
from .retrieval import search_query

Retrieve = Callable[[dict[str, Any]], tuple[dict[str, Any], dict[str, bytes]]]
Extract = Callable[[dict[str, Any], bytes], dict[str, Any] | None]


class ReceiptCache:
    def __init__(self, path: Path):
        parent = path.parent.lstat()
        if (
            not stat.S_ISDIR(parent.st_mode)
            or parent.st_uid != os.getuid()
            or parent.st_mode & 0o077
        ):
            raise ValueError("cache directory must be owner-private")
        fd = os.open(path, os.O_CREAT | os.O_RDONLY | os.O_NOFOLLOW, 0o600)
        try:
            metadata = os.fstat(fd)
            if (
                not stat.S_ISREG(metadata.st_mode)
                or metadata.st_uid != os.getuid()
                or metadata.st_mode & 0o077
            ):
                raise ValueError("cache file must be owner-private")
        finally:
            os.close(fd)
        self.connection = sqlite3.connect(path)
        self.connection.row_factory = sqlite3.Row
        self.connection.execute("PRAGMA foreign_keys=ON")
        version = self.connection.execute("PRAGMA user_version").fetchone()[0]
        if version not in (0, 1):
            self.connection.close()
            raise ValueError("unsupported receipt cache version")
        self.connection.executescript("""
            CREATE TABLE IF NOT EXISTS evidence (
                account TEXT NOT NULL, provider TEXT NOT NULL,
                part_ref TEXT NOT NULL, content_sha256 TEXT NOT NULL,
                extractor_version TEXT NOT NULL, message_id TEXT NOT NULL,
                internal_date_ms INTEGER NOT NULL, mime_type TEXT NOT NULL,
                normalized_json TEXT, retrieved_at TEXT NOT NULL,
                expires_at TEXT NOT NULL, stale INTEGER NOT NULL DEFAULT 0,
                PRIMARY KEY(account, provider, part_ref, content_sha256,
                            extractor_version)
            );
            CREATE TABLE IF NOT EXISTS cursor (
                account TEXT NOT NULL, provider TEXT NOT NULL,
                query_key TEXT NOT NULL, extractor_version TEXT NOT NULL,
                covered_from TEXT NOT NULL, covered_through TEXT NOT NULL,
                PRIMARY KEY(account, provider, query_key, extractor_version)
            );
            PRAGMA user_version=1;
        """)

    def close(self) -> None:
        self.connection.close()

    def __enter__(self) -> ReceiptCache:
        return self

    def __exit__(self, *args: Any) -> None:
        self.close()

    def refresh(
        self,
        request: dict[str, Any],
        *,
        account: str,
        extractor_version: str,
        now: datetime,
        retention_days: int,
        retrieve: Retrieve,
        extract: Extract,
        full_refresh: bool = False,
    ) -> dict[str, Any]:
        search_query(request)
        if not account.strip() or not extractor_version.strip() or now.tzinfo is None:
            raise ValueError("account, extractor version and aware time required")
        if retention_days <= 0:
            raise ValueError("explicit positive retention required")
        provider = request["provider"]
        query_key = digest(
            {k: v for k, v in request.items() if k not in {"start", "end"}}
        )
        start = date.fromisoformat(request["start"])
        end = date.fromisoformat(request["end"])
        cursor = self.connection.execute(
            """SELECT covered_from, covered_through FROM cursor
               WHERE account=? AND provider=? AND query_key=?
                 AND extractor_version=?""",
            (account, provider, query_key, extractor_version),
        ).fetchone()
        effective = dict(request)
        expired = self.connection.execute(
            """SELECT 1 FROM evidence WHERE account=? AND provider=?
               AND extractor_version=? AND expires_at<=? LIMIT 1""",
            (account, provider, extractor_version, now.astimezone(UTC).isoformat()),
        ).fetchone()
        if cursor and not expired and not full_refresh:
            try:
                previous_start = date.fromisoformat(cursor["covered_from"])
                previous_end = date.fromisoformat(cursor["covered_through"])
                if (
                    previous_start <= start <= previous_end + timedelta(days=1)
                    and previous_end <= end
                ):
                    effective["start"] = max(
                        start, previous_end - timedelta(days=1)
                    ).isoformat()
            except ValueError:
                pass  # Invalid cursor: bounded original request, no broader search.
        artifact, content = retrieve(effective)
        if (
            artifact.get("schema_version") != "1.0"
            or artifact.get("artifact_kind") != "retrieved_receipts"
            or artifact.get("owner") != "gmail"
            or artifact.get("request_sha256") != digest(effective)
            or artifact.get("status")
            not in {"available", "no_match", "partial", "unavailable"}
        ):
            raise ValueError("invalid retrieval artifact")
        if not isinstance(artifact["messages"], list) or not isinstance(
            artifact["limitations"], list
        ):
            raise ValueError("invalid retrieval result")
        if artifact["status"] in {"unavailable", "no_match"} and artifact["messages"]:
            raise ValueError("unexpected retrieval candidates")
        complete = (
            artifact["status"] in {"available", "no_match"}
            and not artifact["limitations"]
        )
        _, lower, upper = search_query(effective)
        references = set()
        for message in artifact["messages"]:
            if not lower <= message["internal_date_ms"] < upper:
                raise ValueError("message outside searched period")
            for part in message["parts"]:
                ref = part["part_ref"]
                if ref in references or ref not in content:
                    raise ValueError("missing or duplicate part reference")
                references.add(ref)
        if references != content.keys():
            raise ValueError("unreferenced retrieval content")
        processed = skipped = 0
        now = now.astimezone(UTC)
        now_text = now.isoformat()
        expiry = (now + timedelta(days=retention_days)).isoformat()
        with self.connection:
            self.connection.execute("BEGIN IMMEDIATE")
            for message in artifact["messages"]:
                for part in message["parts"]:
                    ref = part["part_ref"]
                    data = content[ref]
                    if sha256(data).hexdigest() != part["sha256"]:
                        raise ValueError("retrieved content digest mismatch")
                    key = (account, provider, ref, part["sha256"], extractor_version)
                    existing = self.connection.execute(
                        """SELECT normalized_json FROM evidence
                           WHERE account=? AND provider=? AND part_ref=?
                             AND content_sha256=? AND extractor_version=?""",
                        key,
                    ).fetchone()
                    if existing is None:
                        normalized = extract(
                            {**part, "message_id": message["message_id"]}, data
                        )
                        if normalized is not None:
                            validate_candidate(normalized)
                            if (
                                normalized["extractor_version"] != extractor_version
                                or normalized["content_sha256"] != part["sha256"]
                                or normalized["provider"] != provider
                            ):
                                raise ValueError(
                                    "normalized evidence provenance mismatch"
                                )
                        self.connection.execute(
                            """INSERT INTO evidence VALUES (?,?,?,?,?,?,?,?,?,?,?,0)""",
                            (
                                *key,
                                message["message_id"],
                                message["internal_date_ms"],
                                part["mime_type"],
                                json.dumps(normalized)
                                if normalized is not None
                                else None,
                                now_text,
                                expiry,
                            ),
                        )
                        processed += 1
                    else:
                        self.connection.execute(
                            """UPDATE evidence SET stale=0,retrieved_at=?,expires_at=?
                               WHERE account=? AND provider=? AND part_ref=?
                                 AND content_sha256=? AND extractor_version=?""",
                            (now_text, expiry, *key),
                        )
                        skipped += 1
                    self.connection.execute(
                        """UPDATE evidence SET stale=1
                           WHERE account=? AND provider=? AND part_ref=?
                           AND (content_sha256<>? OR extractor_version<>?)""",
                        key,
                    )
            if complete:
                self.connection.execute(
                    """INSERT INTO cursor VALUES (?,?,?,?,?,?)
                       ON CONFLICT(account,provider,query_key,extractor_version)
                       DO UPDATE SET covered_from=excluded.covered_from,
                                     covered_through=excluded.covered_through""",
                    (
                        account,
                        provider,
                        query_key,
                        extractor_version,
                        request["start"],
                        request["end"],
                    ),
                )
        return {
            "status": artifact["status"],
            "processed": processed,
            "skipped": skipped,
            "limitations": artifact["limitations"],
            "searched_from": effective["start"],
        }

    def inventory(
        self, account: str, provider: str, *, now: datetime, extractor_version: str
    ) -> list[dict[str, Any]]:
        rows = self.connection.execute(
            "SELECT * FROM evidence WHERE account=? AND provider=? "
            "ORDER BY part_ref, retrieved_at",
            (account, provider),
        )
        return [
            {
                **dict(row),
                "stale": bool(row["stale"])
                or datetime.fromisoformat(row["expires_at"]) <= now
                or row["extractor_version"] != extractor_version,
            }
            for row in rows
        ]

    def backup(self, destination: Path) -> None:
        """Create a new owner-private SQLite backup, never overwrite."""
        parent = destination.parent.lstat()
        if (
            not stat.S_ISDIR(parent.st_mode)
            or parent.st_uid != os.getuid()
            or parent.st_mode & 0o077
        ):
            raise ValueError("backup directory must be owner-private")
        descriptor = os.open(destination, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        os.close(descriptor)
        try:
            from contextlib import closing

            with closing(sqlite3.connect(destination)) as target:
                self.connection.backup(target)
                if target.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
                    raise ValueError("backup integrity check failed")
        except BaseException:
            destination.unlink(missing_ok=True)
            raise

    def delete_expired(
        self,
        account: str,
        provider: str,
        *,
        now: datetime,
        approved_keys: set[tuple[str, str, str]],
    ) -> int:
        """Delete only explicitly selected expired references after owner review."""
        if now.tzinfo is None:
            raise ValueError("aware expiry time required")
        deleted = 0
        with self.connection:
            for ref, content_sha256, extractor_version in approved_keys:
                cursor = self.connection.execute(
                    """DELETE FROM evidence
                       WHERE account=? AND provider=? AND part_ref=?
                         AND content_sha256=? AND extractor_version=?
                         AND expires_at<=?""",
                    (
                        account,
                        provider,
                        ref,
                        content_sha256,
                        extractor_version,
                        now.astimezone(UTC).isoformat(),
                    ),
                )
                deleted += cursor.rowcount
            if deleted:
                self.connection.execute(
                    "DELETE FROM cursor WHERE account=? AND provider=?",
                    (account, provider),
                )
        return deleted
