"""Calendar half-years need full-source date/currency/policy proof, never annualization."""

import copy
from datetime import date
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import patch

import pdfplumber
import pytest
from reportlab.pdfgen import canvas
from test_financial_dimensions_quarter import context_boundary_pdf, quarter_pdf

from viewpoint_archive._financial_pdf import capture_pdf
from viewpoint_archive.financial_dimensions import DimensionValue, analyze_dimension_evidence
from viewpoint_archive.financial_dimensions_halfyear import derive_halfyear_values, halfyear_context_pages


def halfyear_pdf(path, *, year=2025, wrong_date=False, wrong_currency=False, wrong_calendar=False,
                 disclosure_cross_page=False, disclosure_seam="", **options):
    original = canvas.Canvas

    class HalfyearCanvas(original):
        def drawString(self, x, y, text, *args, **kwargs):
            if disclosure_cross_page and text.startswith("证券代码"):
                super().drawString(40, 70, "公司是否需追溯调整或重述以前年度会计数据")
                if disclosure_seam:
                    super().drawString(40, 45, disclosure_seam)
            if disclosure_cross_page and text == "公司是否需追溯调整或重述以前年度会计数据":
                return None
            if disclosure_cross_page and text.startswith("追溯调整或重述："):
                y = 750
            text = text.replace("2025年第一季度报告", "2025年半年度报告全文")
            text = text.replace("本期发生额", "2025年半年度").replace("上期发生额", "2024年半年度")
            if year == 2026:
                text = text.replace("2025", "YEAR").replace("2024", "2025").replace("YEAR", "2026")
            return super().drawString(x, y, text, *args, **kwargs)

        def save(self):
            self.showPage()
            self.setFont("STSong-Light", 8)
            self.drawString(40, 780, "样本股份有限公司2025年第一季度报告")
            self.drawString(40, 730, "元 指 美元" if wrong_currency else "元 指 人民币元")
            self.drawString(40, 700, "会计年度自公历4月1日起至3月31日止。" if wrong_calendar else
                            "本公司会计年度自公历1月1日起至12月31日止。")
            self.drawString(40, 670, f"截至2025年{'9' if wrong_date else '6'}月30日，本公司金融负债到期期限如下：")
            super().save()

    with patch.object(canvas, "Canvas", HalfyearCanvas):
        captured = quarter_pdf(path, **options)
    with pdfplumber.open(path) as pdf:
        count = len(pdf.pages)
    return capture_pdf(path, expected_sha256=captured.pdf_sha256, pages=tuple(range(1, count + 1)))


def test_halfyear_flow_and_relative_balances_bind_to_calendar_and_original_rmb_definition(tmp_path):
    evidence = halfyear_pdf(tmp_path / "half.pdf", inset=True)
    result = analyze_dimension_evidence(evidence, "600001-2025H1")
    assert len(result.values) == 46
    revenue = next(v for v in result.values if v.metric == "revenue" and v.end.year == 2025)
    assert (revenue.start, revenue.end, revenue.temporal) == (date(2025, 1, 1), date(2025, 6, 30), "duration")
    assert revenue.amount_cny == 1000
    assert revenue.relative_proof["currency_basis"] == "explicit-report-cny-definition"
    assert any(p.exact_text == "元 指 人民币元" for p in revenue.evidence)
    assert all(v.end.month in {6, 12} for v in result.values)
    inventory = next(d for d in result.dimensions if d.key == "inventory_days")
    assert inventory.result.quantize(Decimal("0.0001")) == Decimal("21.1167")
    assert not any("未单列币种" in text for text in inventory.limitations)
    assert not result.refusals and result.project_model_calls == 0


@pytest.mark.parametrize("options", [{"wrong_date": True}, {"wrong_currency": True}, {"wrong_calendar": True}])
def test_halfyear_does_not_guess_missing_currency_calendar_or_financial_reporting_date(tmp_path, options):
    result = analyze_dimension_evidence(halfyear_pdf(tmp_path / "half.pdf", **options), "600001-2025H1")
    assert not result.values and all(d.status != "calculated" for d in result.dimensions)
    assert any("明确证明" in text for text in result.refusals)


