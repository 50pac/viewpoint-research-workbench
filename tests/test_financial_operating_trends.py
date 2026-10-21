"""Economic period checks over synthetic, source-bound statement witnesses."""
import copy
import hashlib
import json
from datetime import date
from decimal import Decimal

import pytest

from viewpoint_archive.financial_operating_trends import analyze_operating_trends


def filing(year, kind, values, *, tag="", company="600001", published_at=None):
    identity = f"{company}-{year}{kind}"
    sha = hashlib.sha256((identity + tag).encode()).hexdigest()
    result = {"document_id": identity + tag, "filing_id": identity, "source_sha256": sha,
              "dimensions": {"filing_id": identity, "pdf_sha256": sha, "values": []}}
    if published_at:
        result["published_at"] = published_at
    for index, item in enumerate(values):
        metric, start, end, amount = item[:4]
        temporal = "instant" if start == end else "duration"
        adjustment = item[4] if len(item) > 4 else "not_stated"
        base = identity + tag + f":{index}"
        pieces = [{"id": base + ":" + role, "role": role, "kind": "cell", "physical_page": 1,
                   "bbox": (0, 0, 10, 10), "exact_text": str(amount) if role == "value" else role}
                  for role in ("value", "label", "header", "unit", "period", "scope")]
        result["dimensions"]["values"].append({"filing_id": identity, "observation_id": base,
            "pdf_sha256": sha, "metric": metric, "raw_value": str(amount), "original_decimal": str(amount),
            "amount_cny": str(amount), "scale": "元", "currency": "CNY", "scope": "consolidated",
            "statement": "bound_bundle", "adjustment": adjustment, "start": start, "end": end,
            "temporal": temporal, "row": {"kind": "native_grid", "table_id": base + ":table",
                "row_id": base + ":row", "slot": 1, "value_id": base + ":value", "label_ids": [base + ":label"]},
            "evidence": pieces})
    return result


def cumulative(year, amounts, metric="revenue"):
    ends = ("03-31", "06-30", "09-30", "12-31")
    return [(metric, f"{year}-01-01", f"{year}-{end}", amount) for end, amount in zip(ends, amounts, strict=False)]


def by_key(result):
    return {row["key"]: row for row in result["cards"]}


def test_impossibly_early_publication_is_not_used_as_known_operating_data():
    value = filing(2025, "H1", cumulative(2025, (100, 250)), published_at="2025-01-01")
    result = analyze_operating_trends([value], "2025-09-01")
    assert result["cards"] == [] and result["quarterly_series"] == []
    assert any("公开日早于" in gap["reason"] for gap in result["gaps"])


def test_ytd_annual_context_ttm_and_single_quarter_are_distinct_and_immutable():
    annual = filing(2024, "FY", cumulative(2024, (100, 250, 450, 700)))
    interim = filing(2025, "Q3", cumulative(2025, (120, 300, 540)))
    source = [annual, interim]
    before = json.dumps(source, sort_keys=True)
    result = analyze_operating_trends(source, "2025-10-20")
    assert json.dumps(source, sort_keys=True) == before
    cards = by_key(result)
    assert cards["ytd-revenue"]["calculations"][0]["result"] == "90"
    assert cards["ytd-revenue"]["category"] == "confirmed_change"
    assert "20.00%" in cards["ytd-revenue"]["conclusion"]
    assert cards["ttm-revenue"]["calculations"][0]["result"] == "790"
    assert "77.14%" in cards["revenue-progress"]["conclusion"]
    assert "不是同比增速" in cards["revenue-progress"]["business_meaning"]
    latest = next(row for row in result["quarterly_series"] if row["year"] == 2025 and row["quarter"] == 3)
    assert latest["amount_cny"] == "240" and latest["derived"]
    assert len(latest["source_observation_ids"]) == 2
    assert cards["quarter-yoy-revenue"]["calculations"][0]["result"] == "40"
    assert cards["quarter-qoq-revenue"]["calculations"][0]["result"] == "60"
    assert "季节性" in cards["quarter-qoq-revenue"]["limitations"][-1]
    assert "只有一个完整年度" in cards["revenue-seasonality"]["conclusion"]
    assert all(card["evidence"] and card["values"] and card["calculations"] for card in result["cards"])
    assert all("物理第" in e["description"] for c in result["cards"] for e in c["evidence"])
    assert result["project_model_calls"] == 0


