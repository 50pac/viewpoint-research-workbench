"""Failure isolation and quota/cache boundaries for visual page batches."""
from __future__ import annotations

import copy
import json
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from viewpoint_archive.archive import RunArchive
from viewpoint_archive.chart_analysis import ChartReview, accept_chart_review, chart_payload
from viewpoint_archive.chart_batches import (
    chart_batch,
    completed_chart_ids,
    merge_chart_batch,
    pending_chart_batches,
    resume_chart_batches,
)
from viewpoint_archive.provider import CodexProvider, ModelFailure


def inventory(pages=4, charts_per_page=4):
    return {"schema_version": "chart-reading-v2", "scope": "视觉与原格分开核对", "omitted": [],
        "images": [{"image_id": f"image-{page}", "document_id": "doc", "page": page,
            "image_path": f"unused-{page}.png", "image_sha256": str(page) * 64,
            "pdf_sha256": "a" * 64} for page in range(1, pages + 1)],
        "charts": [{"chart_id": f"chart-{(page - 1) * charts_per_page + figure}", "image_id": f"image-{page}",
            "document_id": "doc", "page": page, "title": f"图{figure}：收入趋势",
            "normalized_bbox": [0, 0, 1, 1]} for page in range(1, pages + 1)
            for figure in range(1, charts_per_page + 1)], "observations": []}


def response(payload, *, omit=()):
    return ChartReview.model_validate({"schema_version": "chart-reading-v2", "observations": [
        {"chart_id": chart["chart_id"], "readable": True, "metric": "收入", "unit": "亿元", "period": "2025FY",
            "reading": "收入末点向上，仅视觉线索", "series": [], "trends": [], "unreadable_reason": ""}
        for chart in payload["charts"] if chart["chart_id"] not in omit]})


def test_batches_keep_global_chart_and_image_ids_and_only_one_image_per_call():
    review = inventory()
    original = copy.deepcopy(review)
    batches = pending_chart_batches(review)
    assert batches == [[f"chart-{n}" for n in range(start, start + 4)] for start in (1, 5, 9, 13)]
    for identities in batches:
        batch = chart_batch(review, identities)
        payload = chart_payload(batch)
        assert len(payload["images"]) == len(payload["_images"]) == 1
        assert [chart["chart_id"] for chart in payload["charts"]] == identities
        assert {chart["image_id"] for chart in payload["charts"]} == {payload["images"][0]["image_id"]}
    assert review == original


def test_partial_response_and_foreign_chart_never_complete_or_replace_other_batches():
    review = inventory(2)
    first = chart_batch(review, ["chart-1", "chart-2", "chart-3", "chart-4"])
    result = response(chart_payload(first), omit={"chart-2"})
    foreign = response(chart_payload(chart_batch(review, ["chart-5"]))).observations[0]
    accept_chart_review(first, result.model_copy(update={"observations": [*result.observations, foreign]}))
    merge_chart_batch(review, first)
    assert completed_chart_ids(review) == {"chart-1", "chart-3", "chart-4"}
    assert review["rejected_ids"] == ["chart-5"]
    assert pending_chart_batches(review) == [["chart-2"], ["chart-5", "chart-6", "chart-7", "chart-8"]]
    assert review["status"] == "partial"


def test_same_global_ids_in_distinct_page_batches_do_not_reset_accepted_observations():
    review = inventory(2)
    for identities in pending_chart_batches(review):
        batch = chart_batch(review, identities)
        accept_chart_review(batch, response(chart_payload(batch)))
        merge_chart_batch(review, batch)
    assert len(review["observations"]) == 8
    assert review["status"] == "completed" and not review["unreviewed_chart_ids"]


