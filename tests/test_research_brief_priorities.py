"""Reader priorities follow saved, located research conclusions, not checklists."""
import io
import json
import zipfile
from copy import deepcopy
from xml.etree import ElementTree as ET

import pdfplumber
import pytest
from streamlit.testing.v1 import AppTest

from viewpoint_archive.reading_brief import build_reading_brief, reading_metrics
from viewpoint_archive.report_exports import export_report, report_rows
from viewpoint_archive.report_presentation import build_report_model
from viewpoint_archive.result_editorial import build_result_editorial


def research_snapshot():
    snapshot = {"id": "research-priority", "status": "completed", "mode": "research",
        "company": {"name": "示例医药股份有限公司"}, "analysis_spec": {"mode": "research"},
        "sources": {key: {"title": "半年报点评", "institution": institution, "published_at": "2026-08-24",
                          "format": "pdf", "sha256": key * 64}
                    for key, institution in (("a", "甲证券"), ("b", "乙证券"))},
        "research_synthesis": {"mode": "cross_institution", "consensus": [], "disagreements": [],
                               "not_comparable": [], "unique_views": []},
        "critical_topic_review": {"review_mode": "collection", "topics": [
            {"key": "dividends", "label": "分红与股东回报", "status": "not_mentioned", "observations": {},
             "note": "按每份原件分别核对披露，不构造不存在的前后变化或跨机构同一方案。"},
            {"key": "buybacks", "label": "股份回购", "status": "not_mentioned", "observations": {},
             "note": "按每份原件分别核对披露，不构造不存在的前后变化或跨机构同一方案。"}]}}
    for year in (2028, 2027, 2026):
        for metric in ("营业收入", "归母净利润"):
            row = {"id": f"{year}-{metric}", "title": metric, "metric": metric, "period": f"{year}FY",
                "nature": "forecast", "institutions": ["甲证券", "乙证券"],
                "conclusion": f"{year}年{metric}原文列示预测分别为100亿元和120亿元，差额20亿元。",
                "scope": "仅比较机构列示预测；经济范围与模型假设未经独立认证，预测尚未实现。",
                "observations": [{"institution": institution, "published_at": "2026-08-24",
                    "statement": f"预计{year}年{metric}{amount}亿元，以新品获批为前提。",
                    "quote": {"document_id": key, "page": 2, "start": 10, "end": 50,
                              "text": f"预计{year}年{metric}{amount}亿元，以新品获批为前提。"}}
                    for key, institution, amount in (("a", "甲证券", 100), ("b", "乙证券", 120))]}
            snapshot["research_synthesis"]["disagreements"].append(row)
    return snapshot


def test_forecast_disagreements_precede_unsourced_checklists_without_promoting_actual_facts():
    snapshot = research_snapshot()
    before = deepcopy(snapshot)
    model = build_report_model(snapshot)
    editorial = model["editorial"]
    brief = build_reading_brief(model)
    assert len(brief["findings"]) == 6 <= 10
    assert all(item["category"] == "机构分歧" for item in brief["findings"])
    assert all(item["period"] == "2026年全年" for item in brief["findings"][:2])
    assert len(editorial["highlights"]) == 6
    assert all(item["module"] == "机构观点综合" for item in editorial["highlights"])
    assert all(item["category"] == "机构分歧" for item in editorial["highlights"])
    assert editorial["finding_counts"]["core_total"] == 0
    assert editorial["finding_counts"]["current_actual"] == 0
    assert editorial["finding_counts"]["current_forecast"] == 0
    assert editorial["record_counts"]["evidence_gaps"] == 0
    assert {row["label"]: row["count"] for row in reading_metrics(brief)} == {
        "机构共识": 0, "原文列示分歧": 6, "口径待对齐": 0, "独家关注": 0}
    assert any("分红与股东回报" in risk["title"] for risk in brief["risks"])
    assert any("股份回购" in risk["title"] for risk in brief["risks"])
    assert all("不等于公司未发生" in risk["text"] for risk in brief["risks"] if "重要主题必检" in risk["title"])
    assert not any("尚无可导出的分类结论" in text for text in model["notices"])
    assert all(len(card["locators"]) == 2 for card in brief["findings"])
    assert all("预测尚未实现" in card["scope"] for card in brief["findings"])
    assert len(report_rows(snapshot)) == 8
    assert snapshot == before


def test_selected_institution_disagreements_are_indexed_in_gaps_without_reprinting_six_full_conclusions():
    snapshot = research_snapshot()
    before = deepcopy(snapshot)
    brief = build_reading_brief(build_report_model(snapshot))
    core_text = {card["text"] for card in brief["findings"]}
    assert len(core_text) == 6
    assert not any(risk["text"] in core_text for risk in brief["risks"])
    index = [risk for risk in brief["risks"] if risk["title"] == "已列示的机构分歧"]
    assert len(index) == 1 and len(index[0]["refs"]) == 6
    assert len(report_rows(snapshot)) == 8 and snapshot == before


