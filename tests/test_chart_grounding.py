from __future__ import annotations

import copy
from types import SimpleNamespace

import pytest

from viewpoint_archive.chart_grounding import ground_chart_review


def piece(identifier, text, role):
    return {"id": identifier, "role": role, "kind": "cell", "physical_page": 3,
            "bbox": [10, 10, 100, 20], "exact_text": text}


LABELS = {"revenue": "其中：营业收入", "parent_profit": "归属于母公司股东的净利润",
          "cost_of_sales": "其中：营业成本", "consolidated_net_profit": "净利润",
          "selling_expense": "销售费用", "administrative_expense": "管理费用",
          "research_expense": "研发费用", "finance_expense": "财务费用",
          "operating_cash_flow": "经营活动产生的现金流量净额"}


def value(metric, amount, year, *, extended=False):
    identifier = f"{metric}-{year}"
    raw = {"filing_id": "600690-2025FY", "observation_id": identifier, "pdf_sha256": "a" * 64,
        "metric": metric, "raw_value": str(amount), "original_decimal": str(amount), "amount_cny": str(amount),
        "interval": {"start": f"{year}-01-01", "end": f"{year}-12-31", "kind": "annual"},
        "scope": "consolidated", "currency": "CNY", "scale": "元", "adjustment": "not_stated",
        "row": {"kind": "native_grid", "table_id": "table", "row_id": "table:row:" + metric,
                "slot": 1 if year == 2025 else 2, "value_id": identifier, "label_ids": [metric + "-label"]},
        "evidence": [piece(identifier, str(amount), "value"), piece(metric + "-label", LABELS[metric], "label"),
            piece(f"{year}-header", f"{year}年度", "header"), piece("scope", "合并利润表", "scope"),
            piece("unit", "单位：元 币种：人民币", "unit"), piece("period", "2025年1—12月", "period")]}
    if extended:
        raw["statement_id"] = "table"
    else:
        raw["value_state"] = "numeric"
    return raw


@pytest.fixture
def bundle():
    comparisons = [{"metric": metric, "result": {"status": "calculated"},
        "prior": value(metric, prior, 2024), "current": value(metric, current, 2025)}
        for metric, prior, current in (("revenue", 10000000000, 12000000000), ("parent_profit", 500000000, 480000000))]
    amounts = {"revenue": (10000000000, 12000000000), "cost_of_sales": (7000000000, 9000000000),
        "consolidated_net_profit": (600000000, 600000000), "selling_expense": (1000000000, 1080000000),
        "administrative_expense": (200000000, 360000000), "research_expense": (300000000, 360000000),
        "finance_expense": (100000000, 0)}
    values = [value(metric, number, year, extended=True) for metric, numbers in amounts.items()
              for year, number in zip((2024, 2025), numbers, strict=True)]
    return {"reports": [{"side": "new", "report_document_id": "research", "filing_document_id": "filing",
        "filing_id": "600690-2025FY", "pdf_sha256": "a" * 64, "cutoff": "2026-04-01",
        "analysis": {"comparisons": comparisons}, "extended": {"values": values}}]}


def review(title="图5：公司毛利率及净利率", **kwargs):
    return {"observations": [{"chart_id": "chart-1", "title": title, "metric": title, "period": "2020—2025",
        "source": {"document_id": "research", "pdf_sha256": "b" * 64}, "reading": "长期改善", **kwargs}]}


def test_source_ratios_are_recomputed_and_do_not_certify_history(bundle):
    incoming = review()
    result = ground_chart_review(incoming, bundle)
    assert incoming == review()
    claims = {c["metric"]: c for c in result["chart_conclusions"]}
    gross = claims["gross_margin"]
    assert [v["value"] for v in gross["values"]] == ["30.0", "25.00"]
    assert "下降5.00个百分点" in gross["conclusion"]
    assert gross["chart_consistency"]["status"] == "not_read"
    assert "全历史走势" in result["observations"][0]["grounding"]["unsupported_scope"][0]
    assert "不是未来盈利预测" in gross["conditional_implication"]["limitation"]
    assert "-6.00亿元" in gross["conditional_implication"]["conclusion"]


