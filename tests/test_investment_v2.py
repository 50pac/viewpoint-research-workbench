"""Annual scope, business assumptions, conditional judgments and persistent cases.

All forecasts, prices and sources below are isolated test data, never live trades.
"""
from __future__ import annotations

import copy
from datetime import date
from decimal import Decimal

import pytest
from test_investment_research import pe_case

from viewpoint_archive.investment_cases import (
    list_investment_cases,
    load_investment_case,
    save_investment_case,
)
from viewpoint_archive.investment_inputs import annual_revenue_candidates
from viewpoint_archive.investment_page import _actual
from viewpoint_archive.investment_research import evaluate_investment_case, snapshot_digest

D = Decimal


def source_value(*, start="2025-01-01", end="2025-12-31", amount="1000000000", **updates):
    value = {"metric": "revenue", "scope": "consolidated", "currency": "CNY", "temporal": "duration",
        "start": start, "end": end, "amount_cny": amount, "pdf_sha256": "a"*64,
        "filing_id": "TEST-2025FY", "observation_id": "isolated-source",
        "evidence": [{"role": "value", "exact_text": amount}]}
    value.update(updates)
    return value


def snapshot_with(*values):
    return {"financial_analysis": {"reports": [{"analysis": {"dimensions": {"values": list(values)}}}]}}


def test_q3_first_does_not_replace_later_full_year_and_duplicates_deduplicate():
    q3 = source_value(end="2025-09-30", amount="750000000")
    fy = source_value()
    snapshot = snapshot_with(q3, fy, copy.deepcopy(fy))
    result = annual_revenue_candidates(snapshot)
    assert len(result["candidates"]) == 1
    assert "中期" in result["refusals"][0]["reason"]
    assert _actual(snapshot, "revenue") == (D("1000000000"), 2025)


@pytest.mark.parametrize("updates", [
    {"start": "2025-07-01", "end": "2025-12-31"}, {"end": "2025-06-30"},
    {"scope": "parent"}, {"currency": "USD"}, {"temporal": "instant"},
    {"pdf_sha256": ""}, {"evidence": []}, {"amount_cny": "NaN"},
])
def test_not_annual_consolidated_source_amount_is_not_prefilled(updates):
    result = annual_revenue_candidates(snapshot_with(source_value(**updates)))
    assert not result["candidates"]
    assert result["refusals"]


def test_missing_start_does_not_infer_fy_from_december_end():
    snapshot = {"financial_analysis": {"conclusions": [{"id": "financial-revenue", "values": [
        {"side": "current", "amount_cny": "1000000000", "interval": {"end": "2025-12-31"}}]}]}}
    assert not annual_revenue_candidates(snapshot)["candidates"]
    assert _actual(snapshot, "revenue")[0] == 0


def test_conflicting_annual_versions_need_explicit_choice():
    snapshot = snapshot_with(source_value(), source_value(amount="900000000", pdf_sha256="b"*64))
    assert annual_revenue_candidates(snapshot)["conflicting_years"] == [2025]
    assert _actual(snapshot, "revenue")[0] == 0


def test_new_prepared_ledger_remains_date_unverified_and_rejects_future_sources():
    item = {"status": "available", "company": "测试公司", "values": [source_value()],
        "intake_id": "test", "published_at": "2026-03-01", "date_basis": "user_declared_unverified",
        "historical_eligibility": "not_verified"}
    result = annual_revenue_candidates({}, prepared_filings=[item], company="测试公司", cutoff=date(2026, 4, 1))
    assert result["candidates"][0]["historical_eligibility"] == "not_verified"
    assert not annual_revenue_candidates({}, prepared_filings=[item], company="其他公司")["candidates"]
    assert not annual_revenue_candidates({}, prepared_filings=[item], cutoff=date(2026, 2, 1))["candidates"]


@pytest.mark.parametrize("kind", ["wrong_company", "date_conflict", "unknown_date", "wrong_hash", "missing_document"])
def test_archived_annual_base_checks_owner_dates_and_original_hash(kind):
    from types import SimpleNamespace

    snapshot = snapshot_with(source_value())
    snapshot["financial_analysis"]["reports"][0]["filing_document_id"] = "filing"
    document = SimpleNamespace(sha256="b"*64 if kind == "wrong_hash" else "a"*64,
        meta=SimpleNamespace(company="其他公司" if kind == "wrong_company" else "测试公司",
            date_conflict=kind == "date_conflict", published_at=None if kind == "unknown_date" else date(2026, 3, 1)))
    docs = {} if kind == "missing_document" else {"filing": document}
    result = annual_revenue_candidates(snapshot, company="测试公司", cutoff=date(2026, 4, 1), documents=docs)
    assert not result["candidates"] and result["refusals"]