def test_foreign_id_rejection_resolves_when_its_own_page_succeeds_but_audit_remains():
    review = inventory(2)
    first = chart_batch(review, ["chart-1", "chart-2", "chart-3", "chart-4"])
    result = response(chart_payload(first))
    foreign = response(chart_payload(chart_batch(review, ["chart-5"]))).observations[0]
    accept_chart_review(first, result.model_copy(update={"observations": [*result.observations, foreign]}))
    merge_chart_batch(review, first)
    assert review["rejected_ids"] == ["chart-5"]
    second = chart_batch(review, ["chart-5", "chart-6", "chart-7", "chart-8"])
    accept_chart_review(second, response(chart_payload(second)))
    merge_chart_batch(review, second)
    assert review["status"] == "completed" and not review["rejected_ids"]
    assert len(completed_chart_ids(review)) == 8 and not review["unreviewed_chart_ids"]
    assert review["batch_rejections"][0]["rejected_ids"] == ["chart-5"]


def test_unknown_extra_id_is_never_imported_and_does_not_fabricate_a_missing_figure():
    review = inventory(1)
    batch = chart_batch(review, ["chart-1", "chart-2", "chart-3", "chart-4"])
    result = response(chart_payload(batch))
    unknown = result.observations[0].model_copy(update={"chart_id": "unknown-chart"})
    accept_chart_review(batch, result.model_copy(update={"observations": [*result.observations, unknown]}))
    merge_chart_batch(review, batch)
    assert review["status"] == "completed" and not review["rejected_ids"]
    assert "unknown-chart" not in completed_chart_ids(review)
    assert review["batch_rejections"][0]["rejected_ids"] == ["unknown-chart"]


def test_duplicate_in_batch_stays_unresolved_until_clean_retry_without_selecting_first_reading():
    review = inventory(1)
    batch = chart_batch(review, ["chart-1", "chart-2", "chart-3", "chart-4"])
    result = response(chart_payload(batch))
    duplicate = result.observations[0].model_copy(update={"reading": "与首个返回不同的视觉判断"})
    accept_chart_review(batch, result.model_copy(update={"observations": [*result.observations, duplicate]}))
    merge_chart_batch(review, batch)
    assert completed_chart_ids(review) == {"chart-2", "chart-3", "chart-4"}
    assert review["rejected_ids"] == review["unreviewed_chart_ids"] == ["chart-1"]
    assert review["status"] == "partial" and pending_chart_batches(review) == [["chart-1"]]
    clean = chart_batch(review, ["chart-1"])
    accept_chart_review(clean, response(chart_payload(clean)))
    merge_chart_batch(review, clean)
    assert review["status"] == "completed" and len(completed_chart_ids(review)) == 4
    assert not review["rejected_ids"] and review["batch_rejections"][0]["duplicate_ids"] == ["chart-1"]


def test_later_foreign_response_cannot_replace_or_reopen_an_already_valid_figure():
    review = inventory(2)
    first = chart_batch(review, ["chart-1", "chart-2", "chart-3", "chart-4"])
    accept_chart_review(first, response(chart_payload(first)))
    merge_chart_batch(review, first)
    saved = copy.deepcopy(review["observations"][0])
    second = chart_batch(review, ["chart-5", "chart-6", "chart-7", "chart-8"])
    result = response(chart_payload(second))
    foreign = response(chart_payload(first)).observations[0].model_copy(update={"reading": "无权覆盖前图"})
    accept_chart_review(second, result.model_copy(update={"observations": [*result.observations, foreign]}))
    merge_chart_batch(review, second)
    assert review["observations"][0] == saved and review["status"] == "completed"
    assert review["batch_rejections"][0]["rejected_ids"] == ["chart-1"]


