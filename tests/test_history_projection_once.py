"""Cold history projects each large checkpoint once, without fetching its body."""
from contextlib import contextmanager
import hashlib
import json
import sqlite3

import pytest

from viewpoint_archive import analysis_workflow as workflow
from viewpoint_archive.archive import ArchiveReader
from viewpoint_archive.results_catalog import ReadOnlyResultArchive


FIELDS = ("mode", "company", "created_at", "parent", "supersedes", "result_version", "research_submode",
          "old_document_id", "new_document_id", "stage", "revision_reason", "cutoff")


class TracedReader(ArchiveReader):
    def __init__(self, *args, **kwargs):
        self.statements = []
        super().__init__(*args, **kwargs)

    @contextmanager
    def _db(self):
        with super()._db() as db:
            db.set_trace_callback(self.statements.append)
            yield db


def _make_db(tmp_path):
    root = tmp_path / "archive"
    root.mkdir()
    with sqlite3.connect(root / "archive.sqlite3") as db:
        db.executescript("""
            CREATE TABLE runs (id TEXT PRIMARY KEY,status TEXT);
            CREATE TABLE snapshots (seq INTEGER PRIMARY KEY AUTOINCREMENT,run_id TEXT,value TEXT,sha256 TEXT);
            CREATE TABLE documents (id TEXT PRIMARY KEY,value TEXT);
            CREATE TABLE workflow_drafts (scope TEXT PRIMARY KEY,value TEXT);
        """)
    return root


def _snapshot(root, identifier, snapshot, *, status="completed", new_run=True):
    raw = json.dumps({"id": identifier, **snapshot}, ensure_ascii=False)
    with sqlite3.connect(root / "archive.sqlite3") as db:
        if new_run:
            db.execute("INSERT INTO runs VALUES(?,?)", (identifier, status))
        db.execute("INSERT INTO snapshots(run_id,value,sha256) VALUES(?,?,?)",
                   (identifier, raw, hashlib.sha256(raw.encode()).hexdigest()))


def _document(root, identifier, company):
    with sqlite3.connect(root / "archive.sqlite3") as db:
        db.execute("INSERT INTO documents VALUES(?,?)", (identifier, json.dumps({"meta": {"company": company}})))


def _projection_queries(reader):
    return [sql for sql in reader.statements if sql.startswith("SELECT r.id,r.status,")]


def _prior_query():
    projections = ",".join(f"json_extract(s.value,'$.{field}')" for field in FIELDS)
    return ("SELECT r.id,r.status," + projections + ",json_extract(d.value,'$.meta.company') "
            "FROM runs r JOIN snapshots s ON s.seq=(SELECT MAX(seq) FROM snapshots WHERE run_id=r.id) "
            "LEFT JOIN documents d ON d.id=json_extract(s.value,'$.new_document_id') ORDER BY r.rowid DESC")


def _prior_rows(reader):
    """Freeze the previous public history behavior for a synthetic compatibility matrix."""
    with reader._db() as db:
        records = db.execute(_prior_query()).fetchall()
    rows = []
    for record in records:
        row = {"id": record[0], "status": record[1], **dict(zip(FIELDS, record[2:-1], strict=True))}
        if row.get("company"):
            row["company"] = json.loads(row["company"])
        if not row.get("mode"):
            row.update(mode="research", research_submode="comparison", legacy=True, result_version=1,
                       company={"name": record[-1] or "未知公司", "code": "", "exchange": ""})
        rows.append(row)
    return rows


def test_one_native_json_projection_replaces_fourteen_calls_and_keeps_latest(tmp_path):
    root = _make_db(tmp_path)
    _document(root, "doc", "source company must not replace the modern company")
    for index in range(3):
        _snapshot(root, f"run-{index}", {"mode": "financial", "company": {"name": "目标公司", "code": "600036"},
                  "new_document_id": "doc", "result_version": 1, "irrelevant_body": "x" * 200_000})
    _snapshot(root, "run-1", {"mode": "financial", "company": {"name": "目标公司", "code": "600036"},
              "result_version": 2, "stage": "latest stage", "irrelevant_body": "x" * 300_000}, new_run=False)
    reader = TracedReader(root)
    actual = workflow.analysis_runs(reader)
    projection, = _projection_queries(reader)
    assert "LEFT JOIN documents" not in projection and "SELECT s.value" not in projection
    assert not any("FROM documents WHERE id IN" in sql for sql in reader.statements)
    with reader._db() as db:
        old_functions = [row for row in db.execute("EXPLAIN " + _prior_query())
                         if row[1] == "Function" and "json_extract" in str(row[5])]
        new_functions = [row for row in db.execute("EXPLAIN " + projection)
                         if row[1] == "Function" and "json_extract" in str(row[5])]
        projected = db.execute(projection).fetchall()
    assert len(old_functions) == 14 and len(new_functions) == 1
    assert [row["id"] for row in actual] == ["run-2", "run-1", "run-0"]
    assert next(row for row in actual if row["id"] == "run-1")["result_version"] == 2
    # id, status, the small projected array, and the checkpoint sequence that keys the per-run memo.
    assert all(len(row) == 4 and len(row[2]) < 1000 and isinstance(row[3], int) for row in projected)
    assert all("irrelevant_body" not in row for row in actual)


