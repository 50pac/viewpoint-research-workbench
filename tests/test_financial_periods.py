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

from viewpoint_archive._financial_pdf import capture_pdf
from viewpoint_archive._financial_periods import (
    PeriodObservation,
    PeriodPagePlan,
    derive_period_projection,
    select_period_pages,
)
from viewpoint_archive.domain import Document, DocumentMeta, Page, text_digest
from viewpoint_archive.financial_facts import extract_financial_facts


def _document(texts):
    pages = [Page(number=i, text=text, status="text") for i, text in enumerate(texts, 1)]
    return Document(id="period-test", sha256="a" * 64, text_sha256=text_digest(pages),
                    meta=DocumentMeta(company="测试", institution="测试", title="测试", kind="disclosure",
                                      published_at=None), pages=pages, acquired_at="fixture", parser="fixture")


def _sample(tmp_path, definitions=(), *, annual=False, caption=None, headers=None, units=None,
            title="合并及公司利润表", values=("100", "90", "(20)", "-")):
    stream = io.BytesIO()
    pdfmetrics.registerFont(UnicodeCIDFont("STSong-Light"))
    pdf = canvas.Canvas(stream, pagesize=(680, 500), invariant=1)
    pdf.setFont("STSong-Light", 10)
    pdf.drawString(220, 478, title)
    if caption:
        pdf.drawString(230, 460, caption)
    for i, unit in enumerate(units or ("金额单位为人民币千元",)):
        pdf.drawString(40, 440 - i * 14, unit)
    suffix = "年度" if annual else "年半年度"
    headers = headers or (f"2025{suffix}", f"2024{suffix}", f"2025{suffix}", f"2024{suffix}")
    rows = [("项目", *headers), ("", "合并", "合并", "公司", "公司"), ("营业收入", *values)]
    xs, ys = (40, 240, 340, 440, 540, 640), (400, 355, 325, 290)
    for x in xs:
        pdf.line(x, ys[-1], x, ys[0])
    for y in ys:
        pdf.line(xs[0], y, xs[-1], y)
    pdf.setFont("STSong-Light", 9)
    for row_no, row in enumerate(rows):
        for col, text in enumerate(row):
            for offset, line in enumerate(text.split("\n")):
                pdf.drawString(xs[col] + 3, ys[row_no] - 13 - offset * 12, line)
    pdf.showPage()
    for lines in definitions:
        pdf.setFont("STSong-Light", 11)
        for i, line in enumerate(lines):
            pdf.drawString(40, 450 - i * 25, line)
        pdf.showPage()
    pdf.save()
    path = tmp_path / "periods.pdf"
    path.write_bytes(stream.getvalue())
    pages = tuple(range(1, len(definitions) + 2))
    evidence = capture_pdf(path, expected_sha256=hashlib.sha256(path.read_bytes()).hexdigest(), pages=pages)
    plan = PeriodPagePlan(attempted=pages, discovered=pages, omitted=(),
                          definition_candidates=pages[1:], omitted_definitions=())
    return evidence, plan, derive_period_projection(evidence, plan)


def _numeric(rows):
    return [r for r in rows if r.base.value_state == "numeric"]


def test_current_definition_binds_both_scopes_and_never_changes_comparative_year(tmp_path):
    evidence, plan, rows = _sample(tmp_path, (("报告期 指 2025年1月1日至2025年6月30日",),))
    bound = [r for r in rows if r.meaning.state == "mechanically_bound"]
    assert {(r.base.meaning.scope.value, r.base.original_decimal) for r in bound} == {
        ("consolidated", Decimal("100")), ("company", Decimal("-20"))}
    assert all(r.meaning.interval.end == date(2025, 6, 30) for r in bound)
    prior = next(r for r in rows if r.base.original_decimal == 90)
    assert prior.meaning.state == "unresolved" and prior.meaning.interval is None
    assert next(r for r in rows if r.base.value_state == "dash").meaning.state == "unresolved"
    assert rows == derive_period_projection(evidence, plan)
    assert all(PeriodObservation.model_validate_json(r.model_dump_json()) == r for r in rows)


