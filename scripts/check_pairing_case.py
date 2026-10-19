"""Check declared source-review targets, without treating them as human gold labels."""

import argparse
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def inspect(case: str, snapshot: dict) -> dict:
    targets = json.loads((ROOT / "data/pairing_checks.json").read_text(encoding="utf-8"))[case]
    paired = [f for f in snapshot["findings"] if f.get("old") and f.get("new")]
    checks = []

    def record(name, matches):
        checks.append({"target": name, "covered": bool(matches), "finding_ids": [f["id"] for f in matches]})

    for metric in targets["required_paired_metrics"]:
        record(f"{metric}跨期事实配对", [f for f in paired if f["kind"] == "fact_update"
               and all(f[s]["claim"]["metric"] == metric for s in ("old", "new"))])
    for year in targets["forecast_years"]:
        record(f"{year}年归母利润预测同年配对", [f for f in paired
               if all(f[s]["claim"]["kind"] == "forecast" and f[s]["claim"]["period"] == year
                      and f[s]["claim"]["metric"] in {"归母利润", "归母净利润"} for s in ("old", "new"))])
    record("独立评级配对", [f for f in paired if f["kind"] == "maintained"
           and all(f[s]["claim"]["kind"] == "rating" and targets["rating"] in f[s]["statement"]
                   for s in ("old", "new"))])
    if targets.get("domestic_business_pair"):
        record("独立国内经营判断配对", [f for f in paired if all(
            f[s]["claim"]["kind"] == "business_judgment"
            and f[s]["claim"]["subject"] in {"国内", "中国区", "国内市场", "中国市场"}
            for s in ("old", "new"))])
    if targets.get("equity_incentive_reason_in_both_reports"):
        record("两期股权激励理由均保留", [f for f in paired if all(
            "股权激励" in f[s]["rationale"] or "股权激励" in f[s]["statement"]
            for s in ("old", "new"))])
    return {"run_id": snapshot["id"], "case": case, "checks": checks,
            "all_targets_covered": all(c["covered"] for c in checks),
            "note": "仅检查AI原文初审指出的开发目标是否出现，不能证明语义正确或替代人工准确率评测。"}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--case", required=True, choices=["haier", "midea"])
    parser.add_argument("--snapshot", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    result = inspect(args.case, json.loads(args.snapshot.read_text(encoding="utf-8")))
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(result, ensure_ascii=False))


if __name__ == "__main__":
    main()
