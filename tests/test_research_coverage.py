"""Real-PDF tests for explicit review coverage and bounded native statement additions."""
from __future__ import annotations

import hashlib
from datetime import date
from decimal import Decimal

import pytest
from PIL import Image
from reportlab.lib.utils import ImageReader
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.cidfonts import UnicodeCIDFont
from reportlab.pdfgen import canvas

from viewpoint_archive._financial_values import Arithmetic, compare_values
from viewpoint_archive._research_financial import _OPERATING, supplement_page_plan
from viewpoint_archive.domain import DocumentMeta
from viewpoint_archive.pdf_reading import ReadingMaterial, prepare_material
from viewpoint_archive.research_coverage import (
    build_research_coverage,
    preview_coverage_item,
    search_native_tables,
    supplemental_financial_values,
)


def _meta():
    return DocumentMeta(company="样本股份有限公司", institution="样本公司", title="2025年第一季度报告",
                        kind="disclosure", published_at=date(2025, 4, 30))


def _grid(pdf, rows, *, top=690, shift=0):
    xs = [40 + shift, 330 + shift, 440 + shift, 560 + shift]
    for n in range(len(rows) + 1):
        pdf.line(xs[0], top - n * 18, xs[-1], top - n * 18)
    for x in xs:
        pdf.line(x, top, x, top - len(rows) * 18)
    for n, row in enumerate(rows):
        for x, text in zip(xs, row, strict=False):
            pdf.drawString(x + 2, top - n * 18 - 12, text)


def _cash(tmp_path, *, unit="单位：元 币种：人民币", prefix="", body="", shift=0,
          missing=False, remove_row=False, caption="2025年1—3月", header="2025年第一季度"):
    path = tmp_path / "cash.pdf"
    pdfmetrics.registerFont(UnicodeCIDFont("STSong-Light"))
    pdf = canvas.Canvas(str(path), pagesize=(600, 800), invariant=1)
    pdf.setFont("STSong-Light", 9)
    pdf.drawString(40, 790, "样本股份有限公司2025年第一季度报告")
    pdf.drawString(40, 760, "合并现金流量表")
    pdf.drawString(40, 740, caption)
    pdf.drawString(40, 720, unit)
    source = [["项目", header, "2024年第一季度"]]
    source += [[x, "", ""] for x in _OPERATING[:12]]
    _grid(pdf, source)
    pdf.drawString(280, 40, "1/2")
    pdf.showPage()
    pdf.setFont("STSong-Light", 9)
    pdf.drawString(40, 790, "样本股份有限公司2025年第一季度报告")
    if prefix:
        pdf.drawString(40, 765, prefix)
    target = [[x, "", ""] for x in _OPERATING[12:]]
    target[-1] = [target[-1][0], "" if missing else "120.50", "100.00"]
    if remove_row:
        target.pop(2)
    _grid(pdf, target, top=740, shift=shift)
    if body:
        pdf.drawString(40, 300, body)
    pdf.drawString(280, 40, "2/2")
    pdf.save()
    return _prepare(path, tmp_path)


def _prepare(path, tmp_path):
    sha = hashlib.sha256(path.read_bytes()).hexdigest()
    reading = tmp_path / "reading"
    material = ReadingMaterial("600690-2025Q1", path, sha, _meta())
    prepare_material(material, reading)
    return path, reading, sha


def _supplement(source):
    path, reading, sha = source
    return supplemental_financial_values(path, reading, filing_id="600690-2025Q1", expected_sha256=sha)


def test_cash_seam_has_complete_original_evidence_and_exact_arithmetic(tmp_path):
    result = _supplement(_cash(tmp_path))
    assert result.attempted_pages == (1, 2) and not result.omitted_candidate_pages
    assert not result.refusals and len(result.values) == 2
    current, prior = result.values
    assert current.amount_cny == Decimal("120.50") and prior.amount_cny == Decimal("100.00")
    outcome = compare_values(prior, current)
    assert isinstance(outcome, Arithmetic) and outcome.ratio.display_percent == "20.50"
    assert {p.physical_page for p in current.evidence} == {1, 2}
    assert {"scope", "unit", "period", "header", "continuation", "label", "value"} <= {
        p.role for p in current.evidence}
    assert result.historical_eligibility == "caller_must_verify"
    assert all(v.human_confirmation == "pending" for v in result.values)


