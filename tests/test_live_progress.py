from copy import deepcopy
from datetime import datetime, timezone
import json

import pytest

from viewpoint_archive.workflow_progress import build_live_progress, compact_progress_snapshot


NOW = datetime(2026, 10, 21, 10, 2, 5, tzinfo=timezone.utc)


def financial(status="running"):
    return {"id": "task-a", "status": status, "mode": "financial", "stage": "读取财报原格",
        "created_at": "2026-10-21T10:00:00+00:00", "source_ids": ["f1", "f2"],
        "analysis_spec": {"financial_document_ids": ["f1", "f2"], "report_document_ids": []},
        "financial_result": {"reports": [], "conclusions": [], "issues": []}, "stages": {}}


def test_financial_progress_advances_only_as_real_selected_results_are_saved():
    snapshot = financial()
    before = build_live_progress(snapshot, now=NOW)
    snapshot["financial_result"]["reports"].append({"document_id": "f1"})
    one = build_live_progress(snapshot, now=NOW)
    snapshot["financial_result"]["reports"].extend([{"document_id": "f1"}, {"document_id": "unselected"}])
    duplicate = build_live_progress(snapshot, now=NOW)
    snapshot["financial_result"]["reports"].append({"document_id": "f2"})
    two = build_live_progress(snapshot, now=NOW)
    snapshot["stages"]["financial"] = "completed"
    assembled = build_live_progress(snapshot, now=NOW)
    assert 0 < before["fraction"] < one["fraction"] == duplicate["fraction"] < two["fraction"] < assembled["fraction"] < 1
    assert one["counters"] == ["主财报已保留 1/2 份结果"]
    assert assembled["completed_stages"] == 2


def test_queued_is_zero_even_if_it_has_saved_parent_details():
    snapshot = financial("queued")
    snapshot["stages"]["financial"] = "completed"
    snapshot["financial_result"]["reports"] = [{"document_id": "f1"}]
    projection = build_live_progress(snapshot, now=NOW)
    assert projection["fraction"] == 0
    assert projection["completed_stages"] == 0
    assert projection["active"] is True


@pytest.mark.parametrize("status", ["partial", "failed", "cancelled", "interrupted", "blocked"])
def test_unsuccessful_terminal_never_reaches_one_hundred_percent(status):
    snapshot = financial(status)
    snapshot["stages"]["financial"] = "completed"
    snapshot.update(elapsed_seconds=83, finished_at="2026-10-21T10:01:23+00:00")
    result = build_live_progress(snapshot, now=NOW)
    assert result["active"] is False
    assert 0 <= result["fraction"] < 1
    assert result["elapsed_seconds"] == 83
    assert result["elapsed_label"] == "已执行"
    assert "停止" in result["eta_text"]


@pytest.mark.parametrize("status", ["completed", "complete"])
def test_only_successful_terminal_reaches_one_hundred_percent(status):
    snapshot = financial(status)
    result = build_live_progress(snapshot, now=NOW)
    assert result["fraction"] == 1
    assert result["active"] is False


def test_model_timeouts_attempt_budget_and_wall_clock_never_advance_bar_or_create_eta():
    snapshot = financial()
    before = build_live_progress(snapshot, now=NOW)
    snapshot.update(timeout_seconds=3600, model_new_attempts=30, model_cache_hits=10,
        call_timings=[{"task": "chart", "elapsed_seconds": 180, "allocated_seconds": 180}])
    later = build_live_progress(snapshot, now=NOW.replace(hour=11))
    assert before["fraction"] == later["fraction"]
    assert later["elapsed_seconds"] > before["elapsed_seconds"]
    assert "暂不能可靠预计" in later["eta_text"]
    assert "3600" not in later["eta_text"]


def test_submission_clock_is_labelled_honestly_and_started_clock_is_separate():
    snapshot = financial()
    result = build_live_progress(snapshot, now=NOW)
    assert result["elapsed_seconds"] == 125
    assert result["elapsed_label"] == "自提交已过"
    assert result["elapsed_text"] == "2 分 5 秒"
    snapshot["started_at"] = "2026-10-21T18:01:00+08:00"
    result = build_live_progress(snapshot, now=NOW)
    assert result["elapsed_seconds"] == 65
    assert result["elapsed_label"] == "已执行"


