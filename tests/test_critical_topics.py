import json
from copy import deepcopy
from datetime import date

import pytest

from viewpoint_archive.critical_topics import (
    _build_review_v1,
    build_critical_topic_review,
    verify_critical_topic_review,
)
from viewpoint_archive.domain import Document, DocumentMeta, Page, text_digest


def document(identifier, text, *, year=2026, page=1, company="海尔智家"):
    pages = [Page(number=page, text=text, status="text")]
    return Document(id=identifier, sha256=identifier * 8, text_sha256=text_digest(pages),
        meta=DocumentMeta(company=company, institution="券商", title="分红规划", kind="report",
            published_at=date(year, 4, 4)), pages=pages, acquired_at="test", parser="test")


def topic(review, key):
    return next(row for row in review["topics"] if row["key"] == key)


def test_budget_independent_checks_keep_buyback_plan_range_purpose_and_dividend_lower_bounds():
    old = document("old", "公司经营稳健。")
    new = document("new", "公司拟回购30-60 亿元A股股份，股份将用于员工持股计划。"
        "预计2026年现金分红率不低于58%，2027/2028年现金分红率不低于60%。")
    review = build_critical_topic_review(old, new)
    buyback = next(v for v in topic(review, "buybacks")["observations"]["new"] if v["value"])
    assert (buyback["value"], buyback["upper"], buyback["relation"], buyback["modality"]) == ("30", "60", "range", "proposed")
    assert "员工持股" in buyback["purpose"] and "注销" in buyback["purpose_note"]
    values = [v for v in topic(review, "dividends")["observations"]["new"] if v["value"]]
    assert [(v["period"], v["value"], v["relation"]) for v in values] == [
        ("2026", "58", "lower_bound"), ("2027", "60", "lower_bound"), ("2028", "60", "lower_bound")]
    assert not topic(review, "dividends")["comparisons"]
    assert topic(review, "buybacks")["status"] == "identified_unpaired"
    assert topic(review, "eps")["status"] == "not_mentioned"
    verify_critical_topic_review(review, old, new)
    changed = deepcopy(review)
    changed["topics"][0]["observations"]["new"][-1]["relation"] = "point"
    with pytest.raises(ValueError, match="限定词"):
        verify_critical_topic_review(changed, old, new)


def test_forecast_vectors_align_same_target_year_and_do_not_create_current_price_target():
    old = document("old", "预计公司2025-2027年归母利润213/237/263亿；EPS=2.27/2.53/2.80元，对应PE=12/11/10x。")
    new = document("new", "预计公司2026-2028年归母利润206/226/246亿；EPS=2.20/2.41/2.63元，对应PE=9.7/8.9/8.1x。合理估值收盘价21.38元。")
    review = build_critical_topic_review(old, new)
    eps = topic(review, "eps")["comparisons"]
    assert [(r["period"], r["old"]["value"], r["new"]["value"]) for r in eps] == [
        ("2026", "2.53", "2.20"), ("2027", "2.80", "2.41")]
    pe = topic(review, "valuation")
    assert len(pe["comparisons"]) == 2
    assert all("股价" in row["scope"] for row in pe["comparisons"])
    assert not any(v["metric"] == "target_price" for v in pe["observations"]["new"])


def test_rating_is_direct_statement_not_definition_and_negated_rating_never_confirms():
    old = document("old", "维持优于大市评级。")
    new = document("new", "维持优于大市评级。")
    definitions = Page(number=6, text="投资评级标准：优于大市，弱于大市。", status="text")
    new = new.model_copy(update={"pages": [*new.pages, definitions], "text_sha256": text_digest([*new.pages, definitions])})
    review = build_critical_topic_review(old, new)
    assert topic(review, "rating")["comparisons"][0]["status"] == "reported_unchanged"
    negated = document("new", "不再维持优于大市评级。")
    assert not topic(build_critical_topic_review(old, negated), "rating")["comparisons"]


def test_compared_status_does_not_merge_lower_bound_with_point_or_distinct_company():
    old = document("old", "预计2026年现金分红率不低于58%。")
    new = document("new", "预计2026年现金分红率为60%。")
    assert not topic(build_critical_topic_review(old, new), "dividends")["comparisons"]
    other = document("new", "预计2026年现金分红率不低于60%。", company="另一公司")
    assert not topic(build_critical_topic_review(old, other), "dividends")["comparisons"]


