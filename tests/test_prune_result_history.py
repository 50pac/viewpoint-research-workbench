"""History pruning preserves protected lineages, original bytes and replay data."""
from __future__ import annotations

import hashlib
import importlib.util
import json
import sqlite3
import sys
from contextlib import contextmanager
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
spec = importlib.util.spec_from_file_location("prune_result_history", ROOT / "scripts/prune_result_history.py")
prune = importlib.util.module_from_spec(spec)
spec.loader.exec_module(prune)


def fixture_archive(tmp_path):
    archive = tmp_path / "archive"
    archive.mkdir()
    (archive / "sources").mkdir()
    (archive / "sources/original.pdf").write_bytes(b"original-do-not-remove")
    with sqlite3.connect(archive / "archive.sqlite3") as db:
        db.executescript("""
          CREATE TABLE runs(id TEXT PRIMARY KEY,request_id TEXT,spec TEXT,budget_root TEXT,status TEXT);
          CREATE TABLE snapshots(seq INTEGER PRIMARY KEY AUTOINCREMENT,run_id TEXT,value TEXT,sha256 TEXT);
          CREATE TABLE documents(id TEXT PRIMARY KEY,value TEXT);
          CREATE TABLE reading_records(document_id TEXT PRIMARY KEY,value TEXT);
          CREATE TABLE attempts(id INTEGER PRIMARY KEY AUTOINCREMENT,run_id TEXT,budget_root TEXT,task TEXT,created_at TEXT);
          CREATE TABLE events(seq INTEGER PRIMARY KEY AUTOINCREMENT,run_id TEXT,kind TEXT,value TEXT,created_at TEXT);
          CREATE TABLE lookups(id INTEGER PRIMARY KEY AUTOINCREMENT,run_id TEXT,budget_root TEXT,created_at TEXT);
          CREATE TABLE material_jobs(id TEXT,status TEXT,value TEXT);
          CREATE TABLE online_analysis_jobs(id TEXT,status TEXT,value TEXT);
          CREATE TABLE workflow_drafts(scope TEXT,value TEXT);
          CREATE TABLE legacy_analysis_index(id TEXT PRIMARY KEY,path TEXT,sha256 TEXT,value TEXT);
          CREATE TABLE workflow_index_state(key TEXT,value TEXT);
          INSERT INTO workflow_index_state VALUES('legacy_financial_initialized','frozen');
          INSERT INTO documents VALUES('source','{"meta":{"company":"海尔智家"}}');
          INSERT INTO reading_records VALUES('source','packet');
          INSERT INTO events(run_id,kind,value,created_at) VALUES('library','import','{}','now');
          INSERT INTO workflow_drafts VALUES('global','{"selected_run":"old","query":"海尔智家"}');
        """)
    add_run(archive, "base", "2026-10-17T01:00:00+00:00")
    add_run(archive, "latest", "2026-10-19T01:00:00+00:00", parent="base", budget="base")
    add_run(archive, "old", "2026-10-16T01:00:00+00:00")
    add_run(archive, "empty", "2026-10-20T01:00:00+00:00", substantive=False)
    with sqlite3.connect(archive / "archive.sqlite3") as db:
        db.execute("INSERT INTO attempts(run_id,budget_root,task,created_at) VALUES('base','base','model','now')")
        db.execute("INSERT INTO attempts(run_id,budget_root,task,created_at) VALUES('old','old','model','now')")
        for identifier, run in (("retained-job", "latest"), ("removed-job", "old")):
            db.execute("INSERT INTO online_analysis_jobs VALUES(?,?,?)", (identifier, "completed", json.dumps({"analysis_run_id": run})))
    return archive


