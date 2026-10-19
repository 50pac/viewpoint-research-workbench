import csv
import io
import json
import zipfile
from copy import deepcopy
from xml.etree import ElementTree as ET

import pytest

from viewpoint_archive.report_exports import (
    content_digest,
    export_report,
    export_report_html,
    metadata_lines,
    report_filename,
    report_rows,
)


def report_fixture(mode="research"):
    quote = {"document_id": "d1", "page": 1, "text": "公司收入增长10%，拟回购30亿元。"}
    single = {"findings": [{"id": "f1", "category": "possible_judgment", "new": {
        "topic": "收入与回购", "statement": quote["text"], "quote": quote,
        "claim": {"period": "2025FY"}}}], "important_topics": {"buybacks": [
            {"quote": quote, "period": "2026", "relation": "point", "modality": "proposed", "scope": "拟定计划并非实际执行"}]}}
    financial = {"reports": [], "conclusions": [{"title": "营业收入", "category": "confirmed_change", "conclusion": "收入同比增长10%。",
        "current_period": "2025FY", "scope": "年度同口径比较", "source_pieces": [quote]}]}
    value = {"id": "test-task-123", "company": {"name": "示例股份有限公司", "short_name": "示例股份"},
        "status": "completed", "mode": mode, "research_submode": "single", "result_version": 1,
        "analysis_spec": {"cutoff": "2026-10-18"},
        "sources": {"d1": {"title": "年度经营分析", "company": "示例股份有限公司", "published_at": "2026-03-31",
            "format": "xlsx", "sha256": "abc123", "locations": {"1": {"label": "工作表 利润表 · 单元格 B2:C2"}}, "gaps": ["C3公式缺缓存值"]}},
        "errors": [], "limitations": [],
        "chart_review": {"observations": [{"chart_id": "c1", "title": "营业收入变化", "source": quote,
            "readable": True, "period": "2025FY", "points": [{"value": "100", "period": "2025FY"}]}]}}
    if mode in {"research", "comprehensive"}:
        value["single_report_result"] = single
    if mode in {"financial", "comprehensive"}:
        value["financial_result"] = financial
    if mode == "comprehensive":
        value["cross_validation"] = {"rows": [{"status": "insufficient", "finding_id": "f1", "conclusion": "收入数值一致，回购执行尚无证据。",
            "business_meaning": "计划不能当作已经完成。", "remaining": ["回购执行"], "citations": [quote]}]}
    return value


@pytest.mark.parametrize("mode", ["financial", "research", "comprehensive"])
@pytest.mark.parametrize("extension", ["pdf", "docx", "xlsx", "csv", "html", "json"])
def test_all_modes_and_formats_are_nonempty_and_valid(mode, extension):
    snapshot = report_fixture(mode)
    before = deepcopy(snapshot)
    data = export_report(snapshot, extension)
    assert len(data) > 100
    assert snapshot == before
    if extension in {"docx", "xlsx"}:
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            assert archive.testzip() is None
            for name in archive.namelist():
                ET.fromstring(archive.read(name))
            expected = "word/document.xml" if extension == "docx" else "xl/worksheets/sheet2.xml"
            assert "工作表 利润表" in archive.read(expected).decode()
    elif extension == "pdf":
        assert data.startswith(b"%PDF")
        import pdfplumber
        with pdfplumber.open(io.BytesIO(data)) as document:
            text = "\n".join(page.extract_text() or "" for page in document.pages)
            assert "示例股份" in text
            assert "工作表 利润表" in text
            assert "图表核验覆盖" in text
    elif extension == "json":
        assert json.loads(data) == snapshot
    elif extension == "csv":
        rows = list(csv.DictReader(io.StringIO(data.decode("utf-8-sig"))))
        assert rows and any("工作表 利润表" in row["证据定位"] for row in rows)


