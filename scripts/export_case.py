"""Export one frozen case and an explicitly unlabelled human-review sheet."""

from __future__ import annotations

import argparse
import csv
import io
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from viewpoint_archive.archive import RunArchive  # noqa: E402
from viewpoint_archive.exports import export_csv, export_json, export_pdf  # noqa: E402


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("snapshot", type=Path)
    parser.add_argument("--name", default="海尔真实案例")
    parser.add_argument("--archive", type=Path, default=ROOT / "data" / "archive")
    args = parser.parse_args()
    if any(c in args.name for c in '/\\:<>|?*"') or not args.name.strip():
        raise ValueError("导出名称包含无效字符")
    snapshot = json.loads(args.snapshot.read_text(encoding="utf-8"))
    archive = RunArchive(args.archive)
    try:
        if archive.replay(snapshot["id"]) != snapshot:
            raise ValueError("输入快照与资料库记录不一致")
        snapshot = archive.export_snapshot(snapshot["id"])
    finally:
        archive.close()
    output = ROOT / "outputs"
    output.mkdir(exist_ok=True)
    for suffix, function in (("json", export_json), ("csv", export_csv), ("pdf", export_pdf)):
        (output / f"{args.name}.{suffix}").write_bytes(function(snapshot))
    fields = ["run_id", "finding_id", "model_kind", "model_explanation", "old_quote", "new_quote",
              "human_change_label", "human_quote_faithfulness", "human_evidence_label", "reviewer",
              "review_note", "status"]
    buffer = io.StringIO(newline="")
    writer = csv.DictWriter(buffer, fieldnames=fields)
    writer.writeheader()
    for finding in snapshot["findings"]:
        row = {key: "" for key in fields}
        row.update(run_id=snapshot["id"], finding_id=finding["id"], model_kind=finding["kind"],
                   model_explanation=finding["explanation"], status="UNREVIEWED")
        for side in ("old", "new"):
            point = finding.get(side)
            row[side + "_quote"] = json.dumps(point["quote"], ensure_ascii=False) if point else ""
        for key, value in row.items():
            if value.lstrip().startswith(("=", "+", "-", "@")):
                row[key] = "'" + value
        writer.writerow(row)
    (output / f"{args.name}-人工复核.csv").write_bytes(buffer.getvalue().encode("utf-8-sig"))
    print(f"Exported {len(snapshot['findings'])} candidate rows; all human labels are blank.")


if __name__ == "__main__":
    main()
