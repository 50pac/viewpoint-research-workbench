"""Adversarial cases for preventing actual/forecast and scope contamination."""
from copy import deepcopy

import pytest
from test_fact_registry import sample
from test_shared_evidence import bind_text, growth_sample

from viewpoint_archive.domain import Quote, verify_quote
from viewpoint_archive.fact_registry import attach_fact_checks
from viewpoint_archive.shared_evidence import (
    attach_shared_evidence,
    chart_series_eligible,
    is_forecast_period,
    verify_shared_evidence,
)


@pytest.mark.parametrize("text,reason", [
    ("公司2025年营业收入110亿美元，同比增长10%。", "foreign_currency"),
    ("公司2025年营业收入110亿港元，同比增长10%。", "foreign_currency"),
    ("以美元计公司2025年营业收入110亿元，同比增长10%。", "foreign_currency"),
    ("预计公司2025年营业收入110亿元，同比增长10%。", "forecast_or_conditional_text"),
    ("假设需求恢复，公司2025年营业收入110亿元，同比增长10%。", "forecast_or_conditional_text"),
    ("公司2024年营业收入110亿元，同比增长10%。", "quoted_period_mismatch"),
    ("公司2025年上半年营业收入110亿元，同比增长10%。", "quoted_period_mismatch"),
    ("公司Q4营业收入110亿元，同比增长10%。", "quoted_period_missing"),
    ("公司2025年9月30日营业收入110亿元，同比增长10%。", "quoted_period_missing"),
    ("公司2025年第四季度累计营业收入110亿元，同比增长10%。", "quoted_period_missing"),
])
def test_verified_text_constraints_override_mistagged_fact_claim(text, reason):
    snapshot, docs = growth_sample()
    bind_text(snapshot, docs, text)
    attach_shared_evidence(snapshot, docs)
    finding = snapshot["findings"][0]
    assert finding["shared_fact_checks"] == []
    assert finding["shared_fact_blocks"][0]["reason_code"] == reason
    assert finding["shared_fact_blocks"][0]["blocked_components"] == ["numeric_level", "year_on_year"]
    verify_shared_evidence(snapshot, docs)


def test_adjacent_other_metric_growth_does_not_belong_to_revenue():
    snapshot, docs = growth_sample()
    bind_text(snapshot, docs, "公司2025年营业收入110亿元，研发费用同比增长10%。")
    attach_shared_evidence(snapshot, docs)
    finding = snapshot["findings"][0]
    assert [(c["component"], c["status"]) for c in finding["shared_fact_checks"]] == [("numeric_level", "supported")]
    assert finding["shared_fact_blocks"][0]["blocked_components"] == ["year_on_year"]
    assert finding["shared_fact_blocks"][0]["reason_code"] == "growth_not_bound_to_metric"


@pytest.mark.parametrize("label", ["2025E", "2025F", "2025Q4E", "2025年E", "2025H1F", "E2025", "预测2025年", "forecast", "预计"])
def test_forecast_period_marker_is_not_lost_in_normalization(label):
    assert is_forecast_period(label)
    snapshot, docs = growth_sample()
    observation = snapshot["chart_review"]["observations"][0]
    observation["series"][0]["points"] = [{"period": label, "value": "110", "read_method": "data_label", "approximate": False}]
    attach_shared_evidence(snapshot, docs)
    assert not observation.get("registered_point_checks")
    assert observation["registered_point_blocks"][0]["reason_code"] == "forecast_point"


@pytest.mark.parametrize("label", ["2025FY", "2025年", "2025Q4", "2025H1", "2025Q1-Q3", "actual"])
def test_actual_period_marker_is_not_treated_as_forecast(label):
    assert not is_forecast_period(label)


@pytest.mark.parametrize("name", ["海外营业收入", "白酒收入", "北美收入", "冰箱营业收入", "收入（线上）", "公司分部收入"])
def test_unproven_business_series_does_not_reuse_whole_company_revenue(name):
    snapshot, docs = growth_sample()
    observation = snapshot["chart_review"]["observations"][0]
    observation["series"][0]["name"] = name
    attach_shared_evidence(snapshot, docs)
    assert not observation.get("registered_point_checks")
    assert observation["registered_point_blocks"][0]["reason_code"] == "series_not_issuer_actual"


