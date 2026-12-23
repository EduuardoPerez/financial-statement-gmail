# Financial statement Gmail

Optional local receipt evidence component for financial statement reconciliation.
This bootstrap is offline and needs no Google account, token or mailbox access.
It supplies receipt candidates; the synchronizer owns matching and budget
classification, and the orchestrator owns approval and writes.

## Setup

Python 3.15 and uv are required. Run:

```sh
uv sync --locked --no-editable
uv run --locked --no-sync pytest -q
uv run --locked --no-sync financial-statement-gmail examples/request.json
uv run --locked --no-sync financial-statement-gmail examples/request.json --synthetic-response examples/response.json
```

The first lookup reports unavailable because no provider is configured.
The second demonstrates the synthetic provider. Only synthetic examples belong
in shared repositories.

## Version 1.0

The JSON request specifies an inclusive ISO date interval, exact merchant
aliases, references, decimal-text amount, three-letter currency and provider.
At least one merchant alias or reference is required. The response pins the
canonical request SHA-256 (sorted keys, compact UTF-8 JSON). It contains the
owner, artifact kind, version, status, candidates and limitations.

Candidate evidence contains stable opaque evidence ID and receipt/provider
reference, source content digest, offset-aware retrieval time, extractor
version, merchant, receipt date, currency, total and item entries. Item kind
distinguishes purchase, discount, tip, tax, fee and unknown. Amounts are
decimal strings; null is permitted for unknown receipt values. Preserve unknown
fields and limitations rather than inventing values. The provider must use
minimal authorized evidence. Receipts and authorization files remain local.

Status values:

- available: candidate evidence returned, subject to the consumer's review.
- unavailable: no configured or accessible provider.
- partial: incomplete retrieval or evidence.
- conflicting: contradictory evidence.
- no_match: the targeted lookup returned no candidates.

Neither candidate availability nor no-match establishes transaction identity.
Use the consumer validator to verify response shape and request digest before
using evidence. A stale artifact is rejected. Future MAIL-02 through MAIL-09
implement read-only authorization, retrieval, extraction, cache and real-provider
verification. This component has no mailbox credentials or write behavior.

## Workspace

Clone this standalone package next to the processor, synchronizer and
orchestrator under the reconciliation workspace. It uses independent packaging
and tests; the core pipeline can run without installing it. The parent workspace
will register discovery/setup only after the repository has been provisioned.
