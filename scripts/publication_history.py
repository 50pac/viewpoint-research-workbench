"""Build, search and replay source-bound publication histories without network calls."""

from __future__ import annotations

import argparse
import json
import sys
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from viewpoint_archive._official_history import EvidenceRef  # noqa: E402
from viewpoint_archive.publication_history import (  # noqa: E402
    CollectionPin,
    PublicationLedger,
    SearchResult,
    save_search_result,
)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--financial-root", type=Path, required=True)
    parser.add_argument("--evidence-root", type=Path, required=True)
    commands = parser.add_subparsers(dest="command", required=True)
    build = commands.add_parser("build")
    build.add_argument("--snapshot", required=True)
    build.add_argument("--snapshot-sha256", required=True)
    build.add_argument("--capture", required=True)
    build.add_argument("--capture-sha256", required=True)
    build.add_argument("--links")
    build.add_argument("--links-sha256")
    build.add_argument("--output", required=True, type=Path)
    search = commands.add_parser("search")
    search.add_argument("--ledger", required=True, type=Path)
    search.add_argument("--query", required=True)
    search.add_argument("--company", required=True)
    search.add_argument("--cutoff", required=True, type=date.fromisoformat)
    search.add_argument("--limit", type=int, default=6)
    search.add_argument("--output", required=True, type=Path)
    replay = commands.add_parser("replay")
    replay.add_argument("--ledger", required=True, type=Path)
    replay.add_argument("--search-result", type=Path)
    args = parser.parse_args()
    try:
        if args.command == "build":
            if bool(args.links) != bool(args.links_sha256):
                parser.error("--links 与 --links-sha256 必须同时提供")
            ledger = PublicationLedger.build(
                args.financial_root, args.evidence_root,
                CollectionPin(snapshot_object=args.snapshot, snapshot_sha256=args.snapshot_sha256),
                EvidenceRef(path=args.capture, sha256=args.capture_sha256),
                EvidenceRef(path=args.links, sha256=args.links_sha256) if args.links else None,
            )
            path = ledger.save(args.output)
            print(json.dumps({"ledger": str(path), "sha256": ledger.sha256,
                              "materials": len(ledger.bundle.materials),
                              "byte_links": len(ledger.bundle.byte_links),
                              "coverage": [c.model_dump(mode="json") for c in ledger.bundle.official.coverage]},
                             ensure_ascii=False))
            return
        ledger = PublicationLedger.load(args.ledger, financial_root=args.financial_root,
                                        evidence_root=args.evidence_root)
        if args.command == "search":
            result = ledger.search(args.query, company=args.company, cutoff=args.cutoff, limit=args.limit)
            save_search_result(result, args.output)
            print(json.dumps({"receipt": str(args.output), "hits": len(result.hits),
                              "decisions": [d.model_dump(mode="json") for d in result.decisions]},
                             ensure_ascii=False))
        else:
            result = (SearchResult.model_validate_json(args.search_result.read_bytes())
                      if args.search_result else None)
            replayed = ledger.replay(result)
            print(replayed.model_dump_json())
            if replayed.status != "matches":
                raise SystemExit(1)
    except (OSError, ValueError, KeyError, TypeError) as exc:
        print(json.dumps({"status": "failed", "detail": f"{type(exc).__name__}: {exc}"},
                         ensure_ascii=False), file=sys.stderr)
        raise SystemExit(1) from exc


if __name__ == "__main__":
    main()
