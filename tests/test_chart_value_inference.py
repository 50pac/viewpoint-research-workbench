from __future__ import annotations

import copy
from datetime import date
from decimal import Decimal
from types import SimpleNamespace

import pytest
from test_quarterly_facts import _source

from viewpoint_archive.chart_value_inference import build_chart_value_readouts
from viewpoint_archive.quarterly_facts import derive_quarterly


@pytest.fixture
def inputs(tmp_path):
    quarterly = derive_quarterly(_source(tmp_path), "600690-2025FY")
    quarterly.update(document_id="filing", published_at="2026-03-25", available_before=["research"],
                     annual_tieout={"revenue": {"status": "matches"}, "parent_profit": {"status": "matches"}})
    report = {"report_document_id": "research", "filing_document_id": "filing", "filing_id": "600690-2025FY",
              "cutoff": "2026-04-01", "side": "new", "pdf_sha256": quarterly["pdf_sha256"]}
    docs = {"research": SimpleNamespace(meta=SimpleNamespace(company="样本公司", published_at=date(2026, 4, 1))),
            "filing": SimpleNamespace(sha256=quarterly["pdf_sha256"],
                meta=SimpleNamespace(company="样本公司", published_at=date(2026, 3, 25)))}
    return {"reports": [report], "quarterly_facts": [quarterly]}, docs


def calculation(card, name):
    return next(c for c in card["calculations"] if c["name"] == name)


def change_value(bundle, metric, quarter, value):
    original = next(v for v in bundle["quarterly_facts"][0]["values"]
                    if v["metric"] == metric and v["period"] == f"2025Q{quarter}")
    original["amount_cny"] = original["raw_value"] = str(value)
    next(p for p in original["evidence"] if p["role"] == "value")["exact_text"] = str(value)


def test_three_cards_recompute_contribution_cash_divergence_and_profit_sensitivity(inputs):
    bundle, docs = inputs
    before = copy.deepcopy(bundle)
    cards = build_chart_value_readouts(bundle, docs)
    assert len(cards) == 3 and bundle == before
    contribution, cash, margin = cards
    assert Decimal(calculation(contribution, "q4_revenue_share")["result"]) == pytest.approx(Decimal(90) / 420 * 100)
    assert "收入占四季合计21.43%" in contribution["conclusion"]
    assert "利润占13.16%" in contribution["conclusion"]
    assert "8.27个百分点" in contribution["conclusion"]
    assert "反向变动" in cash["business_meaning"]
    assert "环比+4.17%" in cash["conclusion"] and "环比-58.33%" in cash["conclusion"]
    assert "10.00%变为5.56%" in margin["conclusion"]
    assert "利润下行被放大" in margin["business_meaning"]
    assert "不能认定固定成本杠杆为原因" in margin["business_meaning"]
    for card in cards:
        assert card["role"] == "value_readout" and card["source_table_only"]
        assert "category" not in card
        assert card["source_values"] and card["evidence"] and card["calculations"]
        assert all(c["input_ids"] for c in card["calculations"])
        assert "季节性" in card["limitations"][0]


@pytest.mark.parametrize("cause", ["future", "same_day", "unavailable", "wrong_issuer", "wrong_company",
    "wrong_pdf", "false_cutoff", "wrong_cell", "conflicting", "wrong_year"])
def test_unavailable_incompatible_or_unproved_quarter_facts_never_produce_cards(inputs, cause):
    bundle, docs = inputs
    item = bundle["quarterly_facts"][0]
    if cause == "future":
        item["published_at"] = "2026-04-02"
    elif cause == "same_day":
        item["published_at"] = "2026-04-01"
    elif cause == "unavailable":
        item["available_before"] = []
    elif cause == "wrong_issuer":
        item["filing_id"] = "000001-2025FY"
    elif cause == "wrong_company":
        docs["filing"].meta.company = "其他公司"
    elif cause == "wrong_pdf":
        docs["filing"].sha256 = "0" * 64
    elif cause == "false_cutoff":
        bundle["reports"][0]["cutoff"] = "2026-04-02"
    elif cause == "wrong_cell":
        next(v for v in item["values"] if v["metric"] == "parent_profit" and v["period"] == "2025Q4")["amount_cny"] = "999"
    elif cause == "conflicting":
        duplicate = copy.deepcopy(next(v for v in item["values"] if v["metric"] == "parent_profit" and v["period"] == "2025Q4"))
        duplicate.update(amount_cny="999", raw_value="999")
        next(p for p in duplicate["evidence"] if p["role"] == "value")["exact_text"] = "999"
        item["values"].append(duplicate)
    else:
        item["filing_id"] = "600690-2024FY"
    assert build_chart_value_readouts(bundle, docs) == []


