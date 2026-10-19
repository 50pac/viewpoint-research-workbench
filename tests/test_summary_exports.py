from __future__ import annotations

import copy
import io
from html.parser import HTMLParser

import pdfplumber
import pytest

from viewpoint_archive.exports import export_pdf, export_summary_html, export_summary_pdf


def snapshot():
    return {"id": "summary-test", "status": "completed", "created_at": "2026-10-18", "new_document_id": "new",
        "sources": {"new": {"title": "分红规划与经营变化", "published_at": "2026-04-04"}},
        "financial_analysis": {"readout": [{"title": "现金与利润", "conclusion": "利润增长而经营现金流下降。"}]},
        "critical_topic_review": {"topics": [{"key": "buybacks", "label": "股份回购", "status": "identified_unpaired",
            "observations": {"new": [{"metric": "buyback_budget", "value": "30", "upper": "60", "unit": "CNY_100m",
                "relation": "range", "modality": "proposed", "purpose": "用于员工持股", "quote": {"page": 1}}]},
            "comparisons": []}, {"key": "dividends", "label": "分红", "status": "compared", "observations": {"new": [
                {"metric": "dividend_payout_ratio", "period": "2026", "value": "58", "unit": "%", "relation": "lower_bound", "modality": "planned_or_forecast"}]},
                "comparisons": []}], "unread_pages": {"new": [4]}},
        "fact_registry": {"facts": [{"id": "fact-a", "source_pieces": [{"exact_text": "不应复制的巨型原文"*3000}]}]},
        "findings": [{"fact_checks": [{"conclusion": "2025FY收入3023.5亿元已核对。", "unproven_components": ["原因另证"]}]}],
        "investment_research": {"investment_view": {"label": "经营判断已形成", "reason": "价格和估值假设另行计算。"},
            "operating": [{"title": "现金与利润", "conclusion": "利润增长而经营现金流下降。"}],
            "broker_forecasts": [{"conclusion": "2026年券商归母利润预测下修。"}],
            "risks": [{"text": "原材料成本压力；观察下季毛利率。"}], "missing": ["有日期的价格与估值倍数依据"]}}


def text_pdf(value):
    with pdfplumber.open(io.BytesIO(value)) as pdf:
        return len(pdf.pages), "\n".join(page.extract_text() or "" for page in pdf.pages)


@pytest.mark.parametrize("exporter", [export_summary_html, export_summary_pdf])
def test_summary_preserves_snapshot_and_does_not_copy_massive_proof(exporter):
    source = snapshot()
    original = copy.deepcopy(source)
    output = exporter(source, appendix_href="完整证据底稿.pdf")
    text = output.decode() if exporter == export_summary_html else text_pdf(output)[1]
    for term in ("30—60亿元", "用于员工持股", "不低于58%", "2025FY收入3023.5亿元已核对", "原因另证", "有日期的价格", "证据附录下载入口"):
        assert term in "".join(text.split())
    assert "不应复制的巨型原文" not in text
    assert source == original
    if exporter == export_summary_pdf:
        assert text_pdf(output)[0] <= 3


@pytest.mark.parametrize("exporter", [export_summary_html, export_summary_pdf])
def test_old_snapshot_cannot_appear_to_have_new_review(exporter):
    output = exporter({"id": "legacy", "status": "completed"})
    text = output.decode() if exporter == export_summary_html else text_pdf(output)[1]
    for term in ("未生成重要主题必检", "未生成统一事实注册", "未生成预测估值链"):
        assert term in text
    assert "不以已确认变化数推断买入或卖出" in text


def test_html_escapes_source_content_and_rejects_active_appendix_schemes():
    source = snapshot()
    source["sources"]["new"]["title"] = '<script>alert("x")</script>'
    html = export_summary_html(source, appendix_href='javascript:alert("x")').decode()
    assert "<script>" not in html
    assert "&lt;script&gt;" in html
    assert 'href="javascript:' not in html
    assert '<meta charset="utf-8">' in html


def test_summary_html_has_one_companion_link_and_all_relevant_sections():
    class Parser(HTMLParser):
        def __init__(self):
            super().__init__()
            self.links = []
        def handle_starttag(self, tag, attrs):
            if tag == "a":
                self.links.append(dict(attrs).get("href"))
    parser = Parser()
    html = export_summary_html(snapshot(), appendix_href="evidence.pdf?run=1&full=1").decode()
    parser.feed(html)
    assert parser.links == ["evidence.pdf?run=1&full=1"]
    for heading in ("关键经营变化", "重要主题检查", "事实与证据复用", "预测、估值与研究判断", "关键风险与触发条件", "缺口与下一步"):
        assert f"<h2>{heading}</h2>" in html


@pytest.mark.parametrize("href", ["https://[", "//example.invalid/evidence", "data:text/html,x", "file:///private", "foo\nbar"])
def test_invalid_appendix_link_falls_back_to_download_instructions(href):
    html = export_summary_html({}, appendix_href=href).decode()
    assert "<a href=" not in html
    assert "同一快照的完整证据底稿" in html
    assert export_summary_pdf({}, appendix_href=href).startswith(b"%PDF")


def test_pending_run_keeps_incomplete_status_in_first_read():
    html = export_summary_html({"status": "partial"}).decode()
    assert "尚未完整完成" in html


def test_full_workpaper_adds_new_layer_summary_only_when_saved():
    source = snapshot()
    # The minimal summary fixture is deliberately not a complete finding record.
    source["findings"] = []
    text = text_pdf(export_pdf(source))[1]
    assert "新机制研究摘要" in text and "30—60亿元" in text
    assert "不应复制的巨型原文" not in text
    legacy = text_pdf(export_pdf({"id": "legacy", "status": "completed"}))[1]
    assert "新机制研究摘要" not in legacy
