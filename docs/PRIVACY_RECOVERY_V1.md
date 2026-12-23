# Receipt evidence privacy and recovery

The optional Gmail component retrieves bounded evidence using a dedicated
read-only OAuth client. Consent and profile smoke checks are explicit.
Receipt evidence cannot approve a reconciliation or a spreadsheet write.
The caller can continue the core workflow using bank evidence when Gmail
is disabled, unavailable, incomplete or contradictory.

## Verification

Run the base and optional-extra test suites documented in README.md.
Synthetic fixtures exercise access loss, quota retries, truncation, oversized
attachments, corrupted PDF, untrusted HTML, duplicate results, malformed
parts, cache rollback and backup recovery. No message mutation endpoint is
implemented. HTML is parsed as inert data, PDF pages are extracted in memory.
A failed part returns a sanitized limitation; the remaining candidates can be
reviewed. Do not enable verbose transport or parser logging on private data.
The synchronizer and orchestrator test suites also run independently.

## Retention and cleanup

Choose the retention period explicitly for each cache use, based on the owner
approved evidence purpose. Keep the cache, credentials, backups, receipt
artifacts and request files in an owner-private directory. Never commit them.
A stale cached item is historical evidence; its presence does not establish
current mailbox access. Review dependent decision references before removal.
Create an integrity-checked private backup if required, and confirm the exact
expired keys to delete. Use the cache's explicit deletion method; no automatic
purge occurs. Reconcile subsequent backups and other copies with the same
retention decision. Revoke access via Google Account connections and remove
the local token only with owner approval. File deletion is not a promise of
secure erasure from storage, backups or snapshots.

## Recovery and private comparison

Retry a bounded interrupted lookup without changing the original request.
Incomplete searches do not advance a durable cursor; unchanged part digests
and extractor versions avoid duplicate extraction. Restore a verified backup
into a separate private file and inspect it offline before adopting it.
If authorization expires, resume only after explicit owner consent.
When evidence is absent, continue source reconciliation and ask the owner only
about unresolved exceptions. Do not interpret missing receipts as missing
expenses.

For an opt-in real-provider comparison, use a narrow owner-approved request
and separate private output. Compare the returned references, date, original
amount, line amounts and limitations to independently reviewed evidence. Record
only sanitized counts and failures in shared tracking. Real layouts, scanned
PDFs, provider quirks and mailbox completeness need private verification.
No live comparison or production write is part of this synthetic audit.
