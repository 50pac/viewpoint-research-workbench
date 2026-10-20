import hashlib
import json
import sqlite3
import threading
from contextlib import contextmanager

import pytest

from viewpoint_archive.archive import RunArchive
from viewpoint_archive.workflow_state import DraftStore


class NoModel:
    model = "isolated-no-calls"

    def generate(self, *args, **kwargs):
        raise AssertionError("Progress must not call a model")


def checkpoint(owner, identifier="a", **updates):
    value = {"id": identifier, "mode": "financial", "status": "running", "stage": "财报分析中",
        "company": {"name": "Company A", "code": "600000"}, "result_version": 1,
        "created_at": "2026-10-21T00:00:00+00:00", "source_ids": ["original"],
        "analysis_spec": {"financial_document_ids": ["original"]}, "stages": {},
        "findings": [], "errors": [], "private_full_result": "PRIVATE_SOURCE_BODY" * 100000}
    value.update(updates)
    with owner._db() as db:
        db.execute("INSERT OR IGNORE INTO runs(id,request_id,spec,budget_root,status) VALUES(?,?,?,?,?)",
                   (identifier, identifier, "{}", identifier, value["status"]))
    owner._save(value)
    return value


def test_progress_uses_small_copy_of_latest_checkpoint_and_never_reads_full_body_on_poll(tmp_path, monkeypatch):
    owner = RunArchive(tmp_path / "archive", NoModel())
    try:
        original = checkpoint(owner)
        with monkeypatch.context() as patch:
            patch.setattr(owner, "read", lambda *args: pytest.fail("Warm polling reread the full snapshot"))
            progress = owner.analysis_progress("a")
            assert progress["status"] == "running" and progress["progress_projection"]["active"]
            assert "PRIVATE_SOURCE_BODY" not in json.dumps(progress)
            assert len(json.dumps(progress)) < 16000
            progress["progress_projection"]["nodes"][0]["detail"] = "Local mutation"
            assert owner.analysis_progress("a")["progress_projection"]["nodes"][0]["detail"] != "Local mutation"
        assert owner.read("a") == original
        with owner._db() as db:
            assert db.execute("SELECT COUNT(*) FROM attempts").fetchone()[0] == 0
    finally:
        owner.close()


def test_external_checkpoint_and_status_are_seen_on_next_progress_poll(tmp_path):
    owner = RunArchive(tmp_path / "archive", NoModel())
    try:
        original = checkpoint(owner)
        owner.analysis_progress("a")
        updated = dict(original, status="completed", stage="分析完成", elapsed_seconds=37,
            stages={"financial": "completed"}, financial_result={"reports": [{}], "conclusions": []})
        encoded = json.dumps(updated, ensure_ascii=False, sort_keys=True)
        with sqlite3.connect(owner.root / "archive.sqlite3") as db:
            db.execute("INSERT INTO snapshots(run_id,value,sha256) VALUES(?,?,?)",
                ("a", encoded, hashlib.sha256(encoded.encode()).hexdigest()))
            db.execute("UPDATE runs SET status='completed' WHERE id='a'")
        progress = owner.analysis_progress("a")
        assert progress["status"] == "completed"
        assert progress["progress_projection"]["fraction"] == 1
        # An out-of-step external status is not relabelled as a verified result.
        with sqlite3.connect(owner.root / "archive.sqlite3") as db:
            db.execute("UPDATE runs SET status='failed' WHERE id='a'")
        mismatched = owner.analysis_progress("a")
        assert mismatched["status"] == "completed" and mismatched["progress_notice"]
    finally:
        owner.close()


