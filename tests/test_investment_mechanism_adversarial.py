"""Independent adversarial finance, time-axis and isolated UI acceptance tests.

Synthetic inputs are deliberate assumptions, never live company recommendations.
No live archive lease, source file, price API or model invocation is used.
"""
from __future__ import annotations

import copy
from datetime import date
from decimal import Decimal, localcontext

import pytest

from viewpoint_archive.investment_research import build_research_chain, evaluate_investment_case

D = Decimal


def equity_case():
    return {"company": "隔离估值样例", "security_id": "SYNTHETIC", "method": "pe",
        "forecast_mode": "drivers", "as_of": "2026-06-30", "price": "10", "price_as_of": "2026-06-30",
        "price_source": "隔离测试行情，不代表真实证券", "input_available_on": "2026-04-01",
        "input_basis": "隔离样例2025实际基准，全部前瞻数据为测试假设", "base_year": 2025, "target_year": 2027,
        "horizon_months": 12, "base_revenue": "1000000000", "forecast_diluted_shares": "100000000",
        "share_basis": "测试：目标期稀释加权平均股数1亿股", "valuation_basis": "仅测试独立PE假设与数学关系",
        "multiple_independent_of_price": True, "catalyst": "观察2027年盈利是否达到相应情景",
        "falsifier": "连续两期经营现金流转负，重新审查预测", "scenarios": [
            {"name": name, "growth_rates": [growth, growth], "parent_margins": [margin, margin],
             "pe": pe, "basis": "隔离测试情景，非市场数据"}
            for name, growth, margin, pe in (("bear", "0", ".08", "10"),
                ("base", ".1", ".1", "12"), ("bull", ".2", ".12", "15"))]}


def cash_flow_case():
    case = equity_case()
    case.update(method="dcf", target_year=2030, base_working_capital="100000000",
        current_diluted_shares="100000000", net_debt="100000000", minority_interest="10000000",
        other_claims="0", nonoperating_assets="0", bridge_basis="测试：净债务含现金，不另加现金；合并少数股权单列")
    case["scenarios"] = [{"name": name, "growth_rates": [growth]*5, "ebit_margins": [margin]*5,
        "tax_rates": [".25"]*5, "da_ratios": [".02"]*5, "capex_ratios": [".04"]*5,
        "nwc_ratios": [".1"]*5, "wacc": wacc, "terminal_growth": ".02", "terminal_roic": ".12",
        "basis": "隔离FCFF假设"} for name, growth, margin, wacc in (
            ("bear", ".01", ".10", ".12"), ("base", ".05", ".15", ".10"), ("bull", ".08", ".18", ".09"))]
    return case


def case_row(result, name="base"):
    return next(s for s in result["scenarios"] if s["name"] == name)


def test_remote_future_eps_is_not_used_for_near_term_target_price():
    case = equity_case()
    case.update(forecast_mode="reported_eps", target_year=2035)
    for scenario in case["scenarios"]:
        scenario["eps"] = "1"
    with pytest.raises(ValueError, match="PE目标盈利年|远期EPS"):
        evaluate_investment_case(case)


def test_pe_horizon_and_fiscal_eps_basis_are_visible_and_unchanged_inputs_preserved():
    case = equity_case()
    before = copy.deepcopy(case)
    result = evaluate_investment_case(case)
    assert result["valuation_date"] == "2027-06-30"
    assert case_row(result)["forecast"][-1]["year"] == 2027
    assert "指定财政年2027" in case_row(result)["valuation_basis"]
    assert before == case


def test_pe_and_dcf_share_counts_have_distinct_economic_effects():
    pe = equity_case()
    pe_double = copy.deepcopy(pe)
    pe_double["forecast_diluted_shares"] = "200000000"
    assert D(case_row(evaluate_investment_case(pe_double))["value_per_share"])*2 == D(case_row(evaluate_investment_case(pe))["value_per_share"])
    dcf = cash_flow_case()
    double = copy.deepcopy(dcf)
    double["current_diluted_shares"] = "200000000"
    result, more_shares = evaluate_investment_case(dcf), evaluate_investment_case(double)
    assert case_row(result)["enterprise_value"] == case_row(more_shares)["enterprise_value"]
    with localcontext() as ctx:
        ctx.prec = 45
        assert D(case_row(more_shares)["value_per_share"])*2 == D(case_row(result)["value_per_share"])


@pytest.mark.parametrize("field", ["price_source", "input_basis", "share_basis", "valuation_basis", "catalyst", "falsifier", "company", "security_id"])
@pytest.mark.parametrize("value", ["   ", "TODO：请补充"])
def test_whitespace_and_placeholder_source_fields_do_not_enable_judgment(field, value):
    case = equity_case()
    case[field] = value
    with pytest.raises(ValueError):
        evaluate_investment_case(case)