def test_resume_only_matching_source_v2_completed_readings_not_placeholders_or_old_schema():
    old = inventory(2)
    batch = chart_batch(old, ["chart-1", "chart-2"])
    accept_chart_review(batch, response(chart_payload(batch)))
    merge_chart_batch(old, batch)
    old["observations"].append({"chart_id": "chart-3", "verification_status": "unreadable",
        "reading_status": "not_completed", "schema_version": "chart-reading-v2"})
    current = inventory(2)
    current["images"][0]["image_path"] = "relocated-current.png"
    resume_chart_batches(current, old)
    assert completed_chart_ids(current) == {"chart-1", "chart-2"}
    assert current["observations"][0]["source"]["image_path"] == "relocated-current.png"
    assert "chart-3" in current["unreviewed_chart_ids"]
    changed = inventory(2)
    changed["charts"][0]["normalized_bbox"] = [0, 0, .5, 1]
    resume_chart_batches(changed, old)
    assert completed_chart_ids(changed) == {"chart-2"}
    old["schema_version"] = "chart-reading-v1"
    legacy = inventory(2)
    resume_chart_batches(legacy, old)
    assert legacy["observations"] == [] and old["schema_version"] == "chart-reading-v1"


class StageHarness:
    _review_charts = RunArchive._review_charts

    def __init__(self, root, action):
        self.root, self.action = root, action
        self.calls, self.saved, self.cancelled = [], [], False

    def _save(self, snapshot):
        self.saved.append(copy.deepcopy(snapshot))

    def _checkpoint(self, snapshot, deadline):
        if self.cancelled:
            raise ModelFailure("cancelled", "用户取消")
        if time.monotonic() >= deadline:
            raise ModelFailure("timeout", "任务总时限已到")

    def _call(self, snapshot, task, payload, schema, deadline):
        self.calls.append({"ids": [chart["chart_id"] for chart in payload["charts"]],
            "seconds": deadline - time.monotonic()})
        return self.action(self, payload)


@pytest.fixture
def stage_setup(tmp_path, monkeypatch):
    import viewpoint_archive.archive as archive_module
    import viewpoint_archive.materials as materials
    monkeypatch.setattr(archive_module, "prepare_charts", lambda *args: inventory())
    monkeypatch.setattr(archive_module, "verify_chart_sources", lambda *args: None)
    monkeypatch.setattr(materials, "source_path", lambda *args: Path("fixture.pdf"))
    snapshot = {"id": "trial", "status": "running", "limitations": [], "errors": []}
    doc = SimpleNamespace(id="doc")
    return tmp_path, snapshot, doc


def test_one_page_timeout_keeps_other_pages_saved_then_retries_only_missing_page(stage_setup):
    root, snapshot, doc = stage_setup
    def action(archive, payload):
        if len(archive.calls) == 2:
            raise ModelFailure("timeout", "该图页达到分步时限")
        return response(payload)
    archive = StageHarness(root, action)
    archive._review_charts(doc, doc, snapshot, time.monotonic() + 500)
    assert [call["ids"] for call in archive.calls] == [
        [f"chart-{n}" for n in range(start, start + 4)] for start in (1, 5, 9, 13, 5)]
    assert any(len(saved.get("chart_review", {}).get("observations", [])) == 12 for saved in archive.saved)
    assert completed_chart_ids(snapshot["chart_review"]) == {f"chart-{n}" for n in range(1, 17)}
    assert not snapshot["errors"] and snapshot["chart_review"]["status"] == "completed"
    assert all(0 < call["seconds"] <= 90 for call in archive.calls)


def test_cancel_after_first_page_persists_success_and_marks_other_pages_pending(stage_setup):
    root, snapshot, doc = stage_setup
    def action(archive, payload):
        result = response(payload)
        archive.cancelled = True
        return result
    archive = StageHarness(root, action)
    with pytest.raises(ModelFailure, match="用户取消"):
        archive._review_charts(doc, doc, snapshot, time.monotonic() + 500)
    review = snapshot["chart_review"]
    assert len(archive.calls) == 1 and len(completed_chart_ids(review)) == 4
    assert len(review["unreviewed_chart_ids"]) == 12
    assert len(review["observations"]) == 16
    assert sum(row.get("reading_status") == "not_completed" for row in review["observations"]) == 12
    assert len(completed_chart_ids(archive.saved[-1]["chart_review"])) == 4


