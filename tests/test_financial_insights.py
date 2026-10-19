"""Source-bound cross-metric readings, including local refusals and signed amounts."""
from __future__ import annotations

from decimal import ROUND_DOWN, Decimal, Inexact, localcontext

import pytest
from test_financial_values import _synthetic_pair

from viewpoint_archive.financial_analysis import FinancialAnalysis, analyze_filing, financial_insights


def pair(metric, old="100", new="120", **updates):
    output = []
    for value in _synthetic_pair(old, new):
        mapping = {p.id: f"{metric}:{p.id}" for p in value.evidence}
        evidence = tuple(p.model_copy(update={"id": mapping[p.id]}) for p in value.evidence)
        row = value.row.model_copy(update={"table_id": f"{metric}:table", "row_id": f"{metric}:row",
            "value_id": mapping[value.row.value_id],
            "label_ids": tuple(mapping[x] for x in value.row.label_ids)})
        output.append(value.model_copy(update={"filing_id": "600690-2025FY", "metric": metric,
            "observation_id": f"{metric}:{value.observation_id}", "row": row, "evidence": evidence, **updates}))
    return tuple(output)


def values(*, revenue=("100", "120"), profit=("10", "18"), cash=("12", "10"), recurring=("8", "16")):
    output = []
    for metric, amounts in (("revenue", revenue), ("parent_profit", profit),
                            ("operating_cash_flow", cash), ("parent_profit_ex_nonrecurring", recurring)):
        if amounts is not None:
            output.extend(pair(metric, *amounts))
    return tuple(output)


def report(source):
    return analyze_filing(source, "600690-2025FY", "source-verified")


def insights(source):
    return {i.key: i for i in report(source).insights}


def calculation(insight, name):
    return next(c for c in insight.calculations if c.name == name)


def test_five_automatic_rules_give_exact_formula_provenance_and_useful_direction():
    source = values()
    before = tuple(v.model_dump_json() for v in source)
    result = report(source)
    by = {i.key: i for i in result.insights}
    assert len(by) == 5 and all(i.status == "calculated" for i in by.values())
    growth = calculation(by["growth_linkage"], "profit_less_revenue_growth_pp")
    assert growth.result == Decimal("60") and growth.unit == "percentage_points"
    assert "领先60.00个百分点" in by["growth_linkage"].conclusion
    share = by["parent_profit_revenue_share"]
    assert [c.result for c in share.calculations] == [Decimal("10"), Decimal("15"), Decimal("5")]
    assert share.signal == "improving" and "改善" in share.business_meaning
    assert "合并净利率" not in share.name and "不称为合并净利率" in "".join(share.limitations)
    cash = by["cash_revenue_ratio"]
    assert cash.signal == "pressured" and cash.calculations[1].display_value == "8.33"
    multiple = by["cash_parent_profit_multiple"]
    assert multiple.signal == "diverging" and "现金与利润背离" in multiple.conclusion
    assert "含少数股东" in "".join(multiple.limitations)
    assert "不据此认定盈利质量" in "".join(multiple.limitations)
    for insight in by.values():
        assert len(insight.inputs) == len(insight.observation_ids) == 4
        assert all(i.evidence and i.source_ids and i.physical_pages for i in insight.inputs)
        assert all(c.state == "passed" for c in insight.checks)
        assert all(c.formula and c.inputs and c.precision >= 50 for c in insight.calculations)
    assert tuple(v.model_dump_json() for v in source) == before
    assert FinancialAnalysis.model_validate_json(result.model_dump_json()) == result


def test_missing_deducted_profit_only_limits_that_dimension():
    result = insights(values(recurring=None))
    assert result["recurring_parent_profit_share"].status == "needs_evidence"
    assert sum(i.status == "calculated" for i in result.values()) == 4
    assert result["cash_parent_profit_multiple"].signal == "diverging"


def test_same_filing_id_different_pdf_cannot_form_cross_metric_ratios():
    source = (*pair("revenue"), *pair("parent_profit", "10", "18", pdf_sha256="b" * 64),
              *pair("operating_cash_flow", "12", "10"))
    result = report(source)
    by = {i.key: i for i in result.insights}
    assert by["growth_linkage"].status == "not_comparable"
    assert by["parent_profit_revenue_share"].status == "not_comparable"
    assert by["cash_revenue_ratio"].status == "calculated"
    assert any(c.dimension == "same_disclosure" and c.state == "refused"
               for c in by["growth_linkage"].checks)
    assert not any(a.name == "收入与归母利润联动" for a in result.angles)


def test_adjustment_mismatch_across_individually_valid_metrics_is_local_refusal():
    result = insights((*pair("revenue"), *pair("parent_profit", "10", "18", adjustment="restated"),
                       *pair("operating_cash_flow", "12", "10")))
    assert result["parent_profit_revenue_share"].status == "not_comparable"
    assert result["cash_parent_profit_multiple"].status == "not_comparable"
    assert result["cash_revenue_ratio"].status == "calculated"


def test_not_stated_stays_not_stated_and_does_not_block_listed_amount_readings():
    result = insights(values())
    assert all(i.status == "calculated" for i in result.values())
    for insight in result.values():
        assert all(i.adjustment == "not_stated" for i in insight.inputs)
        assert "均未声明" in "".join(insight.limitations)
        assert all(p.human_confirmation == "pending" for c in report(values()).comparisons
                   for p in (c.prior, c.current) if p is not None)