def test_unread_pages_explicit_and_tail_pages_are_checked_without_model_page_budget():
    old = document("old", "公司经营稳健。")
    new = document("new", "目标价为35元。", page=15)
    scan = Page(number=16, text="", status="needs_ocr")
    new = new.model_copy(update={"pages": [*new.pages, scan], "text_sha256": text_digest([*new.pages, scan])})
    review = build_critical_topic_review(old, new)
    assert review["checked_pages"]["new"] == [15]
    assert review["unread_pages"]["new"] == [16]
    assert any(v["metric"] == "target_price" for v in topic(review, "valuation")["observations"]["new"])


def test_vector_condition_is_not_silently_converted_to_unqualified_point_comparison():
    old = document("old", "如果需求恢复，预计公司2026-2027年归母利润206/226亿，EPS=2.20/2.41元。")
    new = document("new", "如果需求恢复，预计公司2026-2027年归母利润216/236亿，EPS=2.30/2.51元。")
    review = build_critical_topic_review(old, new)
    assert not topic(review, "eps")["comparisons"]
    assert all(v["relation"] == "conditional" for v in topic(review, "eps")["observations"]["new"] if v["value"])


def test_same_year_is_not_automatically_a_dividend_plan_without_intent_words():
    old = document("old", "2026年现金分红率为55%。")
    new = document("new", "2026年现金分红率为58%。")
    review = build_critical_topic_review(old, new)
    rows = [v for v in topic(review, "dividends")["observations"]["new"] if v["value"]]
    assert rows[0]["modality"] == "reported_not_independently_verified"


@pytest.mark.parametrize("key,old_text,new_text,metric,old_value,new_value", [
    ("dividends", "2025年每股派发1.00元。", "2025年每股派发1.20元。", "dividend_per_share", "1.00", "1.20"),
    ("buybacks", "2026年公司拟回购30-60亿元，股份用于注销。", "2026年公司拟回购40-80亿元，股份用于注销。", "buyback_budget", "30", "40"),
    ("valuation", "2026年目标价为30元。", "2026年目标价为35元。", "target_price", "30", "35"),
])
def test_dated_topic_revisions_are_compared_with_source_bound_amounts(key, old_text, new_text, metric, old_value, new_value):
    old, new = document("old", old_text), document("new", new_text)
    review = build_critical_topic_review(old, new)
    comparisons = topic(review, key)["comparisons"]
    assert len(comparisons) == 1
    row = comparisons[0]
    assert (row["metric"], row["old"]["value"], row["new"]["value"]) == (metric, old_value, new_value)
    assert row["status"] == "reported_change"
    assert row["id"].startswith("topic-comparison-")
    assert row["comparison_kind"] == "reported_topic_revision"
    assert row["id"] == topic(build_critical_topic_review(old, new), key)["comparisons"][0]["id"]
    for side, text in (("old", old_text), ("new", new_text)):
        quote = row[side]["quote"]
        assert quote["text"] == text[quote["start"]:quote["end"]]
        assert row[side]["period"] in quote["text"]
    if metric == "buyback_budget":
        assert (row["old"]["upper"], row["new"]["upper"]) == ("60", "80")
        assert "30—60" in row["conclusion"] and "40—80" in row["conclusion"]
        assert "未验证同一方案" in row["scope"]
    verify_critical_topic_review(json.loads(json.dumps(review)), old, new)


@pytest.mark.parametrize("key,old_text,new_text", [
    ("dividends", "2025年每股派发1元。", "2026年每股派发1.2元。"),
    ("dividends", "每股派发1元。", "每股派发1.2元。"),
    ("dividends", "2025年每股派发1元（含税）。", "2025年每股派发1.2元（税后）。"),
    ("dividends", "2025年中期每股派发1元。", "2025年每股派发1.2元。"),
    ("dividends", "2025年特别每股派发1元。", "2025年每股派发1.2元。"),
    ("dividends", "2025年每股派发1港元。", "2025年每股派发1.2美元。"),
    ("buybacks", "2026年公司拟回购30-60亿元，股份用于注销。", "2026年公司拟回购40-80亿元，股份用于员工持股。"),
    ("buybacks", "2026年公司拟回购30-60亿元，股份用于注销。", "2026年公司已完成回购40亿元，股份用于注销。"),
    ("buybacks", "2026年公司拟回购30-60亿元。", "2026年公司拟回购40-80亿元。"),
    ("buybacks", "2026年第一期回购方案拟回购30-60亿元，股份用于注销。", "2026年第二期回购方案拟回购40-80亿元，股份用于注销。"),
    ("buybacks", "2026年回购方案A拟回购30-60亿元，股份用于注销。", "2026年回购方案B拟回购40-80亿元，股份用于注销。"),
    ("buybacks", "2026年公司拟回购30-60亿元A股，股份用于注销。", "2026年公司拟回购40-80亿元H股，股份用于注销。"),
    ("buybacks", "2026年公司拟回购30-60亿元，股份用于注销。", "2027年公司拟回购40-80亿元，股份用于注销。"),
    ("valuation", "2026年目标价为30元。", "2027年目标价为35元。"),
    ("valuation", "目标价为30元。", "目标价为35元。"),
    ("valuation", "2026年4月4日目标价为30元。", "2026年4月5日目标价为35元。"),
    ("valuation", "2025-2026年目标价为30元。", "2025-2026年目标价为35元。"),
])
def test_topic_revisions_do_not_merge_periods_purposes_schemes_or_units(key, old_text, new_text):
    review = build_critical_topic_review(document("old", old_text), document("new", new_text))
    assert not topic(review, key)["comparisons"]