def test_conditional_baseline_respects_quarter_comparison_and_legacy_replay(bundle):
    cross_bundle(bundle)
    chart = review("公司单季度毛利率及净利率", period="2025Q3—2025Q4")
    current = ground_chart_review(chart, bundle)
    claims = [c for c in current["chart_conclusions"] if c.get("conditional_implication")]
    assert claims
    assert all("上一比较期" in c["conditional_implication"]["conclusion"] for c in claims)
    assert all("与上年" not in c["conditional_implication"]["conclusion"] for c in claims)
    assert current["grounding"]["wording_version"] == "chart-wording-v2"
    legacy = ground_chart_review(chart, bundle, legacy_period_wording=True)
    assert "wording_version" not in legacy["grounding"]
    replay = ground_chart_review(legacy, bundle, legacy_period_wording=True)
    assert replay["chart_conclusions"] == legacy["chart_conclusions"]
    assert replay["grounding"] == legacy["grounding"]


def test_ambiguous_net_margin_is_separately_defined(bundle):
    result = ground_chart_review(review(), bundle)
    net = next(c for c in result["chart_conclusions"] if c["metric"] == "consolidated_net_margin")
    assert net["chart_consistency"]["definition_status"] == "chart_net_profit_definition_unproved"
    assert "含少数股东损益" in "".join(net["limitations"])
    assert net["values"][-1]["value"] == "5.00"


def test_all_four_expense_series_have_independent_inputs(bundle):
    result = ground_chart_review(review("图8：公司期间费用情况", metric="销售费用率、管理费用率、财务费用率及研发费用率"), bundle)
    assert {c["metric"] for c in result["chart_conclusions"]} == {
        "selling_expense_ratio", "administrative_expense_ratio", "research_expense_ratio", "finance_expense_ratio"}
    assert len({c["semantic_key"] for c in result["chart_conclusions"]}) == 4
    assert next(c for c in result["chart_conclusions"] if c["metric"] == "research_expense_ratio")["category"] == "unchanged"


@pytest.mark.parametrize("mutation", ["scope", "hash", "amount", "raw", "period", "issuer"])
def test_incompatible_source_never_enters_confirmed_amount(bundle, mutation):
    bad = copy.deepcopy(bundle)
    current = bad["reports"][0]["analysis"]["comparisons"][0]["current"]
    if mutation == "scope":
        current["scope"] = "company"
    elif mutation == "hash":
        current["pdf_sha256"] = "c" * 64
    elif mutation == "amount":
        current["amount_cny"] = "888"
    elif mutation == "raw":
        current["raw_value"] = "888"
    elif mutation == "period":
        current["interval"]["end"] = "2025-09-30"
    else:
        current["filing_id"] = "000001-2025FY"
    result = ground_chart_review(review("图1：公司营业收入及增速"), bad)
    assert not result["chart_conclusions"]
    assert result["grounding"]["rejected_sources"]


def test_annual_values_never_validate_quarterly_chart(bundle):
    result = ground_chart_review(review("图7：公司研发费用率情况", metric="当季研发费用及研发费用率", period="2022Q1—2025Q4"), bundle)
    assert not result["chart_conclusions"]
    assert "未套用全年或累计" in "".join(result["observations"][0]["grounding"]["unsupported_scope"])


@pytest.mark.parametrize("point,status", [
    ({"period": "2025FY", "value": "25.0", "approximate": False, "read_method": "data_label"}, "matched"),
    ({"period": "2025FY", "value": "24.9", "approximate": True, "read_method": "axis_estimate", "lower": "24.5", "upper": "25.5"}, "approximate_consistent"),
    ({"period": "2025FY", "value": "29", "approximate": False, "read_method": "data_label"}, "conflict"),
    ({"period": "2024Q3", "value": "25", "approximate": False, "read_method": "data_label"}, "not_read"),
])
def test_chart_points_are_checked_per_period_without_promoting_estimates(bundle, point, status):
    result = ground_chart_review(review(series=[{"name": "毛利率", "metric": "gross_margin", "unit": "%",
        "period_basis": "annual", "points": [point]}]), bundle)
    claim = result["chart_conclusions"][0]
    assert claim["chart_consistency"]["status"] == status
    assert claim["category"] == "confirmed_change"  # The original-table calculation is still valid.
    if status != "matched":
        assert claim["proof_kind"] == "source_table_comparison"