def test_cold_progress_still_verifies_snapshot_hash_and_cache_is_bounded(tmp_path):
    owner = RunArchive(tmp_path / "archive", NoModel())
    try:
        for number in range(9):
            checkpoint(owner, identifier=str(number), private_full_result="tiny")
        assert len(owner._progress_cache) == 8
        assert "0" not in owner._progress_cache
        owner._progress_cache.clear()
        assert owner.analysis_progress("8")["id"] == "8"
        with owner._db() as db:
            db.execute("UPDATE snapshots SET value=? WHERE run_id='0'", ('{"id":"tampered"}',))
        with pytest.raises(ValueError, match="快照校验失败"):
            owner.analysis_progress("0")
        with pytest.raises(ValueError, match="任务不存在"):
            owner.analysis_progress("absent")
    finally:
        owner.close()


def test_external_in_place_edit_invalidates_progress_cache_and_retains_hash_guard(tmp_path):
    owner = RunArchive(tmp_path / "archive", NoModel())
    try:
        original = checkpoint(owner)
        owner.analysis_progress("a")
        updated = dict(original, stage="新的已存档阶段")
        encoded = json.dumps(updated, ensure_ascii=False, sort_keys=True)
        with sqlite3.connect(owner.root / "archive.sqlite3") as db:
            db.execute("UPDATE snapshots SET value=?,sha256=? WHERE run_id='a'",
                       (encoded, hashlib.sha256(encoded.encode()).hexdigest()))
        assert owner.analysis_progress("a")["stage"] == "新的已存档阶段"
        with sqlite3.connect(owner.root / "archive.sqlite3") as db:
            db.execute("UPDATE snapshots SET value=? WHERE run_id='a'", ('{"id":"tampered"}',))
        with pytest.raises(ValueError, match="快照校验失败"):
            owner.analysis_progress("a")
    finally:
        owner.close()


@pytest.mark.parametrize("failure", ["raises", "invalid_return"])
def test_optional_projection_failure_does_not_break_saving_or_hide_saved_result(tmp_path, monkeypatch, failure):
    from viewpoint_archive import workflow_progress

    owner = RunArchive(tmp_path / "archive", NoModel())
    try:
        with monkeypatch.context() as patch:
            def unavailable(_snapshot):
                if failure == "invalid_return":
                    return None
                raise RuntimeError("Optional display unavailable")
            patch.setattr(workflow_progress, "compact_progress_snapshot", unavailable)
            original = checkpoint(owner, status="completed", stage="结果已保存")
            assert owner.read("a") == original
            assert not owner._progress_cache
            fallback = owner.analysis_progress("a")
            assert fallback["status"] == "completed" and fallback["progress_notice"]
            assert fallback["mode"] == "financial" and fallback["company"] == original["company"]
            fallback["company"]["name"] = "Unrelated company"
            assert owner.read("a")["company"]["name"] == "Company A"
            assert "Optional display unavailable" not in json.dumps(fallback)
        recovered = owner.analysis_progress("a")
        assert recovered["progress_projection"]["status"] == "completed"
        assert "progress_notice" not in recovered
    finally:
        owner.close()


def test_draft_reruns_with_same_values_do_not_write_or_overwrite_other_changes(tmp_path):
    statements = []

    class TracedArchive:
        _guard = threading.RLock()

        @contextmanager
        def _db(self):
            with sqlite3.connect(tmp_path / "drafts.sqlite3") as db:
                db.set_trace_callback(statements.append)
                yield db

    owner = TracedArchive()
    left, right = DraftStore(owner), DraftStore(owner)
    left.save("company-a", selection=["source-a"], filters={"start": "2025-01-01", "end": "2026-01-01"})
    statements.clear()
    left.save("company-a", selection=["source-a"], filters={"end": "2026-01-01", "start": "2025-01-01"})
    assert not any("INSERT" in sql or "UPDATE" in sql or "DELETE" in sql for sql in statements)
    right.save("company-a", selected_run="result-b")
    left.save("company-a", selection=["source-b"])
    assert right.read("company-a") == {"selection": ["source-b"], "selected_run": "result-b",
        "filters": {"start": "2025-01-01", "end": "2026-01-01"}}
