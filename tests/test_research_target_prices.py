"""Target evidence must preserve A/H, currencies, scenarios and legacy replay."""
from copy import deepcopy
from decimal import Decimal

import pytest
from test_research_synthesis import _doc, _point, _result

from viewpoint_archive.critical_topics import (
    _build_critical_disclosure_review,
    _build_review_v3,
    build_critical_disclosure_review,
    build_critical_topic_review,
    verify_critical_disclosure_review,
    verify_critical_topic_review,
)
from viewpoint_archive.research_synthesis import build_research_synthesis
from viewpoint_archive.research_target_prices import target_price_observations


def targets(review):
    return next(row for row in review["topics"] if row["key"] == "valuation")["disclosures"]


def test_explicit_cover_pair_binds_each_leg_and_deduplicates_repeated_fields():
    text = ("我们维持样本（600001.CH/1234.HK）持有评级，A 股和 H 股 (852) 1234 5678 "
        "目标价分别为人民币 50.0 元（较现价约 4.7%上行空间）和 54.6 港元（约13.3%上行空间）。"
        "目标价（人民币）50.0。目标价（港币）54.6。")
    doc = _doc("pair", text=text)
    rows = target_price_observations(doc)
    assert [(r["value"], r["currency"], r["security_class"], r["scenario"]) for r in rows] == [
        ("50.0", "CNY", "A", "main_target"), ("54.6", "HKD", "H", "main_target")]
    assert not any(r["period"] or r["comparison_blockers"] for r in rows)
    for row in rows:
        quote, span = row["quote"], row["target_binding"]["amount_span"]
        assert text[span[0]:span[1]] == row["value"]
        assert text[quote["start"]:quote["end"]] == quote["text"]
        assert row["target_binding"]["paired_classes_in_original_order"]
    disclosures = targets(build_critical_disclosure_review([doc]))
    assert len(disclosures) == 2
    assert "A股目标价" in disclosures[0]["conclusion"] and "人民币元/股" in disclosures[0]["conclusion"]
    assert "H股目标价" in disclosures[1]["conclusion"] and "港元/股" in disclosures[1]["conclusion"]


def test_currency_header_is_explicit_but_currency_never_implies_a_share_class():
    doc = _doc("field", text="A股目标价（港币）77。目标价（美元）12。")
    rows = target_price_observations(doc)
    assert [(r["currency"], r["security_class"]) for r in rows] == [("HKD", "A"), ("USD", "not_stated")]


def test_flattened_two_scenarios_require_independent_exact_value_labels():
    # Physical PDF text order interleaves headings and fields. The exact
    # scenario/currency/value labels, not left-to-right field position, bind them.
    text = ("情景假设：样本（1234.HK）。乐观 35 100 HKD59.3 基本 25 HKD54.6 悲观 HKD50.3 "
        "乐观情景：收入好于预期 悲观情景：收入不及预期 目标价：59.3港元 目标价：50.3港元。")
    rows = target_price_observations(_doc("scenario", text=text))
    assert [(r["value"], r["scenario"], r["target_role"]) for r in rows] == [
        ("59.3", "乐观", "scenario_target"), ("50.3", "悲观", "scenario_target")]
    assert all("conditional" in r["comparison_blockers"] for r in rows)
    assert all(r["target_binding"]["scenario_evidence"] in r["quote"]["text"] for r in rows)
    disclosures = targets(build_critical_disclosure_review([_doc("scenario", text=text)]))
    assert "乐观情景" in disclosures[0]["conclusion"] and "港元/股" in disclosures[0]["conclusion"]
    assert "悲观情景" in disclosures[1]["conclusion"]


def test_ambiguous_multi_column_scenario_does_not_use_nearest_heading_or_become_main_target():
    doc = _doc("uncertain", text="乐观情景：收入好转 悲观情景：收入承压 目标价59.3港元 目标价50.3港元。")
    rows = target_price_observations(doc)
    assert len(rows) == 2
    assert all(r["scenario"] == "scenario_unresolved" and r["target_role"] == "scenario_target" for r in rows)
    assert all("scenario_not_uniquely_bound" in r["comparison_blockers"] for r in rows)


@pytest.mark.parametrize("right", [
    "2026年H股目标价为人民币35元。",  # same currency, different security
    "2026年A股目标价为35港元。",  # same security, different currency
    "2026年A股乐观情景目标价为人民币35元。",  # scenario is not the main target
    "2026年目标价为人民币35元。",  # share class stays unknown
    "2026年A股目标价为35元。",  # bare yuan does not establish CNY
])
def test_cross_institution_targets_never_subtract_unaligned_identities(right):
    a = _doc("a", text="2026年A股目标价为人民币30元。")
    b = _doc("b", "另一机构", text=right)
    result = build_research_synthesis({}, {a.id: a, b.id: b})
    assert not result["disagreements"] and not result["consensus"]
    assert any(row["metric"] == "目标价" for row in result["not_comparable"])