@pytest.mark.parametrize("prefix", ["如果需求恢复，", "假设需求恢复，", "若需求恢复，", "在乐观情景条件下，", "有望", "可能"])
@pytest.mark.parametrize("key,old_body,new_body", [
    ("dividends", "2025年每股派发1元。", "2025年每股派发1.2元。"),
    ("buybacks", "2026年公司拟回购30-60亿元，股份用于注销。", "2026年公司拟回购40-80亿元，股份用于注销。"),
    ("valuation", "2026年目标价为30元。", "2026年目标价为35元。"),
])
def test_equal_conditional_language_does_not_turn_into_unqualified_topic_revision(prefix, key, old_body, new_body):
    review = build_critical_topic_review(document("old", prefix+old_body), document("new", prefix+new_body))
    assert not topic(review, key)["comparisons"]
    assert any("conditional" in r.get("comparison_blockers", [])
               for r in topic(review, key)["observations"]["new"] if r["value"])


def test_same_explicit_buyback_scheme_and_announcement_date_can_compare_but_different_dates_cannot():
    prefix = "2026年度回购方案，2026年2月1日董事会公告，"
    old = document("old", prefix+"拟回购30-60亿元，股份用于注销。")
    new = document("new", prefix+"拟回购40-80亿元，股份用于注销。")
    review = build_critical_topic_review(old, new)
    row = topic(review, "buybacks")["comparisons"][0]
    assert row["old"]["announcement_dates"] == ["2026-02-01"]
    other = document("new", (prefix+"拟回购40-80亿元，股份用于注销。").replace("2月1日", "3月1日"))
    assert not topic(build_critical_topic_review(old, other), "buybacks")["comparisons"]


def test_negated_approximate_and_conflicting_amounts_remain_unpaired():
    old = document("old", "2025年每股派发1元。")
    for text in ("2025年不再每股派发1.2元。", "2025年每股派发约1.2元。",
                 "2025年每股派发1.2元。2025年每股派发1.3元。"):
        assert not topic(build_critical_topic_review(old, document("new", text)), "dividends")["comparisons"]
    assert topic(build_critical_topic_review(old, document("new", "2025年每股派发1.00元。")), "dividends")["comparisons"][0]["status"] == "reported_unchanged"


def test_long_risk_sections_keep_every_item_and_do_not_treat_order_or_punctuation_as_change():
    items = [f"区域{i}需求恢复不及预期且汇率波动影响订单兑现" for i in range(1, 21)]
    old_text = "风险提示："+"；".join(items)+"。"
    new_items = [*items[:-1], "原材料价格大幅上涨"]
    old, new = document("old", old_text), document("new", "风险提示："+"。\n".join(new_items)+"。")
    review = build_critical_topic_review(old, new)
    row = topic(review, "risks")["comparisons"][0]
    assert len(old_text) > 250
    assert len(row["old"]["risk_items"]) == 20
    assert row["old"]["quote"]["text"] == old_text
    assert row["added_items"] == ["原材料价格大幅上涨"]
    assert row["removed_items"] == [items[-1]]
    assert len([r for r in topic(review, "risks")["observations"]["new"] if r["metric"] == "disclosed_risk_item"]) == 20
    reordered = document("new", "风险提示："+"；".join(reversed(items))+"。")
    unchanged = topic(build_critical_topic_review(old, reordered), "risks")["comparisons"][0]
    assert unchanged["status"] == "reported_unchanged"
    assert not unchanged["added_items"] and not unchanged["removed_items"]
    assert "风险发生、消除" in unchanged["conclusion"]


def test_risk_section_stops_before_disclaimer_and_one_sided_risk_is_not_a_confirmed_change():
    old = document("old", "经营稳定。")
    new = document("new", "风险提示：1、原材料涨价；2、海外需求下降。\n免责声明：本公司不承诺收益。")
    review = build_critical_topic_review(old, new)
    assert not topic(review, "risks")["comparisons"]
    concrete = next(r for r in topic(review, "risks")["observations"]["new"] if r["metric"] == "disclosed_risk_list")
    assert concrete["risk_items"] == ["原材料涨价", "海外需求下降"]
    assert "免责声明" not in concrete["quote"]["text"]