@pytest.mark.parametrize("field", ["price_as_of", "input_available_on"])
def test_future_information_cannot_enter_historical_case(field):
    case = equity_case()
    case[field] = "2026-07-01"
    with pytest.raises(ValueError, match="前视"):
        evaluate_investment_case(case)


def test_changing_price_changes_valuation_posture_not_operating_forecast():
    low, high = equity_case(), equity_case()
    high["price"] = "30"
    a, b = evaluate_investment_case(low), evaluate_investment_case(high)
    assert a["view"]["stance"] == "constructive"
    assert b["view"]["stance"] == "unattractive"
    assert case_row(a)["forecast"] == case_row(b)["forecast"]
    assert case_row(a)["value_per_share"] == case_row(b)["value_per_share"]


def test_cash_dividends_are_not_hidden_in_capital_price_space():
    no_dividend, dividend = equity_case(), equity_case()
    for s in dividend["scenarios"]:
        s["dividend_per_share"] = "1"
    a, b = evaluate_investment_case(no_dividend), evaluate_investment_case(dividend)
    assert a["view"] == b["view"]
    assert D(case_row(b)["total_scenario_return_pct"])-D(case_row(a)["total_scenario_return_pct"]) == 10
    assert case_row(a)["price_gap_pct"] == case_row(b)["price_gap_pct"]
    assert any("含息" in note and "另列" in note for note in b["limitations"])


@pytest.mark.parametrize("mutation", [{"consensus_year": None}, {"consensus_year": 2026},
    {"consensus_basis": " "}, {"consensus_as_of": "2026-07-01"}, {"consensus_source": " "}])
def test_consensus_requires_same_forecast_year_and_explicit_basis(mutation):
    case = equity_case()
    case.update(consensus_eps="1", consensus_year=2027, consensus_basis="目标年归母稀释EPS",
        consensus_as_of="2026-06-29", consensus_source="隔离共识样例")
    case.update(mutation)
    with pytest.raises(ValueError, match="共识"):
        evaluate_investment_case(case)


def test_absent_consensus_and_probabilities_are_not_invented():
    result = evaluate_investment_case(equity_case())
    assert result["consensus_comparison"] is None
    assert result["probability_weighted_value"] is None
    assert "不是市场一致预期" not in str(result.get("consensus_comparison"))


@pytest.mark.parametrize("weights", [{"bear": ".2", "base": ".5", "bull": ".2"},
    {"bear": "-.1", "base": ".8", "bull": ".3"}, {"base": "1"}])
def test_invalid_probability_tree_is_rejected_even_with_named_source(weights):
    case = equity_case()
    case.update(probabilities=weights, probability_basis="仅为隔离测试概率")
    with pytest.raises(ValueError, match="概率"):
        evaluate_investment_case(case)


def test_dcf_rejects_recounting_past_years_as_future_cash_flow():
    case = cash_flow_case()
    case.update(as_of="2028-01-01", price_as_of="2027-12-31", input_available_on="2027-12-30")
    with pytest.raises(ValueError, match="DCF仅支持|已经过去|过去多年"):
        evaluate_investment_case(case)


def test_dcf_uses_disclosed_calendar_stub_and_actual_discount_dates():
    case = cash_flow_case()
    result = evaluate_investment_case(case)
    row = case_row(result)
    first = row["forecast"][0]
    assert first["cash_flow_date"] == "2026-12-31"
    remaining = D((date(2026, 12, 31)-date(2026, 6, 30)).days)/365
    assert abs(D(first["remaining_year_weight"])-remaining) < D("1e-25")
    assert abs(D(first["discount_years"])-remaining) < D("1e-25")
    with localcontext() as ctx:
        ctx.prec = 40
        expected = sum(D(r["valued_fcff"])/(D("1.1")**D(r["discount_years"])) for r in row["forecast"])
    assert abs(D(row["pv_explicit_fcff"])-expected) < D("1e-20")
    assert any("stub" in note and "均匀" in note for note in result["limitations"])


def test_dcf_removes_end_of_year_realized_cash_flows():
    case = cash_flow_case()
    case.update(as_of="2026-12-31", price_as_of="2026-12-31", input_available_on="2026-12-01")
    first = case_row(evaluate_investment_case(case))["forecast"][0]
    assert D(first["valued_fcff"]) == 0
    assert D(first["remaining_year_weight"]) == 0


@pytest.mark.parametrize("field", ["base_working_capital", "net_debt", "minority_interest", "other_claims", "nonoperating_assets", "current_diluted_shares"])
def test_unknown_dcf_bridge_values_are_not_replaced_with_zero(field):
    case = cash_flow_case()
    case[field] = None
    with pytest.raises(ValueError):
        evaluate_investment_case(case)


