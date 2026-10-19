"""Native income rows, strict context and independent source-proven ratio guards."""
import hashlib
import json
from decimal import Decimal
from pathlib import Path

import pytest
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.cidfonts import UnicodeCIDFont
from reportlab.pdfgen import canvas

from viewpoint_archive._financial_pdf import PdfEvidence, capture_pdf
from viewpoint_archive.financial_extended import (
    _PROFIT_PREFIX,
    ExtendedFinancialValue,
    analyze_extended_values,
    derive_extended,
)

AMOUNTS = {"营业收入": ("200", "100"), "营业成本": ("140", "60"),
    "销售费用": ("20", "12"), "管理费用": ("8", "5"), "研发费用": ("10", "6"),
    "财务费用": ("-2", "1"), "净利润": ("18", "10"),
    "利润总额": ("24", "12"), "所得税费用": ("6", "2")}


def _grid(pdf, rows, top=680, shift=0):
    xs = [40 + shift, 310 + shift, 430 + shift, 560 + shift]
    for i in range(len(rows) + 1):
        pdf.line(xs[0], top - i * 14, xs[-1], top - i * 14)
    for x in xs:
        pdf.line(x, top, x, top - len(rows) * 14)
    for i, row in enumerate(rows):
        for x, text in zip(xs[:-1], row, strict=True):
            pdf.drawString(x + 2, top - i * 14 - 10, text)


def evidence(tmp_path, *, title="合并利润表", unit="单位：元 币种：人民币", caption="2025年1—12月",
             header="2025年度", prior_header="2024年度", extra_context="", blank_finance=False, duplicate_cost=False,
             split=False, seam="", shift=0, remove_prefix_row=False, current_revenue=None):
    path = tmp_path / "profit.pdf"
    pdfmetrics.registerFont(UnicodeCIDFont("STSong-Light"))
    pdf = canvas.Canvas(str(path), pagesize=(600, 800), invariant=1)
    pdf.setFont("STSong-Light", 8)
    pdf.drawString(40, 790, "样本股份有限公司2025年年度报告")
    pdf.drawString(40, 760, title)
    pdf.drawString(40, 740, caption)
    pdf.drawString(40, 720, unit)
    if extra_context:
        pdf.drawString(40, 700, extra_context)
    labels = list(_PROFIT_PREFIX) if split else list(AMOUNTS)
    rows = [[label, *AMOUNTS.get(label, ("", ""))] for label in labels]
    if current_revenue is not None:
        next(row for row in rows if row[0] == "营业收入")[1] = current_revenue
    if blank_finance:
        next(row for row in rows if row[0] == "财务费用")[2] = ""
    if duplicate_cost:
        rows.append(["营业成本", "150", "60"])
    if split:
        first, last = rows[:23], rows[23:]
        if remove_prefix_row:
            first.pop(3)
        _grid(pdf, [["项目", header, prior_header], *first])
        pdf.drawString(280, 30, "1/2")
        pdf.showPage()
        pdf.setFont("STSong-Light", 8)
        pdf.drawString(40, 790, "样本股份有限公司2025年年度报告")
        if seam:
            pdf.drawString(40, 770, seam)
        _grid(pdf, last, top=740, shift=shift)
        pdf.drawString(280, 30, "2/2")
    else:
        _grid(pdf, [["项目", header, prior_header], *rows])
    pdf.save()
    sha = hashlib.sha256(path.read_bytes()).hexdigest()
    return capture_pdf(path, expected_sha256=sha, pages=(1, 2) if split else (1,))


def by_metric(result):
    return {r.metric: r for r in result.ratios}