def test_partial_valid_response_retries_only_omitted_ids(stage_setup):
    root, snapshot, doc = stage_setup
    def action(archive, payload):
        return response(payload, omit={"chart-2"} if len(archive.calls) == 1 else ())
    archive = StageHarness(root, action)
    archive._review_charts(doc, doc, snapshot, time.monotonic() + 500)
    assert archive.calls[-1]["ids"] == ["chart-2"]
    assert len(archive.calls) == 5 and len(completed_chart_ids(snapshot["chart_review"])) == 16


def test_persistent_duplicate_only_retries_ambiguous_figure_and_never_marks_it_completed(stage_setup):
    root, snapshot, doc = stage_setup
    def action(archive, payload):
        result = response(payload)
        if payload["charts"][0]["chart_id"] == "chart-1":
            duplicate = result.observations[0].model_copy(update={"reading": "不同的重复判断"})
            result = result.model_copy(update={"observations": [*result.observations, duplicate]})
        return result
    archive = StageHarness(root, action)
    archive._review_charts(doc, doc, snapshot, time.monotonic() + 500)
    review = snapshot["chart_review"]
    assert len(archive.calls) == 5 and archive.calls[-1]["ids"] == ["chart-1"]
    assert len(completed_chart_ids(review)) == 15
    assert review["unreviewed_chart_ids"] == review["rejected_ids"] == ["chart-1"]
    assert review["status"] == "partial" and len(snapshot["errors"]) == 1
    assert len(review["batch_rejections"]) == 2


def test_budget_stop_does_not_retry_or_discard_completed_pages(stage_setup):
    root, snapshot, doc = stage_setup
    def action(archive, payload):
        if len(archive.calls) == 2:
            raise ModelFailure("budget_exhausted", "共享次数已用完")
        return response(payload)
    archive = StageHarness(root, action)
    archive._review_charts(doc, doc, snapshot, time.monotonic() + 500)
    assert len(archive.calls) == 2 and len(completed_chart_ids(snapshot["chart_review"])) == 4
    assert len(snapshot["chart_review"]["unreviewed_chart_ids"]) == 12
    assert "共享次数已用完" in snapshot["errors"][0]


def test_persistent_timeout_has_only_one_retry_and_retains_other_pages(stage_setup):
    root, snapshot, doc = stage_setup
    def action(archive, payload):
        if payload["charts"][0]["chart_id"] == "chart-5":
            raise ModelFailure("timeout", "本图页持续超时")
        return response(payload)
    archive = StageHarness(root, action)
    archive._review_charts(doc, doc, snapshot, time.monotonic() + 500)
    review = snapshot["chart_review"]
    assert len(archive.calls) == 5
    assert len(completed_chart_ids(review)) == 12
    assert review["unreviewed_chart_ids"] == [f"chart-{n}" for n in range(5, 9)]
    assert review["status"] == "partial" and len(snapshot["errors"]) == 1
    assert "12／16" in snapshot["errors"][0]


def test_total_deadline_after_saved_page_stops_calls_without_losing_that_page(stage_setup, monkeypatch):
    root, snapshot, doc = stage_setup
    clock = [1000.0]
    monkeypatch.setattr(time, "monotonic", lambda: clock[0])
    def action(archive, payload):
        result = response(payload)
        clock[0] = 1101.0
        return result
    archive = StageHarness(root, action)
    archive._review_charts(doc, doc, snapshot, 1100.0)
    assert len(archive.calls) == 1
    assert len(completed_chart_ids(snapshot["chart_review"])) == 4
    assert "任务总时限已到" in snapshot["errors"][0]
    assert snapshot["chart_review"]["status"] == "partial"


