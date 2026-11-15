"""A bulleted plot title must retain its left-hand axis and series strokes."""
import hashlib

import pdfplumber
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.cidfonts import UnicodeCIDFont
from reportlab.pdfgen import canvas

from viewpoint_archive.chart_analysis import (
    NATIVE_CANDIDATE_POLICY,
    _extra_regions,
    prepare_charts,
)
from viewpoint_archive.chart_coverage import build_chart_coverage
from viewpoint_archive.domain import Document, DocumentMeta, Page, text_digest


def bulleted_document(tmp_path, *, graphics=True, title="走势比较"):
    pdfmetrics.registerFont(UnicodeCIDFont("STSong-Light"))
    source = tmp_path / "source.pdf"
    draw = canvas.Canvas(str(source), pagesize=(612, 792))
    draw.setFont("STSong-Light", 11)
    draw.drawString(63, 555, "■")
    draw.drawString(85, 555, title)
    draw.drawString(247, 555, "报告期经营收入增长。")
    if graphics:
        draw.line(80, 450, 80, 535)
        draw.line(80, 490, 224, 490)
        draw.line(104, 430, 124, 430)
        draw.line(152, 430, 171, 430)
        for offset in (0, 10):
            curve = draw.beginPath()
            curve.moveTo(80, 480 + offset)
            curve.lineTo(120, 500 + offset)
            curve.lineTo(170, 475 + offset)
            curve.lineTo(224, 520 + offset)
            draw.drawPath(curve)
        draw.setFont("STSong-Light", 7)
        draw.drawString(65, 530, "20%")
        draw.drawString(65, 450, "-20%")
        draw.drawString(85, 440, "25/9/22")
        draw.drawString(185, 440, "26/9/17")
        draw.drawString(126, 426, "目标公司")
        draw.drawString(174, 426, "沪深300")
    draw.save()
    digest = hashlib.sha256(source.read_bytes()).hexdigest()
    (tmp_path / "sources").mkdir()
    (tmp_path / "sources" / f"{digest}.pdf").write_bytes(source.read_bytes())
    with pdfplumber.open(source) as pdf:
        pages = [Page(number=1, text=pdf.pages[0].extract_text(), status="text")]
    return Document(id="fixture", sha256=digest, text_sha256=text_digest(pages), pages=pages,
        meta=DocumentMeta(company="目标公司", institution="券商", title="报告", kind="report", published_at=None),
        acquired_at="2026-10-22", parser="fixture"), source


def test_bulleted_comparison_plot_is_a_pending_candidate_not_a_verified_endpoint(tmp_path):
    document, source = bulleted_document(tmp_path)
    with pdfplumber.open(source) as pdf:
        # Explicitly preserve the prior inventory rule for old frozen results.
        assert _extra_regions(pdf.pages[0], document.pages[0].text, []) == []
        regions = _extra_regions(pdf.pages[0], document.pages[0].text, [],
            candidate_policy=NATIVE_CANDIDATE_POLICY)
    assert len(regions) == 1 and regions[0]["bbox"][0] < 80
    assert regions[0]["bbox"][2] < 247  # Do not merge the body-text column.
    review = prepare_charts(tmp_path, [document])
    assert review["inventory_candidate_policy"] == NATIVE_CANDIDATE_POLICY
    assert len(review["charts"]) == 1 and review["observations"] == []
    summary = build_chart_coverage(review)["summary"]
    assert summary["catalogued_charts"] == summary["unreviewed_charts"] == 1
    assert summary["certified_read_points"] == summary["charts_latest_endpoint_supported"] == 0
    assert not summary["no_chart_candidates_detected"]


def test_bullet_title_without_data_graphics_is_not_a_plot(tmp_path):
    document, _ = bulleted_document(tmp_path, graphics=False)
    assert prepare_charts(tmp_path, [document])["charts"] == []


def test_comparison_keyword_in_a_prose_title_does_not_create_plot(tmp_path):
    document, _ = bulleted_document(tmp_path, title="未来走势比较仍需观察")
    assert prepare_charts(tmp_path, [document])["charts"] == []
