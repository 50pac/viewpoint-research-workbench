from __future__ import annotations

import hashlib
import io
from datetime import date
from decimal import Decimal
from pathlib import Path

import pytest
from pydantic import ValidationError
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.cidfonts import UnicodeCIDFont
from reportlab.pdfgen import canvas

from viewpoint_archive._financial_context import (
    ContextObservation,
    _numeric,
    derive_context,
    select_context_pages,
)
from viewpoint_archive._financial_pdf import Region, capture_pdf
from viewpoint_archive.domain import Document, DocumentMeta, Page, text_digest


def _statement(tmp_path, *, title="合并及公司利润表", units=("金额单位为人民币千元",),
               periods=None, scopes=("合并", "合并", "公司", "公司"), label_unit="", partial_measure=False):
    stream = io.BytesIO()
    pdfmetrics.registerFont(UnicodeCIDFont("STSong-Light"))
    pdf = canvas.Canvas(stream, pagesize=(680, 500), invariant=1)
    pdf.setFont("STSong-Light", 10)
    pdf.drawString(220, 475, title)
    for index, unit in enumerate(units):
        pdf.drawString(40, 450 - index * 13, unit)
    periods = periods or ("2026年1-3月", "2025年1-3月", "2026年1-3月", "2025年1-3月")
    rows = [
        ("项目", *periods), ("", *scopes),
        ("一、营业总收入" + label_unit, "131,580,870", "128,428,421", "227,380", "240,751"),
        ("其中：营业收入" + label_unit, "131,098,601", "127,838,538", "227,380", "240,751"),
        ("归属于母公司股东的净利润" + label_unit, "12,674,556", "12,422,233", "(503,753)", "-"),
    ]
    xs = (40, 260, 355, 450, 545, 640)
    ys = (410, 370, 345, 315, 285, 255)
    for x in xs:
        pdf.line(x, ys[-1], x, ys[0])
    for y in ys:
        pdf.line(xs[0], y, xs[-1], y)
    pdf.setFont("STSong-Light", 9)
    if partial_measure:
        pdf.line(40, 440, 640, 440)
        for x in (40, 310, 400, 640):
            pdf.line(x, 410, x, 440)
        pdf.drawString(320, 420, "增长率")
    for index, row in enumerate(rows):
        for col, value in enumerate(row):
            for line_no, line in enumerate(value.split("\n")):
                pdf.drawString(xs[col] + 3, ys[index] - 13 - line_no * 12, line)
    pdf.showPage()
    pdf.save()
    data = stream.getvalue()
    path = tmp_path / "statement.pdf"
    path.write_bytes(data)
    evidence = capture_pdf(path, expected_sha256=hashlib.sha256(data).hexdigest(), pages=(1,))
    return evidence, derive_context(evidence)


def test_real_generated_statement_binds_columns_and_retains_missing(tmp_path):
    evidence, observations = _statement(tmp_path)
    assert len(observations) == 12
    assert sum(o.meaning.state == "mechanically_bound" for o in observations) == 11
    current = [o for o in observations if o.metric_candidate == "revenue"
               and o.meaning.period.start == date(2026, 1, 1)]
    assert {(o.meaning.scope.value, o.original_decimal) for o in current} == {
        ("consolidated", Decimal("131098601")), ("company", Decimal("227380")),
    }
    negative = next(o for o in observations if o.original_decimal == Decimal("-503753"))
    assert negative.amount_cny == Decimal("-503753000")
    assert negative.meaning.scope.value == "company"
    assert negative.meaning.period.end == date(2026, 3, 31)
    missing = next(o for o in observations if o.value_state == "dash")
    assert missing.original_decimal is None and missing.amount_cny is None
    assert missing.meaning.state == "unresolved"
    assert all(o.meaning.presentation.adjustment == "not_stated" for o in observations)
    assert derive_context(evidence) == observations


@pytest.mark.parametrize("raw,expected", [
    ("(503,753)", Decimal("-503753")), ("（0.125）", Decimal("-0.125")),
    ("-123.45", Decimal("-123.45")), ("0", Decimal("0")),
])
def test_explicit_signed_number_grammar(raw, expected):
    assert _numeric(raw) == ("numeric", expected)


@pytest.mark.parametrize("raw,state", [
    ("(-503,753)", "invalid"), ("(503,753", "invalid"), ("1,23", "invalid"),
    ("NaN", "invalid"), ("1e5", "invalid"), ("", "blank"), ("不适用", "not_applicable"), ("-", "dash"),
])
def test_missing_and_invalid_numbers_cannot_be_zero(raw, state):
    assert _numeric(raw) == (state, None)