def test_halfyear_full_source_context_can_be_captured_separately_from_main_statement_window(tmp_path):
    evidence = halfyear_pdf(tmp_path / "half.pdf")
    main = evidence.model_copy(update={"pages": tuple(p for p in evidence.pages if p.physical_page in {4, 5, 6})})
    context = evidence.model_copy(update={"pages": tuple(p for p in evidence.pages if p.physical_page not in {4, 5, 6})})
    result = analyze_dimension_evidence(main, "600001-2025H1", relative_context=context)
    assert len(result.values) == 46
    deducted = next(v for v in result.values if v.metric == "parent_profit_ex_nonrecurring" and v.end.year == 2025)
    assert deducted.amount_cny == 80
    assert deducted.relative_proof["currency_basis"] == "explicit-report-cny-definition"


@pytest.mark.parametrize("seam", ["", "以下为母公司另行调整后的会计数据"])
def test_halfyear_restatement_question_and_answer_may_cross_only_clean_adjacent_page_seam(tmp_path, seam):
    result = analyze_dimension_evidence(halfyear_pdf(tmp_path / "half.pdf", disclosure_cross_page=True,
                                                    disclosure_seam=seam), "600001-2025H1")
    if seam:
        assert not result.values and any("跨页页缝" in text for text in result.refusals)
    else:
        assert len(result.values) == 46


def test_halfyear_restatement_comparative_uses_adjusted_amount_and_cannot_be_downgraded(tmp_path):
    result = analyze_dimension_evidence(halfyear_pdf(tmp_path / "half.pdf", year=2026, restated=True), "600001-2026H1")
    prior = next(v for v in result.values if v.metric == "parent_profit" and v.end.year == 2025)
    assert prior.amount_cny == 70 and prior.adjustment == "restated"
    raw = prior.model_dump(mode="python")
    raw["relative_proof"]["restatement"] = None
    raw["adjustment"] = "not_stated"
    with pytest.raises(ValueError, match="重述标记"):
        DimensionValue.model_validate(raw)


def test_halfyear_deducted_profit_requires_complete_six_anchor_source_reconciliation(tmp_path):
    result = analyze_dimension_evidence(halfyear_pdf(tmp_path / "half.pdf"), "600001-2025H1")
    deducted = next(v for v in result.values if v.metric == "parent_profit_ex_nonrecurring")
    raw = deducted.model_dump(mode="python")
    raw["relative_proof"]["anchors"] = raw["relative_proof"]["anchors"][:-1]
    with pytest.raises(ValueError, match="六个原格"):
        DimensionValue.model_validate(raw)


@pytest.mark.parametrize("field,value", [("start", "2025-04-01"), ("end", "2025-12-31"), ("currency", "USD")])
def test_halfyear_values_reject_quarter_annual_and_foreign_currency_relabelling(tmp_path, field, value):
    result = analyze_dimension_evidence(halfyear_pdf(tmp_path / "half.pdf"), "600001-2025H1")
    raw = next(v.model_dump(mode="json") for v in result.values if v.metric == "revenue")
    raw[field] = value
    with pytest.raises(ValueError):
        DimensionValue.model_validate(raw)


@pytest.mark.parametrize("text", ["母公司利润表", "公司利润表", "个别财务报表", "单位：千元", "本表币种为美元", "2024年半年度", "调整后"])
def test_first_halfyear_grid_cannot_inherit_context_past_an_embedded_scope_unit_or_period(tmp_path, text):
    evidence = context_boundary_pdf(tmp_path / "changed-grid.pdf", text, factory=halfyear_pdf)
    result = analyze_dimension_evidence(evidence, "600001-2025H1")
    assert not any(value.statement == "income" for value in result.values)
    assert any("新的范围" in reason for reason in result.refusals)


def test_halfyear_unit_to_first_grid_gap_cannot_hide_parent_company_context(tmp_path):
    evidence = context_boundary_pdf(tmp_path / "changed-gap.pdf", "母公司专用报表", placement="gap", factory=halfyear_pdf)
    result = analyze_dimension_evidence(evidence, "600001-2025H1")
    assert not any(value.statement == "income" for value in result.values)
    assert any("首表之间" in reason for reason in result.refusals)


