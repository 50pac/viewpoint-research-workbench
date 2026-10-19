"""Freeze and inspect the isolated 16-slot financial corpus, without model calls."""

from __future__ import annotations

import argparse
import hashlib
import json
import sqlite3
import sys
import uuid
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from viewpoint_archive.corpus import parse_pdf  # noqa: E402
from viewpoint_archive.domain import Document, DocumentMeta, text_digest  # noqa: E402
from viewpoint_archive.filing_catalog import PERIOD_LABELS, filing_observations  # noqa: E402


def encoded(value: object) -> bytes:
    return (json.dumps(value, ensure_ascii=False, indent=2, sort_keys=True) + "\n").encode("utf-8")


def preserve(root: Path, content: bytes, suffix: str) -> str:
    digest = hashlib.sha256(content).hexdigest()
    path = root / "objects" / f"{digest}.{suffix}"
    path.parent.mkdir(exist_ok=True)
    if path.exists() and path.read_bytes() != content:
        raise ValueError("不可变对象内容不符")
    if not path.exists():
        path.write_bytes(content)
    return path.relative_to(root).as_posix()


def existing_text(receipt: dict, digest: str) -> tuple[Document | None, str | None]:
    identifier = receipt.get("origin_document_id")
    if not identifier:
        return None, None
    for name in ("pairing-review-round2b-haier", "pairing-review-round2b-midea"):
        path = ROOT / "data" / name / "archive.sqlite3"
        if not path.exists():
            continue
        with sqlite3.connect(path.as_uri() + "?mode=ro", uri=True) as db:
            row = db.execute("SELECT value FROM documents WHERE id=?", (identifier,)).fetchone()
        if row:
            document = Document.model_validate_json(row[0])
            if document.sha256 != digest or text_digest(document.pages) != document.text_sha256:
                raise ValueError("原有冻结文本与当前原件散列不符")
            return document, path.relative_to(ROOT).as_posix()
    return None, None


def audit(root: Path) -> dict:
    manifest_bytes = (root / "manifest.json").read_bytes()
    receipt_bytes = (root / "download-status.json").read_bytes()
    manifest, receipts = json.loads(manifest_bytes), json.loads(receipt_bytes)
    expected = {(code, period) for code in ("600690", "000333") for period in PERIOD_LABELS}
    observed = [(item["symbol"], item["period"]) for item in manifest["items"]]
    if len(observed) != len(expected) or set(observed) != expected:
        raise ValueError("财报清单未覆盖每家公司八个节点，或存在重复与范围外记录")
    companies = {"600690": "海尔智家", "000333": "美的集团"}
    if any(item["id"] != f"{item['symbol']}-{item['period']}"
           or item["company"] != companies[item["symbol"]]
           or item["report_label"] != PERIOD_LABELS[item["period"]] for item in manifest["items"]):
        raise ValueError("财报清单的稳定编号、公司或报告标签不符")
    report = {"schema_version": 1, "audited_at": datetime.now(timezone.utc).isoformat(),
              "manifest_object": preserve(root, manifest_bytes, "json"),
              "receipt_object": preserve(root, receipt_bytes, "json"),
              "project_model_calls": 0, "financial_accuracy": "not_human_evaluated",
              "scope": manifest["scope"], "materials": []}
    for item in manifest["items"]:
        result = {**item, "pdf_integrity": "not_checked", "inspection_status": "not_attempted",
                  "historical_eligibility": "needs_date_review", "human_confirmation": "pending"}
        receipt = receipts["items"].get(item["id"], {})
        result["download_receipt_state"] = receipt.get("status", "missing")
        try:
            if receipt.get("status") not in {"downloaded", "cached", "copied_existing"}:
                raise ValueError("没有成功下载或既有原件复用收据")
            if receipt.get("source_url") != item["url"]:
                raise ValueError("来源URL与收据不符")
            original = (root / "raw" / f"{item['id']}.pdf").read_bytes()
            digest = hashlib.sha256(original).hexdigest()
            if digest != receipt["sha256"] or not original.startswith(b"%PDF-"):
                raise ValueError("原PDF散列或文件头不符")
            result["pdf_object"] = preserve(root, original, "pdf")
            result["pdf_integrity"] = "verified"
            document, origin = existing_text(receipt, digest)
            if document is None:
                document = parse_pdf(root / "raw" / f"{item['id']}.pdf", DocumentMeta(
                    company=item["company"], institution=item["institution"], title=item["title"],
                    kind="disclosure", published_at=None, source_url=item["url"],
                    date_note="来源归档日另存，可靠公开日及历史可用性待核。"))
            result["text_origin"] = origin or "parsed_current_original"
            result["text_object"] = preserve(root, encoded(document.model_dump(mode="json")), "json")
            result["inspection"] = filing_observations(
                document, code=item["symbol"], company=item["company"], period=item["period"])
            result["inspection_status"] = "completed_observations_only"
        except (OSError, ValueError, KeyError, sqlite3.Error) as exc:
            result["inspection_status"] = "failed"
            result["error"] = {"type": type(exc).__name__, "message": str(exc)}
        report["materials"].append(result)
        print(f"{item['id']}: {result['inspection_status']}", flush=True)
    report["counts"] = {"expected_slots": len(expected),
                        "pdf_integrity": dict(Counter(x["pdf_integrity"] for x in report["materials"])),
                        "inspection": dict(Counter(x["inspection_status"] for x in report["materials"])),
                        "physical_pages": sum(x.get("inspection", {}).get("page_count", 0)
                                              for x in report["materials"]), "human_confirmed": 0}
    report["limitations"] = ["16个基础期间节点不等于全部公告、更正版本或两年观点分析已经完成。",
                             "来源归档日不是最早公开时刻；公司官网无可核日期的材料继续待核。",
                             "沿用旧冻结文本时保留其原元数据；本集合历史可用性仍单列待核，不自动导入旧运行。",
                             "章节及关键词位置仅供复核定位，财务数字、表格行列、单位及口径尚未结构化核准。",
                             "没有穷尽核查更正、取消、重述与替换版本，不宣称已取得全部最新有效版本。"]
    return report


