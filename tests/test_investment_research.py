import copy
from decimal import Decimal, localcontext

import pytest

from viewpoint_archive.investment_research import evaluate_investment_case


def pe_case():
    return {"company": "示例公司", "security_id": "TEST", "as_of": "2026-10-18",
        "price": "10", "price_as_of": "2026-10-16", "price_source": "隔离测试价格",
        "input_available_on": "2026-03-01", "input_basis": "测试年度原格",
        "method": "pe", "forecast_mode": "drivers", "base_year": 2025, "target_year": 2026,
        "base_revenue": "1000000000", "forecast_diluted_shares": "100000000",
        "share_basis": "预测稀释加权股数", "valuation_basis": "独立同行情景假设，测试数据",
        "multiple_independent_of_price": True, "catalyst": "毛利率兑现", "falsifier": "经营现金持续恶化",
        "scenarios": [{"name": n, "growth_rates": [g], "parent_margins": [m], "pe": p, "basis": "隔离情景假设"}
            for n, g, m, p in (("bear", "0", ".08", "10"), ("base", ".1", ".1", "12"), ("bull", ".2", ".12", "15"))]}


def dcf_case():
    x = pe_case()
    x.update(method="dcf", target_year=2030, base_working_capital="100000000",
        current_diluted_shares="100000000", net_debt="100000000", minority_interest="20000000",
        other_claims="0", nonoperating_assets="0", bridge_basis="净债务含现金、少数股权独立扣减，测试假设")
    x["scenarios"] = [{"name": n, "growth_rates": [g]*5, "ebit_margins": [m]*5,
        "tax_rates": [".25"]*5, "da_ratios": [".02"]*5, "capex_ratios": [".03"]*5,
        "nwc_ratios": [".1"]*5, "wacc": w, "terminal_growth": ".02", "terminal_roic": ".12",
        "basis": "隔离现金流情景"} for n, g, m, w in
        (("bear", ".01", ".12", ".12"), ("base", ".05", ".15", ".1"), ("bull", ".08", ".18", ".09"))]
    return x


def test_driver_to_eps_pe_and_conditional_view():
    x = pe_case()
    before = copy.deepcopy(x)
    result = evaluate_investment_case(x)
    assert result["scenarios"][1]["forecast"][-1]["eps"] == "1.10"
    assert Decimal(result["scenarios"][1]["value_per_share"]) == Decimal("13.2")
    assert result["view"]["stance"] == "constructive"
    assert len(result["sensitivity"]) == 9
    assert result["probability_weighted_value"] is None
    assert result["consensus_comparison"] is None
    assert before == x


@pytest.mark.parametrize("price,stance", [("20", "unattractive"), ("12", "downside_dominates"), ("11.6", "watch")])
def test_price_changes_view_without_changing_operating_forecast(price, stance):
    x = pe_case()
    x["price"] = price
    # Isolate upside rule for watch, while preserving a real downside check.
    if stance == "watch":
        x["policy"] = {"max_downside_pct": "40", "min_reward_risk": "0"}
    assert evaluate_investment_case(x)["view"]["stance"] == stance


@pytest.mark.parametrize("field,value", [("price_as_of", "2026-10-19"), ("input_available_on", "2026-10-19"),
    ("price_currency", "USD"), ("forecast_diluted_shares", "0"), ("base_revenue", "NaN"), ("target_year", 2024)])
def test_bad_inputs_are_rejected(field, value):
    x = pe_case()
    x[field] = value
    with pytest.raises(ValueError):
        evaluate_investment_case(x)


def test_old_quote_and_circular_multiple_do_not_give_actionable_view():
    x = pe_case()
    x.update(price_as_of="2026-01-01", multiple_independent_of_price=False)
    result = evaluate_investment_case(x)
    assert result["view"]["stance"] == "valuation_only"
    assert len(result["view"]["blocking_inputs"]) == 2


def test_negative_earnings_do_not_use_ordinary_pe():
    x = pe_case()
    x["scenarios"][0]["parent_margins"] = ["-.1"]
    with pytest.raises(ValueError, match="正EPS"):
        evaluate_investment_case(x)


def test_scenario_names_are_not_silently_sorted_to_hide_incoherence():
    x = pe_case()
    x["scenarios"][0]["pe"] = "100"
    with pytest.raises(ValueError, match="悲观"):
        evaluate_investment_case(x)


def test_probability_weights_need_explicit_justification_and_sum():
    x = pe_case()
    x["probabilities"] = {"bear": ".2", "base": ".5", "bull": ".3"}
    with pytest.raises(ValueError, match="概率"):
        evaluate_investment_case(x)
    x["probability_basis"] = "用户给定的情景概率，仅测试"
    assert evaluate_investment_case(x)["probability_weighted_value"] is not None


def test_fcff_reconciles_and_terminal_reinvestment_is_explicit():
    result = evaluate_investment_case(dcf_case())
    base = next(s for s in result["scenarios"] if s["name"] == "base")
    first = base["forecast"][0]
    assert Decimal(first["fcff"]) == Decimal(first["nopat"])+Decimal(first["da"])-Decimal(first["capex"])-Decimal(first["change_working_capital"])
    with localcontext() as context:
        context.prec = 50
        assert Decimal(base["equity_value"]) == Decimal(base["enterprise_value"])-Decimal("120000000")
    assert Decimal(base["terminal_reinvestment_rate"]) == Decimal(".02")/Decimal(".12") or abs(Decimal(base["terminal_reinvestment_rate"])-Decimal(".02")/Decimal(".12")) < Decimal("1e-27")
    assert len(result["sensitivity"]) == 9


@pytest.mark.parametrize("change", [{"terminal_growth": ".1", "wacc": ".1"}, {"terminal_roic": ".01"}])
def test_invalid_terminal_value_is_rejected(change):
    x = dcf_case()
    x["scenarios"][1].update(change)
    with pytest.raises(ValueError, match="终值"):
        evaluate_investment_case(x)


def test_dcf_does_not_replace_missing_bridge_with_zero():
    x = dcf_case()
    del x["minority_interest"]
    with pytest.raises(ValueError, match="缺项不补零"):
        evaluate_investment_case(x)