def test_exports_keep_partial_status_topics_coverage_and_escape_source_html():
    snapshot = report_fixture("comprehensive")
    snapshot["status"] = "partial"
    snapshot["errors"] = ["图表读取超时，剩余范围未完成。"]
    snapshot["single_report_result"]["findings"][0]["new"]["statement"] = '<script>alert("bad")</script>& <收入>'
    markup = export_report_html(snapshot).decode()
    assert "部分完成" in markup and "尚未完整完成" in markup
    assert "图表读取超时" in markup
    assert "&lt;script&gt;" in markup and '<script>alert' not in markup
    assert "window.print()" in markup
    assert "重要主题与限定词" in markup and "拟定计划并非实际执行" in markup
    assert "图表核验覆盖" in markup and "不代表所有系列" in markup


def test_csv_does_not_evaluate_untrusted_spreadsheet_formulas():
    snapshot = report_fixture("financial")
    snapshot["financial_result"]["conclusions"][0]["title"] = '=HYPERLINK("https://example.invalid")'
    rows = list(csv.DictReader(io.StringIO(export_report(snapshot, "csv").decode("utf-8-sig"))))
    assert rows[0]["主题"].startswith("'=HYPERLINK")
    with zipfile.ZipFile(io.BytesIO(export_report(snapshot, "xlsx"))) as archive:
        xml = archive.read("xl/worksheets/sheet2.xml").decode()
        assert '<f>' not in xml and 't="inlineStr"' in xml


def test_cache_identity_changes_when_result_or_version_changes():
    snapshot = report_fixture()
    old = content_digest(snapshot)
    snapshot["result_version"] = 2
    assert old != content_digest(snapshot)
    old = content_digest(snapshot)
    snapshot["errors"] = ["new"]
    assert old != content_digest(snapshot)
    assert "示例股份" in report_filename(snapshot, "docx")


def test_financial_native_grid_inherits_source_and_preserves_physical_page_and_formula():
    snapshot = report_fixture("financial")
    snapshot["sources"]["d1"]["format"] = "pdf"
    snapshot["sources"]["d1"]["locations"] = {}
    row = snapshot["financial_result"]["conclusions"][0]
    row.pop("source_pieces")
    row["document_id"] = "d1"
    row["values"] = [{"interval": {"start": "2025-01-01", "end": "2025-12-31"},
        "evidence": [{"physical_page": 122, "role": "value", "exact_text": "100.00", "bbox": [10, 20, 30, 40]}]}]
    row["calculations"] = [{"formula": "current - prior"}]
    exported = report_rows(snapshot)[0]
    assert "第 122 页" in exported["证据定位"] and "原格值 100.00" in exported["证据定位"]
    assert "10.00,20.00,30.00,40.00" in exported["证据定位"]
    assert "本期 - 上期" in exported["适用范围与缺口"]


def test_report_identifies_historical_time_cutoff_parent_and_revision():
    snapshot = report_fixture()
    snapshot.update(created_at="2026-10-18T04:15:02+00:00", parent="prior-task", revision_reason="修正同比口径")
    lines = "\n".join(metadata_lines(snapshot))
    assert "2026-10-18 12:15:02（北京时间）" in lines
    assert "历史截止日：2026-10-18" in lines
    assert "父任务：prior-task" in lines and "修正同比口径" in lines
    assert "可能判断／待核" in lines


def test_legacy_pair_retains_classification_and_both_originals():
    snapshot = report_fixture()
    del snapshot["single_report_result"]
    snapshot["research_submode"] = "comparison"
    snapshot["old_document_id"] = "d1"
    snapshot["findings"] = [{"id": "old-finding", "kind": "uncertain", "old": {"statement": "旧研报收入判断", "quote": {"document_id": "d1", "page": 1}},
        "new": {"statement": "新研报收入判断", "quote": {"document_id": "d1", "page": 1}}, "explanation": "缺少同口径数据。"}]
    rows = report_rows(snapshot)
    assert any("旧研报收入判断" in row["结论与原文"] and "新研报收入判断" in row["结论与原文"] for row in rows)
    assert any(row["结论分类"] == "可能变化／待核" for row in rows)
    assert "研报对比分析" in export_report_html(snapshot).decode()