def test_archived_annual_base_preserves_owner_and_publication_basis():
    from types import SimpleNamespace

    snapshot = snapshot_with(source_value())
    snapshot["financial_analysis"]["reports"][0]["filing_document_id"] = "filing"
    document = SimpleNamespace(sha256="a"*64, meta=SimpleNamespace(company="测试公司", date_conflict=False,
        published_at=date(2026, 3, 1)))
    candidate = annual_revenue_candidates(snapshot, company="测试公司", cutoff=date(2026, 4, 1), documents={"filing": document})["candidates"][0]
    assert candidate["company"] == "测试公司" and candidate["security_id"] == "TEST"
    assert candidate["available_on"] == "2026-03-01"


@pytest.mark.parametrize("changes", [{"base_period_type": "interim"},
    {"base_period_start": "2025-01-01", "base_period_end": "2025-09-30"},
    {"base_period_start": "2025-01-01"}])
def test_api_rejects_interim_or_incomplete_base_scope(changes):
    case = pe_case()
    case.update(changes)
    with pytest.raises(ValueError, match="全年|同时"):
        evaluate_investment_case(case)


def business_case():
    case = pe_case()
    case.update(forecast_mode="business_drivers", target_year=2027,
        base_period_start="2025-01-01", base_period_end="2025-12-31")
    for scenario in case["scenarios"]:
        scenario.update(parent_margins=[".1", ".1"], diluted_shares=["100000000", "110000000"],
            segment_drivers=[{"name": "核心业务", "base_revenue": "600000000",
                "volume_growth_rates": [".1", ".2"], "price_mix_growth_rates": [".02", ".03"], "basis": "隔离量价假设"},
                {"name": "其他业务", "base_revenue": "400000000", "volume_growth_rates": ["0", ".05"],
                "price_mix_growth_rates": ["0", "0"], "basis": "隔离其他业务假设"}])
    return case


def test_segment_volume_price_drives_each_year_and_variable_share_count():
    result = evaluate_investment_case(business_case())
    rows = result["scenarios"][1]["forecast"]
    first = D("600000000")*D("1.1")*D("1.02")+D("400000000")
    second = D("600000000")*D("1.1")*D("1.02")*D("1.2")*D("1.03")+D("400000000")*D("1.05")
    assert D(rows[0]["revenue"]) == first
    assert D(rows[1]["revenue"]) == second
    assert D(rows[1]["diluted_shares"]) == D("110000000")
    assert abs(D(rows[1]["eps"])-second*D(".1")/D("110000000")) < D("1e-25")
    assert len(rows[0]["revenue_components"]) == 2
    assert result["research_layers"]["market_expectations"]["status"] == "not_supplied"


@pytest.mark.parametrize("mutation", ["total", "length", "duplicate"])
def test_business_driver_schedule_must_tie_to_annual_total(mutation):
    case = business_case()
    segments = case["scenarios"][0]["segment_drivers"]
    if mutation == "total":
        segments[0]["base_revenue"] = "500000000"
    elif mutation == "length":
        segments[0]["volume_growth_rates"] = [".1"]
    else:
        segments[1]["name"] = segments[0]["name"]
    with pytest.raises(ValueError):
        evaluate_investment_case(case)


def test_bound_base_revenue_cannot_be_edited_without_detaching_source():
    case = pe_case()
    case["base_revenue_source"] = {"scope": "consolidated", "currency": "CNY", "amount_cny": "900000000",
        "start": "2025-01-01", "end": "2025-12-31"}
    with pytest.raises(ValueError, match="来源不一致"):
        evaluate_investment_case(case)


@pytest.mark.parametrize("extra", [{"company": "其他公司"}, {"security_id": "OTHER"}, {"available_on": "2026-04-01"}])
def test_api_bound_base_preserves_owner_security_and_available_date(extra):
    case = pe_case()
    case["base_revenue_source"] = {"scope": "consolidated", "currency": "CNY", "amount_cny": case["base_revenue"],
        "start": "2025-01-01", "end": "2025-12-31", **extra}
    with pytest.raises(ValueError, match="主体|证券|前视"):
        evaluate_investment_case(case)


def test_condition_price_ceiling_exactly_satisfies_the_binding_policy():
    case = pe_case()
    result = evaluate_investment_case(case)
    ceiling = D(result["decision_rules"]["conditional_research_price_ceiling"])
    values = {s["name"]: D(s["value_per_share"]) for s in result["scenarios"]}
    assert ceiling <= values["base"]/D("1.15")
    assert ceiling <= values["bear"]/D(".75")
    assert result["decision_rules"]["binding_constraint"] == "reward_risk_requirement"


