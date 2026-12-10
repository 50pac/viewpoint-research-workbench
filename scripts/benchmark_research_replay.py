"""Measure local financial preparation and result reopening from a saved run."""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
from datetime import date
from pathlib import Path
from statistics import median
from time import perf_counter

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from viewpoint_archive.archive import ArchiveReader  # noqa: E402
from viewpoint_archive.evidence_display import with_source_documents  # noqa: E402
from viewpoint_archive.financial_dimensions import prepare_dimensions  # noqa: E402
from viewpoint_archive.result_cache import clear, documents_token, read_finished_result  # noqa: E402
from viewpoint_archive.result_editorial import build_result_editorial  # noqa: E402
from viewpoint_archive.workflow_page import _task_documents  # noqa: E402


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("run_id")
    parser.add_argument("--start", type=date.fromisoformat, required=True)
    parser.add_argument("--end", type=date.fromisoformat, required=True)
    parser.add_argument("--archive", type=Path, default=ROOT / "data/archive")
    parser.add_argument("--packets", type=Path, default=ROOT / "outputs/pdf-reading-v2")
    args = parser.parse_args()
    reader = ArchiveReader(args.archive)
    saved = reader.read(args.run_id)
    selected = sorted(
        (r for r in saved["financial_result"]["reports"]
         if r.get("published_at") and args.start <= date.fromisoformat(r["published_at"]) <= args.end),
        key=lambda r: (r["published_at"], r["filing_id"]),
    )
    if len(selected) < 2:
        parser.error("select at least two archived filings")

    def prepare(reports):
        started = perf_counter()
        values = {}
        for report in reports:
            sha = report["source_sha256"]
            result = prepare_dimensions(
                reader.root / "sources" / f"{sha}.pdf", args.packets / report["intake_id"],
                filing_id=report["filing_id"], expected_sha256=sha,
            )
            values[report["filing_id"]] = len(result.values)
        return {"seconds": round(perf_counter() - started, 4), "original_values": values}

    prefix = prepare(selected[:-1])
    incremental = prepare(selected)
    clear()

    def open_result():
        snapshot, derived = read_finished_result(reader, args.run_id)
        docs = _task_documents(reader, snapshot)
        token = documents_token(docs)
        if token not in derived:
            derived[token] = build_result_editorial(with_source_documents(snapshot, docs))
        return derived[token]

    started = perf_counter()
    first = open_result()
    cold_open = perf_counter() - started
    warm_opens = []
    for _ in range(5):
        started = perf_counter()
        repeated = open_result()
        warm_opens.append(perf_counter() - started)
        if repeated != first:
            raise ValueError("reopening returned a different result")

    print(json.dumps({
        "commit": subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT, text=True).strip(),
        "run_id": args.run_id, "start": str(args.start), "end": str(args.end),
        "before_added_period_local_preparation": prefix,
        "with_added_period_local_preparation": incremental,
        "added_filing": selected[-1]["filing_id"],
        "result_read_plus_editorial_cold_seconds": round(cold_open, 4),
        "result_read_plus_editorial_warm_median_seconds": round(median(warm_opens), 4),
        "result_read_plus_editorial_warm_samples_seconds": [round(s, 4) for s in warm_opens],
        "new_model_attempts_in_this_replay": 0,
        "historical_run": {key: saved.get(key) for key in
                           ("status", "elapsed_seconds", "model_new_attempts", "model_cache_hits", "call_timings")},
    }, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