def test_annual_comparison_uses_own_year_and_recurring_clause(tmp_path):
    _, _, rows = _sample(tmp_path, (("2、会计期间", "本公司会计年度自公历1月1日起至12月31日止。"),),
                         annual=True, caption="2025年1—12月")
    prior = next(r for r in rows if r.base.original_decimal == 90)
    assert prior.meaning.state == "mechanically_bound"
    assert prior.meaning.interval.start == date(2024, 1, 1)
    assert {p.rule for p in prior.meaning.agreeing_proofs} == {"issuer-recurring-annual-calendar-v3"}
    _, _, without_policy = _sample(tmp_path, annual=True, caption="2025年1—12月")
    assert next(r for r in without_policy if r.base.original_decimal == 90).meaning.interval is None


@pytest.mark.parametrize("bad", [
    "报告期 指 2025年1月1日至2025年6月30日（预测）",
    "报告期 指 示例2025年1月1日至2025年6月30日",
    "报告期 指 2025年1月1日至2025年6月30日或2025年5月31日",
    "报告期 指 另见说明",
])
def test_unparsed_competing_definition_blocks_valid_one(tmp_path, bad):
    _, _, rows = _sample(tmp_path, (("报告期 指 2025年1月1日至2025年6月30日",), (bad,)))
    assert all(r.meaning.state == "unresolved" for r in rows)
    assert "period_definition_unparsed" in _numeric(rows)[0].meaning.period_reasons


def test_same_year_different_endpoint_cannot_be_rejected_as_another_kind(tmp_path):
    _, _, rows = _sample(tmp_path, (("报告期 指 2025年1月1日至2025年6月30日",),
                                   ("报告期 指 2025年1月1日至2025年5月31日",)))
    assert all(r.meaning.state == "unresolved" for r in rows)
    assert "period_kind_conflict" in _numeric(rows)[0].meaning.period_reasons


def test_annual_template_cannot_override_half_year_caption(tmp_path):
    _, _, rows = _sample(tmp_path, (("2、会计期间", "本公司会计年度自公历1月1日起至12月31日止。"),),
                         annual=True, caption="2025年1—6月")
    current = next(r for r in rows if r.base.original_decimal == 100)
    assert current.meaning.state == "unresolved"
    assert "period_kind_conflict" in current.meaning.period_reasons


@pytest.mark.parametrize("restriction", ["自 2025 年起适用", "本节仅适用于子公司"])
def test_recurring_policy_with_spaced_or_entity_restrictions_is_unresolved(tmp_path, restriction):
    _, _, rows = _sample(tmp_path, ((restriction, "2、会计期间",
                                    "本公司会计年度自公历1月1日起至12月31日止。"),), annual=True)
    assert all(r.meaning.state == "unresolved" for r in rows)
    assert "period_definition_unparsed" in _numeric(rows)[0].meaning.period_reasons


@pytest.mark.parametrize("gap", [0, 4, 10])
@pytest.mark.parametrize("restriction", ["本附注仅适用于子公司甲", "本附注自 2025 年起适用"])
def test_annual_policy_inherits_page_ancestor_restriction_independent_of_distance(tmp_path, gap, restriction):
    lines = (restriction, *("这是本附注的一般说明。" for _ in range(gap)), "2、会计期间",
             "本公司会计年度自公历1月1日起至12月31日止。")
    evidence, _, rows = _sample(tmp_path, (lines,), annual=True)
    prior = next(row for row in rows if row.base.original_decimal == 90)
    assert prior.meaning.state == "unresolved"
    restricted = next(r.id for p in evidence.pages for r in p.regions
                      if r.kind == "line" and r.exact_text == restriction)
    assert restricted in prior.meaning.inspection.definition_regions


def test_compiler_and_unit_caption_preserves_explicit_column_period(tmp_path):
    _, _, rows = _sample(tmp_path, headers=("2025年1-6月",) * 4,
                         caption="编制单位：测试股份有限公司2025年1—6月单位：人民币千元")
    assert all(row.meaning.state == "mechanically_bound" for row in _numeric(rows))


def test_report_term_inherits_ancestor_entity_restriction(tmp_path):
    lines = ("本附注仅适用于子公司甲", *("这是本附注的一般说明。" for _ in range(6)),
             "释义", "报告期 指 2025年1月1日至2025年6月30日")
    _, _, rows = _sample(tmp_path, (lines,))
    assert all(row.meaning.state == "unresolved" for row in rows)