def add_run(archive, identifier, created, *, parent=None, budget=None, substantive=True, mode="research"):
    value = {"id": identifier, "created_at": created, "company": {"name": "海尔智家"}, "mode": mode,
             "status": "completed", "parent": parent, "source_ids": ["source"],
             "findings": [{"id": "finding"}] if substantive else []}
    raw = json.dumps(value, ensure_ascii=False, sort_keys=True)
    with sqlite3.connect(archive / "archive.sqlite3") as db:
        db.execute("INSERT INTO runs VALUES(?,?,?,?,?)", (identifier, identifier, "{}", budget or identifier, "completed"))
        for _ in range(2):
            db.execute("INSERT INTO snapshots(run_id,value,sha256) VALUES(?,?,?)", (identifier, raw, hashlib.sha256(raw.encode()).hexdigest()))
        db.execute("INSERT INTO events(run_id,kind,value,created_at) VALUES(?,?,?,?)", (identifier, "read", "{}", "now"))


def rows(archive, table, projection="*"):
    with sqlite3.connect(archive / "archive.sqlite3") as db:
        return db.execute(f"SELECT {projection} FROM {table}").fetchall()


def test_dry_run_ignores_newer_empty_results_and_prefers_each_available_mode(tmp_path):
    archive = fixture_archive(tmp_path)
    add_run(archive, "financial", "2026-10-18T01:00:00+00:00", mode="financial")
    before = rows(archive, "snapshots")
    plan = prune.make_plan(archive, companies=["海尔智家"], per_company=2)
    assert plan["visible_ids"] == ["financial", "latest"]
    assert plan["hidden_dependency_ids"] == ["base"]
    assert rows(archive, "snapshots") == before


def test_legacy_complete_status_remains_eligible():
    assert prune.meaningful({"status": "complete", "findings": [{"id": "verified"}]})


def test_apply_backs_up_exact_history_preserves_latest_bytes_and_lineage(tmp_path):
    archive = fixture_archive(tmp_path)
    plan = prune.make_plan(archive, selected=["latest"])
    before_latest = rows(archive, "snapshots", "run_id,value,sha256")
    receipt = prune.apply_plan(plan, tmp_path / "backup")
    assert set(r[0] for r in rows(archive, "runs", "id")) == {"base", "latest"}
    assert len(rows(archive, "snapshots")) == 2
    assert rows(archive, "history_retention_hidden", "id") == [("base",)]
    assert len(rows(archive, "attempts")) == 1
    assert rows(archive, "online_analysis_jobs", "id") == [("retained-job",)]
    assert json.loads(rows(archive, "workflow_drafts")[0][1]) == {"query": "海尔智家"}
    assert rows(archive, "workflow_index_state") == [("legacy_financial_initialized", "frozen")]
    assert rows(archive, "documents") and rows(archive, "reading_records")
    assert (archive / "sources/original.pdf").read_bytes() == b"original-do-not-remove"
    assert ("latest", *rows(archive, "snapshots", "value,sha256")[-1]) in before_latest
    with sqlite3.connect(tmp_path / "backup/archive.sqlite3") as db:
        assert db.execute("SELECT COUNT(*) FROM runs").fetchone()[0] == 4
        assert db.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
    assert receipt["integrity_check"] == "ok"
    assert receipt["originals_and_evidence_unchanged"]
    assert prune.apply_plan(plan, tmp_path / "backup")["already_applied"]


@pytest.mark.parametrize("table", ["runs", "material_jobs", "online_analysis_jobs"])
def test_active_work_refuses_plan_and_apply(tmp_path, table):
    archive = fixture_archive(tmp_path)
    plan = prune.make_plan(archive, selected=["latest"])
    with sqlite3.connect(archive / "archive.sqlite3") as db:
        if table == "runs":
            db.execute("UPDATE runs SET status='running' WHERE id='old'")
        else:
            db.execute(f"INSERT INTO {table}(id,status,value) VALUES('active','parsing','{{}}')")
    with pytest.raises(ValueError, match="仍有"):
        prune.make_plan(archive, selected=["latest"])
    with pytest.raises(ValueError, match="仍有"):
        prune.apply_plan(plan, tmp_path / "backup")
    assert not (tmp_path / "backup").exists()


