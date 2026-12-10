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


def test_interpretation_uses_the_same_printed_opening_balance_as_ratio_calculation(tmp_path):
    from test_financial_dimensions_annual import result

    data = bundle(result(tmp_path, balance_header=("项目", "2025年12月31日", "2025年1月1日")))
    frozen = copy.deepcopy(data)
    finding = by_key(build_financial_interpretation(data))["dupont_relationship"]
    assert any(value["end"] == "2025-01-01" for value in finding["inputs"])
    assert finding["status"] == "calculated"
    assert data == frozen


def cash_bridge_rows(**changes):
    rows={"investing_cash_flow":("-130","-120"),"financing_cash_flow":("30","25"),
          "fx_cash_effect":("-5","-3"),"cash_net_change":("15","2")}
    rows.update(changes)
    return rows


def test_cash_bridge_reconciles_native_rows_and_explains_financing_dependency(tmp_path):
    data=bundle(report(tmp_path,cash_bridge=cash_bridge_rows()))
    frozen=copy.deepcopy(data)
    item=by_key(build_financial_interpretation(data))["cash_movement_bridge"]
    assert {key:item["reconciliation"][key] for key in ("status","computed_total_cny","reported_net_change_cny","difference_cny")}=={"status":"matched","computed_total_cny":"15",
        "reported_net_change_cny":"15","difference_cny":"0"}
    assert item["reconciliation"]["tolerance_cny"]=="2.5"
    assert len(item["inputs"])==5 and len(item["evidence"])==5
    assert all(value["scope"]=="consolidated" and value["statement"]=="cash_flow" for value in item["inputs"])
    assert "依赖筹资净流入" in item["business_meaning"]
    assert "不等于新增债务" in "".join(item["limitations"])
    assert item["status"]=="calculated" and item["category"]=="verified_fact"
    assert data==frozen


def bank_word_cash_bundle(*, cross_table=False):
    from test_financial_bank_statements import SHA, cash_page, profile

    from viewpoint_archive._financial_words import _recipe
    from viewpoint_archive.financial_bank_statements import _derive_statement
    from viewpoint_archive.financial_dimensions import DimensionValue, FinancialDimensions

    values, _ = _derive_statement({7: cash_page(7), 8: cash_page(8, continuation=True)},
        _recipe(), SHA, "600001-2026H1", profile(), 7)
    if cross_table:
        second, _ = _derive_statement({9: cash_page(9), 10: cash_page(10, continuation=True)},
            _recipe(), SHA, "600001-2026H1", profile(), 9)
        replacement = {v["metric"]: v for v in second if v["end"] == "2026-06-30"}
        values = [replacement[v["metric"]] if v["metric"] == "fx_cash_effect" and v["end"] == "2026-06-30"
                  else v for v in values]
    dimensions = FinancialDimensions(filing_id="600001-2026H1", pdf_sha256=SHA, rules_sha256="b" * 64,
        values=tuple(DimensionValue.model_validate(v) for v in values))
    return {"reports": [{"document_id": "bank", "filing_id": "600001-2026H1", "source_sha256": SHA,
        "analysis_profile": profile(), "dimensions": dimensions.model_dump(mode="json")}]}


def test_bank_v2_word_cash_bridge_reconciles_same_table_and_preserves_industry_boundary():
    data = bank_word_cash_bundle()
    before = copy.deepcopy(data)
    result = build_financial_interpretation(data)
    item = by_key(result)["cash_movement_bridge"]
    assert item["reconciliation"]["status"] == "matched"
    assert Decimal(item["reconciliation"]["difference_cny"]) == 0
    assert Decimal(item["reconciliation"]["reported_net_change_cny"]) == -5000000
    assert len(item["inputs"]) == 5
    assert all(value["statement"] == "word_statement" and value["scope"] == "consolidated" for value in item["inputs"])
    assert "不以经营现金流相对利润的倍数" in item["business_meaning"]
    assert all(row["unit"] == "百万元" for row in item["reconciliation"]["rounding_inputs"])
    assert "cash_profit_support" not in by_key(result)
    assert data == before


def test_bank_word_cash_bridge_cannot_mix_two_independently_valid_statement_tables():
    data = bank_word_cash_bundle(cross_table=True)
    result = build_financial_interpretation(data)
    assert "cash_movement_bridge" not in by_key(result)
    assert any("同一合并现金流量表" in angle["reason"] for gap in result["gaps"] for angle in gap["affected_angles"])


@pytest.mark.parametrize("change", ["unknown_profile", "old_word_recipe", "wrong_source", "wrong_table", "wrong_period", "wrong_title"])
def test_bank_word_cash_bridge_requires_typed_original_scope_period_table_and_kind(change):
    data = bank_word_cash_bundle()
    row = data["reports"][0]
    value = next(v for v in row["dimensions"]["values"] if v["metric"] == "fx_cash_effect" and v["end"] == "2026-06-30")
    if change == "unknown_profile":
        row.pop("analysis_profile")
    elif change == "old_word_recipe":
        value["word_proof"]["schema_version"] = "four-column-word-dimensions-v1"
    elif change == "wrong_source":
        value["pdf_sha256"] = "b" * 64
    elif change == "wrong_table":
        value["row"]["table_id"] = "other-table"
    elif change == "wrong_period":
        value["start"] = "2026-02-01"
    else:
        next(p for p in value["evidence"] if p["role"] == "continuation")["exact_text"] = "未经审计合并利润表"
    assert "cash_movement_bridge" not in by_key(build_financial_interpretation(data))