def test_nested_numbered_scope_section_cannot_end_annual_applicability_check(tmp_path):
    lines = ("2、会计期间", "本公司会计年度自公历1月1日起至12月31日止。",
             "（1）适用范围", "本附注仅适用于子公司甲")
    _, _, rows = _sample(tmp_path, (lines,), annual=True)
    assert all(row.meaning.state == "unresolved" for row in rows)


def test_complete_term_does_not_hide_next_incomplete_definition_block(tmp_path):
    evidence, _, _ = _sample(tmp_path, (("报告期 指 2025年1月1日至2025年12月31日", "2、会计期间"),
                                       ("本公司的会计期间为2025年1月1日至2025年9月30日",)),
                            annual=True, units=("单位：人民币千元",))
    document = _document([" ".join(r.exact_text for r in page.regions if r.kind == "line")
                          for page in evidence.pages])
    plan = select_period_pages(document)
    assert 3 in plan.definition_candidates and 3 in plan.attempted
    rows = derive_period_projection(evidence, plan)
    assert all(row.meaning.state == "unresolved" for row in rows)


def test_ordinary_subsidiary_glossary_entry_is_not_an_applicability_restriction(tmp_path):
    _, _, rows = _sample(tmp_path, (("子公司甲 指 集团位于中国的子公司",
                                    "报告期 指 2025年1月1日至2025年6月30日"),))
    assert sum(row.meaning.state == "mechanically_bound" for row in rows) == 2


@pytest.mark.parametrize("suffix", ["（预测）", "更正说明"])
def test_compiler_caption_unknown_tail_still_refuses(tmp_path, suffix):
    _, _, rows = _sample(tmp_path, headers=("2025年1-6月",) * 4,
                         caption="编制单位：测试有限公司2025年1—6月单位：千元" + suffix)
    assert all(row.meaning.state == "unresolved" for row in rows)
    assert all("period_caption_unparsed" in row.meaning.period_reasons for row in _numeric(rows))


def test_missing_definition_and_ocr_remain_explicit_refusals(tmp_path):
    evidence, plan, _ = _sample(tmp_path, (("报告期 指 2025年1月1日至2025年6月30日",),))
    missing = PeriodPagePlan(attempted=(1,), discovered=(1, 2), omitted=(2,),
                             definition_candidates=(2,), omitted_definitions=(2,))
    rows = derive_period_projection(evidence.model_copy(update={"pages": evidence.pages[:1]}), missing)
    assert "period_context_not_captured" in _numeric(rows)[0].meaning.period_reasons
    page = evidence.pages[1].model_copy(update={"state": "needs_ocr", "regions": (), "tables": ()})
    rows = derive_period_projection(evidence.model_copy(update={"pages": (evidence.pages[0], page)}), plan)
    assert "period_context_not_captured" in _numeric(rows)[0].meaning.period_reasons


@pytest.mark.parametrize("units,headers,title,values", [
    (("单位：人民币千元", "单位：人民币万元"), None, "合并及公司利润表", ("100", "90", "20", "-")),
    (None, ("2025年半年度\n增长率",) * 4, "合并及公司利润表", ("100", "90", "20", "-")),
    (None, None, "预计合并利润表", ("100", "90", "20", "-")),
    (None, None, "合并及公司利润表", ("不适用", "90", "bad", "-")),
])
def test_period_never_removes_nonperiod_financial_refusals(tmp_path, units, headers, title, values):
    _, _, rows = _sample(tmp_path, (("报告期 指 2025年1月1日至2025年6月30日",),),
                         units=units, headers=headers, title=title, values=values)
    assert rows and all(r.meaning.state == "unresolved" for r in rows)
    for row in rows:
        original = set(getattr(row.base.meaning, "reasons", ())) - {"period_endpoints_unresolved"}
        assert original <= set(row.meaning.retained_base_reasons)


def test_current_definition_cannot_discharge_conflicting_header_years(tmp_path):
    _, _, rows = _sample(tmp_path, (("报告期 指 2025年1月1日至2025年6月30日",),),
                         headers=("2025年半年度\n2024年半年度",) * 4)
    assert all(r.meaning.state == "unresolved" for r in rows)