def test_metrics_require_located_multi_institution_groups_and_exact_duplicates_count_once():
    snapshot = research_snapshot()
    synthesis = snapshot["research_synthesis"]
    synthesis["disagreements"].append(deepcopy(synthesis["disagreements"][0]))
    unlocated = deepcopy(synthesis["disagreements"][0])
    unlocated["conclusion"] = "空来源不得充当分歧。"
    unlocated["observations"] = []
    synthesis["disagreements"].append(unlocated)
    one = deepcopy(synthesis["disagreements"][0])
    one["observations"] = one["observations"][:1]
    one["conclusion"] = "仅一家不能形成机构共识。"
    synthesis["consensus"] = [one]
    assert {row["label"]: row["count"] for row in build_result_editorial(snapshot)["research_overview"]} == {
        "机构共识": 0, "原文列示分歧": 6, "口径待对齐": 0, "独家关注": 0}


def test_reported_negative_fact_is_not_hidden_as_missing_important_theme():
    rows = [{"模块": "重要主题披露", "结论分类": "研报原文披露", "主题": "股份回购",
             "结论与原文": "原文披露：本期未实施股份回购。", "证据定位": "S01 · 第 2 页（PDF物理页）",
             "_fact": {"fact_kind": "disclosure", "status": "reported_absence"}}]
    editorial = build_result_editorial({}, rows)
    assert len(editorial["highlights"]) == 1
    assert "本期未实施" in editorial["highlights"][0]["text"]
    assert not editorial["working_notes"]


def test_each_unsourced_or_unpaired_theme_remains_a_distinct_gap_not_a_financial_gap():
    rows = [{"模块": "重要主题", "结论分类": category, "主题": title, "结论与原文": "逐篇检查尚未形成对比。",
             "证据定位": evidence} for category, title, evidence in (
        ("未见明确原文", "分红", ""), ("未见明确原文", "回购", ""),
        ("已识别未配对", "评级", "S01 · 第 1 页（PDF物理页）"),
        ("已识别未配对", "每股收益", "S02 · 第 2 页（PDF物理页）"))]
    editorial = build_result_editorial({}, rows)
    risks = build_reading_brief({"editorial": editorial, "sections": []})["risks"]
    assert len(risks) == 4
    assert {risk["title"] for risk in risks} == {"重要主题必检：" + row["主题"] for row in rows}
    assert not editorial["highlights"]
    assert editorial["record_counts"]["evidence_gaps"] == 0


@pytest.mark.parametrize("mode", ["financial", "comprehensive"])
def test_financial_and_comprehensive_metrics_keep_actual_fact_definitions(mode):
    snapshot = research_snapshot()
    snapshot["mode"] = snapshot["analysis_spec"]["mode"] = mode
    editorial = build_result_editorial(snapshot)
    assert not editorial["research_overview"]
    assert editorial["finding_counts"]["core_total"] == 0


@pytest.mark.parametrize("extension", ["html", "docx", "pdf"])
def test_all_reading_formats_keep_forecast_and_source_limits_and_move_missing_checks_to_gaps(extension):
    snapshot = research_snapshot()
    data = export_report(snapshot, extension, profile="reading")
    if extension == "html":
        text = data.decode()
    elif extension == "docx":
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            text = "".join(ET.fromstring(archive.read("word/document.xml")).itertext())
    else:
        with pdfplumber.open(io.BytesIO(data)) as document:
            text = "\n".join(page.extract_text() or "" for page in document.pages)
    for phrase in ("原文列示分歧", "2026年", "20亿元", "预测尚未实现", "S01", "S02", "重要主题必检", "不等于公司未发生"):
        assert phrase in text
    assert "独立当期核心发现" not in text
    assert text.index("2026年") < text.index("2028年")


def test_result_ui_uses_research_metrics_and_keeps_confirmed_fact_totals_unchanged():
    snapshot = research_snapshot()
    script = "import json\nfrom viewpoint_archive.result_brief_page import render_result_brief\n"
    script += "render_result_brief(json.loads(" + repr(json.dumps(snapshot)) + "), key_prefix='multi-brief')\n"
    app = AppTest.from_string(script, default_timeout=30).run()
    assert not app.exception
    assert {item.label: item.value for item in app.metric} == {
        "机构共识": "0", "原文列示分歧": "6", "口径待对齐": "0", "独家关注": "0"}
    assert any("不代表某家预测正确" in item.value for item in app.caption)
    assert not any("核心发现统计期间" in item.value for item in app.caption)
