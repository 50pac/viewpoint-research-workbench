from viewpoint_archive.workflow_progress import build_workflow_progress, model_timing_summary


def _nodes(snapshot):
    return {item["key"]: item for item in build_workflow_progress(snapshot)}


def test_queued_workflow_does_not_invent_completed_stages():
    nodes = _nodes({"status": "queued", "mode": "comprehensive", "analysis_spec": {
        "report_document_ids": ["report"], "financial_document_ids": ["filing"]},
        "source_ids": ["filing", "report"], "stages": {}})
    assert set(nodes) == {"sources", "financial", "research", "evidence", "charts", "cross_validation", "summary"}
    assert all(item["status"] == "pending" for item in nodes.values())


def test_chart_timeout_cannot_look_completed_with_source_calculations():
    snapshot = {"status": "partial", "mode": "research", "analysis_spec": {"report_document_ids": ["r"]},
        "source_ids": ["r"], "stages": {"research": "partial"}, "extractions": {"r": [{"id": "p"}]},
        "coverage": {"r": {"complete": True}}, "findings": [{"new": {"id": "p"},
            "evidence": [{"status": "insufficient", "explanation": "缺少独立财报，保留证据缺口。"}]}],
        "chart_review": {"status": "unreviewed", "charts": [{"chart_id": "c"}],
            "unreviewed_chart_ids": ["c"], "observations": [{"readable": False,
                "grounding": {"status": "calculated"}}]}, "errors": ["图表读取未完成：180秒超时"]}
    nodes = _nodes(snapshot)
    assert nodes["research"]["status"] == "completed"
    assert nodes["evidence"]["status"] == "completed"  # An evidence gap differs from a failed check.
    assert nodes["charts"]["status"] == "failed"
    assert nodes["summary"]["status"] == "partial"


def test_partial_coverage_and_fallback_cross_result_stay_partial():
    snapshot = {"status": "partial", "mode": "comprehensive", "analysis_spec": {"report_document_ids": ["r"]},
        "stages": {"financial": "completed"}, "financial_result": {"reports": [{"document_id": "f"}], "conclusions": []},
        "extractions": {"r": [{"id": "p"}]}, "coverage": {"r": {"complete": False}},
        "chart_review": {"status": "completed", "charts": [{"chart_id": "c"}],
            "observations": [{"readable": True}], "omitted": [{"page": 4}]},
        "cross_validation": {"rows": [{"status": "insufficient"}], "counts": {"insufficient": 1}}}
    nodes = _nodes(snapshot)
    assert nodes["financial"]["status"] == "completed"
    assert nodes["research"]["status"] == "partial"
    assert nodes["charts"]["status"] == "partial"
    assert nodes["cross_validation"]["status"] == "partial"


def test_legacy_record_missing_details_stays_unknown():
    nodes = _nodes({"status": "completed", "old_document_id": "a", "new_document_id": "b"})
    assert nodes["sources"]["status"] == "unknown"
    assert nodes["research"]["status"] == "unknown"
    assert nodes["evidence"]["status"] == "unknown"
    assert nodes["charts"]["status"] == "unknown"
    assert nodes["summary"]["status"] == "completed"


def test_financial_mode_does_not_invent_visual_or_model_stages():
    nodes = _nodes({"status": "completed", "mode": "financial", "stages": {"financial": "completed"},
        "financial_result": {"reports": [{}], "conclusions": [{"id": "c"}]}})
    assert set(nodes) == {"sources", "financial", "summary"}
    assert model_timing_summary({"model_cache_hits": 5, "elapsed_seconds": 100}) == []


def test_unbound_financial_placeholders_are_working_records_not_confirmed_findings():
    from copy import deepcopy

    snapshot = {"status": "partial", "mode": "financial", "stages": {"financial": "partial"},
        "financial_result": {"reports": [{"document_id": "f"}],
            "conclusions": [{"status": "needs_evidence"} for _ in range(17)]}}
    original = deepcopy(snapshot)
    detail = _nodes(snapshot)["financial"]["detail"]
    assert "17 条分析底稿记录" in detail
    assert "17 条结论" not in detail
    assert snapshot == original


def test_call_time_aggregation_uses_only_recorded_valid_durations():
    result = model_timing_summary({"call_timings": [
        {"task": "select", "elapsed_seconds": 1.25}, {"task": "select", "elapsed_seconds": 2.5},
        {"task": "chart", "elapsed_seconds": 180}, {"task": "chart", "elapsed_seconds": float("nan")},
        {"task": "assess", "elapsed_seconds": -1}, {"task": "assess"}], "model_cache_hits": 8})
    assert result == [{"模型调用任务": "原文观点筛选", "记录次数": 2, "模型调用耗时（秒）": 3.75},
                      {"模型调用任务": "图表解读", "记录次数": 1, "模型调用耗时（秒）": 180.0}]


def test_progress_can_render_in_streamlit():
    from streamlit.testing.v1 import AppTest

    def page():
        from viewpoint_archive.workflow_progress import render_workflow_progress
        render_workflow_progress({"status": "queued", "mode": "financial", "call_timings": [
            {"task": "select", "elapsed_seconds": 2}], "model_new_attempts": 1}, "test-progress")

    at = AppTest.from_function(page, default_timeout=30).run()
    assert not at.exception
    assert any("本次分析流程" in item.value for item in at.markdown)
    assert at.dataframe[0].value.iloc[0]["模型调用耗时（秒）"] == 2