def test_region_only_in_chart_title_still_blocks_company_total_reuse():
    snapshot, docs = growth_sample()
    observation = snapshot["chart_review"]["observations"][0]
    observation["title"] = "北美收入变化"
    attach_shared_evidence(snapshot, docs)
    assert not observation.get("registered_point_checks")


def test_exact_issuer_name_is_not_confused_with_a_country_or_business_segment():
    assert chart_series_eligible({"metric": "revenue", "name": "中国中免营业收入",
        "chart_title": "图1：中国中免营业收入及增速情况", "issuer_company": "中国中免", "unit": "亿元"})
    assert not chart_series_eligible({"metric": "revenue", "name": "中国中免白酒收入",
        "chart_title": "中国中免白酒收入", "issuer_company": "中国中免", "unit": "亿元"})
    assert chart_series_eligible({"metric": "revenue", "name": "营业收入", "chart_title": "图1：2025年度公司营业收入变化", "unit": "亿元"})


def test_real_quarterly_gross_margin_heading_is_eligible_but_undefined_net_margin_is_not():
    title = "图6：公司单季度毛利率及净利率"
    assert chart_series_eligible({"name": "毛利率", "metric": "gross_margin", "chart_title": title, "unit": "%"})
    assert chart_series_eligible({"name": "单季度毛利率", "metric": "gross_margin", "chart_title": title, "unit": "%"})
    assert not chart_series_eligible({"name": "净利率", "metric": "consolidated_net_margin", "chart_title": title, "unit": "%"})


@pytest.mark.parametrize("text", [
    "公司2025年营业收入110亿元，同比增长10%，预计明年需求恢复。",
    "公司2025年营业收入110亿元，收入表现低于预期。",
])
def test_actual_amount_is_not_rejected_only_for_a_later_outlook_or_expectation_comparison(text):
    snapshot, docs = growth_sample()
    bind_text(snapshot, docs, text)
    attach_shared_evidence(snapshot, docs)
    checks = snapshot["findings"][0]["shared_fact_checks"]
    assert any(c["component"] == "numeric_level" and c["status"] == "supported" for c in checks)


@pytest.mark.parametrize("qualifier", ["（预计值）", "，以上为假设情景", "，上述数值为预测值"])
def test_backward_forecast_qualifier_does_not_certify_an_actual_number(qualifier):
    snapshot, docs = growth_sample()
    bind_text(snapshot, docs, "公司2025年营业收入110亿元"+qualifier+"。")
    attach_shared_evidence(snapshot, docs)
    assert snapshot["findings"][0]["shared_fact_checks"] == []
    assert snapshot["findings"][0]["shared_fact_blocks"][0]["reason_code"] == "forecast_or_conditional_text"


@pytest.mark.parametrize("change,reason", [
    ({"nature": "forecast"}, "forecast_point"),
    ({"is_actual": False}, "forecast_point"),
    ({"currency": "USD"}, "point_scope_mismatch"),
    ({"scope": "segment"}, "point_scope_mismatch"),
    ({"metric": "parent_profit"}, "point_metric_mismatch"),
    ({"unit": "百万元"}, "point_unit_mismatch"),
    ({"period": "2025Q4"}, "point_interval_mismatch"),
])
def test_point_definition_must_match_the_actual_series(change, reason):
    snapshot, docs = growth_sample()
    observation = snapshot["chart_review"]["observations"][0]
    observation["series"][0]["points"] = [{"period": "2025FY", "value": "110", "read_method": "data_label", "approximate": False, **change}]
    attach_shared_evidence(snapshot, docs)
    assert not observation.get("registered_point_checks")
    assert observation["registered_point_blocks"][0]["reason_code"] == reason


def test_approximate_point_requires_a_valid_interval_containing_its_own_reading():
    snapshot, docs = growth_sample()
    observation = snapshot["chart_review"]["observations"][0]
    observation["series"][0]["points"] = [{"period": "2025FY", "value": "120", "read_method": "axis_estimate",
        "approximate": True, "lower": "109", "upper": "111"}]
    attach_shared_evidence(snapshot, docs)
    assert not observation.get("registered_point_checks")
    assert observation["registered_point_blocks"][0]["reason_code"] == "invalid_visual_range"


def test_chart_source_pdf_version_must_match_the_frozen_report():
    snapshot, docs = growth_sample()
    observation = snapshot["chart_review"]["observations"][0]
    observation["source"]["pdf_sha256"] = "another-pdf"
    attach_shared_evidence(snapshot, docs)
    assert not observation.get("registered_point_checks")
    assert observation["registered_point_blocks"][0]["reason_code"] == "chart_source_version_mismatch"


