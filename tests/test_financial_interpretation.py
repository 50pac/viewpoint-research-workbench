import copy
import json
from decimal import Decimal

import pytest
from test_financial_dimensions import report

from viewpoint_archive.financial_dimensions import _dimension_numeric
from viewpoint_archive.financial_interpretation import build_financial_interpretation


def bundle(result):
    return {"reports": [{"document_id": "financial-original", "filing_id": result.filing_id,
        "source_sha256": result.pdf_sha256, "dimensions": result.model_dump(mode="json")} ]}


def by_key(result):
    return {row["key"]: row for row in result["conclusions"]}


def test_source_bound_relationships_explain_facts_and_changes_without_mutating(tmp_path):
    data = bundle(report(tmp_path))
    before = json.dumps(data, ensure_ascii=False, sort_keys=True)
    result = build_financial_interpretation(data)
    assert json.dumps(data, ensure_ascii=False, sort_keys=True) == before
    findings = by_key(result)
    assert len(findings) == 7
    assert "40.00%" in findings["gross_margin_relationship"]["conclusion"]
    assert "44.44%" in findings["gross_margin_relationship"]["conclusion"]
    assert len(result["gaps"]) == 1
    assert any("扣非归母净利润" in item for item in result["gaps"][0]["missing_evidence"])
    assert findings["profit_relationship"]["category"] == "confirmed_change"
    assert "8.89%" in findings["profit_relationship"]["conclusion"]
    assert "10.00%" in findings["profit_relationship"]["conclusion"]
    assert findings["cash_profit_support"]["category"] == "verified_fact"
    assert "1.20倍" in findings["cash_profit_support"]["conclusion"]
    assert findings["trade_working_capital"]["category"] == "confirmed_change"
    assert findings["trade_working_capital"]["calculations"][0]["result"] == "20"
    assert "37.04%" in findings["dupont_relationship"]["conclusion"]
    assert all(r["inputs"] and r["evidence"] and r["calculations"] for r in findings.values())
    assert all("物理第" in e["description"] for r in findings.values() for e in r["evidence"])
    assert result["project_model_calls"] == 0


def test_missing_cells_form_one_gap_summary_but_preserve_available_relationships(tmp_path):
    data = bundle(report(tmp_path, missing_inventory=True))
    result = build_financial_interpretation(data)
    assert len(result["gaps"]) == 1
    assert "期末存货" in result["gaps"][0]["missing_evidence"]
    assert "cash_profit_support" in by_key(result)
    assert "liquidity_composition" not in by_key(result)
    assert all(row["status"] == "calculated" for row in result["conclusions"])
    assert not any(row["category"] == "possible_change" for row in result["conclusions"])


@pytest.mark.parametrize("sign", ["负数", "“－”号", "“—”号"])
def test_contract_and_impairment_relationships_require_bound_cells_and_sign_qualifier(tmp_path, sign):
    data = bundle(report(tmp_path, contract_row=("合同资产", "200", "100"),
                         impairment_row=(f"信用减值损失（损失以{sign}填列）", "-30", "5")))
    before = copy.deepcopy(data)
    result = by_key(build_financial_interpretation(data))
    contracts = result["contract_asset_occupation"]
    assert [item["result"] for item in contracts["calculations"][:3]] == ["260", "140", "120"]
    assert "不同时间基准" in contracts["business_meaning"]
    assert "不等于逾期" in contracts["limitations"][0]
    impairment = result["credit_impairment_change"]
    assert impairment["calculations"][0]["result"] == "-35"
    assert "负数为损失" in impairment["conclusion"] and impairment["inputs"]
    assert data == before


def test_impairment_sign_unknown_does_not_invent_profit_direction(tmp_path):
    result = build_financial_interpretation(bundle(report(tmp_path,
        impairment_row=("信用减值损失", "30", "5"))))
    assert "credit_impairment_change" not in by_key(result)
    assert any("正负号" in angle["reason"] for gap in result["gaps"] for angle in gap.get("affected_angles", []))


def test_unvalidated_numeric_mutation_is_not_used_and_refusal_is_local(tmp_path):
    data = bundle(report(tmp_path))
    for value in data["reports"][0]["dimensions"]["values"]:
        if value["metric"] == "consolidated_net_profit":
            value["amount_cny"] = "999999999"
    result = build_financial_interpretation(data)
    findings = by_key(result)
    assert "profit_relationship" not in findings and "cash_profit_support" not in findings
    assert "cash_investment_cover" in findings and "liquidity_composition" in findings
    assert "999999999" not in " ".join(row["conclusion"] for row in result["conclusions"])


def test_parent_scope_and_other_source_are_never_joined(tmp_path):
    parent = build_financial_interpretation(bundle(report(tmp_path, scope="母公司")))
    assert not parent["conclusions"] and len(parent["gaps"]) == 1
    data = bundle(report(tmp_path))
    for value in data["reports"][0]["dimensions"]["values"]:
        if value["metric"] == "consolidated_net_profit":
            value["pdf_sha256"] = "b" * 64
    result = build_financial_interpretation(data)
    assert "cash_profit_support" not in by_key(result)
    assert "cash_investment_cover" in by_key(result)