def test_same_dates_with_different_period_kind_names_are_compatible():
    profit = tuple(v.model_copy(update={"interval": v.interval.model_copy(update={
        "kind": "explicit_month_interval"})}) for v in pair("parent_profit", "10", "18"))
    result = insights((*pair("revenue"), *profit))
    assert result["growth_linkage"].status == result["parent_profit_revenue_share"].status == "calculated"


def test_normalized_cny_amounts_are_used_when_original_scales_differ():
    profit = tuple(v.model_copy(update={"scale": "千元", "original_decimal": v.original_decimal / 1000,
        "raw_value": str(v.original_decimal / 1000)}) for v in pair("parent_profit", "10", "18"))
    result = insights((*pair("revenue", "100", "120"), *profit))
    ratio = result["parent_profit_revenue_share"]
    assert ratio.status == "calculated" and ratio.calculations[1].result == Decimal("15")
    assert {i.original_scale for i in ratio.inputs} == {"元", "千元"}


@pytest.mark.parametrize("revenue", [("0", "120"), ("-100", "120"), ("100", "0"), ("100", "-120")])
def test_nonpositive_revenue_refuses_only_its_ratio_denominators(revenue):
    result = insights(values(revenue=revenue))
    assert result["parent_profit_revenue_share"].status == "not_comparable"
    assert result["cash_revenue_ratio"].status == "not_comparable"
    assert result["cash_parent_profit_multiple"].status == "calculated"
    assert result["recurring_parent_profit_share"].status == "calculated"


@pytest.mark.parametrize("profit", [("0", "18"), ("-10", "18"), ("10", "0"), ("10", "-18")])
def test_nonpositive_parent_profit_denominator_does_not_disable_cash_or_revenue_shares(profit):
    result = insights(values(profit=profit))
    assert result["cash_parent_profit_multiple"].status == "not_comparable"
    assert result["recurring_parent_profit_share"].status == "not_comparable"
    assert result["cash_revenue_ratio"].status == "calculated"
    assert result["parent_profit_revenue_share"].status == "calculated"
    if Decimal(profit[0]) > 0:
        assert result["growth_linkage"].status == "calculated"
    else:
        assert result["growth_linkage"].status == "not_comparable"


def test_negative_current_profit_with_positive_base_still_has_valid_growth_difference():
    result = insights(values(profit=("10", "-2")))
    growth = result["growth_linkage"]
    assert growth.status == "calculated" and growth.signal == "diverging"
    assert calculation(growth, "parent_profit_growth_percent").result == Decimal("-120")
    assert "收入增长而归母利润下降" in growth.business_meaning
    assert result["parent_profit_revenue_share"].calculations[1].result < 0


@pytest.mark.parametrize("cash", [("0", "0"), ("-12", "-10"), ("12", "-10")])
def test_cash_numerator_can_be_zero_or_negative_without_silently_disappearing(cash):
    result = insights(values(cash=cash))
    assert result["cash_revenue_ratio"].status == result["cash_parent_profit_multiple"].status == "calculated"
    if Decimal(cash[1]) < 0:
        assert "本期经营现金仍为净流出" in result["cash_revenue_ratio"].business_meaning


@pytest.mark.parametrize("recurring,expected", [(("-2", "-1"), "-5.56"), (("12", "20"), "111.11")])
def test_recurring_ratio_is_not_clamped_to_a_composition_percentage(recurring, expected):
    item = insights(values(recurring=recurring))["recurring_parent_profit_share"]
    assert item.status == "calculated" and item.calculations[1].display_value == expected
    assert "不是必在0至100%" in "".join(item.limitations)


def test_mutated_comparison_proof_cannot_be_used_for_cross_metric_calculations():
    comparisons = list(report(values()).comparisons)
    first = comparisons[0]
    comparisons[0] = first.model_copy(update={"arithmetic": first.arithmetic.model_copy(update={
        "difference_cny": Decimal("900")})})
    with pytest.raises(ValueError, match="证明不一致"):
        financial_insights(tuple(comparisons))


def test_local_decimal_context_is_independent_of_hostile_global_context():
    source = values()
    expected = report(source).insights
    with localcontext() as context:
        context.prec = 2
        context.rounding = ROUND_DOWN
        context.Emax = 2
        context.Emin = -2
        context.traps[Inexact] = True
        actual = report(source).insights
    assert actual == expected


def test_tiny_nonzero_movement_does_not_claim_an_increase_of_zero():
    item = insights(values(profit=("10", "12.00000001")))["parent_profit_revenue_share"]
    assert item.signal == "improving" and "不足0.01个百分点" in item.conclusion
    assert item.calculations[-1].result > 0


def test_total_revenue_is_not_silently_substituted_for_revenue():
    source = (*pair("total_revenue"), *pair("parent_profit", "10", "18"),
              *pair("operating_cash_flow", "12", "10"))
    result = insights(source)
    assert result["growth_linkage"].status == "needs_evidence"
    assert result["cash_revenue_ratio"].status == "needs_evidence"
    assert result["cash_parent_profit_multiple"].status == "calculated"