@pytest.mark.parametrize("suffix", ["预测", "示例", "某项目"])
def test_annual_calendar_does_not_authorize_unknown_column_label_tail(tmp_path, suffix):
    _, _, rows = _sample(tmp_path, (("2、会计期间", "本公司会计年度自公历1月1日起至12月31日止。"),),
                         headers=(f"2025年度{suffix}",) * 4)
    assert all(r.meaning.state == "unresolved" for r in rows)
    assert "period_header_unparsed" in _numeric(rows)[0].meaning.period_reasons


def test_caption_with_unknown_suffix_cannot_be_silently_ignored(tmp_path):
    _, _, rows = _sample(tmp_path, (("2、会计期间", "本公司会计年度自公历1月1日起至12月31日止。"),),
                         annual=True, caption="2025年1—6月（预测）")
    assert all(r.meaning.state == "unresolved" for r in rows)
    assert "period_caption_unparsed" in _numeric(rows)[0].meaning.period_reasons


def test_nonperiod_dates_do_not_define_report_period(tmp_path):
    _, _, rows = _sample(tmp_path, (("资产负债表日为2025年6月30日",),))
    assert all(r.meaning.state == "unresolved" for r in rows)


def test_planner_keeps_formal_definitions_not_prose_mentions_and_handles_flat_text():
    document = _document(["目录 利润表 现金流量表", "释义 公司 指 测试 报告期 指 2025年1月1日至2025年6月30日",
                          "会计期间内公司增长迅速，不同会计期间相关数据如下", "2、会计期间",
                          "本公司会计年度自公历1月1日起至12月31日止。", "合并利润表 单位：元",
                          "营业收入 2025年半年度"])
    plan = select_period_pages(document)
    assert plan.definition_candidates == (2, 4, 5)
    assert {2, 4, 5, 6, 7} <= set(plan.attempted)
    assert 3 not in plan.discovered


def test_definition_budget_never_uses_a_second_capture_or_hides_omission():
    document = _document(["报告期 指 2025年1月1日至2025年6月30日"] * 18
                          + ["合并利润表 单位：元", "营业收入"])
    plan = select_period_pages(document)
    assert len(plan.attempted) == 16 and {19, 20} <= set(plan.attempted)
    assert len(plan.definition_candidates) == 18 and len(plan.omitted_definitions) == 4
    with pytest.raises(ValidationError):
        PeriodPagePlan.model_validate({**plan.model_dump(), "omitted_definitions": ()})


@pytest.mark.parametrize("filing,amount,year,definition_page", [
    ("600690-2025FY", "302346783918.30", 2025, 136),
    ("000333-2025H1", "251123714", 2025, 5),
    ("000333-2026H1", "260042490", 2026, 5),
])
def test_original_filing_from_normal_collection_entry(filing, amount, year, definition_page):
    root = Path(__file__).resolve().parents[1] / "data/longitudinal-20261015/financial"
    if not (root / "raw" / f"{filing}.pdf").is_file():
        pytest.skip("Local immutable source not installed")
    result = extract_financial_facts(root, rules="v3", filing_ids=(filing,)).filings[0]
    assert result.failure is None
    assert definition_page in result.coverage.plan.definition_candidates
    assert definition_page in result.coverage.plan.attempted
    assert len(result.evidence.pages) <= 16
    row = next(r for r in result.observations if r.base.metric_candidate == "revenue"
               and r.base.original_decimal == Decimal(amount) and r.meaning.state == "mechanically_bound")
    assert row.meaning.interval.start == date(year, 1, 1)
    assert row.meaning.interval.end == (date(year, 12, 31) if filing.endswith("FY") else date(year, 6, 30))
    assert row.base.meaning.scope.value == "consolidated"


@pytest.mark.parametrize("filing", ["000333-2024Q3", "000333-2025Q1", "000333-2025Q3"])
def test_original_compiler_caption_does_not_downgrade_frozen_bound_rows(filing):
    root = Path(__file__).resolve().parents[1] / "data/longitudinal-20261015/financial"
    if not (root / "raw" / f"{filing}.pdf").is_file():
        pytest.skip("Local immutable source not installed")
    result = extract_financial_facts(root, rules="v3", filing_ids=(filing,)).filings[0]
    assert result.failure is None
    bound_base = [row for row in result.observations if row.base.meaning.state == "mechanically_bound"]
    assert bound_base
    assert all("period_caption_unparsed" not in getattr(row.meaning, "period_reasons", ())
               for row in bound_base)
