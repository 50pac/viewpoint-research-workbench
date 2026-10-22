"""The new SQLite path must leave regular and archive credential checks intact."""
import io
from pathlib import Path
import sqlite3
import sys
import zipfile

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import package_github_snapshot as package


def _database(path, value):
    with sqlite3.connect(path) as connection:
        connection.execute("CREATE TABLE sample(value TEXT)")
        connection.execute("INSERT INTO sample VALUES(?)", (value,))


def test_sqlite_magic_not_filename_controls_logical_route(tmp_path, monkeypatch):
    path = tmp_path / "unusual.data"
    _database(path, "ordinary report")
    seen = []

    def scan(candidate, patterns):
        seen.append((candidate, patterns))
        return {"findings": [{"rule": "test_logical_route"}], "audit": {}}

    monkeypatch.setattr(package, "scan_sqlite_secret_findings", scan)
    assert package.secret_findings(path) == [{"rule": "test_logical_route"}]
    assert seen == [(path, package.SECRET_PATTERNS)]


def test_ordinary_file_keeps_stream_scan_even_with_sqlite_extension(tmp_path, monkeypatch):
    path = tmp_path / "ordinary.sqlite3"
    path.write_bytes(b"x" * (1024**2 - 5) + b"sk-" + b"a" * 32)
    monkeypatch.setattr(package, "scan_sqlite_secret_findings", lambda *_: pytest.fail("wrong route"))
    assert package.secret_findings(path) == [{"rule": "provider_key"}]


def test_zip_member_credential_and_account_filename_are_preserved(tmp_path, monkeypatch):
    path = tmp_path / "report.docx"
    with zipfile.ZipFile(path, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("word/document.xml", b"sk-" + b"a" * 32)
        archive.writestr("credentials.json", "{}")
    monkeypatch.setattr(package, "scan_sqlite_secret_findings", lambda *_: pytest.fail("wrong route"))
    assert package.secret_findings(path) == [
        {"member": "word/document.xml", "rule": "provider_key"},
        {"member": "credentials.json", "rule": "account_filename"},
    ]


def test_real_sqlite_logical_credential_is_blocked(tmp_path):
    path = tmp_path / "source.sqlite3"
    _database(path, "Bearer " + "sk-" + "a" * 32)
    assert package.secret_findings(path) == [{"rule": "provider_key"}]


def test_broken_sqlite_magic_stops_instead_of_empty_findings(tmp_path):
    path = tmp_path / "broken.sqlite3"
    path.write_bytes(package.SQLITE_MAGIC + b"\x00" * 4096)
    with pytest.raises(ValueError):
        package.secret_findings(path)


def test_sqlite_and_zip_polyglot_still_scans_members(tmp_path, monkeypatch):
    path = tmp_path / "hybrid.zip"
    path.write_bytes(package.SQLITE_MAGIC)
    with zipfile.ZipFile(path, "a", compression=zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("inside", b"sk-" + b"a" * 32)
    monkeypatch.setattr(package, "scan_sqlite_secret_findings", lambda *_: {"findings": [], "audit": {}})
    findings = package.secret_findings(path)
    assert {"member": "inside", "rule": "provider_key"} in findings


def test_original_patterns_still_scan_adjacent_and_chunk_boundary_text():
    key = b"sk-" + b"a" * 32
    assert package.stream_secret_rules(io.BytesIO(b"x" * (1024**2 - 2) + key)) == ["provider_key"]