def quarterly(bundle, *, available=True):
    values = []
    for metric, q3, q4 in (("revenue", 4000000000, 3000000000), ("parent_profit", 400000000, 150000000)):
        for quarter, amount in ((3, q3), (4, q4)):
            identifier = f"{metric}-q{quarter}"
            values.append({"id": identifier, "metric": metric, "period": f"2025Q{quarter}", "amount_cny": str(amount),
                "raw_value": str(amount), "scale": "元", "currency": "CNY", "filing_id": "600690-2025FY", "pdf_sha256": "a" * 64,
                "unit": "元", "scope": "issuer_reported_quarterly", "row": {"table_id": "qtable", "row_id": "row-" + metric,
                    "slot": quarter, "value_id": identifier, "label_ids": [metric]},
                "evidence": [piece(identifier, str(amount), "value"), piece(metric, "营业收入" if metric == "revenue" else "归属于上市公司股东的净利润", "label"),
                    piece("qheader", {3: "第三季度（7-9月份）", 4: "第四季度（10-12月份）"}[quarter], "header"), piece("qperiod", "2025年分季度主要财务数据", "period"),
                    piece("qunit", "单位：元 币种：人民币", "unit")]})
    item = {"filing_id": "600690-2025FY", "document_id": "filing", "pdf_sha256": "a" * 64,
        "published_at": "2026-03-20", "available_before": ["research"] if available else [], "values": values}
    bundle["quarterly_facts"] = [item]
    return item


def test_direct_quarterly_cells_produce_real_qoq_conclusion(bundle):
    quarterly(bundle)
    result = ground_chart_review(review("图2：公司单季营业收入及增速", period="2023Q1—2025Q4"), bundle)
    claim = result["chart_conclusions"][0]
    assert claim["values"][-1]["value"] == "3000000000"
    assert "环比-25.00%" in claim["conclusion"]
    assert claim["prior_period"] == "2025Q3"
    assert claim["current_period"] == "2025Q4"
    assert "季节性" in "".join(claim["limitations"])


def test_quarterly_profitability_is_explicitly_attributable(bundle):
    quarterly(bundle)
    result = ground_chart_review(review("图6：公司单季度毛利率及净利率", period="2023Q1—2025Q4"), bundle)
    assert len(result["chart_conclusions"]) == 1
    claim = result["chart_conclusions"][0]
    assert claim["metric"] == "parent_net_margin"
    assert [v["value"] for v in claim["values"]] == ["10.0", "5.00"]
    assert "未将其冒充图中定义不明" in "".join(claim["limitations"])


@pytest.mark.parametrize("cause", ["future", "unavailable", "wrong_issuer", "wrong_cell", "conflicting", "beyond_chart"])
def test_quarterly_facts_do_not_leak_or_silently_override_conflict(bundle, cause):
    item = quarterly(bundle)
    period = "2023Q1—2025Q4"
    if cause == "future":
        item["published_at"] = "2026-04-03"
    elif cause == "unavailable":
        item["available_before"] = []
    elif cause == "wrong_issuer":
        item["filing_id"] = "000001-2025FY"
    elif cause == "wrong_cell":
        item["values"][0]["amount_cny"] = "1"
    elif cause == "conflicting":
        other = copy.deepcopy(item["values"][0])
        other["amount_cny"] = "1"
        other["raw_value"] = "1"
        other["evidence"][0]["exact_text"] = "1"
        item["values"].append(other)
    else:
        period = "2023Q1—2025Q3"
    result = ground_chart_review(review("图2：公司单季营业收入及增速", period=period), bundle)
    assert not result["chart_conclusions"]


def test_document_identity_and_historical_cutoff_are_checked(bundle):
    docs = {"research": SimpleNamespace(meta=SimpleNamespace(company="海尔", published_at="2026-04-01")),
            "filing": SimpleNamespace(sha256="a" * 64, meta=SimpleNamespace(company="其他公司", published_at="2026-03-20"))}
    result = ground_chart_review(review("图1：公司营业收入及增速"), bundle, docs)
    assert not result["chart_conclusions"]
    assert "发行主体" in result["grounding"]["rejected_sources"][0]["reason"]


def test_zero_revenue_keeps_other_source_conclusions_available(bundle):
    for item in bundle["reports"][0]["extended"]["values"]:
        if item["metric"] == "revenue" and item["interval"]["start"].startswith("2025"):
            for key in ("raw_value", "original_decimal", "amount_cny"):
                item[key] = "0"
            item["evidence"][0]["exact_text"] = "0"
    result = ground_chart_review(review(), bundle)
    assert not result["chart_conclusions"]
    assert any("收入非正" in r["reason"] for r in result["grounding"]["rejected_sources"])


