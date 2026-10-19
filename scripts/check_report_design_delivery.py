"""Render six existing research results without changing their archives.

The five published workflow trials and the legacy report supplied by the user
are opened through read-only adapters. No analysis is started and no model is
called. Outputs are review copies, never replacements for archived results.
"""
from __future__ import annotations

import argparse
import hashlib
import io
import json
import sqlite3
import sys
import time
import zipfile
from collections import Counter
from pathlib import Path
from xml.etree import ElementTree as ET

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
LEGACY_PREFIX = "738d49f2"


def file_hash(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def samples():
    from viewpoint_archive.results_catalog import ReadOnlyResultArchive, load_trial_catalog

    records = load_trial_catalog(ROOT)
    if len(records) != 5:
        raise ValueError(f"应有五份已发布的试运行记录，实际为 {len(records)} 份")
    production = ROOT / "data" / "archive"
    with sqlite3.connect((production / "archive.sqlite3").as_uri() + "?mode=ro", uri=True) as db:
        ids = [row[0] for row in db.execute("SELECT id FROM runs WHERE id LIKE ?", (LEGACY_PREFIX + "%",))]
    if len(ids) != 1:
        raise ValueError("未找到唯一的旧版研报对比记录")
    adapter = ReadOnlyResultArchive(production, set(ids))
    records.append((adapter, {"id": ids[0], "scenario": "用户原报告对应的旧版研报对比", "mode": "research"}))
    return records


def pdf_text(data: bytes):
    import pdfplumber

    with pdfplumber.open(io.BytesIO(data)) as document:
        texts = [page.extract_text() or "" for page in document.pages]
        return len(texts), "\n".join(texts)


def inspect_office(data: bytes) -> str:
    with zipfile.ZipFile(io.BytesIO(data)) as package:
        assert package.testzip() is None, "Word 容器有损坏"
        for name in package.namelist():
            if name.endswith((".xml", ".rels")):
                ET.fromstring(package.read(name))
        return "\n".join(ET.fromstring(package.read("word/document.xml")).itertext())


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=ROOT / ".audit" / "report-design-delivery-20261019")
    parser.add_argument("--profile", choices=("reading", "full"), default="full")
    parser.add_argument("--run-id", action="append", default=[], help="Only inspect these explicitly selected sample task IDs")
    args = parser.parse_args()

    from viewpoint_archive import report_exports
    from viewpoint_archive.report_exports import content_digest, export_report, report_filename, report_rows
    from viewpoint_archive.report_presentation import build_report_model

    records = samples()
    if args.run_id:
        ids = set(args.run_id)
        records = [record for record in records if record[1]["id"] in ids]
        assert len(records) == len(ids), "指定任务不属于六份验收样例"
    args.output.mkdir(parents=True, exist_ok=True)
    databases = {owner.root / "archive.sqlite3" for owner, _ in records}
    protected = {path: file_hash(path) for path in databases}
    checks = []
    for owner, summary in records:
        started = time.monotonic()
        run_id = summary["id"]
        before = content_digest(owner.read(run_id))
        for document in owner.documents():
            source = owner.source_path(document)
            protected.setdefault(source, file_hash(source))
        snapshot = owner.export_snapshot(run_id)
        exported_digest = content_digest(snapshot)
        semantic_rows = report_rows(snapshot)
        presentation = build_report_model(snapshot)
        projected_rows = [row for section in presentation["sections"] for row in section["rows"]] + presentation["topics"]
        expected_counts = Counter((row["模块"], row["结论分类"]) for row in semantic_rows if row["模块"] != "范围与未完成事项")
        actual_counts = Counter((row["module"], row["category"]) for row in projected_rows)
        assert actual_counts == expected_counts, "新排版改变了原结论的模块或分类数量"
        def strip_controls(text):
            return "".join(char for char in str(text or "") if char in "\t\n\r" or ord(char) >= 32).strip()
        expected_content = Counter((row["模块"], row["结论分类"], strip_controls(row["结论与原文"])) for row in semantic_rows if row["模块"] != "范围与未完成事项")
        actual_content = Counter((row["module"], row["category"], row["conclusion"]) for row in projected_rows)
        assert actual_content == expected_content, "新排版截断或改写了既有正文结论"
        folder = args.output / run_id[:8]
        folder.mkdir(exist_ok=True)
        output = {"id": run_id, "scenario": summary["scenario"], "status": snapshot.get("status"),
                  "mode": snapshot.get("mode") or "legacy_research", "rows": len(semantic_rows),
                  "snapshot_sha256": before, "formats": {}, "profile": args.profile,
                  "module_and_category_counts": [{"module": module, "category": category, "count": count}
                                                  for (module, category), count in sorted(actual_counts.items())],
                  "all_original_conclusion_texts_preserved": True}
        for extension in ("pdf", "html", "docx"):
            data = export_report(snapshot, extension, profile=args.profile)
            filename = Path(report_filename(snapshot, extension))
            if args.profile == "reading":
                filename = filename.with_name(filename.stem + "_reading" + filename.suffix)
            destination = folder / filename
            destination.write_bytes(data)
            item = {"file": str(destination), "sha256": hashlib.sha256(data).hexdigest(), "bytes": len(data)}
            if extension == "pdf":
                assert data.startswith(b"%PDF-"), "PDF 文件头无效"
                pages, text = pdf_text(data)
                assert text.strip(), "PDF 缺少可读取正文"
                item["pages"] = pages
            elif extension == "html":
                text = data.decode("utf-8")
                assert "window.print()" in text, "网页报告缺少真实打印动作"
            else:
                text = inspect_office(data)
            assert run_id[:8] in text, "报告缺少对应任务标识"
            company = snapshot.get("company") or {}
            company_name = company.get("short_name") or company.get("name") if isinstance(company, dict) else str(company)
            if company_name:
                assert company_name in text, "报告缺少目标公司"
            if snapshot.get("status") == "partial":
                assert any(word in text for word in ("部分完成", "未完成", "阶段结果")), "部分完成记录缺少范围提示"
            assert content_digest(snapshot) == exported_digest, "报告生成改变了内存中的分析结果"
            output["formats"][extension] = item
            print(json.dumps({"id": run_id, "format": extension, "bytes": len(data), "pages": item.get("pages")}, ensure_ascii=False), flush=True)
        assert content_digest(owner.read(run_id)) == before, "归档结果被修改"
        output["source_snapshot_unchanged"] = True
        output["seconds"] = round(time.monotonic() - started, 2)
        checks.append(output)
    for path, expected in protected.items():
        assert file_hash(path) == expected, "受保护的原件或资料库有变更：" + str(path)
    receipt = {"template_version": getattr(report_exports, "REPORT_TEMPLATE_VERSION", "unversioned"),
               "profile": args.profile,
               "new_analysis_runs": 0, "new_model_calls": 0, "read_only_sources": True,
               "database_and_original_hashes_unchanged": True,
               "visual_inspection": "Generated review copies require separate page-image inspection.", "checks": checks}
    (args.output / "manifest.json").write_text(json.dumps(receipt, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({"samples": len(checks), "receipt": str(args.output / "manifest.json"),
                      "database_and_original_hashes_unchanged": True}, ensure_ascii=False), flush=True)


if __name__ == "__main__":
    main()
