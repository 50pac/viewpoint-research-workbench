"""Restored financial receipts stay bound to this project's original bytes."""
import hashlib
import json
import sqlite3
from contextlib import contextmanager

import pytest

from viewpoint_archive.analysis_workflow import read_legacy


class Archive:
    def __init__(self, project):
        self.project = project
        self.financial_config = project / "financial-workspace.json"

    @contextmanager
    def _db(self):
        db = sqlite3.connect(self.project / "history.sqlite3")
        try:
            with db:
                yield db
        finally:
            db.close()


def fixture(project, *, stored_path=None):
    project.mkdir(parents=True)
    source = project / "outputs" / "financial-review" / "review-sample.json"
    source.parent.mkdir(parents=True)
    source.write_text('{"outcome":"original financial receipt"}', encoding="utf-8")
    digest = hashlib.sha256(source.read_bytes()).hexdigest()
    path = str(stored_path or source)
    snapshot = {"id": "legacy-financial-existing", "legacy": True, "mode": "financial",
                "company": {"name": "铜陵有色"}, "created_at": "2026-10-20T00:00:00+00:00",
                "parent": None, "result_version": 1, "legacy_kind": "review", "stage": "旧财务记录",
                "legacy_reference": {"path": path, "sha256": digest},
                "financial_result": {"reports": [{"original": "unchanged"}]}}
    archive = Archive(project)
    archive.financial_config.write_text(json.dumps({"receipts_dir": "outputs/financial-review"}),
                                        encoding="utf-8")
    with archive._db() as db:
        db.execute("CREATE TABLE legacy_analysis_index (id TEXT PRIMARY KEY,path TEXT,sha256 TEXT,value TEXT)")
        db.execute("CREATE TABLE workflow_index_state (key TEXT PRIMARY KEY,value TEXT)")
        db.execute("INSERT INTO workflow_index_state VALUES('legacy_financial_initialized','already-indexed')")
        db.execute("INSERT INTO legacy_analysis_index VALUES(?,?,?,?)",
                   (snapshot["id"], path, digest, json.dumps(snapshot, ensure_ascii=False)))
    return archive, source, snapshot


@pytest.mark.parametrize("old_folder", ["old", "outputs/old"])
def test_moved_project_reads_original_receipt_without_rewriting_legacy_identity(tmp_path, old_folder):
    old = tmp_path / old_folder
    _, _, snapshot = fixture(old)
    new = tmp_path / "restored"
    old.resolve().relative_to(tmp_path.resolve())
    new.resolve().relative_to(tmp_path.resolve())
    old.rename(new)
    restored = Archive(new)
    assert read_legacy(restored, snapshot["id"]) == snapshot
    with restored._db() as db:
        stored = db.execute("SELECT path,value FROM legacy_analysis_index").fetchone()
    assert stored == (snapshot["legacy_reference"]["path"], json.dumps(snapshot, ensure_ascii=False))


@pytest.mark.parametrize("change", ["tampered", "missing"])
def test_restored_receipt_never_falls_back_to_still_existing_old_workspace(tmp_path, change):
    old_archive, old_source, snapshot = fixture(tmp_path / "old")
    restored, source, _ = fixture(tmp_path / "restored", stored_path=old_source)
    assert read_legacy(old_archive, snapshot["id"]) == snapshot
    if change == "tampered":
        source.write_text('{"outcome":"altered current receipt"}', encoding="utf-8")
        with pytest.raises(ValueError, match="内容与历史索引不一致"):
            read_legacy(restored, snapshot["id"])
    else:
        source.unlink()
        with pytest.raises(FileNotFoundError):
            read_legacy(restored, snapshot["id"])
    assert read_legacy(old_archive, snapshot["id"]) == snapshot


@pytest.mark.parametrize("path", ["outputs/../outside.json", "../outside.json",
                                  r"C:\old\outputs\..\outside.json"])
def test_legacy_receipt_rejects_parent_traversal_before_opening_source(tmp_path, path):
    archive, _, snapshot = fixture(tmp_path / "project", stored_path=path)
    with pytest.raises(ValueError, match="路径不能越出项目目录"):
        read_legacy(archive, snapshot["id"])


def test_legacy_external_absolute_receipt_keeps_its_existing_binding(tmp_path):
    external = tmp_path / "external-receipt.json"
    archive, source, snapshot = fixture(tmp_path / "project", stored_path=external)
    external.write_bytes(source.read_bytes())
    source.write_text("not the externally indexed receipt", encoding="utf-8")
    assert read_legacy(archive, snapshot["id"]) == snapshot


def test_legacy_relative_receipt_is_bound_to_current_project_root(tmp_path):
    archive, _, snapshot = fixture(tmp_path / "project", stored_path="outputs/financial-review/review-sample.json")
    assert read_legacy(archive, snapshot["id"]) == snapshot


@pytest.mark.parametrize("path", [r"C:\old\outputs\financial-review\review-sample.json",
                                  "/old/outputs/financial-review/review-sample.json"])
def test_restored_receipt_supports_both_saved_path_separator_styles(tmp_path, path):
    archive, _, snapshot = fixture(tmp_path / "project", stored_path=path)
    assert read_legacy(archive, snapshot["id"]) == snapshot
