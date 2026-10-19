"""Prepare a saved source packet, or explicitly run one live model analysis."""

from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

PROJECT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT / "src"))

from viewpoint_archive.archive import RunArchive  # noqa: E402
from viewpoint_archive.domain import DocumentMeta  # noqa: E402
from viewpoint_archive.provider import CodexProvider  # noqa: E402
from viewpoint_archive.sources import OfficialCatalog  # noqa: E402


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--live", action="store_true", help="联网调用模型并消耗账户额度")
    parser.add_argument("--old", default="haier-guosen-20251103")
    parser.add_argument("--new", default="haier-guosen-20260404")
    parser.add_argument("--model", default="gpt-6-astra")
    parser.add_argument("--archive", type=Path, default=PROJECT / "data" / "archive")
    parser.add_argument("--timeout", type=int, default=300,
                        help="本次执行的秒数上限，默认300；离线批量复核可延长至最多1800")
    args = parser.parse_args()
    if not 30 <= args.timeout <= 1800:
        parser.error("--timeout 必须在30到1800秒之间")
    manifest = json.loads((PROJECT / "data" / "sample_manifest.json").read_text(encoding="utf-8"))
    items = {item["id"]: item for item in manifest["items"]}
    company = items[args.new]["company"]
    archive = RunArchive(args.archive, CodexProvider(model=args.model), timeout=args.timeout,
                         catalog=OfficialCatalog(PROJECT / "data" / "sample_manifest.json"))
    documents = {}
    try:
        for item in items.values():
            path = PROJECT / "data" / "raw" / f"{item['id']}.pdf"
            if not path.exists() or item["company"] != company or not item["verified"]:
                continue
            metadata = DocumentMeta(company=item["company"], institution=item["institution"],
                title=item["title"], kind=item["kind"], published_at=item["published_at"],
                source_url=item["url"], date_note=item["verification_note"])
            existing = next((d for d in archive.documents() if d.meta == metadata), None)
            doc = (archive.ensure_reading_version(existing.id) if existing and item["kind"] == "report"
                   else existing or archive.ingest(path, metadata))
            documents[item["id"]] = doc
            print(json.dumps({"source": item["id"], "document_id": doc.id, "pages": len(doc.pages),
                              "text_pages": sum(p.status == "text" for p in doc.pages)}, ensure_ascii=False),
                  flush=True)
        if not args.live:
            print("资料已导入；没有调用模型。")
            return 0
        import uuid
        run_id = archive.submit(documents[args.old].id, documents[args.new].id, uuid.uuid4().hex)
        print(f"run_id={run_id}", flush=True)
        previous = None
        while True:
            snapshot = archive.read(run_id)
            stage = (snapshot["status"], snapshot["stage"], snapshot["budget_used"])
            if stage != previous:
                print(json.dumps({"status": stage[0], "stage": stage[1], "attempts": stage[2]},
                                 ensure_ascii=False), flush=True)
                previous = stage
            if snapshot["status"] not in {"queued", "running"}:
                break
            time.sleep(1)
        replay = archive.replay(run_id)
        output = PROJECT / "artifacts" / "cases" / run_id
        output.mkdir(parents=True, exist_ok=True)
        (output / "snapshot.json").write_text(json.dumps(replay, ensure_ascii=False, indent=2), encoding="utf-8")
        print(json.dumps({"run_id": run_id, "status": replay["status"], "findings": len(replay["findings"]),
                          "errors": replay["errors"], "replay": "verified"}, ensure_ascii=False), flush=True)
        return 0 if replay["status"] == "completed" else 1
    finally:
        archive.close()


if __name__ == "__main__":
    raise SystemExit(main())