@pytest.mark.parametrize("change", [
    {"unit": "单位：美元"}, {"unit": "单位：万元"},
    {"prefix": "单位：万元 币种：人民币"}, {"prefix": "母公司现金流量表"},
    {"prefix": "2026年1—3月"}, {"prefix": "其他无法解释的说明"},
    {"body": "本表仅限特殊业务"}, {"body": "以下为预测结果"},
    {"shift": 2}, {"remove_row": True}, {"caption": "2025年1—9月"},
    {"header": "2025年第一季度某口径"},
])
def test_ambiguous_units_period_scope_seam_and_missing_rows_never_bind(tmp_path, change):
    result = _supplement(_cash(tmp_path, **change))
    assert not result.values and result.refusals


def test_blank_amount_remains_blank_and_does_not_borrow_another_column(tmp_path):
    result = _supplement(_cash(tmp_path, missing=True))
    assert len(result.values) == 1
    assert result.values[0].interval.start.year == 2024
    assert result.values[0].raw_value == "100.00"


def test_financial_source_tamper_is_rejected(tmp_path):
    source = _cash(tmp_path)
    source[0].write_bytes(source[0].read_bytes() + b"changed")
    with pytest.raises(ValueError, match="SHA256"):
        _supplement(source)


def test_native_table_index_keeps_raw_blank_slots_and_search_is_bounded(tmp_path):
    path, reading, sha = _cash(tmp_path)
    coverage = build_research_coverage(path, reading, expected_sha256=sha)
    assert coverage.pages == 2 and len(coverage.tables) == 2
    assert coverage.tables[0].cells[1][1] == ""
    matches = search_native_tables(coverage, "经营活动产生的现金流量净额", limit=1)
    assert len(matches) == 1 and matches[0].physical_page == 2
    assert matches[0].financial_meaning == "not_inferred"
    assert preview_coverage_item(path, coverage, matches[0].id).startswith(b"\x89PNG")
    with pytest.raises(ValueError):
        search_native_tables(coverage, "", limit=1)
    with pytest.raises(ValueError):
        search_native_tables(coverage, "现金流", limit=51)


def test_image_and_vector_caption_are_review_targets_without_numeric_claims(tmp_path):
    path = tmp_path / "image.pdf"
    pdfmetrics.registerFont(UnicodeCIDFont("STSong-Light"))
    pdf = canvas.Canvas(str(path), pagesize=(600, 800), invariant=1)
    pdf.setFont("STSong-Light", 11)
    pdf.drawString(40, 760, "图1：收入及增速")
    pdf.drawImage(ImageReader(Image.new("RGB", (400, 300), "white")), 40, 200, 500, 500)
    pdf.save()
    path, reading, sha = _prepare(path, tmp_path)
    coverage = build_research_coverage(path, reading, expected_sha256=sha)
    assert {v.origin for v in coverage.visual_targets} == {"image_warning", "chart_caption"}
    assert all(v.requires_visual_review and not v.extracted_chart_values for v in coverage.visual_targets)
    target = next(v for v in coverage.visual_targets if v.origin == "chart_caption")
    assert target.nearby_title == "图1：收入及增速" and target.physical_page == 1
    assert preview_coverage_item(path, coverage, target.id).startswith(b"\x89PNG")
    path.write_bytes(path.read_bytes() + b"changed")
    with pytest.raises(ValueError, match="原PDF"):
        preview_coverage_item(path, coverage, target.id)