@pytest.mark.parametrize("title", ["预计合并利润表", "合并利润表调整说明", "有关合并利润表的说明"])
def test_forecast_and_explanation_titles_cannot_supply_actual_statement_context(tmp_path, title):
    _, observations = _statement(tmp_path, title=title)
    assert observations
    assert all(o.meaning.state == "unresolved" for o in observations)
    assert all(o.meaning.period is None and o.meaning.scope is None for o in observations)


def test_explicit_months_use_actual_calendar_and_bare_annual_labels_do_not(tmp_path):
    _, leap = _statement(tmp_path, periods=("2024年2-2月",) * 4)
    assert all(o.meaning.period.end == date(2024, 2, 29) for o in leap)
    _, annual = _statement(tmp_path, periods=("2025年度", "2024年度", "2025年半年度", "2024年半年度"))
    assert all(o.meaning.state == "unresolved" and o.meaning.period is None for o in annual)


def test_mixed_title_requires_per_column_scope_and_single_title_cannot_contradict_column(tmp_path):
    _, missing_scope = _statement(tmp_path, scopes=("", "", "", ""))
    assert all(o.meaning.scope is None and o.meaning.state == "unresolved" for o in missing_scope)
    _, conflicting = _statement(tmp_path, title="合并利润表")
    company_values = [o for o in conflicting if o.original_decimal in (Decimal("227380"), Decimal("-503753"))]
    assert all(o.meaning.state == "unresolved" and o.meaning.scope is None for o in company_values)


@pytest.mark.parametrize("scale,shift", [("元", 0), ("千元", 3), ("万元", 4), ("亿元", 8)])
def test_reporting_unit_scales_are_exact(tmp_path, scale, shift):
    _, observations = _statement(tmp_path, units=(f"金额单位为人民币{scale}",))
    revenue = next(o for o in observations if o.original_decimal == Decimal("131098601"))
    assert revenue.amount_cny == Decimal("131098601") * (10 ** shift)


def test_competing_table_defaults_are_not_erased_by_row_exception(tmp_path):
    _, observations = _statement(tmp_path, units=("除特别注明外，金额单位为人民币千元", "单位：人民币万元"),
                                 label_unit="（元）")
    assert observations
    assert all(o.amount_cny is None and "unit_conflict" in o.meaning.reasons for o in observations)


@pytest.mark.parametrize("marker,expected", [
    ("未重列", "unadjusted"), ("重述前", "unadjusted"), ("经重列", "restated"), ("重述后", "restated"),
])
def test_restated_marker_does_not_misread_negative_or_before_wording(tmp_path, marker, expected):
    _, observations = _statement(tmp_path, periods=(f"2026年1-3月\n{marker}",) * 4)
    assert all(o.meaning.presentation.adjustment == expected for o in observations)


def test_conflicting_adjustment_markers_refuse_binding(tmp_path):
    _, observations = _statement(tmp_path, periods=("2026年1-3月\n调整前及调整后",) * 4)
    assert all(o.meaning.state == "unresolved" and "adjustment_conflict" in o.meaning.reasons for o in observations)


def test_partially_overlapping_measure_parent_cannot_leave_amount_column_eligible(tmp_path):
    _, observations = _statement(tmp_path, partial_measure=True)
    affected = [o for o in observations if o.original_decimal in (Decimal("131098601"), Decimal("127838538"))]
    assert len(affected) == 2
    assert all(o.amount_cny is None and o.meaning.state == "unresolved" for o in affected)
    assert all("ambiguous_header" in o.meaning.reasons for o in affected)


def test_numeric_type_boundary_rejects_nonfinite_and_inconsistent_bound_values(tmp_path):
    _, observations = _statement(tmp_path)
    original = observations[0].model_dump()
    for changes in ({"original_decimal": Decimal("NaN")}, {"original_decimal": None},
                    {"amount_cny": None}, {"value_state": "blank"}, {"amount_cny": Decimal("1")}):
        with pytest.raises(ValidationError):
            ContextObservation.model_validate({**original, **changes})


def _document(texts):
    pages = [Page(number=i, text=text, status="text") for i, text in enumerate(texts, 1)]
    return Document(id="test", sha256="a" * 64, text_sha256=text_digest(pages),
                    meta=DocumentMeta(company="测试", institution="测试", title="测试", kind="disclosure",
                                      published_at=None), pages=pages, acquired_at="fixture", parser="fixture")