def test_missing_ytd_base_does_not_compare_full_year_or_invent_ttm():
    result = analyze_operating_trends([
        filing(2024, "FY", [("revenue", "2024-01-01", "2024-12-31", 700)]),
        filing(2025, "Q3", [("revenue", "2025-01-01", "2025-09-30", 540)]),
    ], "2025-10-20")
    cards = by_key(result)
    assert "ytd-revenue" not in cards and "ttm-revenue" not in cards
    assert "quarter-yoy-revenue" not in cards and "quarter-qoq-revenue" not in cards
    assert not result["quarterly_series"]
    assert cards["revenue-progress"]["category"] == "possible_change"
    assert any("全年金额替代" in gap["reason"] for gap in result["gaps"])


def test_balance_changes_are_instants_and_never_become_quarterly_flows():
    values = [("cash", "2024-12-31", "2024-12-31", 100),
              ("cash", "2025-09-30", "2025-09-30", 130)]
    result = analyze_operating_trends([filing(2025, "Q3", values)], "2025-10-20")
    card = by_key(result)["balance-cash"]
    assert card["calculations"][0]["result"] == "30"
    assert "余额变化" in card["business_meaning"]
    assert not result["quarterly_series"]


@pytest.mark.parametrize("base", [0, -100])
def test_nonpositive_bases_do_not_produce_growth_rates(base):
    result = analyze_operating_trends([filing(2025, "Q1", [
        ("parent_profit", "2024-01-01", "2024-03-31", base),
        ("parent_profit", "2025-01-01", "2025-03-31", 20),
    ])], "2025-04-30")
    cards = by_key(result)
    for key in ("ytd-parent_profit", "quarter-yoy-parent_profit"):
        assert "基期为零或负数" in cards[key]["conclusion"]
        assert not any(row["unit"] == "%" for row in cards[key]["calculations"])


def test_two_complete_years_describe_repeated_peak_without_guaranteeing_seasonality():
    result = analyze_operating_trends([
        filing(2023, "FY", cumulative(2023, (100, 250, 450, 700))),
        filing(2024, "FY", cumulative(2024, (110, 275, 495, 770))),
        filing(2025, "Q1", cumulative(2025, (120,))),
    ], "2025-04-30")
    card = by_key(result)["revenue-seasonality"]
    assert "连续2个完整年度" in card["conclusion"] and "均在第4季度" in card["conclusion"]
    assert card["category"] == "possible_change"
    assert "未来季节规律保证" in card["limitations"][-1]
    assert "利润或现金流" in card["business_meaning"]


def test_nonconsecutive_or_inconsistent_peaks_do_not_claim_repeated_seasonality():
    for years, amounts in [((2022, 2024), ((10, 30, 60, 100), (10, 30, 60, 100))),
                           ((2023, 2024), ((50, 60, 80, 100), (10, 30, 60, 100)))]:
        reports = [filing(year, "FY", cumulative(year, seq)) for year, seq in zip(years, amounts, strict=True)]
        card = by_key(analyze_operating_trends(reports, "2025-04-30"))["revenue-seasonality"]
        assert "尚未形成稳定" in card["conclusion"]


def test_competing_annual_versions_are_not_selected_by_document_order():
    annual = filing(2024, "FY", cumulative(2024, (100, 250, 450, 700)))
    replacement = filing(2024, "FY", [("revenue", "2024-01-01", "2024-12-31", 710, "restated")], tag="restated")
    interim = filing(2025, "Q3", cumulative(2025, (120, 300, 540)))
    first = analyze_operating_trends([annual, replacement, interim], "2025-10-20")
    second = analyze_operating_trends([interim, replacement, annual], "2025-10-20")
    assert first == second
    cards = by_key(first)
    assert "ttm-revenue" not in cards and "revenue-progress" not in cards
    assert any("竞争金额" in gap["reason"] for gap in first["gaps"])
    assert "ytd-revenue" in cards


def test_direct_quarter_and_cumulative_disagreement_is_a_gap():
    values = cumulative(2025, (100, 250, 450)) + [("revenue", "2025-07-01", "2025-09-30", 222)]
    result = analyze_operating_trends([filing(2025, "Q3", values)], "2025-10-20")
    assert not any(row["quarter"] == 3 for row in result["quarterly_series"])
    assert any("直接列示额与累计差分不一致" in gap["reason"] for gap in result["gaps"])


