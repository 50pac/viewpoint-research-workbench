"""Read every physical page into an independent v2 packet, without model calls."""

from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from viewpoint_archive.pdf_reading import financial_materials, prepare_material  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path, default=ROOT / "financial-workspace.json")
    parser.add_argument("--filing", action="append")
    parser.add_argument("--force", action="store_true")
    args = parser.parse_args()
    materials = financial_materials(args.config)
    if args.filing:
        unknown = set(args.filing) - {m.id for m in materials}
        if unknown:
            parser.error(f"未知财报：{sorted(unknown)}")
        materials = tuple(m for m in materials if m.id in args.filing)
    output = args.config.resolve().parent / "outputs/pdf-reading-v2"
    results = []
    for material in materials:
        started = time.perf_counter()
        try:
            _, receipt = prepare_material(material, output / material.id, force=args.force,
                progress=lambda p: print(f"{material.id}: preserved physical page {p}", flush=True)
                if p == 1 or p % 50 == 0 else None)
            row = {"filing_id": material.id, "status": "preserved", **receipt.model_dump(mode="json")}
        except Exception as exc:
            row = {"filing_id": material.id, "status": "failed", "error": f"{type(exc).__name__}: {exc}"}
        row["elapsed_seconds"] = round(time.perf_counter() - started, 3)
        results.append(row)
        output.mkdir(parents=True, exist_ok=True)
        (output / "batch-review.json").write_text(json.dumps({"project_model_calls": 0,
            "scope": "all physical pages; text-layer conservation is not human financial accuracy",
            "materials": results}, ensure_ascii=False, indent=2), encoding="utf-8")
        print(json.dumps({"filing_id": material.id, "status": row["status"],
                          "pages": row.get("pages"), "seconds": row["elapsed_seconds"]}, ensure_ascii=False),
              flush=True)
    return 1 if any(r["status"] == "failed" for r in results) else 0


if __name__ == "__main__":
    raise SystemExit(main())