def deliver(root: Path, report: dict, snapshot: Path) -> None:
    output = ROOT / "outputs/两年财报原文与期间清单_20261015.md"
    lines = ["# 两年财报原文与期间清单", "", f"审查时间：{report['audited_at']}", "",
             "基础范围为海尔、美的各8个期间。原件核验、文本提取、人工财务确认分别统计。", "",
             "| 公司 | 报告期 | 来源归档日 | 原件散列 | 物理页数 | 身份字符检查 |",
             "| --- | --- | --- | --- | ---: | --- |"]
    for item in report["materials"]:
        check = item.get("inspection", {})
        integrity = "散列一致" if item["pdf_integrity"] == "verified" else "未通过核验"
        identity = "字符已观察，仍待复核" if check.get("identity_status") == "markers_observed" else "待复核"
        lines.append(f"| {item['company']} | {item['report_label']} | {item['source_archive_date'] or '待核'} | "
                     f"{integrity} | {check.get('page_count', '')} | {identity} |")
    lines.extend(["", f"合计：{report['counts']['physical_pages']}个物理页；人工确认0份。", "",
                  "## 证据定位候选", "", "以下为关键词命中的物理页，不是已确认的表格值或语义支持。", "",
                  "| 公司及期间 | 主要指标候选页 | 合并利润表候选页 | 合并现金流量表候选页 |",
                  "| --- | --- | --- | --- |"])
    for item in report["materials"]:
        index = item.get("inspection", {}).get("section_candidates", {})
        cells = ["、".join(str(h["physical_page"]) for h in index.get(k, [])) or "未命中，待核"
                 for k in ("主要财务指标", "利润表", "现金流量表")]
        lines.append(f"| {item['company']} {item['period']} | " + " | ".join(cells) + " |")
    lines.extend(["", "## 待完成", "", *["- " + text for text in report["limitations"]], "",
                  f"冻结快照：{snapshot.relative_to(ROOT).as_posix()}。原PDF、全文文本及来源收据均有散列对象。", ""])
    output.write_text("\n".join(lines), encoding="utf-8")
    bundle = ROOT / "outputs/两年财报原材料_20261015.zip"
    with ZipFile(bundle, "w", compression=ZIP_DEFLATED) as archive:
        archive.write(output, output.name)
        archive.writestr("来源与状态.json", encoded(report))
        archive.writestr("00先读我.txt", (
            "两年基础财报原材料包\n\n"
            "海尔智家、美的集团各8份原文，按公司文件夹和报告期编号排列。报告期不等于披露日期。\n"
            "先看期间清单，再查看对应PDF；来源、散列和待核状态见来源与状态.json。\n"
            "JSON中的pdf_object及text_object指向开发资料库，包内PDF请按公司、period及report_label定位。\n"
            "本包保留原PDF，不包含模型结论或已确认财务数值。文本可提取和封面字符匹配不代表金融正确。\n"
            f"{sum(not item['source_archive_date'] for item in report['materials'])}份来源归档日期待核，"
            "更正及替换版本未穷尽；所有人工确认仍未完成。\n"
            "复核重点包括合并与母公司、单季与累计、元/千元/万元、比较期调整和原文物理页。\n"
            "该包扩充基础材料，不替换原121条人工审核版本。\n").encode("utf-8"))
        for item in report["materials"]:
            if item["pdf_integrity"] == "verified":
                archive.write(root / item["pdf_object"], f"{item['company']}/{item['period']}_{item['report_label']}.pdf")
    print(json.dumps({"counts": report["counts"], "report": str(output), "bundle": str(bundle)}, ensure_ascii=False))


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=ROOT / "data/longitudinal-20261015/financial")
    root = parser.parse_args().root.resolve()
    report = audit(root)
    snapshots = root / "snapshots"
    snapshots.mkdir(exist_ok=True)
    snapshot = snapshots / f"{datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')}-{uuid.uuid4().hex[:8]}.json"
    snapshot.write_bytes(encoded(report))
    pointer = {"snapshot": snapshot.relative_to(root).as_posix(),
               "sha256": hashlib.sha256(snapshot.read_bytes()).hexdigest()}
    temporary = root / f".latest-{uuid.uuid4().hex}.tmp"
    temporary.write_bytes(encoded(pointer))
    temporary.replace(root / "latest.json")
    deliver(root, report, snapshot)


if __name__ == "__main__":
    main()
