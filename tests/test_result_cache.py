"""Finished results are read once per checkpoint; anything newer is read again."""
from contextlib import contextmanager
import hashlib
import json
import sqlite3

import pytest

from viewpoint_archive import analysis_workflow as workflow
from viewpoint_archive import result_cache
from viewpoint_archive.archive import ArchiveReader


class Owner:
    """Writable archive stand-in that counts full reads."""

    def __init__(self, root):
        self.root = root
        self.reads = 0
        self.financial_config = None

    @contextmanager
    def _db(self):
        db = sqlite3.connect(self.root / "archive.sqlite3")
        try:
            with db:
                yield db
        finally:
            db.close()

    def read(self, run_id):
        self.reads += 1
        with self._db() as db:
            row = db.execute("SELECT value FROM snapshots WHERE run_id=? ORDER BY seq DESC LIMIT 1", (run_id,)).fetchone()
        if row is None:
            raise ValueError("任务不存在")
        return json.loads(row[0])


def _make(tmp_path):
    root = tmp_path / "archive"
    root.mkdir(parents=True)
    with sqlite3.connect(root / "archive.sqlite3") as db:
        db.executescript("""
            CREATE TABLE runs (id TEXT PRIMARY KEY,status TEXT);
            CREATE TABLE snapshots (seq INTEGER PRIMARY KEY AUTOINCREMENT,run_id TEXT,value TEXT,sha256 TEXT);
            CREATE TABLE documents (id TEXT PRIMARY KEY,value TEXT);
            CREATE TABLE workflow_drafts (scope TEXT PRIMARY KEY,value TEXT);
        """)
    return root


def _save(root, identifier, snapshot, *, status="completed", new_run=True):
    raw = json.dumps({"id": identifier, "status": status, **snapshot}, ensure_ascii=False)
    with sqlite3.connect(root / "archive.sqlite3") as db:
        if new_run:
            db.execute("INSERT INTO runs VALUES(?,?)", (identifier, status))
        else:
            db.execute("UPDATE runs SET status=? WHERE id=?", (status, identifier))
        db.execute("INSERT INTO snapshots(run_id,value,sha256) VALUES(?,?,?)",
                   (identifier, raw, hashlib.sha256(raw.encode()).hexdigest()))


@pytest.fixture(autouse=True)
def _clean():
    result_cache.clear()
    yield
    result_cache.clear()


def test_finished_result_is_read_once_and_page_preferences_do_not_reload_it(tmp_path):
    root = _make(tmp_path)
    _save(root, "a", {"stage": "done"})
    owner = Owner(root)
    first, derived = result_cache.read_finished_result(owner, "a")
    derived["brief"] = "built once"
    with sqlite3.connect(root / "archive.sqlite3") as db:
        db.execute("INSERT INTO workflow_drafts VALUES('result-query','{}')")
    second, again = result_cache.read_finished_result(owner, "a")
    assert second is first and again is derived and again["brief"] == "built once"
    assert owner.reads == 1


def test_a_new_checkpoint_replaces_the_cached_result_and_its_derived_values(tmp_path):
    root = _make(tmp_path)
    _save(root, "a", {"stage": "done"})
    owner = Owner(root)
    _, derived = result_cache.read_finished_result(owner, "a")
    derived["brief"] = "old"
    _save(root, "a", {"stage": "reviewed"}, new_run=False)
    snapshot, fresh = result_cache.read_finished_result(owner, "a")
    assert snapshot["stage"] == "reviewed" and fresh == {} and owner.reads == 2


def test_only_a_few_large_results_stay_in_memory_and_unknown_tasks_still_fail(tmp_path):
    root = _make(tmp_path)
    owner = Owner(root)
    for index in range(5):
        _save(root, f"run-{index}", {"stage": "done"})
        result_cache.read_finished_result(owner, f"run-{index}")
    assert len(result_cache._ENTRIES) == 3
    result_cache.read_finished_result(owner, "run-0")
    assert owner.reads == 6
    with pytest.raises(ValueError):
        result_cache.read_finished_result(owner, "missing")


def test_two_archives_with_the_same_task_number_do_not_share_a_result(tmp_path):
    first_root, second_root = _make(tmp_path / "one"), _make(tmp_path / "two")
    _save(first_root, "a", {"stage": "production"})
    _save(second_root, "a", {"stage": "trial"})
    assert result_cache.read_finished_result(Owner(first_root), "a")[0]["stage"] == "production"
    assert result_cache.read_finished_result(Owner(second_root), "a")[0]["stage"] == "trial"