def test_cash_bridge_keeps_original_difference_as_conflict(tmp_path):
    data=bundle(report(tmp_path,cash_bridge=cash_bridge_rows(cash_net_change=("19","2"))))
    item=by_key(build_financial_interpretation(data))["cash_movement_bridge"]
    assert item["status"]==item["category"]=="conflict"
    assert item["reconciliation"]["difference_cny"]=="-4"
    assert "未闭合" in item["business_meaning"]
    assert "不认定" in item["business_meaning"]
    assert len(item["inputs"])==5


@pytest.mark.parametrize("unit,net,expected_difference,expected_tolerance",[
    ("万元","15.01","-100.00","5200.000"),
    ("元","15.01","-0.01","0.520"),
])
def test_cash_bridge_disclosed_rounding_keeps_difference_and_traceable_bounds(tmp_path,unit,net,expected_difference,expected_tolerance):
    rows=cash_bridge_rows(investing_cash_flow=("-130.00","-120.00"),financing_cash_flow=("30.00","25.00"),
        fx_cash_effect=("-5.00","-3.00"),cash_net_change=(net,"2.00"))
    data=bundle(report(tmp_path,unit=f"单位：{unit} 币种：人民币",cash_bridge=rows))
    item=by_key(build_financial_interpretation(data))["cash_movement_bridge"]
    proof=item["reconciliation"]
    assert item["status"]==proof["status"]=="rounded"
    assert Decimal(proof["difference_cny"])==Decimal(expected_difference)
    assert Decimal(proof["tolerance_cny"])==Decimal(expected_tolerance)
    assert len(proof["rounding_inputs"])==5
    ocf=next(row for row in proof["rounding_inputs"] if row["metric"]=="operating_cash_flow")
    assert ocf["raw_value"]=="120" and ocf["display_decimal_places"]==0
    assert ocf["unit"]==unit
    assert "不认定原表精确闭合" in item["conclusion"]
    assert "不证明差额必然来自四舍五入" in proof["rounding_assumption"]


def test_cash_bridge_near_zero_non_financing_sign_is_not_forced(tmp_path):
    rows=cash_bridge_rows(investing_cash_flow=("-120.01","-120.00"),financing_cash_flow=("30.00","25.00"),
        fx_cash_effect=("0.00","-3.00"),cash_net_change=("29.99","2.00"))
    item=by_key(build_financial_interpretation(bundle(report(tmp_path,cash_bridge=rows))))["cash_movement_bridge"]
    assert item["reconciliation"]["status"]=="matched"
    assert "符号存在不确定性" in item["business_meaning"]
    assert "不能强称" in item["business_meaning"]


def test_cash_bridge_real_zero_is_distinct_from_missing_fx_row(tmp_path):
    zero=cash_bridge_rows(investing_cash_flow=("-20","-10"),financing_cash_flow=("0","0"),
        fx_cash_effect=("0","0"),cash_net_change=("100","90"))
    item=by_key(build_financial_interpretation(bundle(report(tmp_path,cash_bridge=zero))))["cash_movement_bridge"]
    assert item["reconciliation"]["status"]=="matched"
    assert "没有筹资净流入" in item["business_meaning"]
    zero.pop("fx_cash_effect")
    result=build_financial_interpretation(bundle(report(tmp_path,cash_bridge=zero)))
    assert "cash_movement_bridge" not in by_key(result)
    assert any("汇率变动" in missing for gap in result["gaps"] for missing in gap["missing_evidence"])


def test_legacy_sources_without_bridge_rows_do_not_gain_empty_bridge_gap(tmp_path):
    result=build_financial_interpretation(bundle(report(tmp_path)))
    assert "cash_movement_bridge" not in by_key(result)
    assert not any("现金变动" in item["title"] for gap in result["gaps"] for item in gap.get("affected_angles",[]))


def test_all_corrupted_bridge_inputs_remain_a_visible_verification_gap(tmp_path):
    data=bundle(report(tmp_path,cash_bridge=cash_bridge_rows()))
    for raw in data["reports"][0]["dimensions"]["values"]:
        if raw["metric"] in {"investing_cash_flow","financing_cash_flow","fx_cash_effect","cash_net_change"}:
            raw["pdf_sha256"]="b"*64
    result=build_financial_interpretation(data)
    assert "cash_movement_bridge" not in by_key(result)
    assert any("现金变动" in angle["title"] and "来源验证" in angle["reason"]
        for gap in result["gaps"] for angle in gap.get("affected_angles",[]))


@pytest.mark.parametrize("mutation",[{"pdf_sha256":"b"*64},{"end":"2025-06-30"},
    {"scope":"parent"},{"statement":"bound_bundle","adjustment":"restated"}])
def test_cash_bridge_does_not_join_other_source_period_scope_or_adjustment(tmp_path,mutation):
    data=bundle(report(tmp_path,cash_bridge=cash_bridge_rows()))
    for raw in data["reports"][0]["dimensions"]["values"]:
        if raw["metric"]=="fx_cash_effect" and raw["start"].startswith("2025"):
            raw.update(mutation)
    result=build_financial_interpretation(data)
    assert "cash_movement_bridge" not in by_key(result)
    assert "cash_investment_cover" in by_key(result)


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
