import hashlib
import json
import sqlite3

from streamlit.testing.v1 import AppTest
from test_results_catalog import make_catalog

from viewpoint_archive.results_catalog import ReadOnlyResultArchive, load_trial_catalog


def test_history_cache_is_copied_scoped_and_sees_external_stage_and_status(tmp_path):
    folder = make_catalog(tmp_path)
    owner = ReadOnlyResultArchive(folder, {"a" * 32, "b" * 32})
    first = owner.analysis_runs()
    assert len(first) == 2
    cache = owner._history_summaries_cache
    first[0]["company"]["name"] = "Changed in one page"
    assert owner.analysis_runs()[0]["company"]["name"] == "Company"
    assert owner._history_summaries_cache is cache
    assert not owner.analysis_runs(mode="financial")
    assert not owner.analysis_runs(company="Other")
    with sqlite3.connect(folder / "archive.sqlite3") as db:
        value = db.execute("SELECT value FROM snapshots WHERE run_id=?", ("a" * 32,)).fetchone()[0]
        snapshot = json.loads(value)
        snapshot.update(stage="New external checkpoint", result_version=2)
        value = json.dumps(snapshot)
        db.execute("INSERT INTO snapshots(run_id,value,sha256) VALUES(?,?,?)",
                   ("a" * 32, value, hashlib.sha256(value.encode()).hexdigest()))
        db.execute("UPDATE runs SET status='partial' WHERE id=?", ("a" * 32,))
    updated = next(row for row in owner.analysis_runs() if row["id"] == "a" * 32)
    assert updated["status"] == "partial" and updated["result_version"] == 2
    assert updated["stage"] == "New external checkpoint"
    assert owner._history_summaries_cache is not cache


def test_trial_index_cache_invalidates_manifest_and_keeps_fresh_source_verification(tmp_path):
    make_catalog(tmp_path)
    owner, summary = load_trial_catalog(tmp_path)[0]
    again, other = load_trial_catalog(tmp_path)[0]
    assert owner is again
    other["company"]["name"] = "Only a local filter"
    assert load_trial_catalog(tmp_path)[0][1]["company"]["name"] == "Company"
    manifest = tmp_path / ".audit/five-scenario-final-20261018.json"
    metadata = json.loads(manifest.read_text())
    metadata["scenarios"][0]["scenario"] = "Updated published label"
    manifest.write_text(json.dumps(metadata), encoding="utf-8")
    changed, record = load_trial_catalog(tmp_path)[0]
    assert changed is not owner and record["scenario"] == "Updated published label"
    assert changed.documents(ids=[]) == []
    assert changed.documents(ids=["unpublished"]) == []
    document = changed.documents(ids=["doc"])[0]
    changed.source_path(document).write_text("tampered source", encoding="utf-8")
    import pytest
    with pytest.raises(ValueError, match="改变"):
        changed.export_snapshot(summary["id"])


def test_financial_large_detail_is_not_rendered_until_opened():
    source = '''
import streamlit as st
from viewpoint_archive.workflow_page import _financial_results
result = {"conclusions": [], "reports": [{"document_id": "doc", "analysis": {
    "comparisons": [{"result": {"conclusion": "DEFERRED_LONG_DETAIL"}}]},
    "reading": {"raw": "ORIGINAL_READING"}}]}
_financial_results(result, "task-a")
'''
    at = AppTest.from_string(source, default_timeout=30).run()
    assert not at.exception
    assert not any("DEFERRED_LONG_DETAIL" in str(item.value) for item in at.markdown)
    assert not at.json
    at.session_state["task-a-financial-detail-0"] = True
    at.run()
    assert not at.exception
    assert any("DEFERRED_LONG_DETAIL" in str(item.value) for item in at.markdown)
    assert not at.json
    at.session_state["task-a-financial-detail-0"] = False
    at.run()
    assert not at.exception and not at.json
    assert not any("DEFERRED_LONG_DETAIL" in str(item.value) for item in at.markdown)


def test_source_picker_reads_metadata_without_transferring_parsed_pages(tmp_path):
    from test_archive import SyntheticProvider

    from viewpoint_archive.archive import RunArchive
    from viewpoint_archive.domain import DocumentMeta

    owner = RunArchive(tmp_path / "store", SyntheticProvider())
    try:
        path = tmp_path / "source.txt"
        path.write_text("Large original body", encoding="utf-8")
        document = owner.ingest(path, DocumentMeta(company="Company", institution="Issuer",
            title="Original", kind="disclosure", published_at=None))
        summary = owner.document_summaries()[0]
        assert summary.id == document.id and summary.meta == document.meta
        assert not hasattr(summary, "pages")
        assert owner.documents(ids=[]) == []
        assert owner.documents(ids=[document.id]) == [document]
        assert owner.documents(ids=["absent"]) == []
    finally:
        owner.close()
