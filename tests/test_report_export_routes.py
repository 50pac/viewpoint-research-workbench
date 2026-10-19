"""Compatibility routes must share the workbench's presentation exporters."""
from copy import deepcopy

import pytest
from test_report_exports import report_fixture


@pytest.mark.parametrize("extension,renderer", [("pdf", "export_report_pdf"), ("html", "export_report_html"), ("docx", "export_report_docx")])
def test_primary_format_dispatch_uses_the_same_presentation_renderer(monkeypatch, extension, renderer):
    from viewpoint_archive import report_exports

    snapshot = report_fixture("comprehensive")
    calls = []

    def exported(value, **kwargs):
        calls.append(value)
        return b"review-presentation"

    monkeypatch.setattr(report_exports, renderer, exported)
    assert report_exports.export_report(snapshot, extension) == b"review-presentation"
    assert calls == [snapshot]


@pytest.mark.parametrize("extension", ["pdf", "html"])
def test_workflow_compatibility_entry_uses_the_primary_renderer(monkeypatch, extension):
    from viewpoint_archive import report_exports, workflow_exports

    snapshot = report_fixture("financial")
    calls = []

    def exported(value, **kwargs):
        calls.append(value)
        return b"shared-report-template"

    monkeypatch.setattr(report_exports, "export_report_" + extension, exported)
    assert getattr(workflow_exports, "export_workflow_" + extension)(snapshot) == b"shared-report-template"
    assert calls == [snapshot]


def test_financial_formula_objects_do_not_break_visual_reports():
    from viewpoint_archive.report_exports import export_report

    snapshot = report_fixture("financial")
    snapshot["financial_result"]["reports"] = [{
        "filing_id": "filing", "dimensions": {"dimensions": [{
            "name": "盈利质量", "status": "calculated", "conclusion": "现金含量比值为 1.2。",
            "formula": {"expression": "operating_cash_flow / net_profit", "inputs": {"operating_cash_flow": "120", "net_profit": "100"}},
            "limitations": ["仅对应本期"],
        }]},
    }]
    before = deepcopy(snapshot)
    for extension in ("pdf", "html", "docx"):
        assert len(export_report(snapshot, extension)) > 100
    assert snapshot == before


def test_legacy_pair_without_explicit_mode_remains_a_research_comparison():
    from viewpoint_archive.report_exports import export_report_html, report_filename

    snapshot = report_fixture()
    snapshot.pop("mode")
    snapshot.pop("company")
    snapshot.pop("single_report_result")
    snapshot.pop("research_submode")
    snapshot.update(old_document_id="d1", new_document_id="d2", findings=[])
    snapshot["sources"]["d1"].update(company="示例股份有限公司", published_at="2025-03-31")
    snapshot["sources"]["d2"] = {
        "company": "示例股份有限公司", "title": "二期经营分析", "institution": "示例证券", "published_at": "2026-03-31", "format": "pdf"}
    markup = export_report_html(snapshot).decode()
    assert "研报对比分析" in markup
    assert "示例股份有限公司" in markup
    assert "2025-03-31" in markup and "2026-03-31" in markup
    assert "研报对比分析" in report_filename(snapshot, "pdf")


def test_native_non_pdf_location_and_partial_scope_survive_a_long_appendix():
    import io

    import pdfplumber

    from viewpoint_archive.report_exports import export_report_html, export_report_pdf

    snapshot = report_fixture("financial")
    snapshot.update(status="partial", errors=["仍有扫描页未识别。"])
    snapshot["financial_result"]["conclusions"][0]["conclusion"] = "长段证据内容。" * 1400 + "段尾保留标记FINISH"
    markup = export_report_html(snapshot).decode()
    assert "工作表 利润表 · 单元格 B2:C2" in markup
    assert "段尾保留标记FINISH" in markup and "仍有扫描页未识别" in markup
    with pdfplumber.open(io.BytesIO(export_report_pdf(snapshot))) as document:
        text = "\n".join(page.extract_text() or "" for page in document.pages)
    assert "段尾保留标记FINISH" in "".join(text.split())
    assert "工作表 利润表" in text and "仍有扫描页未识别" in text