def test_risk_item_numbers_are_preserved_and_following_forecast_heading_is_excluded():
    text = "风险提示：1.5%汇率波动可能影响订单；(2) 原材料上涨。\n五、盈利预测与估值\n预计公司2026年盈利增加。"
    review = build_critical_topic_review(document("old", text), document("new", text))
    row = topic(review, "risks")["comparisons"][0]
    assert row["old"]["risk_items"] == ["1.5%汇率波动可能影响订单", "原材料上涨"]
    assert "预计公司" not in row["old"]["quote"]["text"]


def test_flattened_inline_investment_section_is_not_absorbed_into_risk_items():
    old_text = "风险提示：行业竞争加剧；原材料上涨；需求恢复不及预期。 投资建议：上调盈利预测。 盈利预测和财务指标 2025 2026。"
    new_text = old_text.replace("上调盈利预测", "下调盈利预测")
    review = build_critical_topic_review(document("old", old_text), document("new", new_text))
    row = topic(review, "risks")["comparisons"][0]
    assert row["old"]["risk_items"] == ["原材料上涨", "行业竞争加剧", "需求恢复不及预期"]
    assert row["status"] == "reported_unchanged"
    assert "投资建议" not in row["old"]["quote"]["text"]


def test_plan_amount_is_not_relabelled_as_implemented_by_a_later_execution_amount():
    text = "2026年公司拟回购30-60亿元，累计回购20亿元，股份用于注销。"
    review = build_critical_topic_review(document("old", text), document("new", text))
    rows = [r for r in topic(review, "buybacks")["observations"]["new"] if r["value"]]
    assert [(r["value"], r["modality"]) for r in rows] == [("30", "proposed"), ("20", "implemented")]


def test_same_dated_dividend_for_different_company_is_not_compared():
    old = document("old", "2025年每股派发1元。")
    new = document("new", "2025年每股派发1.2元。", company="另一公司")
    assert not topic(build_critical_topic_review(old, new), "dividends")["comparisons"]


def test_buyback_share_count_is_not_a_budget_and_foreign_currency_is_kept():
    text = "2026年拟回购30亿股，股份用于注销。2026年拟回购2亿美元，股份用于注销。2026年拟回购3亿元人民币，股份用于注销。"
    review = build_critical_topic_review(document("old", text), document("new", text))
    rows = [r for r in topic(review, "buybacks")["observations"]["new"] if r["value"]]
    assert [(r["value"], r["unit"], r["currency"]) for r in rows] == [
        ("2", "亿美元（原文）", "USD"), ("3", "亿元（原文）", "CNY")]


@pytest.mark.parametrize("old_text,new_text", [
    ("2026年拟回购60-30亿元，股份用于注销。", "2026年拟回购80-40亿元，股份用于注销。"),
    ("2026年拟回购-30亿元，股份用于注销。", "2026年拟回购-40亿元，股份用于注销。"),
])
def test_invalid_budget_amounts_are_preserved_but_not_compared(old_text, new_text):
    review = build_critical_topic_review(document("old", old_text), document("new", new_text))
    assert not topic(review, "buybacks")["comparisons"]
    assert any("invalid_amount_or_range" in r.get("comparison_blockers", [])
        for r in topic(review, "buybacks")["observations"]["new"] if r["value"])


def test_contract_words_do_not_mean_approximate_amounts():
    old = document("old", "公司未违约，2025年每股派发1元。")
    new = document("new", "公司未违约，2025年每股派发1.2元。")
    assert topic(build_critical_topic_review(old, new), "dividends")["comparisons"][0]["status"] == "reported_change"


def test_v1_saved_review_remains_verifiable_and_unknown_versions_are_rejected():
    old = document("old", "2025年每股派发1元。风险提示：原材料上涨。")
    new = document("new", "2025年每股派发1.2元。风险提示：需求下降。")
    legacy = _build_review_v1(old, new)
    assert legacy["schema_version"] == "critical-topics-v1"
    verify_critical_topic_review(json.loads(json.dumps(legacy)), old, new)
    current = build_critical_topic_review(old, new)
    assert current["schema_version"] == "critical-topics-v3"
    verify_critical_topic_review(json.loads(json.dumps(current)), old, new)
    current["schema_version"] = "future"
    with pytest.raises(ValueError):
        verify_critical_topic_review(current, old, new)