def test_halfyear_matching_date_caption_between_unit_and_first_grid_remains_valid(tmp_path):
    evidence = context_boundary_pdf(tmp_path / "valid-gap.pdf", "2025年6月30日", placement="gap", factory=halfyear_pdf)
    result = analyze_dimension_evidence(evidence, "600001-2025H1")
    assert next(value for value in result.values if value.metric == "consolidated_net_profit" and value.end.year == 2025).amount_cny == 100


def policy_halfyear_pdf(path, *, currency="公司采用人民币作为记账本位币。",
                        calendar="公司会计年度为公历1月1日至12月31日。",
                        balance_date="2025年06月30日", caption_scope="", include_balance_date=True,
                        **options):
    """Use ordinary accounting-policy wording and a date on the actual main table."""
    original = canvas.Canvas

    class PolicyCanvas(original):
        def drawString(self, x, y, text, *args, **kwargs):
            if text == "元 指 人民币元":
                text = currency
            elif text == "本公司会计年度自公历1月1日起至12月31日止。":
                text = calendar
            elif text.startswith("截至2025年6月30日"):
                text = "金融负债到期信息另列，不作为主表日期。"
            result = super().drawString(x, y, text, *args, **kwargs)
            if text == "编制单位：样本股份有限公司" and include_balance_date:
                super().drawString(40, 710, balance_date)
                if caption_scope:
                    super().drawString(320, 710, caption_scope)
            return result

    with patch.object(canvas, "Canvas", PolicyCanvas):
        return halfyear_pdf(path, **options)


def test_halfyear_v2_binds_explicit_rmb_policy_calendar_and_consolidated_balance_date(tmp_path):
    result = analyze_dimension_evidence(policy_halfyear_pdf(tmp_path / "policies.pdf"), "600001-2025H1")
    assert len(result.values) == 46 and not result.refusals
    revenue = next(v for v in result.values if v.metric == "revenue" and v.end.year == 2025)
    assert revenue.relative_proof["version"] == "half-year-native-v2"
    assert revenue.amount_cny == 1000
    assert (revenue.start, revenue.end) == (date(2025, 1, 1), date(2025, 6, 30))
    assert {"公司采用人民币作为记账本位币。", "公司会计年度为公历1月1日至12月31日。"} <= {
        p.exact_text for p in revenue.evidence}
    cash = next(v for v in result.values if v.metric == "cash" and v.end.year == 2025)
    assert any(p.role == "period" and p.exact_text == "2025年06月30日" for p in cash.evidence)
    assert next(v for v in result.values if v.metric == "parent_profit_ex_nonrecurring").amount_cny == 80
    assert all(v.temporal == "instant" for v in result.values if v.statement == "balance")


@pytest.mark.parametrize("options", [
    {"currency": "公司采用美元作为记账本位币。"},
    {"currency": "母公司采用人民币作为记账本位币。"},
    {"currency": "部分子公司采用人民币作为记账本位币。"},
    {"currency": "公司采用人民币作为记账本位币，但本报表以美元列示。"},
    {"calendar": "公司会计年度为公历4月1日至3月31日。"},
    {"balance_date": "2024年06月30日"},
    {"balance_date": "2025年09月30日"},
    {"balance_date": "2025年12月31日"},
    {"include_balance_date": False},
    {"caption_scope": "母公司专用报表"},
])
def test_halfyear_v2_does_not_infer_currency_period_or_inherit_parent_scope(tmp_path, options):
    result = analyze_dimension_evidence(policy_halfyear_pdf(tmp_path / "unsafe-policy.pdf", **options), "600001-2025H1")
    assert not result.values and all(d.status != "calculated" for d in result.dimensions)
    assert result.refusals


@pytest.mark.parametrize("text", ["母公司利润表", "本表币种为美元", "单位：千元", "2024年半年度", "调整后"])
def test_halfyear_v2_keeps_table_context_boundaries(tmp_path, text):
    evidence = context_boundary_pdf(tmp_path / "new-context.pdf", text, factory=policy_halfyear_pdf)
    result = analyze_dimension_evidence(evidence, "600001-2025H1")
    assert not any(v.statement == "income" for v in result.values)
    assert any("新的范围" in reason for reason in result.refusals)