def test_native_values_keep_original_row_unit_period_and_recomputable_ratio(tmp_path):
    result = derive_extended(evidence(tmp_path), "600690-2025FY")
    assert len(result.values) == 18 and not result.refusals
    assert result.project_model_calls == 0
    ratios = by_metric(result)
    assert all(r.status == "calculated" for r in ratios.values())
    gross = ratios["gross_margin"]
    assert (gross.prior_percent, gross.current_percent, gross.change_pp) == (40, 30, -10)
    assert "(200 - 140) / 200" in gross.substituted_formulas["current"]
    assert gross.source_pieces and gross.prior_values and gross.current_values
    for value in result.values:
        assert value.row.value_id in {p.id for p in value.evidence if p.role == "value"}
        assert {"value", "label", "header", "period", "scope", "unit"} <= {p.role for p in value.evidence}
        assert value.human_confirmation == "pending"
        ExtendedFinancialValue.model_validate_json(value.model_dump_json())
    assert ratios["period_expense_ratio"].current_percent == 18
    assert ratios["period_expense_ratio"].prior_percent == 24
    assert "财务费用" in ratios["period_expense_ratio"].formula
    assert "不据此单独归因净利润变化" in ratios["finance_expense_ratio"].conclusion
    assert "少数股东" in ratios["consolidated_net_margin"].conclusion


@pytest.mark.parametrize("change", [
    {"title": "母公司利润表"}, {"unit": "单位：元 币种：美元"},
    {"unit": "单位：万元"}, {"caption": "2025年1—9月"},
    {"header": "2025年度其他口径"}, {"extra_context": "以下预测数据"},
    {"extra_context": "仅适用于特殊范围"}, {"extra_context": "另一个未解释的口径说明"},
])
def test_ambiguous_native_context_never_becomes_amount_or_ratio(tmp_path, change):
    result = derive_extended(evidence(tmp_path, **change), "600690-2025FY")
    assert not result.values
    assert all(r.status != "calculated" for r in result.ratios)


def test_conflicting_cost_candidate_blocks_gross_margin_only(tmp_path):
    result = derive_extended(evidence(tmp_path, duplicate_cost=True), "600690-2025FY")
    ratios = by_metric(result)
    assert ratios["gross_margin"].status == "not_comparable"
    assert ratios["gross_margin"].prior_percent is None
    assert all(r.status == "calculated" for key, r in ratios.items() if key != "gross_margin")
    assert len([v for v in result.values if v.metric == "cost_of_sales"]) == 4


def test_blank_finance_is_not_zero_and_blocks_only_dependent_ratios(tmp_path):
    result = derive_extended(evidence(tmp_path, blank_finance=True), "600690-2025FY")
    ratios = by_metric(result)
    assert result.refusals and any("零值" in r.reason for r in result.refusals)
    assert ratios["finance_expense_ratio"].status == ratios["period_expense_ratio"].status == "needs_evidence"
    assert ratios["gross_margin"].status == ratios["consolidated_net_margin"].status == "calculated"


def test_source_units_scale_exactly_and_negative_finance_expense_is_signed(tmp_path):
    result = derive_extended(evidence(tmp_path, unit="单位：万元 币种：人民币"), "600690-2025FY")
    value = next(v for v in result.values if v.metric == "finance_expense" and v.interval.start.year == 2025)
    assert value.original_decimal == -2 and value.amount_cny == -20000
    ratio = by_metric(result)["finance_expense_ratio"]
    assert ratio.current_percent == -1 and ratio.change_pp == -2


def test_adjustment_mismatch_and_nonpositive_revenue_never_produce_ratios(tmp_path):
    source = derive_extended(evidence(tmp_path), "600690-2025FY")
    for mode in ("adjustment", "zero", "negative"):
        values = []
        for value in source.values:
            if value.metric == "revenue" and value.interval.start.year == 2025:
                updates = ({"adjustment": "adjusted"} if mode == "adjustment" else
                           {"amount_cny": Decimal(0) if mode == "zero" else Decimal(-1)})
                value = value.model_copy(update=updates)
            values.append(value)
        ratios = analyze_extended_values(values, "600690-2025FY")
        assert all(r.status == "not_comparable" and r.change_pp is None for r in ratios)


@pytest.mark.parametrize("amount", ["0", "-100"])
def test_genuine_source_bound_nonpositive_revenue_has_no_income_ratios(tmp_path, amount):
    result = derive_extended(evidence(tmp_path, current_revenue=amount), "600690-2025FY")
    assert len(result.values) == 18
    assert all(r.status == "not_comparable" and r.change_pp is None for r in result.ratios)
    assert all("营业收入为零或负数" in r.conclusion for r in result.ratios)


