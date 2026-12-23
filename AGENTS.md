# Repository guidelines

## Language and privacy

Write project-authored content in English. Use only synthetic examples in Git.
Never commit receipts, financial records, message identifiers, credentials,
private spreadsheet links, local paths or generated evidence. Keep authorization,
inputs, outputs and private evidence outside version control.

## Responsibility

This standalone optional component retrieves authorized read-only receipt
evidence and normalizes candidates. It owns retrieval and provenance. The
synchronizer owns matching and budget classification; the orchestrator owns
sequencing and approval. Missing or incomplete evidence cannot establish identity
or authorize a write. The core reconciliation must operate without Gmail.

## Development

Use Python 3.15, uv, a src package, pytest, Ruff, mypy and pre-commit.
Run the checks documented in README.md and inspect Git status before changes.
Use the Project cards linked in [docs/CONTEXT.md](docs/CONTEXT.md) for scope and
handoffs. Do not commit, push or open pull requests unless requested.