def test_a_missing_cash_cell_only_removes_cash_card_not_other_valid_cards(inputs):
    bundle, docs = inputs
    item = bundle["quarterly_facts"][0]
    item["values"] = [v for v in item["values"] if not (v["metric"] == "operating_cash_flow" and v["period"] == "2025Q4")]
    cards = build_chart_value_readouts(bundle, docs)
    assert len(cards) == 2
    assert all("cash_profit" not in card["id"] for card in cards)


def test_annual_mismatch_removes_contribution_without_hiding_quarter_comparison(inputs):
    bundle, docs = inputs
    bundle["quarterly_facts"][0]["annual_tieout"]["revenue"]["status"] = "mismatch"
    cards = build_chart_value_readouts(bundle, docs)
    assert len(cards) == 2
    assert all("contribution" not in card["id"] for card in cards)


def test_nonpositive_cash_base_has_absolute_change_and_no_misleading_percentage(inputs):
    bundle, docs = inputs
    change_value(bundle, "operating_cash_flow", 3, 0)
    cash = next(card for card in build_chart_value_readouts(bundle, docs) if "cash_profit" in card["id"])
    assert "基期非正，不计算增速" in cash["conclusion"]
    assert "cash_qoq" not in {c["name"] for c in cash["calculations"]}
    assert calculation(cash, "cash_change")["result"] == "25"


def test_nonpositive_revenue_prevents_margin_division_and_nonpositive_annual_profit_prevents_contribution(inputs):
    bundle, docs = inputs
    change_value(bundle, "revenue", 4, 0)
    change_value(bundle, "parent_profit", 1, -1000)
    cards = build_chart_value_readouts(bundle, docs)
    assert len(cards) == 1 and "cash_profit" in cards[0]["id"]


def test_same_direction_cash_and_profit_are_not_described_as_divergence_or_complete_conversion(inputs):
    bundle, docs = inputs
    change_value(bundle, "operating_cash_flow", 4, 10)
    cash = next(card for card in build_chart_value_readouts(bundle, docs) if "cash_profit" in card["id"])
    assert "未呈反向变动" in cash["business_meaning"]
    assert "不证明利润已全部回款" in cash["business_meaning"]


def test_visual_estimates_cannot_influence_source_table_readouts_and_output_is_independent(inputs):
    bundle, docs = inputs
    expected = build_chart_value_readouts(bundle, docs)
    bundle["chart_review"] = {"observations": [{"points": [{"metric": "revenue", "value": "9999999999999"}]}]}
    assert build_chart_value_readouts(bundle, docs) == expected
    expected[0]["source_values"][0]["evidence"][0]["exact_text"] = "mutated"
    assert build_chart_value_readouts(bundle, docs)[0]["source_values"][0]["evidence"][0]["exact_text"] != "mutated"


def test_same_quarterly_table_available_to_both_reports_does_not_duplicate_cards(inputs):
    bundle, docs = inputs
    old = copy.deepcopy(bundle["reports"][0])
    old.update(side="old", report_document_id="older", cutoff="2026-03-30")
    bundle["reports"].insert(0, old)
    bundle["quarterly_facts"][0]["available_before"].append("older")
    docs["older"] = SimpleNamespace(meta=SimpleNamespace(company="样本公司", published_at=date(2026, 3, 30)))
    cards = build_chart_value_readouts(bundle, docs)
    assert len(cards) == 3 and all(c["report_document_id"] == "research" for c in cards)
