"""Reference titles and decorative marks are not issuer disclosures or risks."""
from copy import deepcopy

import pytest
from test_critical_topics import document, topic

from viewpoint_archive.critical_topics import (
    CONTENT_SCOPE_POLICY,
    _build_critical_disclosure_review,
    _build_current_review,
    build_critical_disclosure_review,
    build_critical_topic_review,
    observe_current_topics,
    verify_critical_disclosure_review,
    verify_critical_topic_review,
)


def test_interleaved_related_title_does_not_create_current_dividend_disclosure():
    doc = document("new", "相关研究报告 <<目标公司2024年年报点评：中期 "
        "报告期手续费收入398.55亿元、同比5.99%。分项看，财富管理手续费及佣金收入 "
        "分红落地，静待零售回暖>>--2025- 161.92亿元、同比26.53%。")
    legacy = _build_critical_disclosure_review([doc])
    current = build_critical_disclosure_review([doc])
    assert topic(legacy, "dividends")["new_state"] == "identified"
    assert topic(current, "dividends")["new_state"] == "not_mentioned"
    assert current["content_scope_policy"] == CONTENT_SCOPE_POLICY
    verify_critical_disclosure_review(current, [doc])
    verify_critical_disclosure_review(deepcopy(legacy), [doc])


def test_current_dividend_inside_interleaved_reference_span_is_not_erased():
    doc = document("new", "相关研究报告 <<公司年报点评：收入回暖 "
        "本次公司拟分红，每股派发1.2元，2026年现金分红率为35%。 "
        "资产质量平稳>>--2025-03-30。")
    found = observe_current_topics(doc)["dividends"]
    assert any(r["metric"] == "dividend_per_share" and r["value"] == "1.2" for r in found)
    assert any(r["metric"] == "dividend_payout_ratio" and r["value"] == "35" for r in found)
    assert any(r["metric"] == "dividends" and r["exact_term"] == "分红" for r in found)


def test_mentions_without_explicit_dated_reference_delimiters_are_retained():
    for text in ("公司分红落地，静待零售回暖。", "相关研究报告涉及分红，当前每股派发1元。",
                 "公司分红落地，静待零售回暖>>，未来继续观察。",
                 "<<历史年报>>--2025-03-30。公司分红落地，静待零售回暖>>--2026-03-30。"):
        assert observe_current_topics(document("new", text))["dividends"]


def test_symbol_only_risk_is_removed_but_source_quote_and_real_thresholds_are_retained():
    doc = document("new", "风险提示：市场波动影响投资收益；零售资产质量承压。 ◼ 盈利预测和财务指标2026E。")
    before = _build_critical_disclosure_review([doc])
    assert any(r.get("value") == "◼" for r in topic(before, "risks")["observations"]["new"])
    after = build_critical_disclosure_review([doc])
    rows = topic(after, "risks")["observations"]["new"]
    risk_list = next(r for r in rows if r["metric"] == "disclosed_risk_list")
    assert risk_list["risk_items"] == ["市场波动影响投资收益", "零售资产质量承压"]
    assert "◼" in risk_list["quote"]["text"]  # Preserve exact source, never clean a quotation.
    assert not any(r.get("value") == "◼" for r in rows)
    threshold = observe_current_topics(document("threshold", "风险提示：油价上涨20%；A股流动性下降；2。"))
    assert {r["value"] for r in threshold["risks"] if r["metric"] == "disclosed_risk_item"} == {
        "油价上涨20%", "A股流动性下降", "2"}
    verify_critical_disclosure_review(before, [doc])
    verify_critical_disclosure_review(after, [doc])


def test_pair_replay_keeps_old_scope_and_rejects_unknown_or_tampered_new_policy():
    old = document("old", "风险提示：市场波动。 ◼ 盈利预测和财务指标。")
    new = document("new", "风险提示：市场波动；零售资产质量承压。 ◼ 盈利预测和财务指标。")
    legacy = _build_current_review(old, new)
    frozen = deepcopy(legacy)
    current = build_critical_topic_review(old, new)
    verify_critical_topic_review(legacy, old, new)
    verify_critical_topic_review(current, old, new)
    assert legacy == frozen and "content_scope_policy" not in legacy
    comparison = topic(current, "risks")["comparisons"][0]
    assert comparison["added_items"] == ["零售资产质量承压"]
    assert "◼" not in comparison["unchanged_items"]
    invalid = deepcopy(current)
    invalid["content_scope_policy"] = "unknown"
    with pytest.raises(ValueError, match="策略"):
        verify_critical_topic_review(invalid, old, new)
    invalid = deepcopy(current)
    topic(invalid, "risks")["observations"]["new"][1]["value"] = "凭空增加风险"
    with pytest.raises(ValueError):
        verify_critical_topic_review(invalid, old, new)
