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
