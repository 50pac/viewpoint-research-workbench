from copy import deepcopy
from decimal import Decimal

import pytest
from test_analysis_engine import pair

from viewpoint_archive.conclusion_groups import group_results
from viewpoint_archive.financial_analysis import analyze_filing
from viewpoint_archive.research_financial_bridge import (
    _encoded,
    _publish,
    financial_cards,
    financial_readout,
    verify_financial_bundle,
)


def test_card_adapter_reports_facts_and_ratios_without_duplicate_revenue():
    values = (*pair("100", "120", "revenue"), *pair("100", "120", "total_revenue"),
        *pair("10", "15", "parent_profit"), *pair("20", "18", "operating_cash_flow"))
    report = analyze_filing(values, "600690-2025FY", "test").model_dump(mode="json")
    cards = financial_cards(report)
    assert len({c["id"] for c in cards}) == len(cards)
    assert "financial-total_revenue" not in {c["id"] for c in cards}
    assert "financial-revenue" in {c["id"] for c in cards}
    assert all(c["status"] == "calculated" and c["values"] and c["calculations"] for c in cards)
    groups = group_results({"financial_analysis": {"conclusions": cards}})
    assert len(groups["confirmed_change"]) + len(groups["unchanged"]) == len(cards)
    assert not groups["possible_change"]


def test_zero_change_is_reference_and_missing_metric_does_not_become_bad_business():
    report = analyze_filing(pair("100", "100", "revenue"), "600690-2025FY", "test").model_dump(mode="json")
    cards = financial_cards(report)
    assert len(cards) == 1 and cards[0]["category"] == "unchanged"
    assert not group_results({"financial_analysis": {"conclusions": cards}})["confirmed_change"]


def test_financial_immutable_packet_rejects_modified_conclusions_and_file(tmp_path):
    bundle = {"reports": [], "conclusions": [{"value": "1"}], "issues": []}
    bundle["proof"] = _publish(tmp_path, _encoded(bundle))
    verify_financial_bundle(tmp_path, bundle, {})
    changed = deepcopy(bundle)
    changed["conclusions"][0]["value"] = "999"
    with pytest.raises(ValueError, match="不一致"):
        verify_financial_bundle(tmp_path, changed, {})
    (tmp_path / bundle["proof"]["path"]).write_bytes(b"changed")
    with pytest.raises(ValueError, match="改变"):
        verify_financial_bundle(tmp_path, bundle, {})


def test_card_rate_arithmetic_is_preserved_exactly():
    report = analyze_filing(pair("237", "206", "parent_profit"), "600690-2025FY", "test").model_dump(mode="json")
    card = financial_cards(report)[0]
    assert Decimal(card["calculations"][0]["difference_cny"]) == -31
    assert card["values"][0]["amount_cny"] == "237"


def test_readout_states_cash_profit_divergence_without_claiming_cause_or_value():
    report = analyze_filing((*pair("100", "120", "revenue"), *pair("10", "11", "parent_profit"),
        *pair("20", "18", "operating_cash_flow")), "600690-2025FY", "test").model_dump(mode="json")
    notes = financial_readout(report, {})
    assert len(notes) == 2
    assert "利润增速低于收入" in notes[0]["conclusion"]
    assert "分化" in notes[1]["conclusion"] and "原表确认" in notes[1]["conclusion"]
    assert not financial_readout(analyze_filing((), "600690-2025FY", "test").model_dump(mode="json"), {})