def test_adjustment_mismatch_prevents_subtraction_and_ttm():
    values = cumulative(2025, (100, 250, 450))
    values[1] = (*values[1], "restated")
    result = analyze_operating_trends([filing(2025, "Q3", values)], "2025-10-20")
    assert {row["quarter"] for row in result["quarterly_series"]} == {1}
    assert any("调整口径不一致" in row["reason"] for row in result["gaps"])


def test_tampered_amount_and_foreign_company_do_not_enter_analysis():
    source = filing(2025, "Q1", cumulative(2025, (100,)))
    source["dimensions"]["values"][0]["amount_cny"] = "999999"
    result = analyze_operating_trends([source], "2025-04-30")
    assert not result["cards"] and not result["quarterly_series"]
    result = analyze_operating_trends([
        filing(2024, "FY", cumulative(2024, (100, 250, 450, 700))),
        filing(2025, "Q3", cumulative(2025, (120, 300, 540)), company="600002"),
    ], "2025-10-20")
    assert not result["cards"] and not result["quarterly_series"]
    assert any("不同证券代码" in row["reason"] for row in result["gaps"])


def test_publication_cutoff_and_parent_scope_do_not_leak_future_data():
    reports = [filing(2024, "FY", cumulative(2024, (100, 250, 450, 700)), published_at="2025-04-30")]
    result = analyze_operating_trends(reports, "2025-04-01")
    assert not result["cards"] and any("公开日晚于" in gap["reason"] for gap in result["gaps"])
    source = filing(2025, "Q1", cumulative(2025, (100,)))
    source["dimensions"]["values"][0]["scope"] = "parent"
    assert not analyze_operating_trends([source], "2025-04-30")["cards"]


def test_newest_current_period_and_quarter_margin_use_matched_single_quarters():
    rows = cumulative(2024, (100, 250, 450, 700)) + cumulative(2024, (60, 150, 270, 420), "cost_of_sales")
    current = cumulative(2025, (120, 300, 540)) + cumulative(2025, (60, 150, 270), "cost_of_sales")
    result = analyze_operating_trends([filing(2024, "FY", rows), filing(2025, "Q3", current)], "2025-10-20")
    card = by_key(result)["quarter-gross-margin"]
    assert "50.00%" in card["conclusion"] and "40.00%" in card["conclusion"]
    assert Decimal(next(c["result"] for c in card["calculations"] if c["formula"] == "本季毛利率－上年同季毛利率")) == 10
    assert card["category"] == "confirmed_change"
    assert card["current_period"] == "2025年7—9月"
    assert all(item["current_period"] == "2025年7—9月"
               for item in result["cards"] if item["key"].startswith("quarter-"))


def test_legacy_bound_values_are_revalidated_without_using_cached_math():
    data = filing(2025, "Q1", [("revenue", "2024-01-01", "2024-03-31", 100),
                               ("revenue", "2025-01-01", "2025-03-31", 120)])
    original = copy.deepcopy(data)
    values = []
    for dimension in data["dimensions"].pop("values"):
        value = copy.deepcopy(dimension)
        value.update(state="mechanically_bound", value_state="numeric", human_confirmation="pending",
                     interval={"start": value.pop("start"), "end": value.pop("end"), "kind": "explicit_month_interval"})
        for key in ("statement", "temporal"):
            value.pop(key)
        values.append(value)
    data["analysis"] = {"comparisons": [{"prior": values[0], "current": values[1],
                                         "arithmetic": {"difference_cny": "999999999"}}]}
    result = analyze_operating_trends([data], date(2025, 4, 30))
    assert by_key(result)["ytd-revenue"]["calculations"][0]["result"] == "20"
    assert by_key(result)["ytd-revenue"]["conclusion"] == by_key(analyze_operating_trends([original], "2025-04-30"))["ytd-revenue"]["conclusion"]


def test_invalid_policy_or_excess_reports_are_explicit_and_not_truncated():
    with pytest.raises(ValueError, match="分析类型"):
        analyze_operating_trends([], "2025-04-30", policy="annualise")
    with pytest.raises(ValueError, match="未静默截取"):
        analyze_operating_trends([{}] * 15, "2025-04-30")