def test_packet_tampering_and_wrong_source_are_rejected(tmp_path):
    path, reading, sha = _cash(tmp_path)
    with pytest.raises(ValueError, match="来源"):
        build_research_coverage(path, reading, expected_sha256="0" * 64)
    packet = next(reading.glob("reading-*.gz"))
    packet.write_bytes(packet.read_bytes() + b"changed")
    with pytest.raises(ValueError, match="散列"):
        build_research_coverage(path, reading, expected_sha256=sha)


def test_budget_uses_complete_windows_and_exposes_every_omission(tmp_path):
    path, reading, _ = _cash(tmp_path)
    from viewpoint_archive.domain import Page
    from viewpoint_archive.pdf_reading import load_reading_record

    document, _ = load_reading_record(reading)
    document = document.model_copy(update={"pages": [Page(number=i, status="text", text=(
        "合并现金流量表2025年1—3月" if i % 2 else "现金流量净额")) for i in range(1, 23)]})
    selected, omitted = supplement_page_plan(document)
    assert len(selected) == 16 and len(omitted) == 6
    assert set(selected) | set(omitted) == set(range(1, 23))
    assert all((n in selected) == (n + 1 in selected) for n in range(1, 23, 2))


def _workspace_reading(tmp_path):
    from test_financial_workspace import _build_case

    from viewpoint_archive.domain import Document

    case = _build_case(tmp_path / "case")
    document = Document.model_validate_json((case.root / "financial" / case.text_object).read_bytes())
    filing = case.selection.prior.filing_id
    reading = case.root / "outputs/pdf-reading-v2" / filing
    material = ReadingMaterial(filing, case.root / "financial" / case.pdf_object,
                               document.sha256, document.meta)
    prepare_material(material, reading)
    return case, reading


def test_workspace_analysis_uses_and_publishes_separate_replayed_supplement(tmp_path):
    from viewpoint_archive.financial_workspace import Pick, Selection

    case, reading = _workspace_reading(tmp_path)
    workspace = case.open()
    filing = case.selection.prior.filing_id
    view = workspace.review(Selection(company=case.selection.company, cutoff=case.selection.cutoff,
        prior=Pick(filing_id=filing), current=Pick(filing_id=filing)))
    report = workspace.analyze(view.token, filing)
    proof = report.source_review["supplemental_proof"]
    assert proof["values"] == 6 and proof["attempted_pages"] == (1,)
    assert (case.root / proof["path"]).is_file()
    coverage = workspace.research_coverage(view.token, filing)
    assert len(coverage.tables) == 1
    assert workspace.coverage_preview(view.token, filing, coverage.tables[0].id).startswith(b"\x89PNG")
    # Warm cache still rechecks the packet hash, and revokes the analysis if it changes.
    packet = next(reading.glob("reading-*.gz"))
    packet.write_bytes(packet.read_bytes() + b"changed")
    with pytest.raises(ValueError, match="散列"):
        workspace.analyze(view.token, filing)
    with pytest.raises(ValueError):
        workspace.current(view.token)


def test_analysis_ui_exposes_complete_table_query_and_actual_page_preview(tmp_path):
    from streamlit.testing.v1 import AppTest

    case, _ = _workspace_reading(tmp_path)
    config = case.root / "workspace.json"
    test = AppTest.from_string("from pathlib import Path\n"
        "from viewpoint_archive.financial_analysis_page import analysis_page\n"
        f"analysis_page(Path({str(config)!r}))", default_timeout=60).run()
    test.button(key="analysis-start").click().run()
    assert not test.exception and not test.error
    test.button(key="analysis-coverage-load").click().run()
    filing = case.selection.prior.filing_id
    test.text_input(key=f"analysis-table-query-{filing}").set_value("营业收入").run()
    assert not test.exception and not test.error
    frames = [frame.value for frame in test.dataframe]
    # The financial coverage matrix is now separate from the original table.
    assert any("分析维度" in frame.columns for frame in frames)
    assert any("营业收入" in frame.to_string(index=False) and "分析维度" not in frame.columns
               for frame in frames)
    test.checkbox(key=f"analysis-table-preview-{filing}").check().run()
    assert not test.exception and not test.error
    assert len(test.get("image")) == 1