def test_public_rows_preserve_fields_status_company_and_legacy_semantics(tmp_path):
    root = _make_db(tmp_path)
    _document(root, "modern", "must not replace modern issuer")
    _document(root, "legacy", "旧研报公司")
    snapshots = [
        ("modern", {"mode": "comprehensive", "company": {"name": "公司全称", "short_name": "简称", "code": "600036", "exchange": "SSE"},
                    "created_at": "2026-10-21", "parent": "parent", "supersedes": "superseded", "result_version": 3,
                    "research_submode": "synthesis", "old_document_id": "old", "new_document_id": "modern", "stage": "done",
                    "revision_reason": "复核", "cutoff": "2026-10-21", "status": "stale"}, "partial"),
        ("empty-company-object", {"mode": "financial", "company": {}, "new_document_id": "modern"}, "failed"),
        ("encoded-company", {"mode": "research", "company": json.dumps({"name": "历史编码公司"}), "new_document_id": "modern"}, "cancelled"),
        ("missing-mode", {"new_document_id": "legacy"}, "completed"),
        ("null-mode", {"mode": None, "company": None, "new_document_id": "legacy"}, "interrupted"),
        ("empty-mode", {"mode": "", "company": {"name": "old ignored name"}, "new_document_id": "legacy"}, "queued"),
        ("orphan-document", {"new_document_id": "missing"}, "running"),
        ("missing-document", {}, "failed"),
    ]
    for identifier, snapshot, status in snapshots:
        _snapshot(root, identifier, snapshot, status=status)
    with sqlite3.connect(root / "archive.sqlite3") as db:
        db.execute("INSERT INTO runs VALUES('no-checkpoint','failed')")
    reader = TracedReader(root)
    expected = _prior_rows(reader)
    reader.statements.clear()
    actual = workflow.analysis_runs(reader)
    assert actual == expected
    assert len(actual) == len(snapshots)  # no-checkpoint remains absent, exactly as the old inner join.
    assert actual[0]["company"]["name"] == "未知公司"
    assert next(row for row in actual if row["id"] == "modern")["status"] == "partial"
    assert workflow.analysis_runs(reader, company="简称") == [row for row in expected if row["id"] == "modern"]
    assert workflow.analysis_runs(reader, mode="financial") == [row for row in expected if row["mode"] == "financial"]
    metadata_query, = [sql for sql in reader.statements if "FROM documents WHERE id IN" in sql]
    assert "'modern'" not in metadata_query


def test_legacy_document_lookup_is_deduplicated_batched_without_losing_history(tmp_path):
    root = _make_db(tmp_path)
    with sqlite3.connect(root / "archive.sqlite3") as db:
        for index in range(902):
            db.execute("INSERT INTO documents VALUES(?,?)",
                       (f"doc-{index}", json.dumps({"meta": {"company": f"公司{index}"}})))
            identifier = f"legacy-{index}"
            raw = json.dumps({"id": identifier, "new_document_id": f"doc-{index}"})
            db.execute("INSERT INTO runs VALUES(?,?)", (identifier, "completed"))
            db.execute("INSERT INTO snapshots(run_id,value,sha256) VALUES(?,?,?)",
                       (identifier, raw, hashlib.sha256(raw.encode()).hexdigest()))
    _snapshot(root, "same-document", {"mode": None, "new_document_id": "doc-0"})
    _snapshot(root, "orphan", {"new_document_id": "missing"})
    reader = TracedReader(root)
    actual = workflow.analysis_runs(reader)
    assert len(actual) == 904
    lookups = [sql for sql in reader.statements if "FROM documents WHERE id IN" in sql]
    assert len(lookups) == 2
    assert sum(sql.count("'doc-0'") for sql in lookups) == 1
    assert not any(" LIMIT " in sql.upper() for sql in _projection_queries(reader))
    assert next(row for row in actual if row["id"] == "same-document")["company"]["name"] == "公司0"
    assert next(row for row in actual if row["id"] == "orphan")["company"]["name"] == "未知公司"


