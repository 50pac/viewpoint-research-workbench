from datetime import date
import hashlib
import json
import sqlite3

import pytest

from viewpoint_archive.domain import Document, DocumentMeta, Page, text_digest
from viewpoint_archive.results_catalog import TRIAL_ARCHIVES, TRIAL_MANIFEST, load_trial_catalog


def make_catalog(tmp_path):
    folder = tmp_path / TRIAL_ARCHIVES[0]
    folder.mkdir(parents=True)
    pages = [Page(number=1, text="Company revenue grew.", status="text")]
    raw = pages[0].text.encode()
    digest = hashlib.sha256(raw).hexdigest()
    (folder / "sources").mkdir()
    (folder / "sources" / f"{digest}.txt").write_bytes(raw)
    document = Document(id="doc", sha256=digest, text_sha256=text_digest(pages), pages=pages,
        meta=DocumentMeta(company="Company", institution="Broker", title="Report", kind="report", published_at=date(2025, 1, 1)),
        acquired_at="2026-10-18", parser="test", format="txt")
    connection = sqlite3.connect(folder / "archive.sqlite3")
    connection.executescript("""
        CREATE TABLE documents (id TEXT PRIMARY KEY,value TEXT);
        CREATE TABLE runs (id TEXT PRIMARY KEY,status TEXT);
        CREATE TABLE snapshots (seq INTEGER PRIMARY KEY AUTOINCREMENT,run_id TEXT,value TEXT,sha256 TEXT);
        CREATE TABLE events (value TEXT);
    """)
    connection.execute("INSERT INTO documents VALUES(?,?)", (document.id, document.model_dump_json()))
    for run_id in ("a" * 32, "b" * 32):
        snapshot = {"id": run_id, "status": "completed", "mode": "research", "company": {"name": "Company"},
                    "source_ids": [document.id], "findings": [], "errors": [], "new_document_id": document.id}
        value = json.dumps(snapshot, ensure_ascii=False)
        connection.execute("INSERT INTO runs VALUES(?,?)", (run_id, "completed"))
        connection.execute("INSERT INTO snapshots(run_id,value,sha256) VALUES(?,?,?)",
                           (run_id, value, hashlib.sha256(value.encode()).hexdigest()))
    connection.commit()
    connection.close()
    (tmp_path / TRIAL_MANIFEST).write_text(json.dumps({"scenarios": [{"run_id": "a" * 32, "scenario": "研报单篇",
        "artifact": "C:/outside/ignored.html"}]}), encoding="utf-8")
    return folder


def test_catalog_only_published_results_and_read_only_integrity(tmp_path):
    folder = make_catalog(tmp_path)
    original = (folder / "archive.sqlite3").read_bytes()
    catalog = load_trial_catalog(tmp_path)
    assert len(catalog) == 1
    adapter, summary = catalog[0]
    assert summary["scenario"] == "研报单篇"
    assert summary["result_source"] == "trial" and adapter.readonly
    assert len(adapter.documents()) == 1
    assert adapter.source_path(adapter.documents()[0]).is_file()
    assert adapter.replay(summary["id"])["status"] == "completed"
    exported = adapter.export_snapshot(summary["id"])
    assert exported["sources"]["doc"]["format"] == "txt"
    assert exported["export_provenance"]["snapshot_sha256"]
    with pytest.raises(ValueError, match="清单"):
        adapter.read("b" * 32)
    with adapter._db() as connection:
        with pytest.raises(sqlite3.OperationalError):
            connection.execute("DELETE FROM events")
        assert connection.execute("SELECT COUNT(*) FROM events").fetchone()[0] == 0
    assert (folder / "archive.sqlite3").read_bytes() == original
    assert not (folder / "service.lock").exists()


def test_missing_optional_catalog_and_nonmatching_company_are_empty(tmp_path):
    assert load_trial_catalog(tmp_path) == []
    make_catalog(tmp_path)
    adapter, _ = load_trial_catalog(tmp_path)[0]
    assert adapter.analysis_runs(company={"name": "Other"}) == []
    assert adapter.analysis_runs(mode="financial") == []


def test_corrupt_snapshot_or_source_is_not_silently_exported(tmp_path):
    folder = make_catalog(tmp_path)
    adapter, summary = load_trial_catalog(tmp_path)[0]
    source = adapter.source_path(adapter.documents()[0])
    source.write_text("changed", encoding="utf-8")
    with pytest.raises(ValueError, match="改变"):
        adapter.export_snapshot(summary["id"])
    connection = sqlite3.connect(folder / "archive.sqlite3")
    connection.execute("UPDATE snapshots SET sha256='broken' WHERE run_id=?", (summary["id"],))
    connection.commit()
    connection.close()
    with pytest.raises(ValueError, match="校验"):
        adapter.read(summary["id"])


def test_manifest_ids_are_validated_without_following_artifact_paths(tmp_path):
    make_catalog(tmp_path)
    (tmp_path / TRIAL_MANIFEST).write_text(json.dumps({"scenarios": [{"run_id": "../outside"}]}), encoding="utf-8")
    with pytest.raises(ValueError, match="无效任务编号"):
        load_trial_catalog(tmp_path)