def test_financial_workflow_does_not_count_its_compatibility_bundle_twice():
    from viewpoint_archive.report_exports import report_rows
    from viewpoint_archive.report_presentation import build_report_model

    snapshot = report_fixture("financial")
    duplicate = deepcopy(snapshot["financial_result"]["conclusions"][0])
    duplicate.update(id="historical-financial-1", status="calculated", scope="年度同口径比较")
    snapshot["financial_analysis"] = {"conclusions": [duplicate]}
    rows = report_rows(snapshot)
    confirmed = [row for row in rows if row["结论分类"] == "已确认变化"]
    assert len(confirmed) == 1
    counts = {item["label"]: item["count"] for item in build_report_model(snapshot)["counts"]}
    assert counts["已确认变化"] == 1


def test_template_upgrade_invalidates_download_and_print_preview(monkeypatch):
    from streamlit.testing.v1 import AppTest
    from test_report_center import Archive, render

    from viewpoint_archive import report_center

    snapshot = report_fixture()
    archive = Archive(snapshot)
    page = AppTest.from_function(render, args=(archive, snapshot)).run()
    next(button for button in page.button if button.label == "生成下载文件").click().run()
    next(button for button in page.button if button.label == "打开打印预览").click().run()
    assert page.get("download_button") and page.get("iframe")
    old_calls = len(archive.calls)
    monkeypatch.setattr(report_center, "REPORT_TEMPLATE_VERSION", report_center.REPORT_TEMPLATE_VERSION + ".upgraded")
    page.run()
    assert not page.exception
    assert not page.get("download_button") and not page.get("iframe")
    next(button for button in page.button if button.label == "生成下载文件").click().run()
    assert page.get("download_button") and len(archive.calls) == old_calls + 1


def test_moving_long_originals_to_appendix_keeps_the_original_end_in_all_visual_formats():
    import io
    import zipfile
    from xml.etree import ElementTree as ET

    import pdfplumber

    from viewpoint_archive.report_exports import export_report

    snapshot = report_fixture()
    point = snapshot["single_report_result"]["findings"][0]["new"]
    point["statement"] = "回购计划尚未执行。"
    point["verified_quote"] = {**point["quote"], "text": "完整原文段落。" * 1000 + "引用末尾BOUND_END"}
    for extension in ("html", "pdf", "docx"):
        data = export_report(snapshot, extension)
        if extension == "html":
            text = data.decode()
        elif extension == "pdf":
            with pdfplumber.open(io.BytesIO(data)) as document:
                text = "\n".join(page.extract_text() or "" for page in document.pages)
        else:
            with zipfile.ZipFile(io.BytesIO(data)) as package:
                text = "".join(ET.fromstring(package.read("word/document.xml")).itertext())
        assert "引用末尾BOUND_END" in "".join(text.split())
        assert "回购计划尚未执行" in text


def test_reading_profile_preserves_json_evidence_and_default_remains_full():
    import json

    from viewpoint_archive.report_exports import export_report, export_report_html

    snapshot = report_fixture()
    point = snapshot["single_report_result"]["findings"][0]["new"]
    point["statement"] = "回购计划尚未执行。"
    point["verified_quote"] = {**point["quote"], "text": "完整原文段落。" * 500 + "引用末尾PROFILE_END"}
    before = deepcopy(snapshot)
    default = export_report_html(snapshot)
    assert default == export_report_html(snapshot, profile="full")
    assert "引用末尾PROFILE_END" in default.decode()
    assert json.loads(export_report(snapshot, "json", profile="reading")) == snapshot
    assert export_report(snapshot, "json", profile="full") == export_report(snapshot, "json", profile="reading")
    reading = export_report_html(snapshot, profile="reading").decode()
    assert "回购计划尚未执行" in reading
    assert "工作表 利润表" in reading
    assert "引用末尾PROFILE_END" not in reading
    assert snapshot == before