def test_hard_block_withdraws_legacy_level_override_but_preserves_original_model_assessment():
    snapshot, docs = growth_sample()
    bind_text(snapshot, docs, "预计公司2025年营业收入110亿元，同比增长10%。")
    attach_fact_checks(snapshot, docs)
    finding = snapshot["findings"][0]
    original = deepcopy(finding["evidence"][0]["model_assessment"])
    frozen_checks = deepcopy(finding["fact_checks"])
    assert finding["evidence"][0]["status"] == "supports"
    attach_shared_evidence(snapshot, docs)
    evidence = finding["evidence"][0]
    assert finding["fact_checks"] == frozen_checks
    assert evidence["model_assessment"] == original
    assert evidence["status"] == original["status"] == "insufficient"
    assert "fact_reuse" not in evidence
    assert "forecast_or_conditional_text" in evidence["fact_reuse_block"]["reason_codes"]
    assert "未认证本期数字" in evidence["explanation"]
    verify_shared_evidence(snapshot, docs)
    again = deepcopy(snapshot)
    attach_shared_evidence(again, docs)
    assert again == snapshot


@pytest.mark.parametrize("tamper", ["blocks", "status", "reuse", "block_note"])
def test_hard_blocks_and_legacy_withdrawal_are_verified(tamper):
    snapshot, docs = growth_sample()
    bind_text(snapshot, docs, "预计公司2025年营业收入110亿元，同比增长10%。")
    attach_fact_checks(snapshot, docs)
    attach_shared_evidence(snapshot, docs)
    finding = snapshot["findings"][0]
    if tamper == "blocks":
        finding["shared_fact_blocks"] = []
    elif tamper == "status":
        finding["evidence"][0]["status"] = "supports"
    elif tamper == "reuse":
        finding["evidence"][0]["fact_reuse"] = {"status": "level_supported"}
    else:
        finding["evidence"][0].pop("fact_reuse_block")
    with pytest.raises(ValueError, match="统一证据"):
        verify_shared_evidence(snapshot, docs)


def test_missing_nonempty_chart_checks_cannot_hide_a_supported_point():
    snapshot, docs = growth_sample()
    attach_shared_evidence(snapshot, docs)
    snapshot["chart_review"]["observations"][0].pop("registered_point_checks")
    with pytest.raises(ValueError, match="统一证据"):
        verify_shared_evidence(snapshot, docs)


def test_missing_empty_chart_fields_remain_compatible_without_rewriting_visual_packet():
    snapshot, docs = growth_sample()
    observation = snapshot["chart_review"]["observations"][0]
    observation["series"] = []
    attach_shared_evidence(snapshot, docs)
    assert "registered_point_checks" not in observation
    assert "registered_point_blocks" not in observation
    verify_shared_evidence(snapshot, docs)


@pytest.mark.parametrize("text", [
    "公司2025年实现营收3023.5亿 /+5.7%，归母净利润195.5亿/+4.4%，扣非归母净利润186.0亿/+4.5%。",
    "公司2025年扣非归母净利润186.0亿元，归母净利润195.5亿元。",
])
def test_full_accounting_metric_owns_amount_even_when_deducted_profit_is_mentioned_first(text):
    snapshot, docs = growth_sample()
    comparison = snapshot["financial_analysis"]["reports"][0]["analysis"]["comparisons"][0]
    comparison["current"].update(metric="parent_profit", amount_cny="19550000000")
    comparison["prior"]["metric"] = "parent_profit"
    claim = snapshot["findings"][0]["new"]["claim"]
    claim.update(metric="归母净利润", raw_metric="归母净利润")
    bind_text(snapshot, docs, text)
    attach_shared_evidence(snapshot, docs)
    finding = snapshot["findings"][0]
    check = next(c for c in finding["shared_fact_checks"] if c["component"] == "numeric_level")
    assert check["status"] == "supported" and check["reported_display"] == "195.5"
    assert check["value_binding_quote"]["text"].startswith("归母净利润195.5")
    assert not any(b["reason_code"] == "metric_mentions_ambiguous" for b in finding["shared_fact_blocks"])
    verify_shared_evidence(snapshot, docs)