@pytest.mark.parametrize("key", ["currency_definition", "calendar_year", "financial_balance_date", "balance_date_title"])
def test_halfyear_v2_policy_and_date_witnesses_replay_unchanged_source_coordinates(tmp_path, key):
    result = analyze_dimension_evidence(policy_halfyear_pdf(tmp_path / "replay.pdf"), "600001-2025H1")
    raw = next(v.model_dump(mode="python") for v in result.values if v.metric == "revenue")
    raw = copy.deepcopy(raw)
    raw["relative_proof"][key]["exact_text"] += "篡改"
    with pytest.raises(ValueError, match="原文、坐标或原件身份"):
        DimensionValue.model_validate(raw)


def test_halfyear_v1_proof_and_validation_remain_the_original_literal_contract(tmp_path):
    result = analyze_dimension_evidence(halfyear_pdf(tmp_path / "legacy.pdf"), "600001-2025H1")
    revenue = next(v for v in result.values if v.metric == "revenue")
    assert revenue.relative_proof["version"] == "half-year-native-v1"
    assert "balance_date_context" not in revenue.relative_proof
    assert DimensionValue.model_validate(revenue.model_dump(mode="json")) == revenue


def test_halfyear_v2_context_page_selection_finds_policy_wording_and_actual_balance_caption(tmp_path):
    evidence = policy_halfyear_pdf(tmp_path / "context-pages.pdf")
    document = SimpleNamespace(pages=tuple(SimpleNamespace(
        number=p.physical_page, text="\n".join(r.exact_text for r in p.regions if r.kind == "line"))
        for p in evidence.pages))
    assert halfyear_context_pages(document, "600001-2025H1") == (1, 2, 3, 4, 7)


def test_halfyear_v2_context_from_a_different_original_cannot_supply_missing_policy(tmp_path):
    main = policy_halfyear_pdf(tmp_path / "main.pdf", currency="公司采用美元作为记账本位币。")
    other = policy_halfyear_pdf(tmp_path / "other.pdf")
    with pytest.raises(ValueError, match="不是同份原件"):
        derive_halfyear_values(main, "600001-2025H1", context_evidence=other)


@pytest.mark.parametrize("key", ["balance_date_title", "balance_date_unit", "financial_balance_date"])
def test_halfyear_v2_cannot_move_real_but_unrelated_regions_into_balance_date_proof(tmp_path, key):
    result = analyze_dimension_evidence(policy_halfyear_pdf(tmp_path / "unrelated.pdf"), "600001-2025H1")
    raw = copy.deepcopy(next(v.model_dump(mode="python") for v in result.values if v.metric == "revenue"))
    # A genuine, correctly hashed source line still must have the right meaning
    # and physical position; a policy page cannot become a balance-sheet caption.
    raw["relative_proof"][key] = raw["relative_proof"]["calendar_year"]
    with pytest.raises(ValueError):
        DimensionValue.model_validate(raw)


def test_halfyear_v2_preserves_restatement_and_adjusted_summary_column(tmp_path):
    evidence = policy_halfyear_pdf(tmp_path / "new-restated.pdf", year=2026,
                                   balance_date="2026年06月30日", restated=True)
    result = analyze_dimension_evidence(evidence, "600001-2026H1")
    profit = next(v for v in result.values if v.metric == "parent_profit" and v.end.year == 2025)
    deducted = next(v for v in result.values if v.metric == "parent_profit_ex_nonrecurring" and v.end.year == 2025)
    assert (profit.amount_cny, profit.adjustment) == (70, "restated")
    assert (deducted.amount_cny, deducted.adjustment) == (60, "restated")
    raw = copy.deepcopy(profit.model_dump(mode="python"))
    raw["relative_proof"]["restatement"] = None
    raw["adjustment"] = "not_stated"
    with pytest.raises(ValueError, match="重述标记"):
        DimensionValue.model_validate(raw)