def test_cache_copy_and_draft_writes_keep_the_projection_while_changes_invalidate(tmp_path):
    root = _make_db(tmp_path)
    _snapshot(root, "a", {"mode": "research", "company": {"name": "原公司"}, "stage": "first"})
    reader = TracedReader(root)
    first = workflow.analysis_runs(reader)
    cache = reader._history_summaries_cache
    first[0]["company"]["name"] = "local edit"
    with sqlite3.connect(root / "archive.sqlite3") as db:
        db.execute("INSERT INTO workflow_drafts VALUES('result-query','{}')")
    assert workflow.analysis_runs(reader)[0]["company"]["name"] == "原公司"
    assert reader._history_summaries_cache is cache and len(_projection_queries(reader)) == 1
    with sqlite3.connect(root / "archive.sqlite3") as db:
        db.execute("UPDATE runs SET status='partial' WHERE id='a'")
    assert workflow.analysis_runs(reader)[0]["status"] == "partial"
    assert len(_projection_queries(reader)) == 2
    _snapshot(root, "a", {"mode": "research", "company": {"name": "原公司"}, "stage": "new", "result_version": 2}, new_run=False)
    assert workflow.analysis_runs(reader)[0]["stage"] == "new"
    assert len(_projection_queries(reader)) == 3
    _document(root, "added", "新增资料")
    workflow.analysis_runs(reader)
    assert len(_projection_queries(reader)) == 4


def test_cache_revision_still_checks_config_and_does_not_install_a_racing_projection(tmp_path, monkeypatch):
    root = _make_db(tmp_path)
    _snapshot(root, "a", {"mode": "financial", "company": {"name": "公司"}})
    config = tmp_path / "financial-workspace.json"
    config.write_text("{}", encoding="utf-8")
    reader = TracedReader(root, financial_config=config)
    workflow.analysis_runs(reader)
    config.write_text('{"unrelated_config_change":true}', encoding="utf-8")
    workflow.analysis_runs(reader)
    assert len(_projection_queries(reader)) == 2
    del reader._history_summaries_cache
    original = workflow._history_revision
    calls = 0

    def changed_after_projection(archive, db):
        nonlocal calls
        calls += 1
        revision = original(archive, db)
        return (*revision, "new stage arrived") if calls == 2 else revision

    monkeypatch.setattr(workflow, "_history_revision", changed_after_projection)
    assert workflow.analysis_runs(reader)[0]["id"] == "a"
    assert calls == 2 and not hasattr(reader, "_history_summaries_cache")
    monkeypatch.setattr(workflow, "_history_revision", original)
    assert workflow.analysis_runs(reader)[0]["id"] == "a"
    assert hasattr(reader, "_history_summaries_cache")


def test_readonly_reader_and_trial_allowlist_keep_their_boundaries(tmp_path):
    root = _make_db(tmp_path)
    for identifier in ("a" * 32, "b" * 32):
        _snapshot(root, identifier, {"mode": "research", "company": {"name": "公司"}})
    database = root / "archive.sqlite3"
    before = database.read_bytes()
    reader = TracedReader(root)
    assert len(workflow.analysis_runs(reader)) == 2
    with reader._db() as db:
        assert db.execute("PRAGMA query_only").fetchone()[0] == 1
        with pytest.raises(sqlite3.OperationalError):
            db.execute("UPDATE runs SET status='failed'")
    adapter = ReadOnlyResultArchive(root, {"a" * 32})
    actual = adapter.analysis_runs()
    assert [row["id"] for row in actual] == ["a" * 32]
    assert adapter.analysis_runs(company="Other") == []
    assert adapter.analysis_runs(mode="financial") == []
    assert database.read_bytes() == before
    assert not (root / "service.lock").exists()
    with reader._db() as db:
        assert db.execute("PRAGMA index_list(snapshots)").fetchall() == []


def test_empty_history_returns_no_rows_or_document_lookup(tmp_path):
    reader = TracedReader(_make_db(tmp_path))
    assert workflow.analysis_runs(reader) == []
    assert workflow.analysis_runs(reader) == []
    assert len(_projection_queries(reader)) == 1
    assert not any("FROM documents WHERE id IN" in sql for sql in reader.statements)
