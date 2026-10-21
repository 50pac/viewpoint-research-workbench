"""Preparation progress must measure saved readiness, not time or download starts."""
from copy import deepcopy

from viewpoint_archive.workflow_progress import build_acquisition_progress


def selection():
    return {"status": "running", "spec": {"selected_candidates": {
        "disclosure": [{"id": "financial-one"}, {"id": "financial-two"}], "report": []}},
        "materials": []}


def test_download_and_parse_do_not_count_as_ready_but_saved_original_does():
    job = selection()
    job["materials"] = [
        {"candidate": {"id": "financial-one"}, "status": "downloaded"},
        {"candidate": {"id": "financial-two"}, "status": "parsing"}]
    assert build_acquisition_progress(job)["fraction"] == 0
    job["materials"][0].update(status="ready", document_id="document-one")
    original = deepcopy(job)
    progress = build_acquisition_progress(job)
    assert progress["fraction"] == 0.5
    assert progress["label"] == "所选材料就绪 · 1/2 项"
    assert job == original


def test_unselected_rejected_and_duplicate_material_records_do_not_inflate_readiness():
    job = selection()
    job["materials"] = [
        {"candidate": {"id": "financial-one"}, "status": "ready", "document_id": "one"},
        {"candidate": {"id": "financial-one"}, "status": "ready", "document_id": "one"},
        {"candidate": {"id": "financial-two"}, "status": "ready", "document_id": "one"},
        {"candidate": {"id": "unselected"}, "status": "ready", "document_id": "other"}]
    job["explicit_selection_failures"] = [{"candidate_id": "financial-two", "reason": "原件重复"}]
    progress = build_acquisition_progress(job)
    assert progress["ready"] == 1 and progress["total"] == 2
    assert progress["fraction"] == 0.5


def test_local_online_alias_can_fulfil_both_selections_without_claiming_distinct_sources():
    job = {"status": "running", "spec": {
        "selected_candidates": {"disclosure": [{"id": "remote-alias"}], "report": []},
        "financial_document_ids": ["same-original"]},
        "materials": [{"candidate": {"id": "remote-alias"}, "status": "ready", "document_id": "same-original"}],
        "selected_local_materials": [{"document_id": "same-original"}]}
    progress = build_acquisition_progress(job)
    assert progress["ready"] == progress["total"] == 2
    assert progress["fraction"] == 1
    assert "同一原件可覆盖多个选择项" in progress["scope"]
    assert "不代表独立文件数" in progress["scope"]


def test_old_automatic_task_and_empty_checklist_have_no_invented_percentage():
    old = {"status": "running", "stage": "解析入库", "spec": {"financial_count": 2},
        "materials": [{"status": "ready", "document_id": "one"}]}
    progress = build_acquisition_progress(old)
    assert progress["fraction"] is None and progress["total"] is None
    assert "暂无可靠" in progress["label"] and "未估算剩余时间" in progress["scope"]
    empty = build_acquisition_progress({"spec": {"selected_candidates": {"disclosure": [], "report": []}}})
    assert empty["fraction"] is None