def test_invalid_page_response_does_not_erase_other_pages_or_loop_forever(stage_setup):
    root, snapshot, doc = stage_setup
    def action(archive, payload):
        if payload["charts"][0]["chart_id"] == "chart-1":
            return ChartReview.model_validate({"observations": []})
        return response(payload)
    archive = StageHarness(root, action)
    archive._review_charts(doc, doc, snapshot, time.monotonic() + 500)
    review = snapshot["chart_review"]
    assert len(archive.calls) == 5 and len(completed_chart_ids(review)) == 12
    assert sum(attempt["status"] == "invalid_response" for attempt in review["batch_attempts"]) == 2
    assert review["unreviewed_chart_ids"] == [f"chart-{n}" for n in range(1, 5)]


def test_task_time_is_shared_fairly_and_too_little_time_never_starts_model(stage_setup):
    root, snapshot, doc = stage_setup
    archive = StageHarness(root, lambda archive, payload: response(payload))
    archive._review_charts(doc, doc, snapshot, time.monotonic() + 40)
    assert 9 <= archive.calls[0]["seconds"] <= 10
    assert all(call["seconds"] <= 40 for call in archive.calls)
    other = StageHarness(root, lambda archive, payload: response(payload))
    other._review_charts(doc, doc, {"id": "short", "status": "running", "limitations": [], "errors": []},
        time.monotonic() + 2)
    assert not other.calls


def test_resuming_same_stage_skips_saved_success_and_only_calls_missing_pages(stage_setup):
    root, snapshot, doc = stage_setup
    def first_action(archive, payload):
        if len(archive.calls) == 2:
            raise ModelFailure("budget_exhausted", "旧预算用完")
        return response(payload)
    first = StageHarness(root, first_action)
    first._review_charts(doc, doc, snapshot, time.monotonic() + 500)
    second = StageHarness(root, lambda archive, payload: response(payload))
    second._review_charts(doc, doc, snapshot, time.monotonic() + 500)
    assert len(second.calls) == 3
    assert all("chart-1" not in call["ids"] for call in second.calls)
    assert len(completed_chart_ids(snapshot["chart_review"])) == 16


def test_real_call_keeps_existing_root_budget_and_reuses_completed_page_cache(tmp_path):
    class CachedSynthetic(CodexProvider):
        model = "synthetic-no-live-model"
        def __init__(self):
            self.cache = {}
            self.calls = 0
        def cached_response(self, task, payload, schema, output):
            key = json.dumps(payload, sort_keys=True)
            return (self.cache[key], "synthetic-cache") if key in self.cache else None
        def propose(self, task, payload, schema, output, deadline, cancelled):
            self.calls += 1
            value = response(payload).model_dump(mode="json")
            self.cache[json.dumps(payload, sort_keys=True)] = value
            return value
    provider = CachedSynthetic()
    archive = RunArchive(tmp_path / "archive", provider)
    try:
        with archive._db() as db:
            db.execute("INSERT INTO runs(id,request_id,spec,budget_root,status) VALUES(?,?,?,?,?)",
                ("root", "root", "{}", "root", "running"))
            for number in range(7):
                db.execute("INSERT INTO attempts(run_id,budget_root,task,created_at) VALUES(?,?,?,?)",
                    ("root", "root", "assess", str(number)))
        snapshot = {"id": "root", "status": "running"}
        first = chart_payload(chart_batch(inventory(), ["chart-1", "chart-2", "chart-3", "chart-4"]))
        archive._call(snapshot, "chart", first, ChartReview, time.monotonic() + 10)
        archive._call(snapshot, "chart", first, ChartReview, time.monotonic() + 10)
        second = chart_payload(chart_batch(inventory(), ["chart-5", "chart-6", "chart-7", "chart-8"]))
        with pytest.raises(ModelFailure, match="八次"):
            archive._call(snapshot, "chart", second, ChartReview, time.monotonic() + 10)
        with archive._db() as db:
            assert db.execute("SELECT COUNT(*) FROM attempts WHERE budget_root='root'").fetchone()[0] == 8
        assert provider.calls == 1 and snapshot["model_cache_hits"] == 1
    finally:
        archive.close()