def test_page_plan_keeps_title_and_following_rows_without_requiring_net_profit_on_title_page():
    texts = ["目录 主要会计数据 利润表 现金流量表"] * 18
    texts += ["主要会计数据和财务指标 单位：元 币种：人民币", "营业收入 归属\n于 现金\n流量 本报告期"]
    texts += ["合并利润表 2025年1-9月 单位：元 币种：人民币 营业总收入", "归属于母公司股东的净利润"]
    texts += ["合并现金流量表 2025年1-9月 单位：人民币元", "经营活动产生的现金流量净额"]
    plan = select_context_pages(_document(texts))
    assert {19, 20, 21, 22, 23, 24} <= set(plan.attempted)
    assert len(plan.attempted) <= 16
    assert plan.omitted and set(plan.omitted).isdisjoint(plan.attempted)
    assert set(plan.discovered) == set(plan.attempted) | set(plan.omitted)


def test_statement_title_at_page_end_does_not_require_unit_on_same_page():
    document = _document([
        "经营情况讨论", "合并利润表 2024年1—9月 编制单位：测试股份有限公司",
        "单位：元 币种：人民币 项目 营业总收入 归属于母公司股东的净利润",
    ])
    plan = select_context_pages(document)
    assert plan.attempted == (2, 3)


@pytest.fixture(scope="module")
def real_haier():
    path = Path(__file__).resolve().parents[1] / "data/longitudinal-20261015/financial/raw/600690-2025Q3.pdf"
    if not path.is_file():
        pytest.skip("Local immutable Haier filing is unavailable")
    return capture_pdf(path, expected_sha256=hashlib.sha256(path.read_bytes()).hexdigest(), pages=(1, 2, 14, 15, 16))


def test_original_summary_unit_bridge_does_not_borrow_statement_scope_or_period(real_haier):
    regions = {r.id: r for p in real_haier.pages for r in p.regions}
    observations = derive_context(real_haier)
    summary = [o for o in observations if regions[o.value_evidence].physical_page == 2]
    assert summary and any(o.amount_cny is not None for o in summary)
    assert all(o.meaning.state == "unresolved" and o.meaning.scope is None and o.meaning.period is None for o in summary)
    unit = next(o.meaning.unit for o in summary if o.amount_cny is not None)
    assert unit.rule == "open_summary_to_first_table_v2"
    assert unit.physical_pages == (1, 2) and unit.declaring_page_suffix and unit.target_page_prefix
    continuation = [o for o in observations if regions[o.value_evidence].physical_page == 15]
    assert continuation and all(o.meaning.state == "unresolved" for o in continuation)


def test_original_midea_statement_and_summary_headers_exclude_body_percentages():
    path = Path(__file__).resolve().parents[1] / "data/longitudinal-20261015/financial/raw/000333-2026Q1.pdf"
    if not path.is_file():
        pytest.skip("Local immutable Midea filing is unavailable")
    evidence = capture_pdf(path, expected_sha256=hashlib.sha256(path.read_bytes()).hexdigest(), pages=(2, 8, 10))
    regions = {r.id: r for p in evidence.pages for r in p.regions}
    observations = derive_context(evidence)
    statement = [o for o in observations if regions[o.value_evidence].physical_page in {8, 10}]
    assert len(statement) == 16 and all(o.meaning.state == "mechanically_bound" for o in statement)
    negative = next(o for o in statement if o.original_decimal == Decimal("-503753"))
    assert negative.amount_cny == Decimal("-503753000") and negative.meaning.scope.value == "company"
    for observation in observations:
        for identifier in observation.header_path:
            assert _numeric(regions[identifier].exact_text.strip().rstrip("%％"))[0] != "numeric"


@pytest.mark.parametrize("change", ["missing_page", "trailing_prose", "new_heading"])
def test_cross_page_unit_requires_complete_uninterrupted_section(real_haier, change):
    evidence = real_haier
    if change == "missing_page":
        evidence = evidence.model_copy(update={"pages": evidence.pages[1:]})
    else:
        page_index, y, text = (0, 610.0, "本段另有其他说明") if change == "trailing_prose" else (1, 70.0, "二、其他业务")
        page = evidence.pages[page_index]
        region = Region(id="inserted-negative-case", physical_page=page.physical_page, bbox=(40, y, 200, y + 10),
                        table_id=None, kind="line", exact_text=text)
        page = page.model_copy(update={"regions": tuple(sorted((*page.regions, region), key=lambda r: r.bbox[1]))})
        pages = list(evidence.pages)
        pages[page_index] = page
        evidence = evidence.model_copy(update={"pages": tuple(pages)})
    by_id = {r.id: r for p in evidence.pages for r in p.regions}
    summary = [o for o in derive_context(evidence) if by_id[o.value_evidence].physical_page == 2]
    assert summary and all(o.amount_cny is None for o in summary)