def test_quarterly_scale_is_proved_from_original_unit(bundle):
    item = quarterly(bundle)
    for value in item["values"]:
        amount = str(int(value["amount_cny"]) // 10000)
        value.update(raw_value=amount, scale="万元")
        value["evidence"][0]["exact_text"] = amount
        value["evidence"][-1]["exact_text"] = "单位：万元 币种：人民币"
    result = ground_chart_review(review("图2：公司单季营业收入及增速", period="2023Q1—2025Q4"), bundle)
    assert "环比-25.00%" in result["chart_conclusions"][0]["conclusion"]


def test_latest_yoy_line_can_be_verified_from_same_period_source_pair(bundle):
    result = ground_chart_review(review("图1：公司营业收入及增速", series=[{"name": "收入YOY", "metric": "revenue_yoy",
        "period_basis": "annual", "unit": "%", "points": [
            {"period": "2024FY", "value": "12", "approximate": False, "read_method": "data_label"},
            {"period": "2025FY", "value": "20.0", "approximate": False, "read_method": "data_label"}]}]), bundle)
    consistency = result["chart_conclusions"][0]["chart_consistency"]
    assert consistency["status"] == "matched"
    assert len(consistency["points"]) == 1
    assert consistency["points"][0]["metric"] == "revenue_yoy"


def test_qoq_source_change_is_never_used_to_validate_a_yoy_line(bundle):
    quarterly(bundle)
    result = ground_chart_review(review("图2：公司单季营业收入及增速", period="2023Q1—2025Q4",
        series=[{"name": "收入YOY", "metric": "revenue_yoy", "period_basis": "quarterly", "unit": "%", "points": [
            {"period": "2025Q4", "value": "-25", "approximate": False, "read_method": "data_label"}]}]), bundle)
    assert result["chart_conclusions"][0]["chart_consistency"]["status"] == "not_read"


def cross_bundle(bundle):
    annual = bundle["reports"][0]
    annual["analysis"]["comparisons"].append({"metric": "operating_cash_flow", "result": {"status": "calculated"},
        "prior": value("operating_cash_flow", 900000000, 2024), "current": value("operating_cash_flow", 1000000000, 2025)})
    quarterly_values = []
    for metric, amounts in {"revenue": [3000000000, 3000000000, 4000000000, 2000000000],
        "parent_profit": [100000000, 100000000, 150000000, 130000000],
        "operating_cash_flow": [100000000, 200000000, 300000000, 400000000]}.items():
        for quarter, amount in enumerate(amounts, 1):
            identifier = f"q{quarter}-{metric}"
            quarterly_values.append({"id": identifier, "metric": metric, "period": f"2025Q{quarter}", "year": 2025,
                "quarter": quarter, "amount_cny": str(amount), "raw_value": str(amount), "unit": "元", "scale": "元",
                "currency": "CNY", "filing_id": "600690-2025FY", "pdf_sha256": "a" * 64,
                "scope": "issuer_reported_quarterly", "adjustment": "as_reported_in_this_filing",
                "row": {"table_id": "qtable", "row_id": "row-" + metric, "slot": quarter, "value_id": identifier, "label_ids": [metric]},
                "evidence": [piece(identifier, str(amount), "value"),
                    piece(metric, {"revenue": "营业收入", "parent_profit": "归属于上市公司股东的净利润",
                                   "operating_cash_flow": LABELS["operating_cash_flow"]}[metric], "label"),
                    piece("header", ["第一季度（1-3月份）", "第二季度（4-6月份）", "第三季度（7-9月份）", "第四季度（10-12月份）"][quarter - 1], "header"),
                    piece("period", "2025年分季度主要财务数据", "period"), piece("unit", "单位：元 币种：人民币", "unit")]})
    bundle["quarterly_facts"] = [{"filing_id": "600690-2025FY", "document_id": "filing", "pdf_sha256": "a" * 64,
        "published_at": "2026-03-20", "available_before": ["research"], "values": quarterly_values}]
    def cumulative(month, amounts):
        source = {"filing_id": "600690-2025" + {6: "H1", 9: "Q3"}[month], "pdf_sha256": {6: "c", 9: "d"}[month] * 64,
            "filing_document_id": {6: "h1-filing", 9: "q3-filing"}[month], "cutoff": "2025-11-03",
            "analysis": {"comparisons": []}, "extended": {"values": []}, "available_before": ["research"]}
        for metric, amount in amounts.items():
            raw = value(metric, amount, 2025, extended=metric not in {"revenue", "parent_profit", "operating_cash_flow"})
            raw.update(filing_id=source["filing_id"], pdf_sha256=source["pdf_sha256"])
            raw["interval"].update(end=f"2025-{month:02d}-30", kind="half_year" if month == 6 else "explicit_month_interval")
            raw["evidence"][2]["exact_text"] = "2025年半年度" if month == 6 else "2025年前三季度（1-9月）"
            raw["evidence"][-1]["exact_text"] = f"2025年1—{month}月"
            if metric in {"revenue", "parent_profit", "operating_cash_flow"}:
                source["analysis"]["comparisons"].append({"metric": metric, "result": {"status": "needs_evidence"}, "prior": None, "current": raw})
            else:
                source["extended"]["values"].append(raw)
        return source
    h1 = cumulative(6, {"revenue": 6000000000, "parent_profit": 200000000, "operating_cash_flow": 300000000,
                       "research_expense": 160000000, "cost_of_sales": 4200000000, "consolidated_net_profit": 220000000})
    q3 = cumulative(9, {"revenue": 10000000000, "parent_profit": 350000000, "operating_cash_flow": 600000000,
                       "research_expense": 320000000, "cost_of_sales": 7200000000, "consolidated_net_profit": 390000000})
    q3["report_document_id"] = "old-research"
    bundle["reports"].append(q3)
    bundle["supplemental_reports"] = [h1]
    return h1, q3


def test_triple_tieout_allows_scoped_current_year_q3_q4_expense_analysis(bundle):
    cross_bundle(bundle)
    result = ground_chart_review(review("图7：公司研发费用率情况", metric="当季研发费用及研发费用率", period="2023Q1—2025Q4"), bundle)
    claims = {c["metric"]: c for c in result["chart_conclusions"]}
    assert set(claims) == {"research_expense", "research_expense_ratio"}
    ratio = claims["research_expense_ratio"]
    assert ratio["proof_kind"] == "cross_filing_listed_arithmetic"
    assert "4.00%变为2.00%" in ratio["conclusion"]
    assert "按FY−9M及9M−H1" in ratio["conclusion"]
    assert "环比-75.00%" in claims["research_expense"]["conclusion"]
    assert "分类保持一致" in ratio["business_meaning"]
    assert ratio["derivation_proof"]["prior"]["prior_versions_used"] is False


@pytest.mark.parametrize("metric", ["revenue", "parent_profit", "operating_cash_flow"])
def test_each_control_must_match_exactly_before_cross_filing_derivation(bundle, metric):
    _, q3 = cross_bundle(bundle)
    target = next(c["current"] for c in q3["analysis"]["comparisons"] if c["metric"] == metric)
    changed = str(int(target["amount_cny"]) + 1)
    for key in ("amount_cny", "original_decimal", "raw_value"):
        target[key] = changed
    target["evidence"][0]["exact_text"] = changed
    result = ground_chart_review(review("图7：公司研发费用率情况", metric="当季研发费用及研发费用率", period="2023Q1—2025Q4"), bundle)
    assert not result["chart_conclusions"]


def test_missing_h1_does_not_turn_one_quarter_level_into_a_change(bundle):
    cross_bundle(bundle)
    bundle["supplemental_reports"] = []
    result = ground_chart_review(review("图7：公司研发费用率情况", metric="当季研发费用及研发费用率", period="2023Q1—2025Q4"), bundle)
    assert result["chart_conclusions"]
    assert all(c["category"] == "confirmed_fact" for c in result["chart_conclusions"])
    assert all(c["comparison_type"] == "single_period_derived" for c in result["chart_conclusions"])
    assert result["grounding"]["confirmed_subclaims"] == 0


def test_expense_adjustment_mismatch_is_not_hidden_by_matching_controls(bundle):
    _, q3 = cross_bundle(bundle)
    next(v for v in q3["extended"]["values"] if v["metric"] == "research_expense")["adjustment"] = "adjusted"
    result = ground_chart_review(review("图7：公司研发费用率情况", metric="当季研发费用及研发费用率", period="2023Q1—2025Q4"), bundle)
    assert not result["chart_conclusions"]


def test_compound_quarter_headers_and_split_cfo_labels_remain_bound(bundle):
    quarterly(bundle)
    for v in bundle["quarterly_facts"][0]["values"]:
        header = v["evidence"][2]
        title, months = header["exact_text"].split("（")
        header["exact_text"] = title
        v["evidence"].append(piece("header-months", "（" + months, "header"))
    result = ground_chart_review(review("图2：公司单季营业收入及增速", period="2023Q1—2025Q4"), bundle)
    assert result["chart_conclusions"]