def test_known_same_currency_share_class_and_unqualified_targets_compare_as_reported_estimates():
    a = _doc("a", text="2026年A股目标价为人民币30元。")
    b = _doc("b", "另一机构", text="2026年A股目标价为人民币35元。")
    result = build_research_synthesis({}, {a.id: a, b.id: b})
    row = next(row for row in result["disagreements"] if row["metric"] == "目标价")
    assert Decimal(row["numeric_range"]["gap"]) == 5
    assert row["numeric_range"]["unit"] == "人民币元/股"
    assert "A股目标价" in row["conclusion"]
    assert "甲机构为30" in row["conclusion"] and "另一机构为35" in row["conclusion"]
    assert all(o["currency"] == "CNY" and o["security_class"] == "A" for o in row["observations"])


def test_model_numeric_fallback_cannot_bypass_unknown_target_currency_or_share_class():
    a = _doc("a", text="预计2025年目标价30元。")
    b = _doc("b", "另一机构", text="预计2025年目标价35元。")
    points = [_point(d, v, nature="forecast", metric="目标价", unit="元/股") for d, v in ((a, "30"), (b, "35"))]
    result = _result(points, [a, b])
    assert not result["consensus"] and not result["disagreements"]
    assert any("币种" in reason for row in result["not_comparable"] for reason in row["comparability_reasons"])


def test_temporal_target_identity_and_conditional_scope_are_preserved():
    a = _doc("a", text="2026年A股目标价为人民币30元。")
    b = _doc("b", text="2026年A股目标价为人民币35元。")
    review = build_critical_topic_review(a, b)
    comparison = next(row for row in review["topics"] if row["key"] == "valuation")["comparisons"][0]
    assert "A股目标价" in comparison["conclusion"] and "人民币元/股" in comparison["conclusion"]
    changed = _doc("h", text="2026年H股目标价为35港元。")
    assert not next(row for row in build_critical_topic_review(a, changed)["topics"] if row["key"] == "valuation")["comparisons"]


def test_legacy_v3_and_disclosure_v1_replay_without_reinterpreting_targets():
    a = _doc("a", text="2026年目标价30港元。")
    b = _doc("b", text="2026年目标价35港元。")
    legacy = _build_review_v3(a, b)
    assert legacy["schema_version"] == "critical-topics-v3"
    verify_critical_topic_review(deepcopy(legacy), a, b)
    legacy_disclosures = _build_critical_disclosure_review([a, b], legacy=True)
    assert "target_price_binding_version" not in legacy_disclosures
    verify_critical_disclosure_review(deepcopy(legacy_disclosures), [a, b])
    current = build_critical_disclosure_review([a, b])
    verify_critical_disclosure_review(deepcopy(current), [a, b])
    tampered = deepcopy(current)
    targets(tampered)[0]["currency"] = "CNY"
    with pytest.raises(ValueError):
        verify_critical_disclosure_review(tampered, [a, b])


def test_unknown_parser_version_and_tampered_target_binding_are_rejected():
    doc = _doc("a", text="2026年A股目标价为人民币30元。")
    result = build_critical_disclosure_review([doc])
    wrong = deepcopy(result)
    wrong["target_price_binding_version"] = "future"
    with pytest.raises(ValueError):
        verify_critical_disclosure_review(wrong, [doc])
    wrong = deepcopy(result)
    targets(wrong)[0]["target_binding"]["amount_span"][0] += 1
    with pytest.raises(ValueError):
        verify_critical_disclosure_review(wrong, [doc])


@pytest.mark.parametrize("text,relation,blocker", [
    ("2026年A股目标价约人民币30元。", "approximate", "approximate"),
    ("2026年A股目标价人民币30元左右。", "approximate", "approximate"),
    ("2026年A股目标价不低于人民币30元。", "lower_bound", None),
    ("2026年A股目标价人民币30元以下。", "upper_bound", None),
    ("2026年不再给出A股目标价人民币30元。", "point", "negated_or_cancelled"),
])
def test_target_qualifiers_and_withdrawn_statement_never_turn_into_plain_forecast(text, relation, blocker):
    doc = _doc("qualified", text=text)
    rows = target_price_observations(doc)
    assert len(rows) == 1 and rows[0]["relation"] == relation
    if blocker:
        assert blocker in rows[0]["comparison_blockers"]
    if blocker == "negated_or_cancelled":
        assert rows[0]["modality"] == "cancelled_or_negated"


def test_cancelled_model_target_with_full_numeric_basis_cannot_bypass_source_limit():
    a = _doc("a", text="2025年A股目标价人民币30元不再有效。")
    b = _doc("b", "另一机构", text="2025年A股目标价人民币35元不再有效。")
    points = [_point(d, v, nature="forecast", metric="目标价", unit="人民币元/股") for d, v in ((a, "30"), (b, "35"))]
    result = _result(points, [a, b])
    assert not result["consensus"] and not result["disagreements"]
