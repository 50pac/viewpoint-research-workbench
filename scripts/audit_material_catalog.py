"""Audit saved public-directory responses and downloaded reports without model calls."""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
import uuid
from collections import Counter
from dataclasses import asdict
from datetime import date, datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from viewpoint_archive.material_catalog import audit_report_pages, inspect_report_pdf  # noqa: E402


def encoded(value: object) -> bytes:
    return (json.dumps(value, ensure_ascii=False, indent=2, sort_keys=True) + "\n").encode("utf-8")


def preserve(root: Path, content: bytes, suffix: str) -> str:
    digest = hashlib.sha256(content).hexdigest()
    target = root / "objects" / f"{digest}.{suffix}"
    target.parent.mkdir(exist_ok=True)
    if target.exists():
        if target.read_bytes() != content:
            raise ValueError("不可变来源对象的内容不一致")
    else:
        target.write_bytes(content)
    return target.relative_to(root).as_posix()


def audit(root: Path) -> dict:
    root = root.resolve()
    status_bytes = (root / "reports-download-status.json").read_bytes()
    status = json.loads(status_bytes)
    report = {"schema_version": 2, "policy_version": "material-catalog-v2",
              "audited_at": datetime.now(timezone.utc).isoformat(),
              "scope": {"start": "2024-10-15", "end": "2026-10-15"},
              "download_receipt_object": preserve(root, status_bytes, "json"),
              "queries": [], "materials": [], "project_model_calls": 0,
              "global_coverage": "unknown", "financial_accuracy": "not_human_evaluated"}
    for code, company in (("600690", "海尔智家"), ("000333", "美的集团")):
        response_paths = sorted((root / "discovery").glob(f"reports-{code}-page*.json"))
        pages = [json.loads(p.read_bytes()) for p in response_paths]
        request_bytes = (root / "discovery" / f"reports-{code}-request.json").read_bytes()
        request_params = json.loads(request_bytes)["params"]
        query = audit_report_pages(pages, code=code, company=company,
                                   start=date(2024, 10, 15), end=date(2026, 10, 15),
                                   request_params=request_params)
        report["queries"].append({**query.to_dict(),
            "request_object": preserve(root, request_bytes, "json"),
            "response_objects": [preserve(root, p.read_bytes(), "json") for p in response_paths]})
        for candidate in query.candidates:
            receipt = status.get("items", {}).get(candidate.id)
            item = {**asdict(candidate), "discovery": "candidate", "publicly_available_at": None,
                    "identity_date": "needs_review", "content_quality": "not_assessed",
                    "human_confirmation": "pending", "download": "missing_receipt",
                    "pdf_integrity": "not_checked"}
            if receipt is not None:
                item["download"] = receipt.get("status", "unknown")
            if receipt and receipt.get("status") in {"downloaded", "cached"}:
                source = root / "reports-raw" / f"{candidate.id}.pdf"
                try:
                    if receipt.get("source_url") != candidate.pdf_url:
                        raise ValueError("下载来源与候选目录URL不一致")
                    original = source.read_bytes()
                    if hashlib.sha256(original).hexdigest() != receipt["sha256"]:
                        raise ValueError("原PDF与下载收据的散列不一致")
                    item["pdf_object"] = preserve(root, original, "pdf")
                    item["pdf_integrity"] = "verified"
                    inspection, document = inspect_report_pdf(source, candidate, receipt["sha256"])
                    item["text_object"] = preserve(root, encoded(document), "json")
                    item["inspection"] = inspection
                    item["inspection_status"] = "completed_observations_only"
                except (OSError, ValueError, KeyError) as exc:
                    if item["pdf_integrity"] != "verified":
                        item["pdf_integrity"] = "failed"
                    item["inspection_status"] = "failed"
                    item["inspection_error"] = {"type": type(exc).__name__, "message": str(exc)}
            report["materials"].append(item)
            print(f"{company} {candidate.id}: {item.get('inspection_status', item['download'])}", flush=True)
    report["counts"] = {
        "candidates": len(report["materials"]),
        "download_states": dict(Counter(x["download"] for x in report["materials"])),
        "pdf_integrity_states": dict(Counter(x["pdf_integrity"] for x in report["materials"])),
        "inspection_states": dict(Counter(x.get("inspection_status", "not_attempted") for x in report["materials"])),
        "cover_marker_states": dict(Counter(x.get("inspection", {}).get("cover_marker_status", "not_inspected")
                                            for x in report["materials"])),
        "human_confirmed": 0,
    }
    report["limitations"] = [
        "查询闭合仅指该来源在本次窗口的分页与记录数一致，未知全网覆盖分母。",
        "目录日期不是封面成文日或首次公开日，所有可靠公开日期仍待核。",
        "有公司/代码/机构字符标记且可提取文本不等于全文质量或金融语义已通过。",
        "已观察到该目录之外的机构研报线索，仍需其他公开或授权目录交叉补漏。",
        "不自动导入运行库、不改变现有121条观点审核表、不调用项目模型。",
        "本报告统计研报；定期财报和关键事件公告目录仍需单独闭合与原文核验。",
    ]
    return report


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=ROOT / "data/longitudinal-20261015")
    args = parser.parse_args()
    report = audit(args.root)
    root = args.root.resolve()
    run = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ") + "-" + uuid.uuid4().hex[:8]
    snapshots = root / "catalog-snapshots"
    snapshots.mkdir(exist_ok=True)
    snapshot = snapshots / f"{run}.json"
    snapshot.write_bytes(encoded(report))
    pointer = {"snapshot": snapshot.relative_to(root).as_posix(),
               "sha256": hashlib.sha256(snapshot.read_bytes()).hexdigest()}
    temporary = root / f".catalog-latest-{run}.tmp"
    temporary.write_bytes(encoded(pointer))
    temporary.replace(root / "catalog-latest.json")
    output = ROOT / "outputs/两年材料覆盖与待核清单_20261015.md"
    lines = ["# 两年材料覆盖与待核清单", "", f"审查记录：{report['audited_at']}",
             "窗口2024-10-15至2026-10-15。范围为本次已保存的公开目录响应，尚无人工金融确认。", "",
             "| 公司 | 该目录候选 | 本轮核验原PDF | 完成文本检查 | 目录分页闭合 |",
             "| --- | ---: | ---: | ---: | --- |"]
    for q in report["queries"]:
        items = [x for x in report["materials"] if x["code"] == q["code"]]
        lines.append(f"| {items[0]['company'] if items else q['code']} | {len(items)} | "
                     f"{sum(x['pdf_integrity'] == 'verified' for x in items)} | "
                     f"{sum(x.get('inspection_status') == 'completed_observations_only' for x in items)} | "
                     f"{'是，仅此来源本次查询' if q['query_closed'] else '否，见JSON问题'} |")
    inspected = [x for x in report["materials"] if x.get("inspection_status") == "completed_observations_only"]
    pending = [x for x in inspected if x["inspection"]["cover_marker_status"] == "needs_review"]
    lines.extend(["", f"已检查{sum(x['inspection']['page_count'] for x in inspected)}个物理页。"
                  f"封面公司、代码、机构字符标记齐全{len(inspected) - len(pending)}份，"
                  f"缺少至少一项标记{len(pending)}份。所有可靠公开日、内容质量和人工确认仍待核。",
                  "", "下载收据状态与本轮原件核验分开统计；缺失、散列不符或来源冲突不计入已核验原PDF。",
                  "", "## 机构覆盖", "", "| 公司 | 机构原名 | 目录候选数 |",
                  "| --- | --- | ---: |"])
    for q in report["queries"]:
        for institution, count in sorted(q["institution_counts"].items(), key=lambda p: (-p[1], p[0])):
            lines.append(f"| {q['code']} | {institution} | {count} |")
    lines.extend(["", "## 封面标记优先复核", "", "以下仅为自动提取未找到字符的清单，不等于原件身份错误。逐份查看原PDF第1物理页，记录姓名、依据与结论；"
                  f"其余{len(inspected) - len(pending)}份也未取得人工身份或日期确认。", "",
                  "| 公司 | 机构 | 目录编号 | 未观察到的标记 |",
                  "| --- | --- | --- | --- |"])
    labels = {"company": "公司名", "security_code": "证券代码", "institution": "机构名"}
    for item in pending:
        missing = "、".join(labels[k] for k, v in item["inspection"]["cover_markers"].items() if not v)
        lines.append(f"| {item['company']} | {item['institution_label']} | {item['id']} | {missing} |")
    lines.extend(["", "## 未完成项", "", *["- " + text for text in report["limitations"]], "",
                  "机构比较必须先确认同公司、同主题、同预测目标年或统计期间、口径和可用信息集。评级原词与尺度保留，不能将不同机构的同名评级直接等同。",
                  "", f"机器可复核快照：{snapshot.relative_to(ROOT).as_posix()}。每份原PDF、冻结文本、目录响应和下载收据另有SHA-256对象引用。", ""])
    output.write_text("\n".join(lines), encoding="utf-8")
    print(json.dumps({"snapshot": str(snapshot), "counts": report["counts"], "report": str(output)}, ensure_ascii=False))


if __name__ == "__main__":
    main()
