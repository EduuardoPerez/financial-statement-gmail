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
using evidence. A stale artifact is rejected. MAIL-02 provides optional read-only authorization. Subsequent cards implement retrieval, extraction, cache and real-provider verification. Core lookup remains offline without a configured provider.

## Workspace

Clone this standalone package next to the processor, synchronizer and
orchestrator under the reconciliation workspace. It uses independent packaging
and tests; the core pipeline can run without installing it. The parent workspace
will register discovery/setup only after the repository has been provisioned.

## Optional Gmail authorization

Use a dedicated Google Cloud desktop OAuth client, enable Gmail API, configure
the consent screen and add the intended test account if required. Request
only the Gmail read-only scope. See [Google's desktop setup](https://developers.google.com/workspace/gmail/api/quickstart/python)
and [Gmail scope reference](https://developers.google.com/workspace/gmail/api/auth/scopes).
Gmail read-only is a restricted scope; consent and provider verification
requirements depend on the Google Cloud configuration and intended audience.

Install the optional provider explicitly:

```sh
uv sync --locked --all-groups --extra gmail --no-editable
mkdir -p ~/.config/financial-statement-gmail
chmod 700 ~/.config/financial-statement-gmail
```

Save the dedicated downloaded desktop client JSON as
`~/.config/financial-statement-gmail/credentials.json` with mode 600.
Use a different OAuth client from Sheets; never copy Sheets tokens into this
directory. The interactive consent command opens the local browser only
when invoked explicitly:

```sh
uv run --locked --no-sync financial-statement-gmail --authorize --consent
```

The token is written atomically with mode 600. The CLI prints only an
authorization status and never the token. Use `--authorize` without
`--consent` to refresh or reuse an existing token without opening a browser.
The default receipt lookup remains credential-free. A private opt-in smoke
check requests the Gmail profile endpoint and discards the response body:

```sh
uv run --locked --no-sync financial-statement-gmail --authorize --smoke
```

A missing, denied, expired, revoked, unavailable or scope-mismatched credential
does not authorize receipt retrieval. Revoke the dedicated client in your
[Google Account connections](https://myaccount.google.com/connections), then
remove its saved token locally when no longer needed. No mailbox access is
required by the automated tests. Do not run the real consent/smoke commands
in CI.

## Targeted Gmail retrieval

For the private opt-in retrieval mode, add an IANA time zone such as
`"timezone": "America/Argentina/Buenos_Aires"` to a version 1.0 request.
The inclusive local dates become epoch-second bounds and returned message
timestamps are checked independently. The period is limited to 31 days.
Merchant aliases and references are quoted search anchors; an explicit
provider other than Gmail adds a further term. Optional
`"require_amount_text": true` also searches decimal-point and decimal-comma
amount variants. Amount text is not identity evidence.

```sh
uv run --locked --no-sync financial-statement-gmail private-request.json --retrieve
```

This explicit mode uses the previously authorized Gmail client. It calls only
GET operations, paginates bounded search results, and returns a private
`retrieved_receipts` artifact containing request digest, status, limitations,
message references and timestamps, part references, MIME type, byte size and
content digests. Multiple messages remain independent candidates. The CLI
discards the part bytes; the Python retrieval interface returns them transiently
in memory for the future provider-specific extractors. The artifact is distinct
from the normalized `receipt_candidates` contract and must not be used as a
confirmed receipt or budget classification.

Default limits are five pages, 50 distinct messages, 100 MIME parts, 2 MB per
supported part and 10 MB total part data. Only plain text, HTML and PDF bytes
are returned; unsupported attachments, malformed data, access loss, quota or
truncated searches have explicit limitations. HTTP bodies are capped, transient
errors have at most three attempts, and message content is untrusted data.
No HTML is rendered, links followed, or message instructions executed. A
complete search with no matches is distinct from an incomplete or unavailable
search. Do not send private request/response files to Git or shared logs.

Google API references: [search and filtering](https://developers.google.com/workspace/gmail/api/guides/filtering),
[message resource](https://developers.google.com/workspace/gmail/api/reference/rest/v1/users.messages),
and [attachment retrieval](https://developers.google.com/workspace/gmail/api/reference/rest/v1/users.messages.attachments/get).

## Private incremental receipt cache

The Gmail-owned SQLite cache is optional and accessed through
`financial_statement_gmail.cache.ReceiptCache`. Create a private directory
(mode 700) and use a new database inside it (mode 600). The caller supplies
an opaque, independently verified account scope, provider request, extractor
version, aware retrieval time and explicitly chosen retention in days.
The refresh interface takes a targeted retrieval callable (for example
`retrieve_authorized`) and a deterministic part extractor. The extractor
returns a validated normalized candidate or null. Raw part bytes are never
stored. The upcoming provider-specific extraction cards reuse this interface.

The durable cursor binds the account, provider, query parameters and extractor
version. A successful refresh of a compatible period overlaps the last
two days; identical part reference, digest and extractor version reuse the
existing extraction. Changed content or extractor version is stored separately
and marks prior evidence stale. Invalid, expired or incompatible cursors fall
back to the original bounded request. Use full_refresh=True to recheck older
changes within that period. Partial and unavailable results never advance the
cursor. Database updates and cursor publication are one transaction; an
interrupted extraction rolls back and can be retried. External retrieval is
read-only. An inventory is available offline and identifies expired and
version-stale entries.

The inventory is evidence history, not proof that a receipt still exists in
the mailbox. The cursor is a local search coverage marker, not Gmail's global
history cursor. A complete no-match refresh does not erase prior evidence.
Only the owner may choose retention; no automatic purge is performed.
Before removing expired evidence, check dependent decision references and
retain an authorized backup. The backup method produces a new private SQLite
copy with integrity checking; opening that copy supports offline recovery.
Deletion requires explicitly selected expired reference/digest/version keys,
invalidates corresponding cursors, and never removes unexpired evidence.
Keep backups, caches and normalized receipt data outside Git.

## Marketplace and wallet receipt normalization

For a targeted request with provider `mercado_libre` or `mercado_pago`,
the explicit retrieval mode can normalize transient text/HTML parts:

```sh
uv run --locked --no-sync financial-statement-gmail private-request.json --retrieve --normalize
```

The versioned receipt candidate retains its original part reference and digest.
The optional commerce extension contains separate order, payment and refund
records, exact identifiers, product totals (null when unknown), vendors,
shipments, funding sources, and separate fulfillment and payment statuses.
JSON-LD and explicit hidden reference attributes are parsed as data; simple
Spanish receipt labels provide partial evidence. Supported layouts are synthetic
contract examples; actual provider templates require private verification.
Unrecognized or conflicting evidence remains partial or unresolved.

Payment notices with the same exact provider operation ID and record kind are
grouped in payment_notice_groups, retaining the individual evidence references.
Different orders sharing a total remain distinct. Conflicting notices are
explicitly flagged. Consumers must review evidence groups before deriving any
economic identity or budget allocation; no totals are summed across notices.
Legacy candidates without the optional extension remain compatible.

## Delivery evidence

The same explicit retrieval and normalization command supports provider
`rappi` or `pedidosya`. Synthetic structured HTML order fixtures cover
products, quantities, substituted products, discounts, shipping, service and
tips. The optional delivery extension preserves the exact order reference,
delivery timestamp, individual lines and whether each line belongs to the
receipt total. Separate tips are retained outside the included item lines.
The decimal reconciliation reports balanced, discrepancy or incomplete
without rounding away a difference. Unknown components remain visible.
Duplicate notifications retain independent evidence IDs and the same order
reference; identical totals never establish identity. No budget category
is assigned. Actual provider layouts still require private verification.

## Pharmacy invoice evidence

For provider `farmacity`, install the optional PDF extractor alongside Gmail:

```sh
uv sync --locked --all-groups --extra gmail --extra pdf --no-editable
uv run --locked --no-sync financial-statement-gmail private-request.json --retrieve --normalize
```

The PDF adapter reads bounded attachments in memory using pdfplumber.
Synthetic text invoices exercise date, coupon, coarse payment instrument,
quantity, retail and charged line totals, line promotions, invoice-level
discount and coverage. PDF content with generic MIME is accepted only after
checking the PDF signature. Unreadable, missing or unsupported data remains
partial. Line descriptions are replaced with ordinal labels to minimize
sensitive retained information. Invoice reconciliation subtracts only
invoice-level adjustments from already discounted line totals and retains
the exact source precision and discrepancy. Comparing the requested statement
amount flags differences without rewriting the invoice. Actual provider layouts
require private verification; scanned and unsupported layouts remain unresolved.
