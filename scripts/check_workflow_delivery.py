"""Verify append-only user records around a managed-service update."""
from __future__ import annotations

import argparse
import hashlib
import json
import sqlite3
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
EVIDENCE = ROOT / ".audit/workflow-delivery-20261018"


def state(connection):
    return {"documents": {row[0]: hashlib.sha256(row[1].encode()).hexdigest()
                          for row in connection.execute("SELECT id,value FROM documents")},
            "snapshots": {str(row[0]): hashlib.sha256(row[1].encode()).hexdigest()
                          for row in connection.execute("SELECT seq,value FROM snapshots")},
            "run_ids": [row[0] for row in connection.execute("SELECT id FROM runs")],
            "attempts": connection.execute("SELECT count(*) FROM attempts").fetchone()[0]}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--baseline", action="store_true")
    args = parser.parse_args()
    EVIDENCE.mkdir(parents=True, exist_ok=True)
    database = ROOT / "data/archive/archive.sqlite3"
    with sqlite3.connect(database.resolve().as_uri() + "?mode=ro", uri=True) as connection:
        current = state(connection)
        originals = [json.loads(row[0]) for row in connection.execute("SELECT value FROM documents")]
        if args.baseline:
            baseline = EVIDENCE / "baseline.json"
            if baseline.exists():
                raise SystemExit("Baseline already exists; preserving the original pre-update evidence.")
            with sqlite3.connect(EVIDENCE / "before.sqlite3") as copy:
                connection.backup(copy)
            baseline.write_text(json.dumps(current, ensure_ascii=False, indent=2), encoding="utf-8")
            print(json.dumps({"baseline_saved": True, "documents": len(current["documents"]),
                              "runs": len(current["run_ids"]), "snapshots": len(current["snapshots"]),
                              "attempts": current["attempts"]}))
            return
    baseline = json.loads((EVIDENCE / "baseline.json").read_text(encoding="utf-8"))
    unchanged = all(current[table].get(key) == value for table in ("documents", "snapshots")
                    for key, value in baseline[table].items()) and set(baseline["run_ids"]) <= set(current["run_ids"])
    originals_valid = True
    for original in originals:
        source = database.parent / "sources" / (original["sha256"] + "." + original.get("format", "pdf"))
        digest = hashlib.sha256()
        if not source.is_file():
            originals_valid = False
            continue
        with source.open("rb") as handle:
            for chunk in iter(lambda: handle.read(1024 * 1024), b""):
                digest.update(chunk)
        originals_valid = originals_valid and digest.hexdigest() == original["sha256"]
    with urllib.request.urlopen("http://127.0.0.1:8501/_stcore/health", timeout=10) as response:
        healthy = response.status == 200 and response.read().strip() == b"ok"
    supervisor = json.loads((ROOT / ".audit/service/supervisor.json").read_text(encoding="utf-8"))
    result = {"original_records_unchanged": unchanged, "original_files_valid": originals_valid, "health_ok": healthy,
              "documents": len(current["documents"]), "runs": len(current["run_ids"]),
              "snapshots": len(current["snapshots"]), "attempts": current["attempts"],
              "supervisor_status": supervisor.get("status"), "child_pid": supervisor.get("child_pid"),
              "heartbeat": supervisor.get("heartbeat")}
    (EVIDENCE / "service-check.json").write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(result, ensure_ascii=False))
    if not unchanged or not originals_valid or not healthy:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
