import io
from contextlib import nullcontext

import pdfplumber
import pytest

from viewpoint_archive.exports import export_pdf, export_summary_html, quote_location


def _snapshot(format_name, location):
    quote = {"document_id": "source", "page": 3, "text": "收入同比增长。", "start": 0,
             "end": 7, "source_sha256": "a" * 64, "text_sha256": "b" * 64}
    return {"id": "native-result", "status": "completed", "schema_version": 4,
            "analysis_spec": {"mode": "research"}, "new_document_id": "source",
            "sources": {"source": {"format": format_name, "title": "原件", "locations": {"3": location}}},
            "findings": [{"id": "f1", "kind": "uncertain", "old": None, "new": {"statement": "收入同比增长。"},
                          "quotes": [quote], "evidence": [], "number": {}, "questions": [], "verification": "quoted"}],
            "coverage": {"source": {"pages_sent": [3], "total_pages": 4, "pages_not_sent": [4],
                                    "truncated_pages": [], "complete": False}}}


@pytest.mark.parametrize("format_name,label", [("docx", "Word 第 8 段"), ("xlsx", "工作表 利润表 · 单元格 D12"),
                                               ("txt", "文本第 31 至 40 行"), ("csv", "CSV 第 4 行 · B4")])
def test_native_export_uses_actual_locator_instead_of_pdf_page(format_name, label):
    snapshot = _snapshot(format_name, {"label": label})
    with pdfplumber.open(io.BytesIO(export_pdf(snapshot))) as document:
        text = "\n".join(page.extract_text() or "" for page in document.pages)
    assert all(piece.strip() in text for piece in label.split("·"))
    assert "第 3 页" not in text
    assert "送入分析的原文位置" in text
    assert "物理页" not in text


def test_missing_native_locator_does_not_claim_pdf_physical_page():
    snapshot = _snapshot("xlsx", {})
    assert quote_location(snapshot, {"document_id": "source", "page": 3}) == "Excel 原文单元 3（详细定位未记录）"
    snapshot["sources"]["source"].pop("format")
    assert quote_location(snapshot, {"document_id": "source", "page": 3}) == "第 3 页"


def test_critical_topic_quote_does_not_shadow_finding_quote_renderer():
    snapshot = _snapshot("docx", {"label": "Word 第 8 段"})
    old_quote = {"document_id": "source", "page": 3, "text": "目标价30元", "start": 0,
                 "end": 6, "source_sha256": "a" * 64, "text_sha256": "b" * 64}
    new_quote = {**old_quote, "text": "目标价35元"}
    snapshot["critical_topic_review"] = {"topics": [{"key": "valuation", "label": "估值", "comparisons": [
        {"id": "target", "metric": "target_price", "status": "reported_change", "conclusion": "目标价提升",
         "scope": "仅对照原文", "old": {"quote": old_quote}, "new": {"quote": new_quote}}]}]}
    with pdfplumber.open(io.BytesIO(export_pdf(snapshot))) as document:
        text = "\n".join(page.extract_text() or "" for page in document.pages)
    assert "目标价提升" in text and "收入同比增长" in text and "Word 第 8 段" in text


def test_new_workflow_summary_excludes_independent_investment_chain():
    snapshot = _snapshot("pdf", {})
    output = export_summary_html(snapshot).decode()
    assert "预测、估值与研究判断" not in output
    assert "未生成预测估值链" not in output
    snapshot.pop("analysis_spec")
    assert "预测、估值与研究判断" in export_summary_html(snapshot).decode()


def test_research_topic_panel_accepts_native_source_catalog(monkeypatch):
    from viewpoint_archive import research_layers_page as page
    captions = []

    class Display:
        def expander(self, *args, **kwargs):
            return nullcontext()

        def caption(self, text):
            captions.append(text)

        def __getattr__(self, _name):
            return lambda *args, **kwargs: None

    monkeypatch.setattr(page, "st", Display())
    quote = {"document_id": "source", "page": 3, "text": "目标价30元"}
    snapshot = _snapshot("xlsx", {"label": "工作表 预测 · C3"})
    snapshot["critical_topic_review"] = {"scope": "原文对照", "topics": [{"key": "valuation", "label": "估值",
        "status": "identified_unpaired", "comparisons": [], "observations": {"old": [], "new": [
            {"quote": quote, "metric": "target_price", "value": "30", "relation": "eq", "modality": "stated"}]}}]}
    page.show_research_layers(snapshot)
    assert any("工作表 预测 · C3" in line for line in captions)
    assert not any("物理页3" in line for line in captions)