def test_falsifier_trigger_overrides_positive_valuation_without_inventing_observation():
    case = pe_case()
    trigger = {"metric": "全年经营现金/归母净利润", "period": "2026全年", "unit": "倍",
        "operator": "below", "threshold": ".8", "basis": "用户研究阈值，测试假设"}
    case["thesis_triggers"] = [trigger]
    result = evaluate_investment_case(case)
    assert result["decision_rules"]["trigger_checks"][0]["status"] == "needs_observation"
    assert result["view"]["stance"] == "constructive"
    trigger.update(observed_value=".6", observed_on="2026-10-17", observation_source="隔离同口径观测")
    assert evaluate_investment_case(case)["view"]["stance"] == "reunderwrite"
    trigger["observed_on"] = "2026-10-19"
    with pytest.raises(ValueError, match="观测值"):
        evaluate_investment_case(case)


def test_historical_cases_can_reopen_across_sessions_without_recomputation(tmp_path):
    case = pe_case()
    result = evaluate_investment_case(case)
    identifier = save_investment_case(tmp_path, result)
    assert save_investment_case(tmp_path, result) == identifier
    assert load_investment_case(tmp_path, identifier) == result
    assert list_investment_cases(tmp_path)["cases"][0]["id"] == identifier
    assert len(list((tmp_path/"investment-cases").glob("*.json"))) == 1
    path = tmp_path/"investment-cases"/(identifier+".json")
    path.write_bytes(path.read_bytes().replace(b'"price": "10"', b'"price": "20"'))
    with pytest.raises(ValueError, match="散列"):
        load_investment_case(tmp_path, identifier)
    assert list_investment_cases(tmp_path)["issues"]
    with pytest.raises(ValueError):
        load_investment_case(tmp_path, "../anything")


def test_historical_case_rejects_fake_inner_calculation_digest(tmp_path):
    value = evaluate_investment_case(pe_case())
    value["view"]["stance"] = "forged"
    with pytest.raises(ValueError, match="计算记录"):
        save_investment_case(tmp_path, value)


def isolated_page(path):
    from datetime import date
    from pathlib import Path
    from types import SimpleNamespace

    from viewpoint_archive.investment_page import investment_page

    class Archive:
        root = Path(path)
        def runs(self):
            return [{"id": "isolated", "status": "completed"}]
        def read(self, identifier):
            return {"id": "isolated", "status": "completed", "new_document_id": "new",
                "investment_research": {"research_focus": "隔离样例", "operating": [], "market_context": {}}}
        def documents(self):
            return [SimpleNamespace(id="new", meta=SimpleNamespace(company="隔离公司", published_at=date(2026, 4, 4)))]
    investment_page(Archive())


def test_page_submits_eps_case_then_reopens_it_in_a_fresh_browser_session(tmp_path):
    from streamlit.testing.v1 import AppTest

    at = AppTest.from_function(isolated_page, args=(str(tmp_path),)).run(timeout=20)
    assert not at.exception
    def number(label, value):
        next(w for w in at.number_input if w.label.startswith(label)).set_value(value)
    def text(label, value):
        next(w for w in at.text_input if w.label.startswith(label)).set_value(value)
    number("价格基准", 10.0)
    next(w for w in at.date_input if w.label.startswith("价格所属日期")).set_value(date(2026, 4, 4))
    text("证券代码", "TEST")
    text("价格来源", "隔离价格出处")
    text("股本依据", "隔离预测EPS稀释股数口径")
    for w in at.text_area:
        w.set_value("隔离测试依据，非真实公司预测")
    for label, eps, pe in (("悲观", .8, 10.0), ("基准", 1.1, 12.0), ("乐观", 1.4, 15.0)):
        number(label+"目标年EPS", eps)
        number(label+"合理PE", pe)
        text(label+"：需求", "隔离情景依据")
    next(w for w in at.checkbox if w.label.startswith("PE来自独立")).check()
    next(w for w in at.checkbox if w.label.startswith("我已逐项确认")).check()
    next(w for w in at.button if w.label.startswith("计算预测")).click().run(timeout=20)
    assert not at.exception
    assert not at.error, [w.value for w in at.error]
    cases = list_investment_cases(tmp_path)["cases"]
    assert len(cases) == 1
    fresh = AppTest.from_function(isolated_page, args=(str(tmp_path),)).run(timeout=20)
    next(w for w in fresh.selectbox if w.label == "重开已保存估值案例").set_value(cases[0]["id"]).run(timeout=20)
    assert not fresh.exception
    assert not fresh.error
    assert any("条件性正面" in w.value for w in fresh.subheader)


def test_canonical_digest_matches_legacy_case_proof():
    result = evaluate_investment_case(pe_case())
    proof = result.pop("calculation_sha256")
    assert snapshot_digest(result) == proof