def test_copying_a_changed_amount_cannot_bypass_original_cell_proof(tmp_path):
    result = derive_extended(evidence(tmp_path), "600690-2025FY")
    changed = [v.model_copy(update={"raw_value": "150", "original_decimal": Decimal(150), "amount_cny": Decimal(150)})
               if v.metric == "cost_of_sales" and v.interval.start.year == 2025 else v for v in result.values]
    ratios = {r.metric: r for r in analyze_extended_values(changed, "600690-2025FY")}
    assert ratios["gross_margin"].status == "not_comparable"
    assert all(r.status == "calculated" for key, r in ratios.items() if key != "gross_margin")


@pytest.mark.parametrize("period,caption,current,prior", [
    ("H1", "2025年1—6月", "2025年半年度", "2024年半年度"),
    ("Q1", "2025年1—3月", "2025年第一季度", "2024年第一季度"),
    ("Q3", "2025年1—9月", "2025年前三季度（1-9月）", "2024年前三季度（1-9月）"),
])
def test_explicit_matching_interim_periods_are_bound_without_treating_as_full_year(tmp_path, period, caption, current, prior):
    result = derive_extended(evidence(tmp_path, caption=caption, header=current, prior_header=prior), "600690-2025" + period)
    assert len(result.values) == 18 and all(r.status == "calculated" for r in result.ratios)
    assert all(v.interval.end.month == {"H1": 6, "Q1": 3, "Q3": 9}[period] for v in result.values)


def test_complete_ordered_income_prefix_proves_adjacent_page_inheritance(tmp_path):
    result = derive_extended(evidence(tmp_path, split=True), "600690-2025FY")
    assert len(result.values) == 18 and not result.refusals
    net = next(v for v in result.values if v.metric == "consolidated_net_profit")
    assert net.row.table_id != net.statement_id
    assert {p.physical_page for p in net.evidence} == {1, 2}
    assert "continuation" in {p.role for p in net.evidence}
    assert by_metric(result)["consolidated_net_margin"].status == "calculated"


@pytest.mark.parametrize("change", [{"seam": "母公司利润表"}, {"seam": "单位：万元"},
    {"seam": "2026年1—12月"}, {"seam": "这里另有一个口径"},
    {"shift": 2}, {"remove_prefix_row": True}])
def test_unproved_continuation_blocks_net_only_and_preserves_direct_expense_rows(tmp_path, change):
    result = derive_extended(evidence(tmp_path, split=True, **change), "600690-2025FY")
    ratios = by_metric(result)
    assert result.refusals and ratios["consolidated_net_margin"].status == "needs_evidence"
    assert ratios["gross_margin"].status == ratios["period_expense_ratio"].status == "calculated"


def test_captured_region_tamper_fails_before_derivation(tmp_path):
    source = evidence(tmp_path)
    page = source.pages[0]
    changed = page.regions[0].model_copy(update={"exact_text": "伪造"})
    bad = source.model_copy(update={"pages": (page.model_copy(update={"regions": (changed, *page.regions[1:])}),)})
    with pytest.raises(ValueError, match="编号"):
        derive_extended(bad, "600690-2025FY")


def test_actual_haier_fy_native_table_and_continuation_if_audit_fixture_present():
    path = Path(__file__).resolve().parents[1] / ".audit/research-v5-20261017/supplement-600690-2025FY.json"
    if not path.is_file():
        pytest.skip("local audited Haier FY capture is absent")
    payload = json.loads(path.read_text(encoding="utf-8"))
    result = derive_extended(PdfEvidence.model_validate(payload["evidence"]), payload["filing_id"])
    assert len(result.values) == 18 and not result.refusals
    ratios = by_metric(result)
    assert all(r.status == "calculated" for r in result.ratios)
    assert f"{ratios['gross_margin'].current_percent:.2f}" == "26.66"
    assert f"{ratios['period_expense_ratio'].change_pp:.2f}" == "-1.02"
    assert f"{ratios['consolidated_net_margin'].change_pp:.2f}" == "-0.17"
    assert {p.physical_page for p in ratios["consolidated_net_margin"].source_pieces} == {122, 123}