def test_stale_or_edited_plan_refuses_before_creating_backup(tmp_path):
    archive = fixture_archive(tmp_path)
    plan = prune.make_plan(archive, selected=["latest"])
    plan["retained_run_ids"].remove("base")
    with pytest.raises(ValueError, match="已变化"):
        prune.apply_plan(plan, tmp_path / "backup")
    assert len(rows(archive, "runs")) == 4
    assert not (tmp_path / "backup").exists()


def test_changed_database_refuses_old_plan_and_does_not_delete_new_work(tmp_path):
    archive = fixture_archive(tmp_path)
    plan = prune.make_plan(archive, selected=["latest"])
    add_run(archive, "new-user-run", "2026-10-21T01:00:00+00:00")
    with pytest.raises(ValueError, match="已变化"):
        prune.apply_plan(plan, tmp_path / "backup")
    assert len(rows(archive, "runs")) == 5
    assert not (tmp_path / "backup").exists()


def test_budget_attempts_protect_sibling_lineage_and_preserve_budget_count(tmp_path):
    archive = fixture_archive(tmp_path)
    add_run(archive, "sibling", "2026-10-18T01:00:00+00:00", parent="base", budget="base")
    with sqlite3.connect(archive / "archive.sqlite3") as db:
        db.execute("INSERT INTO attempts(run_id,budget_root,task,created_at) VALUES('sibling','base','model','now')")
    plan = prune.make_plan(archive, selected=["latest"])
    assert plan["hidden_dependency_ids"] == ["base", "sibling"]
    prune.apply_plan(plan, tmp_path / "backup")
    assert len(rows(archive, "attempts")) == 2


def test_lookup_only_sibling_and_its_parent_remain_hidden_without_resetting_lookup_budget(tmp_path):
    archive = fixture_archive(tmp_path)
    add_run(archive, "lookup-parent", "2026-10-17T02:00:00+00:00")
    add_run(archive, "lookup-sibling", "2026-10-18T01:00:00+00:00", parent="lookup-parent", budget="base")
    with sqlite3.connect(archive / "archive.sqlite3") as db:
        db.executemany("INSERT INTO lookups(run_id,budget_root,created_at) VALUES(?,?,?)", [
            ("base", "base", "2026-10-17"), ("lookup-sibling", "base", "2026-10-18"),
            ("lookup-sibling", "base", "2026-10-19"), ("old", "old", "2026-10-16")])
        assert db.execute("SELECT COUNT(*) FROM attempts WHERE run_id='lookup-sibling'").fetchone()[0] == 0
    before = [row for row in rows(archive, "lookups") if row[2] == "base"]
    plan = prune.make_plan(archive, selected=["latest"])
    assert plan["visible_ids"] == ["latest"]
    assert plan["hidden_dependency_ids"] == ["base", "lookup-parent", "lookup-sibling"]
    prune.apply_plan(plan, tmp_path / "backup")
    assert rows(archive, "lookups") == before
    assert set(rows(archive, "history_retention_hidden", "id")) == {
        ("base",), ("lookup-parent",), ("lookup-sibling",)}
    assert {row[0] for row in rows(archive, "runs", "id")} == {
        "latest", "base", "lookup-parent", "lookup-sibling"}


def test_missing_parent_or_unknown_reference_table_refuses_plan(tmp_path):
    archive = fixture_archive(tmp_path)
    with sqlite3.connect(archive / "archive.sqlite3") as db:
        db.execute("CREATE TABLE future_result_links(run_id TEXT)")
    with pytest.raises(ValueError, match="尚未支持"):
        prune.make_plan(archive, selected=["latest"])
    with sqlite3.connect(archive / "archive.sqlite3") as db:
        db.execute("DROP TABLE future_result_links")
        db.execute("DELETE FROM runs WHERE id='base'")
    with pytest.raises(ValueError, match="父任务缺失"):
        prune.make_plan(archive, selected=["latest"])


