"""Period-end balances remain source facts even when upstream labels say duration."""
import json
from datetime import date
from decimal import Decimal

import pytest
from test_financial_operating_trends import cumulative, filing

from viewpoint_archive.financial_operating_trends import _Series, analyze_operating_trends


def test_real_cash_equivalent_balances_never_become_q1_or_negative_q2_flows_and_originals_stay_frozen():
    q1 = filing(2026, "Q1", cumulative(2026, ("7197791923.14",), "cash_equivalents"))
    half = filing(2026, "H1", [("cash_equivalents", "2026-01-01", "2026-06-30", "4218333255.57")])
    for report, physical_page in ((q1, 11), (half, 72)):
        for value in report["dimensions"]["values"]:
            for piece in value["evidence"]:
                piece["physical_page"] = physical_page
    sources = [q1, half]
    before = json.dumps(sources, ensure_ascii=False, sort_keys=True)
    result = analyze_operating_trends(sources, "2026-10-19", policy="range_analysis")
    assert not result["quarterly_series"]
    assert not any(row["metric"] == "cash_equivalents" for row in result["quarterly_series"])
    assert any("期末余额不按累计流量相减" in row["reason"] for row in result["gaps"])
    assert any("期末现金及现金等价物余额" in row["reason"] for row in result["gaps"])
    assert "-2979458667.57" not in json.dumps(result, ensure_ascii=False)
    assert json.dumps(sources, ensure_ascii=False, sort_keys=True) == before
    series = _Series(sources, date(2026, 10, 19))
    assert {point.amount for point in series.points.values()} == {Decimal("7197791923.14"), Decimal("4218333255.57")}
    assert [point.inputs[0].value.evidence[0].physical_page for point in series.points.values()] == [11, 72]


@pytest.mark.parametrize("metric", ["cash_equivalents", "cash", "total_assets", "total_liabilities", "trade_receivables", "inventory"])
def test_known_balances_mislabeled_duration_cannot_enter_direct_quarters_or_cumulative_differences(metric):
    values = cumulative(2026, (100, 250, 450, 700), metric)
    values.append((metric, "2026-04-01", "2026-06-30", 150))
    source = filing(2026, "FY", values)
    before = json.dumps(source, sort_keys=True)
    result = analyze_operating_trends([source], "2027-04-30")
    assert result["quarterly_series"] == []
    assert any("直接单季流量" in row["reason"] for row in result["gaps"])
    assert json.dumps(source, sort_keys=True) == before


def test_true_flow_metrics_keep_q1_and_cumulative_q2_differences_including_negative_operating_cash_flow():
    values = cumulative(2026, ("7197791923.14", "4218333255.57"), "cash_equivalents")
    values += cumulative(2026, ("38300000000", "75100000000"), "revenue")
    values += cumulative(2026, ("1400000000", "3000000000"), "parent_profit")
    values += cumulative(2026, ("1200000000", "-1100000000"), "operating_cash_flow")
    result = analyze_operating_trends([filing(2026, "H1", values)], "2026-10-19", policy="range_analysis")
    quarters = {(row["metric"], row["quarter"]): row for row in result["quarterly_series"]}
    assert {metric for metric, _ in quarters} == {"revenue", "parent_profit", "operating_cash_flow"}
    for metric, q1, q2 in (("revenue", "38300000000", "36800000000"),
                          ("parent_profit", "1400000000", "1600000000"),
                          ("operating_cash_flow", "1200000000", "-2300000000")):
        assert Decimal(quarters[(metric, 1)]["amount_cny"]) == Decimal(q1)
        assert not quarters[(metric, 1)]["derived"]
        assert Decimal(quarters[(metric, 2)]["amount_cny"]) == Decimal(q2)
        assert quarters[(metric, 2)]["derived"]
        assert len(quarters[(metric, 2)]["source_observation_ids"]) == 2


def test_normal_instant_balances_still_support_year_end_balance_change():
    source = filing(2026, "H1", [("cash", "2025-12-31", "2025-12-31", 100),
                                 ("cash", "2026-06-30", "2026-06-30", 130)])
    result = analyze_operating_trends([source], "2026-10-19")
    card = next(row for row in result["cards"] if row["key"] == "balance-cash")
    assert card["calculations"][0]["result"] == "30"
    assert result["quarterly_series"] == []
    assert not any("单季口径" == row["angle"] for row in result["gaps"])
