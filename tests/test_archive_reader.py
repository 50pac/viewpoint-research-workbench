import sqlite3

import pytest
from test_archive import SyntheticProvider, finish, inputs

from viewpoint_archive.archive import ArchiveReader, RunArchive


def logical_contents(root):
    with sqlite3.connect((root / "archive.sqlite3").as_uri() + "?mode=ro", uri=True) as db:
        return list(db.iterdump())


def test_reader_verifies_real_archive_without_provider_or_history_writes(tmp_path, monkeypatch):
    root = tmp_path / "archive"
    service = RunArchive(root, provider=SyntheticProvider())
    old, new, *_ = inputs(service, tmp_path)
    identifier = service.submit(old, new, "reader-test")
    expected = finish(service, identifier)
    service.close()
    before = logical_contents(root)
    monkeypatch.setattr("viewpoint_archive.archive.CodexProvider", lambda: pytest.fail("provider constructed"))
    reader = ArchiveReader(root)
    assert reader.run_for_request("reader-test") == identifier
    assert reader.replay(identifier) == expected
    assert reader.runs()[0] == expected
    assert logical_contents(root) == before
    assert not hasattr(reader, "submit_analysis") and not hasattr(reader, "ingest")


def test_reader_never_recovers_pending_tasks_and_rejects_source_tampering(tmp_path):
    root = tmp_path / "archive"
    service = RunArchive(root, provider=SyntheticProvider())
    old, new, *_ = inputs(service, tmp_path)
    identifier = service.submit(old, new, "reader-tamper")
    finish(service, identifier)
    source = service.source_path(next(d for d in service.documents() if d.id == old))
    service.close()
    with sqlite3.connect(root / "archive.sqlite3") as db:
        db.execute("UPDATE runs SET status='queued' WHERE id=?", (identifier,))
    before = logical_contents(root)
    reader = ArchiveReader(root)
    assert logical_contents(root) == before
    source.write_bytes(source.read_bytes() + b"changed")
    with pytest.raises(ValueError, match="原件或冻结文本"):
        reader.replay(identifier)
    assert logical_contents(root) == before


def test_reader_missing_archive_does_not_create_a_directory(tmp_path):
    missing = tmp_path / "missing"
    with pytest.raises(ValueError, match="不存在"):
        ArchiveReader(missing)
    assert not missing.exists()
