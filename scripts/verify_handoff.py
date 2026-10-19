"""Verify an extracted handoff; optional runtime checks use no project model calls."""

from __future__ import annotations

import argparse
import hashlib
import json
import sqlite3
import sys
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def sha(path: Path) -> str:
    value = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            value.update(block)
    return value.hexdigest()


def verify_files(root: Path) -> dict:
    manifest = json.loads((root / "交接/文件清单.json").read_bytes())
    for item in manifest["files"]:
        path = (root / item["path"]).resolve()
        if not path.is_relative_to(root) or not path.is_file():
            raise ValueError(f"Missing or out-of-root file: {item['path']}")
        if path.stat().st_size != item["bytes"] or sha(path) != item["sha256"]:
            raise ValueError(f"File hash mismatch: {item['path']}")
    expected = {item["path"] for item in manifest["files"]} | {"交接/文件清单.json"}
    generated = {".venv", "__pycache__", ".pytest_cache", ".ruff_cache", ".cache", "tmp"}
    actual = {p.relative_to(root).as_posix() for p in root.rglob("*")
              if not generated.intersection(p.relative_to(root).parts) and p.is_file()}
    if actual != expected:
        raise ValueError("Unexpected files in the extracted snapshot; verify before installing or running")
    return {"files_checked": len(manifest["files"]), "hashes": "passed", "file_set": "passed"}


def runtime_checks(root: Path) -> dict:
    sys.path.insert(0, str(root / "src"))
    from viewpoint_archive.archive import RunArchive
    from viewpoint_archive.financial_workspace import FinancialWorkspace, Pick, Selection

    # Explicitly reject model proposals if a supposedly offline check tries to call one.
    class NoModel:
        def propose(self, *args, **kwargs):
            raise AssertionError("Model calls are forbidden in handoff verification")

    result = {"project_model_calls": 0, "legacy": [], "sqlite_integrity": []}
    for database in sorted((root / "data").rglob("archive.sqlite3")):
        with sqlite3.connect(database.as_uri() + "?mode=ro", uri=True) as connection:
            integrity = connection.execute("PRAGMA integrity_check").fetchone()[0]
            assert integrity == "ok"
            result["sqlite_integrity"].append(database.relative_to(root).as_posix())
    print(f"All {len(result['sqlite_integrity'])} database integrity checks passed.", flush=True)
    cases = (("data/pairing-review-round2b-haier", "0e05dd60ee534d928dc72580ca35759a"),
             ("data/pairing-review-round2b-midea", "28993535d7dd415d81b9b420d1cf04ef"))
    for folder, run_id in cases:
        archive = RunArchive(root / folder, provider=NoModel())
        try:
            snapshot = archive.replay(run_id)
            assert snapshot["id"] == run_id
            result["legacy"].append({"archive": folder, "run_id": run_id,
                                     "status": snapshot["status"], "replay": "passed"})
        finally:
            archive.close()
    print("Existing Haier and Midea analysis replays passed; no model calls.", flush=True)
    archive = RunArchive(root / "data/archive", provider=NoModel())
    try:
        from viewpoint_archive.chart_analysis import resolve_chart_image
        from viewpoint_archive.conclusion_groups import result_counts
        from viewpoint_archive.exports import export_csv, export_json, export_pdf

        completed = next(row for row in archive.runs() if row.get("status") == "completed")
        snapshot = archive.replay(completed["id"])
        exported = archive.export_snapshot(snapshot["id"])
        for renderer in (export_json, export_csv, export_pdf):
            assert renderer(exported)
        image_paths = [resolve_chart_image(archive.root, image).relative_to(root).as_posix()
                       for image in snapshot.get("chart_review", {}).get("images", [])]
        result["latest_research"] = {"run_id": snapshot["id"], "replay": "passed",
            "counts": result_counts(snapshot), "chart_grounding": snapshot.get("chart_review", {}).get("grounding"),
            "relocated_image_paths": image_paths, "three_exports": "passed", "model_calls": 0}
    finally:
        archive.close()
    print("Latest research, chart sources and three exports passed in the extracted location.", flush=True)
    result["web_ui"] = "not checked; start the app and verify manually as described in 接手先读.md"
    workspace = FinancialWorkspace.open(root / "financial-workspace.json")
    history = workspace.catalog(company="海尔智家", cutoff=date(2026, 10, 15))
    assert len(history.decisions) == 16
    assert sum(d.code == "selected" for d in history.decisions) == 8
    print("Financial historical qualification passed; replaying original bounded PDF pages.", flush=True)
    view = workspace.review(Selection(
        company="海尔智家", cutoff=date(2026, 10, 15),
        prior=Pick(filing_id="600690-2025FY", observation_id=
                   "013635b872fd49db6a8cf5a74a91df6f96f91b93a0e2a34ce39bcd7bcefc0d62"),
        current=Pick(filing_id="600690-2025FY", observation_id=
                     "58a9cdcfa46b31245f92099e96248448c73904b5d340350440ee1dd093b9ba39")))
    assert str(view.receipt.outcome.difference_cny) == "16331488981.78"
    assert view.receipt.outcome.ratio.display_percent == "5.71"
    assert view.receipt.human_confirmation == "pending"
    assert workspace.replay(view.receipt.id).status == "matches"
    print("Original financial PDF replay passed; checking five service exports.", flush=True)
    for extension in ("json", "csv", "pdf", "prior_pdf", "current_pdf"):
        assert workspace.download(view.token, extension).content
    result["financial_service"] = {"receipt_id": view.receipt.id, "replay": "matches",
                                   "physical_pages": [p.physical_page for p in view.previews],
                                   "five_export_formats": "passed service calls, not browser downloads"}
    return result


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--runtime", action="store_true")
    args = parser.parse_args()
    result = {"verification_root": str(ROOT), **verify_files(ROOT)}
    print(json.dumps(result, ensure_ascii=False), flush=True)
    if args.runtime:
        result["runtime"] = runtime_checks(ROOT)
    print(json.dumps(result, ensure_ascii=False, indent=2), flush=True)


if __name__ == "__main__":
    main()