@pytest.mark.parametrize("created", ["2026-10-21T10:00:00", "bad", "2026-10-21T11:00:00+00:00", None])
def test_unknown_naive_and_future_timestamps_do_not_invent_negative_or_local_duration(created):
    snapshot = financial()
    snapshot["created_at"] = created
    result = build_live_progress(snapshot, now=NOW)
    assert result["elapsed_seconds"] is None
    assert result["elapsed_text"] == "尚未记录"


def test_stopped_task_with_no_elapsed_uses_frozen_finish_instead_of_now():
    snapshot = financial("partial")
    snapshot["finished_at"] = "2026-10-21T10:01:05+00:00"
    a = build_live_progress(snapshot, now=NOW)
    b = build_live_progress(snapshot, now=NOW.replace(hour=15))
    assert a["elapsed_seconds"] == b["elapsed_seconds"] == 65
    assert a["elapsed_label"] == "自提交至结束"


def test_research_saved_subitems_do_not_claim_alignment_before_findings_exist():
    snapshot = {"status": "running", "mode": "research", "source_ids": ["r1", "r2"],
        "analysis_spec": {"report_document_ids": ["r1", "r2"]}, "stage": "对齐观点变化",
        "extractions": {"r1": [{"id": "p1"}]}, "findings": []}
    one = build_live_progress(snapshot, now=NOW)
    snapshot["extractions"]["r2"] = []
    two = build_live_progress(snapshot, now=NOW)
    assert two["fraction"] > one["fraction"]
    assert two["counters"] == ["研报已保留 2/2 份观点抽取结果"]
    research = next(node for node in two["nodes"] if node["key"] == "research")
    assert research["status"] != "completed"


def test_not_required_chart_stage_is_excluded_and_unread_chart_never_claims_accuracy():
    snapshot = {"status": "partial", "mode": "research", "source_ids": ["r1"],
        "analysis_spec": {"report_document_ids": ["r1"]},
        "findings": [{"new": {}, "evidence": []}],
        "chart_review": {"status": "not_required"}}
    skipped = build_live_progress(snapshot, now=NOW)
    assert skipped["total_stages"] == 4
    snapshot["chart_review"] = {"status": "unreviewed", "charts": [{"chart_id": "c1"}]}
    unread = build_live_progress(snapshot, now=NOW)
    assert unread["total_stages"] == 5
    assert "本次登记 1 幅图表" in unread["counters"]
    assert unread["fraction"] < 1


def test_compact_polling_payload_excludes_evidence_and_recomputes_only_clock():
    snapshot = financial()
    snapshot.update(findings=[{"new": {"quote": "private raw evidence" * 10000}, "evidence": []}],
        call_timings=[{"task": "extract", "elapsed_seconds": 30}])
    original = deepcopy(snapshot)
    compact = compact_progress_snapshot(snapshot)
    assert "private raw evidence" not in json.dumps(compact)
    assert len(json.dumps(compact, ensure_ascii=False)) < 6000
    assert set(compact) <= {"id", "status", "stage", "created_at", "started_at", "finished_at",
        "elapsed_seconds", "mode", "company", "research_submode", "result_version", "parent", "legacy",
        "progress_schema", "progress_projection"}
    earlier = build_live_progress(compact, now=NOW)
    later = build_live_progress(compact, now=NOW.replace(hour=11))
    assert earlier["fraction"] == later["fraction"]
    assert later["elapsed_seconds"] > earlier["elapsed_seconds"]
    assert snapshot == original
    earlier["nodes"][0]["label"] = "mutated by caller"
    assert build_live_progress(compact, now=NOW)["nodes"][0]["label"] != "mutated by caller"


@pytest.mark.parametrize("status", ["running", "partial", "completed", "cancelled"])
def test_light_progress_can_render_each_lifecycle_state(status):
    from streamlit.testing.v1 import AppTest

    def page(state):
        from viewpoint_archive.workflow_progress import compact_progress_snapshot, render_live_progress
        snapshot = {"id": "a", "status": state, "mode": "financial", "stage": "读取财报原格",
            "source_ids": ["f"], "analysis_spec": {"financial_document_ids": ["f"]}}
        render_live_progress(compact_progress_snapshot(snapshot), key="a")

    app = AppTest.from_function(page, args=(status,), default_timeout=30).run()
    assert not app.exception
    captions = " ".join(item.value for item in app.caption)
    assert "结论准确率" in captions
    if status == "completed":
        assert app.success
    elif status in {"partial", "cancelled"}:
        assert app.warning