def test_conflicting_direct_quarter_is_not_bypassed_by_consistent_ytd():
    source = filing(2025, "Q3", cumulative(2025, (100, 250, 450)) + [
        ("revenue", "2025-07-01", "2025-09-30", 200)])
    conflict = filing(2025, "Q3", [("revenue", "2025-07-01", "2025-09-30", 222)], tag="other")
    result = analyze_operating_trends([source, conflict], "2025-10-20")
    assert not any(row["quarter"] == 3 for row in result["quarterly_series"])
    assert any("未用累计差分绕过" in gap["reason"] for gap in result["gaps"])


def test_agreeing_duplicates_are_not_added_and_derived_formula_is_saved():
    source = filing(2025, "Q3", cumulative(2025, (100, 250, 450)))
    duplicate = copy.deepcopy(source)
    duplicate["document_id"] = "duplicate"
    result = analyze_operating_trends([source, duplicate], "2025-10-20")
    latest = next(row for row in result["quarterly_series"] if row["quarter"] == 3)
    assert latest["amount_cny"] == "200"
    card = by_key(result)["quarter-qoq-revenue"]
    assert any("累计－" in calc["formula"] and calc["result"] == "200" for calc in card["calculations"])


@pytest.mark.parametrize("profit", [20, 0, -10])
def test_single_quarter_cash_quality_never_mixes_parent_profit(profit):
    rows = [("consolidated_net_profit", "2025-01-01", "2025-03-31", profit),
            ("operating_cash_flow", "2025-01-01", "2025-03-31", -20),
            ("parent_profit", "2025-01-01", "2025-03-31", 999)]
    result = analyze_operating_trends([filing(2025, "Q1", rows)], "2025-04-30")
    card = by_key(result)["quarter-cash-quality"]
    assert {value["metric"] for value in card["values"]} == {"consolidated_net_profit", "operating_cash_flow"}
    assert card["calculations"][0]["result"] == str(-20 - profit)
    if profit <= 0:
        assert not any(c["unit"] == "倍" for c in card["calculations"])
    else:
        assert "暂未得到同季现金支持" in card["business_meaning"]


def test_changes_precede_context_and_larger_amounts_precede_smaller_changes():
    rows = [(metric, f"{year}-01-01", f"{year}-03-31", amount)
            for metric, current in (("revenue", 150), ("parent_profit", 120))
            for year, amount in ((2024, 100), (2025, current))]
    result = analyze_operating_trends([filing(2025, "Q1", rows)], "2025-04-30")
    changes = [card for card in result["cards"] if card["category"] == "confirmed_change"]
    assert changes[0]["difference_cny"] == "50"
    assert len(result["rules_sha256"]) == 64


@pytest.mark.parametrize("old_profit,old_cash", [(30, 100), (0, -100)])
def test_quarter_profit_cash_direction_uses_same_quarter_and_preserves_nonpositive_bases(old_profit, old_cash):
    rows = []
    for year, profit, cash in ((2024, old_profit, old_cash), (2025, 60, 40)):
        rows += [("parent_profit", f"{year}-04-01", f"{year}-06-30", profit),
                 ("operating_cash_flow", f"{year}-04-01", f"{year}-06-30", cash),
                 ("revenue", f"{year}-01-01", f"{year}-06-30", 1000)]
    source = [filing(2025, "H1", rows)]
    before = copy.deepcopy(source)
    card = by_key(analyze_operating_trends(source, "2025-09-01"))["quarter-profit-cash-direction"]
    assert card["current_period"] == "2025年4—6月"
    assert card["calculations"][0]["result"] == str(60-old_profit)
    assert card["calculations"][1]["result"] == str(40-old_cash)
    assert all(c["unit"] != "倍" for c in card["calculations"])
    assert "归母" in card["limitations"][-1] and "未将两者相除" in card["limitations"][-1]
    if old_profit > 0:
        assert "方向背离" in card["business_meaning"] and "100.00%" in card["conclusion"] and "-60.00%" in card["conclusion"]
    else:
        assert sum(c["unit"] == "%" for c in card["calculations"]) == 0
        assert "基期非正" in card["conclusion"]
    assert source == before


def test_quarter_profit_cash_direction_does_not_substitute_full_year_or_mismatched_scope():
    rows = [("parent_profit", "2025-04-01", "2025-06-30", 60),
            ("parent_profit", "2024-01-01", "2024-12-31", 100),
            ("operating_cash_flow", "2025-04-01", "2025-06-30", 40),
            ("operating_cash_flow", "2024-04-01", "2024-06-30", 100)]
    assert "quarter-profit-cash-direction" not in by_key(analyze_operating_trends([filing(2025, "H1", rows)], "2025-09-01"))