def test_backup_failure_leaves_live_database_unchanged(tmp_path, monkeypatch):
    archive = fixture_archive(tmp_path)
    plan = prune.make_plan(archive, selected=["latest"])
    def fail_backup(*args):
        raise ValueError("backup verification failed")
    monkeypatch.setattr(prune, "backup_database", fail_backup)
    with pytest.raises(ValueError, match="backup verification"):
        prune.apply_plan(plan, tmp_path / "backup")
    assert len(rows(archive, "runs")) == 4
    assert len(rows(archive, "snapshots")) == 8


def test_wal_database_is_compacted_and_receipt_reports_real_file_size(tmp_path):
    archive = fixture_archive(tmp_path)
    with sqlite3.connect(archive / "archive.sqlite3") as db:
        db.execute("PRAGMA journal_mode=WAL")
        raw = db.execute("SELECT value FROM snapshots WHERE run_id='old' LIMIT 1").fetchone()[0]
        value = json.loads(raw)
        value["old_progress_padding"] = "x" * 1024 * 1024
        raw = json.dumps(value)
        db.execute("INSERT INTO snapshots(run_id,value,sha256) VALUES('old',?,?)",
                   (raw, hashlib.sha256(raw.encode()).hexdigest()))
        db.commit()
        db.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    receipt = prune.apply_plan(prune.make_plan(archive, selected=["latest"]), tmp_path / "backup")
    assert receipt["after_bytes"] == (archive / "archive.sqlite3").stat().st_size
    assert receipt["after_bytes"] < receipt["before_bytes"]


def test_service_lock_refuses_running_service(tmp_path):
    archive = fixture_archive(tmp_path)
    plan = prune.make_plan(archive, selected=["latest"])
    with prune.service_lock(archive), pytest.raises(ValueError, match="停止工作台"):
        prune.apply_plan(plan, tmp_path / "backup")
    assert len(rows(archive, "runs")) == 4


def test_legacy_file_retained_and_index_does_not_revive(tmp_path):
    archive = fixture_archive(tmp_path)
    source = tmp_path / "legacy-analysis.json"
    source.write_text("original-analysis", encoding="utf-8")
    value = {"id": "legacy", "status": "completed", "legacy": True, "legacy_kind": "analysis",
             "company": {"name": "美的集团"}, "financial_result": {"reports": [
                 {"analysis": {"comparisons": [{"result": {"status": "calculated"}}]}}]}}
    with sqlite3.connect(archive / "archive.sqlite3") as db:
        for identifier in ("legacy", "removed-legacy"):
            db.execute("INSERT INTO legacy_analysis_index VALUES(?,?,?,?)",
                       (identifier, str(source), prune.digest(source), json.dumps(value)))
    plan = prune.make_plan(archive, selected=["latest", "legacy"])
    prune.apply_plan(plan, tmp_path / "backup")
    assert rows(archive, "legacy_analysis_index", "id") == [("legacy",)]
    assert source.read_text() == "original-analysis"
    assert rows(archive, "workflow_index_state")


def test_hidden_parent_stays_readable_and_new_runs_are_visible(tmp_path):
    from viewpoint_archive.analysis_workflow import analysis_runs
    from viewpoint_archive.archive import ArchiveReader

    archive = fixture_archive(tmp_path)
    prune.apply_plan(prune.make_plan(archive, selected=["latest"]), tmp_path / "backup")
    add_run(archive, "next", "2026-10-21T01:00:00+00:00")
    reader = ArchiveReader(archive)
    @contextmanager
    def readonly():
        with sqlite3.connect((archive / "archive.sqlite3").as_uri() + "?mode=ro", uri=True) as db:
            yield db
    reader._db = readonly
    assert reader.read("base")["id"] == "base"
    assert {r["id"] for r in analysis_runs(reader)} == {"latest", "next"}