def test_genuine_repeated_parent_profit_values_remain_ambiguous():
    snapshot, docs = growth_sample()
    snapshot["findings"][0]["new"]["claim"].update(metric="归母净利润", raw_metric="归母净利润")
    bind_text(snapshot, docs, "公司2025年归母净利润195.5亿元，归母净利润196亿元。")
    attach_shared_evidence(snapshot, docs)
    assert snapshot["findings"][0]["shared_fact_checks"] == []
    assert snapshot["findings"][0]["shared_fact_blocks"][0]["reason_code"] == "metric_mentions_ambiguous"


def quarterly_context_sample(antecedent):
    snapshot, docs = sample()
    snapshot["findings"] = [snapshot["findings"][1]]
    quarter = "Q4毛利率同比-5.1pct至24.8%，受原材料上涨拖累。"
    text = antecedent + quarter
    bind_text(snapshot, docs, text)
    snapshot["findings"][0]["new"]["verified_quote"] = verify_quote(
        Quote(document_id="research", page=1, text=quarter), docs).model_dump(mode="json")
    return snapshot, docs


def test_quarter_year_can_be_source_bound_to_same_sentence_same_metric_annual_antecedent():
    snapshot, docs = quarterly_context_sample("同口径下，公司2025年毛利率同比-1.1pct至26.7%；")
    attach_shared_evidence(snapshot, docs)
    check = snapshot["findings"][0]["shared_fact_checks"][0]
    assert (check["component"], check["status"], check["period"]) == ("numeric_level", "supported", "2025Q4")
    binding = check["period_binding"]
    assert binding["method"] == "same_sentence_explicit_year_and_quarter"
    assert "公司2025年毛利率" in binding["quote"]["text"]
    assert "Q4毛利率" in binding["quote"]["text"]
    assert "同比" in check["unproven_components"][0] or any("同比" in x for x in check["unproven_components"])
    verify_shared_evidence(snapshot, docs)
    check["period_binding"]["period"] = "2024Q4"
    with pytest.raises(ValueError):
        verify_shared_evidence(snapshot, docs)


@pytest.mark.parametrize("antecedent,reason", [
    ("公司2025年毛利率为26.7%。", "quoted_period_missing"),
    ("公司2024年毛利率为26.7%；", "quoted_period_mismatch"),
    ("公司2025年毛利率较2024年下降至26.7%；", "quoted_period_missing"),
    ("预计公司2025年毛利率为26.7%；", "forecast_or_conditional_text"),
    ("假设原材料回落，公司2025年毛利率为26.7%；", "forecast_or_conditional_text"),
    ("行业公司2025年毛利率为26.7%；", "quoted_period_missing"),
    ("公司2025年收入增长5%；", "quoted_period_missing"),
])
def test_omitted_quarter_year_does_not_leak_across_sentences_years_or_forecasts(antecedent, reason):
    snapshot, docs = quarterly_context_sample(antecedent)
    attach_shared_evidence(snapshot, docs)
    assert snapshot["findings"][0]["shared_fact_checks"] == []
    assert snapshot["findings"][0]["shared_fact_blocks"][0]["reason_code"] == reason


@pytest.mark.parametrize("rerun_legacy", [False, True])
def test_resolved_side_drops_parent_derived_block_tag_without_changing_original_model(rerun_legacy):
    snapshot, docs = growth_sample()
    bind_text(snapshot, docs, "预计公司2025年营业收入110亿元，同比增长10%。")
    attach_fact_checks(snapshot, docs)
    original = deepcopy(snapshot["findings"][0]["evidence"][0]["model_assessment"])
    attach_shared_evidence(snapshot, docs)
    assert "fact_reuse_block" in snapshot["findings"][0]["evidence"][0]
    bind_text(snapshot, docs, "公司2025年营业收入110亿元，同比增长10%。")
    if rerun_legacy:
        attach_fact_checks(snapshot, docs)
    attach_shared_evidence(snapshot, docs)
    evidence = snapshot["findings"][0]["evidence"][0]
    assert not snapshot["findings"][0]["shared_fact_blocks"]
    assert "fact_reuse_block" not in evidence
    assert "未认证本期数字" not in evidence["explanation"]
    assert evidence["model_assessment"] == original
    assert all(c["status"] == "supported" for c in snapshot["findings"][0]["shared_fact_checks"])
    verify_shared_evidence(snapshot, docs)
