"""Important original disclosures remain useful without inventing changes."""
from copy import deepcopy

import pytest
from streamlit.testing.v1 import AppTest
from test_critical_topics import document, topic

from viewpoint_archive.critical_topics import (
    _build_review_v2,
    build_critical_disclosure_review,
    build_critical_topic_review,
    verify_critical_disclosure_review,
    verify_critical_topic_review,
)


def test_unpaired_capital_return_has_source_bound_independent_conclusions():
    old = document("old", "公司经营稳健。")
    new = document("new", "公司拟回购30-60亿元，股份用于员工持股。"
                   "预计2026年现金分红率不低于58%，2027/2028年现金分红率不低于60%。")
    result = build_critical_topic_review(old, new)
    buyback = topic(result, "buybacks")["disclosures"][0]
    assert buyback["status"] == "reported_disclosure"
    assert buyback["side"] == "new" and buyback["period"] is None
    assert "30—60" in buyback["conclusion"] and "拟议" in buyback["conclusion"]
    assert any("未唯一注明" in row for row in buyback["unresolved"])
    assert any("预算不等于实际" in row for row in buyback["unresolved"])
    dividend = topic(result, "dividends")["disclosures"]
    assert [(row["period"], row["value"]) for row in dividend] == [
        ("2026", "58"), ("2027", "60"), ("2028", "60")]
    assert all("下限" in row["conclusion"] and "规划／预测" in row["conclusion"] for row in dividend)
    assert not topic(result, "dividends")["comparisons"]
    for row in [buyback, *dividend]:
        quote = row["quote"]
        assert quote["text"] == new.pages[0].text[quote["start"]:quote["end"]]
        assert "不证明公司已实施" in row["scope"]
    verify_critical_topic_review(result, old, new)


def test_paired_topic_is_not_repeated_as_unpaired_disclosure_and_v2_replays():
    old, new = document("old", "2026年目标价为30元。"), document("new", "2026年目标价为35元。")
    legacy = _build_review_v2(old, new)
    original = deepcopy(legacy)
    verify_critical_topic_review(legacy, old, new)
    result = build_critical_topic_review(old, new)
    assert not topic(result, "valuation")["disclosures"]
    current_rows = topic(result, "valuation")["comparisons"]
    legacy_rows = topic(legacy, "valuation")["comparisons"]
    assert [(row["metric"], row["period"], row["old"]["value"], row["new"]["value"], row["status"])
            for row in current_rows] == [(row["metric"], row["period"], row["old"]["value"], row["new"]["value"], row["status"])
            for row in legacy_rows]
    assert current_rows[0]["unit"] == "元/股（币种未注明）"
    assert legacy == original and legacy["schema_version"] == "critical-topics-v2"


@pytest.mark.parametrize("text,expected", [
    ("如果需求恢复，预计2026年现金分红率不低于58%。", "附条件的"),
    ("2026年公司取消回购30-60亿元计划。", "取消或否定"),
])
def test_conditions_and_cancellation_stay_visible_in_statement(text, expected):
    old, new = document("old", "经营正常。"), document("new", text)
    result = build_critical_topic_review(old, new)
    rows = [row for item in result["topics"] for row in item["disclosures"]]
    assert rows and all(expected in row["conclusion"] or "原文列示" in row["conclusion"] for row in rows)
    assert all("未形成可比前后变化" in row["conclusion"] for row in rows)
    changed = deepcopy(result)
    selected = next(item for item in changed["topics"] if item["disclosures"])
    selected["disclosures"][0]["conclusion"] = "公司已经完成计划，未来盈利确定增长。"
    with pytest.raises(ValueError, match="限定词"):
        verify_critical_topic_review(changed, old, new)


def test_missing_new_value_does_not_imply_withdrawal_and_keywords_are_not_conclusions():
    result = build_critical_topic_review(document("old", "拟回购30-60亿元。"), document("new", "关注分红和回购。"))
    rows = topic(result, "buybacks")["disclosures"]
    assert len(rows) == 1 and rows[0]["side"] == "old"
    assert "前篇研报披露" in rows[0]["conclusion"]
    assert not topic(result, "dividends")["disclosures"]
    assert "不等于该事项首次出现或被撤回" in rows[0]["scope"]


def test_important_disclosure_conclusions_are_visible_in_the_workbench():
    review = build_critical_topic_review(document("old", "经营正常。"), document("new", "拟回购30-60亿元，股份用于员工持股。"))
    snapshot = {"critical_topic_review": review, "findings": []}
    source = "from viewpoint_archive.research_layers_page import show_research_layers\n" + f"show_research_layers({snapshot!r})"
    app = AppTest.from_string(source, default_timeout=20).run()
    assert not app.exception
    assert any("30—60" in item.value and "拟议" in item.value for item in app.info)
    assert any("不计入已确认经营变化" in item.value for item in app.caption)


def test_single_and_different_institutions_keep_originals_without_inventing_a_pair():
    first = document("first", "2026年目标价为30元。拟回购30-60亿元。")
    second = document("second", "2026年目标价为30元。拟回购30-60亿元。")
    second = second.model_copy(update={"meta": second.meta.model_copy(update={"institution": "另一券商"})})
    single = build_critical_disclosure_review([first])
    assert single["review_mode"] == "single"
    assert all(not item["comparisons"] for item in single["topics"])
    verify_critical_disclosure_review(single, [first])
    result = build_critical_disclosure_review([second, first])
    targets = topic(result, "valuation")["disclosures"]
    assert len(targets) == 2 and {row["institution"] for row in targets} == {"券商", "另一券商"}
    assert result["review_mode"] == "collection"
    assert all(not item["comparisons"] for item in result["topics"])
    assert build_critical_disclosure_review([first, second]) == result
    changed = deepcopy(result)
    topic(changed, "valuation")["disclosures"][0]["institution"] = "错误机构"
    with pytest.raises(ValueError, match="机构"):
        verify_critical_disclosure_review(changed, [first, second])


@pytest.mark.parametrize("mode,single", [("research", True), ("comprehensive", True), ("research", False)])
def test_single_or_collection_worker_stores_and_replays_independent_disclosures(tmp_path, mode, single):
    from contextlib import closing

    from test_analysis_workflow import spec
    from test_archive import SyntheticProvider, finish, inputs

    from viewpoint_archive.archive import RunArchive

    with closing(RunArchive(tmp_path / "store", SyntheticProvider())) as archive:
        ids = inputs(archive, tmp_path)
        selected = spec(mode, ids, "critical-worker", single=single)
        if not single:
            from viewpoint_archive.materials import source_path
            original = archive.documents(ids=[ids[0]])[0]
            other = archive.ingest(source_path(archive, original),
                original.meta.model_copy(update={"institution": "Another broker"}))
            selected["report_document_ids"] = [other.id, ids[1]]
        result = finish(archive, archive.submit_analysis(selected))
        # This fixture has no financial workspace; the independent research
        # disclosure step must still finish and replay in a partial package.
        assert result["status"] == ("partial" if mode == "comprehensive" else "completed"), result["errors"]
        review = result["critical_topic_review"]
        assert review["review_mode"] == ("single" if single else "collection")
        assert all(not item["comparisons"] for item in review["topics"])
        assert archive.replay(result["id"]) == result
