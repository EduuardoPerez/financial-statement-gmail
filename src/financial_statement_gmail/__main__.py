"""Read a targeted request and emit a receipt candidate artifact."""

import argparse
import json
from pathlib import Path

from .contract import SyntheticProvider, lookup


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("request", type=Path)
    parser.add_argument("--synthetic-response", type=Path)
    args = parser.parse_args()
    request = json.loads(args.request.read_text())
    provider = (
        SyntheticProvider(json.loads(args.synthetic_response.read_text()))
        if args.synthetic_response
        else None
    )
    print(json.dumps(lookup(request, provider), ensure_ascii=False, sort_keys=True))


if __name__ == "__main__":
    main()