def test_finished_progress_is_reused_but_a_running_task_is_always_loaded(tmp_path):
    root = _make(tmp_path)
    _save(root, "done", {"stage": "done"})
    _save(root, "live", {"stage": "reading"}, status="running")
    owner = Owner(root)
    calls = []

    def load(identifier):
        calls.append(identifier)
        return {"id": identifier, "status": "running" if identifier == "live" else "completed", "stages": {}}

    first = result_cache.finished_progress(owner, "done", lambda: load("done"))
    first["stages"]["local edit"] = True
    with sqlite3.connect(root / "archive.sqlite3") as db:
        db.execute("INSERT INTO workflow_drafts VALUES('global','{}')")
    assert result_cache.finished_progress(owner, "done", lambda: load("done"))["stages"] == {}
    assert calls == ["done"]
    result_cache.finished_progress(owner, "live", lambda: load("live"))
    result_cache.finished_progress(owner, "live", lambda: load("live"))
    assert calls == ["done", "live", "live"]
    _save(root, "live", {"stage": "done"}, new_run=False)
    result_cache.finished_progress(owner, "live", lambda: load("done"))
    result_cache.finished_progress(owner, "live", lambda: load("done"))
    assert calls == ["done", "live", "live", "done"]


def test_a_stale_progress_view_is_not_kept(tmp_path):
    root = _make(tmp_path)
    _save(root, "a", {"stage": "done"})
    owner, calls = Owner(root), []

    def stale():
        calls.append(1)
        return {"status": "completed", "progress_notice": "任务状态刚有更新"}

    result_cache.finished_progress(owner, "a", stale)
    result_cache.finished_progress(owner, "a", stale)
    assert len(calls) == 2


def test_history_projection_survives_a_restart_and_only_new_checkpoints_are_walked(tmp_path):
    root = _make(tmp_path)
    for index in range(3):
        _save(root, f"run-{index}", {"mode": "financial", "company": {"name": "公司"}, "result_version": 1,
                                     "body": "x" * 100_000})
    first = Owner(root)
    expected = workflow.analysis_runs(first)
    with sqlite3.connect(root / "archive.sqlite3") as db:
        saved = json.loads(db.execute("SELECT value FROM workflow_index_state WHERE key='history_projection_v1'").fetchone()[0])
    assert set(saved["rows"]) == {"run-0", "run-1", "run-2"}

    restarted = Owner(root)
    statements = []
    original = restarted._db

    @contextmanager
    def traced():
        with original() as db:
            db.set_trace_callback(statements.append)
            yield db

    restarted._db = traced
    assert workflow.analysis_runs(restarted) == expected
    projection, = [sql for sql in statements if sql.startswith("SELECT r.id,r.status,")]
    assert "CASE WHEN s.seq IN (1,2,3) THEN NULL ELSE json_extract" in projection

    _save(root, "run-1", {"mode": "financial", "company": {"name": "公司"}, "result_version": 2, "stage": "复核"},
          new_run=False)
    updated = workflow.analysis_runs(restarted)
    assert next(row for row in updated if row["id"] == "run-1")["result_version"] == 2
    assert [row["id"] for row in updated] == [row["id"] for row in expected]
    with sqlite3.connect(root / "archive.sqlite3") as db:
        saved = json.loads(db.execute("SELECT value FROM workflow_index_state WHERE key='history_projection_v1'").fetchone()[0])
    assert saved["rows"]["run-1"][0] == 4


def test_an_unreadable_saved_projection_is_rebuilt_and_readonly_archives_are_not_written(tmp_path):
    root = _make(tmp_path)
    _save(root, "a", {"mode": "research", "company": {"name": "公司"}})
    with sqlite3.connect(root / "archive.sqlite3") as db:
        db.execute("CREATE TABLE workflow_index_state (key TEXT PRIMARY KEY,value TEXT NOT NULL)")
        db.execute("INSERT INTO workflow_index_state VALUES('history_projection_v1','{\"fields\":[],\"rows\":{\"a\":[\"1\",[]]}}')")
    before = (root / "archive.sqlite3").read_bytes()
    reader = ArchiveReader(root)
    assert workflow.analysis_runs(reader)[0]["company"]["name"] == "公司"
    assert (root / "archive.sqlite3").read_bytes() == before
    assert workflow.analysis_runs(Owner(root))[0]["company"]["name"] == "公司"
    with sqlite3.connect(root / "archive.sqlite3") as db:
        saved = json.loads(db.execute("SELECT value FROM workflow_index_state WHERE key='history_projection_v1'").fetchone()[0])
    assert saved["rows"]["a"][0] == 1 and len(saved["fields"]) == 12
