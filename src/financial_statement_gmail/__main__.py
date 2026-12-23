"""Read a targeted request and emit a receipt candidate artifact."""

import argparse
import json
from pathlib import Path

from .auth import authorize
from .contract import SyntheticProvider, lookup
from .retrieval import retrieve_authorized


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("request", type=Path, nargs="?")
    parser.add_argument("--authorize", action="store_true")
    parser.add_argument("--retrieve", action="store_true")
    parser.add_argument("--consent", action="store_true")
    parser.add_argument("--smoke", action="store_true")
    parser.add_argument("--synthetic-response", type=Path)
    args = parser.parse_args()
    if args.authorize:
        if args.request or args.synthetic_response or args.retrieve:
            parser.error("authorization is separate from receipt lookup")
        outcome = authorize(enabled=True, consent=args.consent, smoke=args.smoke)
        print(json.dumps({"status": outcome.status}))
        if outcome.status != "authorized":
            raise SystemExit(1)
        return
    if args.consent or args.smoke or args.request is None:
        parser.error("provide a request or explicitly select --authorize")
    request = json.loads(args.request.read_text())
    if args.retrieve:
        if args.synthetic_response:
            parser.error("retrieval and synthetic receipt response are separate modes")
        artifact, _ = retrieve_authorized(request)
        print(json.dumps(artifact, ensure_ascii=False, sort_keys=True))
        return
    provider = (
        SyntheticProvider(json.loads(args.synthetic_response.read_text()))
        if args.synthetic_response
        else None
    )
    print(json.dumps(lookup(request, provider), ensure_ascii=False, sort_keys=True))


if __name__ == "__main__":
    main()
