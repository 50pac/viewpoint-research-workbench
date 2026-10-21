import json

from streamlit.testing.v1 import AppTest
from test_report_exports import report_fixture


def test_compact_result_can_open_full_review_without_running_analysis():
    snapshot = report_fixture("comprehensive")
    encoded = json.dumps(snapshot, ensure_ascii=True)
    script = "from viewpoint_archive.result_brief_page import render_result_brief\nimport json\nimport streamlit as st\n"
    script += "result = render_result_brief(json.loads(" + repr(encoded) + "), key_prefix='brief-test')\n"
    script += "if result: st.success('完整底稿入口已开启')\n"
    app = AppTest.from_string(script, default_timeout=30).run()
    assert not app.exception
    assert any(value.value == "本次分析要点" for value in app.subheader)
    from viewpoint_archive.result_editorial import build_result_editorial

    counts = build_result_editorial(snapshot)["finding_counts"]
    shown = {value.label: value.value for value in app.metric}
    assert shown["独立当期核心发现"] == str(counts["core_total"])
    assert shown["当期已核实事实"] == str(counts["current_actual"])
    assert shown["研报预测／评级修订"] == str(counts["current_forecast"])
    assert any("含历史与派生关系" in value.label for value in app.expander)
    assert any("计划不能当作已经完成" in str(value.value) or "收入数值一致" in str(value.value) for value in app.markdown)
    assert len(app.checkbox) == 1 and not app.checkbox[0].value
    app.checkbox[0].check().run()
    assert not app.exception
    assert any("完整底稿入口" in value.value for value in app.success)


def test_verified_fact_detail_names_the_supported_metric_before_the_mixed_original():
    snapshot = {"id": "scoped-ui", "status": "completed", "single_report_result": {"findings": [{
        "id": "f1", "category": "verified_fact", "new": {"topic": "产能利用率",
            "statement": "产能利用率93.1%，AI虹吸导致其他厂商订单减少。", "rationale": "研报解释，未独立核实原因。",
            "claim": {"kind": "historical_fact", "metric": "产能利用率", "period": "2026Q1"}},
        "evidence": [{"side": "new", "status": "supports", "explanation": "一季报原文列示产能利用率93.1%。"}]}]}}
    script = "from viewpoint_archive.workflow_page import _single_results\nfrom types import SimpleNamespace\nimport json\n"
    script += "_single_results(SimpleNamespace(read_only=True), json.loads(" + repr(json.dumps(snapshot)) + "), lambda *a, **k: None, lambda *a, **k: None, documents={})\n"
    app = AppTest.from_string(script).run()
    assert not app.exception
    texts = [item.value for item in app.markdown]
    assert any("已核范围：产能利用率" in text and "93.1%" in text for text in texts)
    assert not any("AI虹吸" in text for text in texts)
    assert any("AI虹吸" in item.value for item in app.text)
    assert any(item.label == "研报原文与原因表述（未整段核实）" for item in app.expander)


def test_financial_brief_warns_on_empty_binding_and_omits_broker_revision_metric():
    snapshot = report_fixture("financial")
    snapshot["financial_result"] = {"reports": [{"coverage": {"bound_values": 0}}], "conclusions": []}
    script = "from viewpoint_archive.result_brief_page import render_result_brief\nimport json\n"
    script += "render_result_brief(json.loads(" + repr(json.dumps(snapshot)) + "), key_prefix='empty-financial')\n"
    app = AppTest.from_string(script, default_timeout=30).run()
    assert not app.exception
    assert any("关键财务原格尚未绑定" in item.value for item in app.warning)
    assert "派生财务关系" in {item.label for item in app.metric}
    assert "研报预测／评级修订" not in {item.label for item in app.metric}


def test_legacy_brief_shows_original_status_overview_without_inventing_confirmed_changes():
    from test_report_readonly_compatibility import legacy_snapshot

    snapshot = legacy_snapshot()
    script = "from viewpoint_archive.result_brief_page import render_result_brief\nimport json\n"
    script += "render_result_brief(json.loads(" + repr(json.dumps(snapshot)) + "), key_prefix='legacy-test')\n"
    app = AppTest.from_string(script).run()
    assert not app.exception
    assert {item.label: item.value for item in app.metric} == {
        "原记录列示观察": "1", "原记录已计算维度": "0", "原记录待补条目": "1"}
    assert any("未据此新增已确认经营变化" in item.value for item in app.caption)
    assert any("3,260,063,000元" in item.value for item in app.markdown)

