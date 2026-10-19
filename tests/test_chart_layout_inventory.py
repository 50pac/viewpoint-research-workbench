from __future__ import annotations

import hashlib

import pdfplumber
import pytest
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.cidfonts import UnicodeCIDFont
from reportlab.pdfgen import canvas

from viewpoint_archive.chart_analysis import chart_titles, prepare_charts
from viewpoint_archive.chart_coverage import build_chart_coverage
from viewpoint_archive.domain import Document, DocumentMeta, Page


def document(tmp_path, *, plot=True, prose=False, pages=1, heading="市场表现"):
    pdfmetrics.registerFont(UnicodeCIDFont("STSong-Light"))
    path = tmp_path / "chart.pdf"
    drawing = canvas.Canvas(str(path), pagesize=(600, 800))
    for _ in range(pages):
        drawing.setFont("STSong-Light", 11)
        drawing.drawString(50, 650, "未来市场表现仍需观察" if prose else heading)
        if plot:
            for offset in range(7):
                drawing.line(50, 610-offset*15, 220, 610-offset*10)
            drawing.drawString(50, 495, "资料来源：公开行情")
        drawing.showPage()
    drawing.save()
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    (tmp_path / "sources").mkdir()
    (tmp_path / "sources" / f"{digest}.pdf").write_bytes(path.read_bytes())
    with pdfplumber.open(path) as pdf:
        rows = [Page(number=index+1, status="text", text=page.extract_text()) for index, page in enumerate(pdf.pages)]
    return Document(id="fixture", sha256=digest, text_sha256=hashlib.sha256("".join(p.text for p in rows).encode()).hexdigest(),
        meta=DocumentMeta(company="样本公司", institution="券商", title="研报", kind="report", published_at=None),
        pages=rows, acquired_at="2026-10-20", parser="fixture")


@pytest.mark.parametrize("heading", ["市场表现", "公司近一年市场表现", "个股表现"])
def test_unnumbered_market_plot_enters_inventory_instead_of_not_required(tmp_path, heading):
    result = prepare_charts(tmp_path, [document(tmp_path, heading=heading)])
    assert result["status"] == "prepared"
    assert len(result["charts"]) == 1
    assert result["charts"][0]["location"] == "unnumbered_label_and_graphics"
    assert heading in result["charts"][0]["title"]
    coverage = build_chart_coverage(result)["summary"]
    assert coverage["catalogued_charts"] == coverage["unreviewed_charts"] == 1
    assert not coverage["no_chart_candidates_detected"]


def test_chart_label_without_graphics_and_prose_mention_are_not_figures(tmp_path):
    assert prepare_charts(tmp_path, [document(tmp_path, plot=False)])["charts"] == []


def test_keyword_inside_prose_is_not_a_figure_heading(tmp_path):
    assert prepare_charts(tmp_path, [document(tmp_path, prose=True)])["charts"] == []


def test_budget_omissions_are_in_denominator(tmp_path):
    result = prepare_charts(tmp_path, [document(tmp_path, pages=3)])
    coverage = build_chart_coverage(result)
    assert len(result["charts"]) == 2 and len(result["omitted"]) == 1
    assert coverage["summary"]["catalogued_charts"] == 3
    assert coverage["summary"]["omitted_charts"] == 1


def test_unreadable_page_is_a_visible_inventory_gap(tmp_path):
    doc = document(tmp_path, plot=False)
    doc.pages[0] = doc.pages[0].model_copy(update={"status": "ocr_required", "text": ""})
    result = prepare_charts(tmp_path, [doc])
    assert result["status"] == "partial" and not result["charts"]
    summary = build_chart_coverage(result)["summary"]
    assert summary["unresolved_inventory_pages"] == 1
    assert not summary["no_chart_candidates_detected"]


def test_numbered_caption_variants_do_not_accept_number_in_prose():
    assert chart_titles("图表1：营业收入\n图2 营业成本") == ["图表1：营业收入", "图2 营业成本"]
    assert chart_titles("图表数量20份，2025年收入100亿") == []