def test_minority_interest_reduces_common_equity_without_changing_operating_value():
    case, more_minority = cash_flow_case(), cash_flow_case()
    more_minority["minority_interest"] = "30000000"
    a, b = case_row(evaluate_investment_case(case)), case_row(evaluate_investment_case(more_minority))
    assert a["enterprise_value"] == b["enterprise_value"]
    with localcontext() as ctx:
        ctx.prec = 45
        assert D(a["equity_value"])-D(b["equity_value"]) == D("20000000")
    assert abs(D(a["value_per_share"])-D(b["value_per_share"])-D(".2")) < D("1e-25")


def test_terminal_growth_needs_reinvestment_and_discount_spread():
    result = evaluate_investment_case(cash_flow_case())
    row = case_row(result)
    with localcontext() as ctx:
        ctx.prec = 40
        reinvestment = D(".02")/D(".12")
        expected = D(row["forecast"][-1]["nopat"])*D("1.02")*(1-reinvestment)
    assert abs(D(row["terminal_fcff"])-expected) < D("1e-20")
    for key, value in (("terminal_growth", ".1"), ("terminal_roic", ".01")):
        bad = cash_flow_case()
        bad["scenarios"][1][key] = value
        with pytest.raises(ValueError, match="终值"):
            evaluate_investment_case(bad)


def test_operating_loss_does_not_create_automatic_tax_refund():
    case = cash_flow_case()
    for scenario in case["scenarios"]:
        scenario["ebit_margins"][0] = "-.1"
    first = case_row(evaluate_investment_case(case))["forecast"][0]
    assert D(first["ebit"]) < 0
    assert first["nopat"] == first["ebit"]


def test_no_cash_divergence_is_inferred_from_forecast_cut_alone():
    snapshot = {"financial_analysis": {"readout": [{"title": "经营", "conclusion": "利润和现金同步改善。"}]},
        "forecast_comparisons": [{"year": 2027, "status": "reported_comparison", "difference": "-1", "conclusion": "预测下修"}]}
    chain = build_research_chain(snapshot)
    assert "分化" not in chain["research_focus"]


def test_negated_cash_divergence_cannot_become_a_positive_claim():
    snapshot = {"financial_analysis": {"readout": [{"title": "现金与利润", "conclusion": "现金与利润同步增长，未出现分化。"}]},
        "forecast_comparisons": [{"year": 2027, "status": "reported_comparison", "difference": "-1", "conclusion": "预测下修"}]}
    chain = build_research_chain(snapshot)
    assert "提示现金与利润表现分化" not in chain["research_focus"]


def _isolated_investment_page(path):
    from datetime import date
    from pathlib import Path
    from types import SimpleNamespace

    from viewpoint_archive.investment_page import investment_page

    class FakeArchive:
        root = Path(path)
        def runs(self):
            return [{"id": "isolated", "status": "completed"}]
        def read(self, identifier):
            return {"id": identifier, "status": "completed", "new_document_id": "new",
                "financial_analysis": {"conclusions": [{"id": "financial-revenue", "values": [
                    {"side": "current", "amount_cny": "1000000000", "interval": {"end": "2025-12-31"}}]}]},
                "investment_research": {"research_focus": "隔离示例", "operating": [], "market_context": {}}}
        def documents(self):
            return [SimpleNamespace(id="new", meta=SimpleNamespace(company="隔离公司", published_at=date(2026, 4, 4)))]
    investment_page(FakeArchive())


def test_isolated_page_rejects_unknown_quote_date_and_dcf_defaults_stay_unknown(tmp_path):
    from streamlit.testing.v1 import AppTest

    at = AppTest.from_function(_isolated_investment_page, args=(str(tmp_path),)).run(timeout=20)
    assert not at.exception
    price_date = next(widget for widget in at.date_input if widget.label.startswith("价格所属日期"))
    assert price_date.value is None
    next(widget for widget in at.checkbox if widget.label.startswith("我已逐项确认")).check()
    next(widget for widget in at.button if widget.label.startswith("计算预测")).click().run(timeout=20)
    assert any("价格实际日期" in error.value for error in at.error)
    assert not list(tmp_path.rglob("*.json"))
    next(widget for widget in at.radio if widget.label == "估值路径").set_value("FCFF现金流折现").run(timeout=20)
    assert not at.exception
    for prefix in ("基期非现金无息营运资本", "净债务", "少数股权价值", "其他优先索偿权", "非经营资产价值"):
        widget = next(widget for widget in at.number_input if widget.label.startswith(prefix))
        assert widget.value is None
    assert not list(tmp_path.rglob("*.json"))
