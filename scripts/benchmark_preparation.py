"""Measure equivalent cold and reused financial preparation without model calls."""

import argparse
import hashlib
import json
import statistics
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

def main():
    from viewpoint_archive.archive import ArchiveReader
    from viewpoint_archive.financial_dimensions import (
        _PREPARATION_CACHE,
        _PREPARATION_LOCK,
        prepare_dimensions,
    )

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run", required=True)
    parser.add_argument("--filing", required=True)
    parser.add_argument("--rounds", type=int, default=5)
    parser.add_argument("--output", type=Path, default=ROOT / "tmp/preparation-benchmark.json")
    args = parser.parse_args()
    if not 1 <= args.rounds <= 20:
        parser.error("rounds must be between 1 and 20")
    run = ArchiveReader(ROOT / "data/archive").read(args.run)
    report = next(r for r in run["financial_result"]["reports"] if r["filing_id"] == args.filing)
    pdf = ROOT / "data/archive/sources" / f"{report['source_sha256']}.pdf"
    reading = ROOT / "outputs/pdf-reading-v2" / report["intake_id"]
    rows, expected = [], None
    for _ in range(args.rounds):
        with _PREPARATION_LOCK:
            _PREPARATION_CACHE.clear()
        pair = {}
        for kind in ("cold", "reused"):
            start = time.perf_counter()
            result = prepare_dimensions(pdf, reading, filing_id=args.filing,
                                        expected_sha256=report["source_sha256"])
            pair[kind] = time.perf_counter() - start
            digest = hashlib.sha256(result.model_dump_json().encode()).hexdigest()
            expected = expected or digest
            if digest != expected or not result.values:
                raise ValueError("benchmark produced different or empty results")
        rows.append(pair)
    medians = {kind: statistics.median(row[kind] for row in rows) for kind in ("cold", "reused")}
    output = {"filing": args.filing, "rounds": args.rounds, "values": len(result.values),
              "output_sha256": expected, "errors": 0, "seconds": rows, "median_seconds": medians,
              "speedup": medians["cold"] / medians["reused"],
              "scope": "Repeated financial preparation in one process; source and reading hashes verified each time. Excludes first PDF reading, model calls, and full workflow."}
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(output, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(output, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