def test_adjustment_conflict_does_not_mix_and_does_not_reclassify(tmp_path):
    data = bundle(report(tmp_path))
    raw = data["reports"][0]
    for value in raw["dimensions"]["values"]:
        # A source-bound bundle may validly contain a restated original; a
        # different status on the other input still refuses the relationship.
        if value["metric"] == "consolidated_net_profit":
            value["statement"] = "bound_bundle"
            value["adjustment"] = "restated"
    result = build_financial_interpretation(data)
    assert "profit_relationship" not in by_key(result)
    assert "cash_investment_cover" in by_key(result)
    assert any("调整" in angle["reason"] for gap in result["gaps"] for angle in gap.get("affected_angles", []))


def _replace_bundle_amount(data, metric, amount, *, year=2025):
    for value in data["reports"][0]["dimensions"]["values"]:
        if value["metric"] != metric or not value["start"].startswith(str(year)):
            continue
        value.update(statement="bound_bundle", raw_value=str(amount), original_decimal=str(amount),
                     amount_cny=str(amount))
        for evidence in value["evidence"]:
            if evidence["role"] == "value":
                evidence["exact_text"] = str(amount)


@pytest.mark.parametrize("base", [0, -20])
def test_nonpositive_profit_base_uses_amounts_without_false_growth(tmp_path, base):
    data = bundle(report(tmp_path))
    _replace_bundle_amount(data, "consolidated_net_profit", base, year=2024)
    _replace_bundle_amount(data, "consolidated_net_profit", 0)
    result = build_financial_interpretation(data)
    findings = by_key(result)
    assert "基期非正" in findings["profit_relationship"]["conclusion"]
    assert not any("本期合并净利润÷上年同期合并净利润" in c["formula"]
                   for c in findings["profit_relationship"]["calculations"])
    assert not any(c["unit"] == "倍" for c in findings["cash_profit_support"]["calculations"])


def test_q3_is_not_annualised_and_previous_fy_never_becomes_prior_q3(tmp_path):
    data = bundle(report(tmp_path))
    raw = data["reports"][0]
    raw["filing_id"] = raw["dimensions"]["filing_id"] = "600001-2025Q3"
    for value in raw["dimensions"]["values"]:
        value["filing_id"] = "600001-2025Q3"
        value["statement"] = "bound_bundle"
        if value["end"] == "2025-12-31":
            value["end"] = "2025-09-30"
            if value["temporal"] == "instant":
                value["start"] = "2025-09-30"
    result = build_financial_interpretation(data)
    findings = by_key(result)
    assert "profit_relationship" not in findings
    assert findings["dupont_relationship"]["period"] == "2025年1—9月"
    assert "期间不年化" in findings["dupont_relationship"]["limitations"][0]
    assert any("上年同期营业收入" in g["missing_evidence"] for g in result["gaps"])


def test_duplicate_same_amount_evidence_is_deduplicated_but_conflict_is_refused(tmp_path):
    data = bundle(report(tmp_path))
    values = data["reports"][0]["dimensions"]["values"]
    candidate = next(v for v in values if v["metric"] == "revenue" and v["start"].startswith("2025"))
    duplicate = copy.deepcopy(candidate)
    duplicate["observation_id"] = "duplicate-same-original"
    values.append(duplicate)
    assert len(build_financial_interpretation(data)["conclusions"]) == 7
    duplicate["statement"] = "bound_bundle"
    duplicate["adjustment"] = "restated"
    result = build_financial_interpretation(data)
    assert "profit_relationship" not in by_key(result)
    assert "cash_investment_cover" in by_key(result)


@pytest.mark.parametrize("raw,expected", [
    ("−1,234.50", Decimal("-1234.50")), ("－1，234.50", Decimal("-1234.50")),
    ("（1，234.50）", Decimal("-1234.50")), ("1，234.50", Decimal("1234.50")),
])
def test_typographical_numeric_forms_keep_exact_value(raw, expected):
    assert _dimension_numeric(raw) == ("numeric", expected)


@pytest.mark.parametrize("raw", ["1 234.50", "1,23.50", "−-1", "1,000 2,000", "12，34", "−"])
def test_typographical_recovery_does_not_join_columns_or_invent_zero(raw):
    state, number = _dimension_numeric(raw)
    assert state != "numeric" and number is None


def test_negative_capex_requires_proved_deduction_presentation(tmp_path):
    data = bundle(report(tmp_path, capex="-30"))
    result = build_financial_interpretation(data)
    assert "cash_investment_cover" not in by_key(result)
    assert "cash_profit_support" in by_key(result)


def test_native_statement_typographical_comma_retains_original_cell(tmp_path):
    source = report(tmp_path, cost_row=("营业成本", "1，600", "1，500"))
    costs = [v for v in source.values if v.metric == "cost_of_sales"]
    assert {v.raw_value for v in costs} == {"1，600", "1，500"}
    assert {v.amount_cny for v in costs} == {Decimal(1600), Decimal(1500)}
    turnover = next(d for d in source.dimensions if d.key == "inventory_days")
    assert turnover.status == "calculated"
    assert "原格1600" in turnover.substituted_formula
    assert all(any(p.exact_text == v.raw_value and p.role == "value" for p in v.evidence) for v in costs)


def test_single_relationship_is_never_called_a_change_without_comparison(tmp_path):
    data = bundle(report(tmp_path))
    result = build_financial_interpretation(data)
    for row in result["conclusions"]:
        if row["key"] not in {"profit_relationship", "trade_working_capital", "gross_margin_relationship"}:
            assert row["category"] == "verified_fact"
    assert build_financial_interpretation({})["conclusions"] == []
