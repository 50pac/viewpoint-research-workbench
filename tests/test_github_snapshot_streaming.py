"""Manifest-only volumes retain the same bytes and all build safeguards."""
from __future__ import annotations

import hashlib
import json
import random
import sqlite3
import subprocess
import sys
import zipfile
from pathlib import Path

import pytest
from test_github_snapshot_package import _project, _write
from test_handoff_build import load_script


@pytest.fixture
def package(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "scripts"))
    return load_script("package_github_snapshot")


def test_manifest_only_build_retains_zip_and_identical_standard_volume_metadata(tmp_path, package):
    root, output, _ = _project(tmp_path)
    _write(root, "data/archive/random.bin", random.Random(3).randbytes(180_000))
    receipt = package.build(root, output, volume_bytes=4096, volume_manifest_only=True)
    assert output.exists() and not list(output.parent.glob("*.part*"))
    assert receipt["volume_storage"] == "zip_ranges"
    assert receipt["zip_member_sha256"] == "passed"
    planned = json.loads((output.parent / package.VOLUME_MANIFEST).read_text(encoding="utf-8"))
    assert receipt["volume_count"] == len(planned["parts"]) > 1
    materialized = package.prepare_snapshot_volumes(output, receipt["sha256"], volume_bytes=4096)
    assert materialized == planned
    assembler = load_script("assemble_snapshot")
    download = tmp_path / "synthetic-download"
    download.mkdir()
    for name in (package.VOLUME_MANIFEST, package.ASSEMBLY_SCRIPT, *(part["name"] for part in planned["parts"])):
        (download / name).write_bytes((output.parent / name).read_bytes())
    restored = assembler.assemble_snapshot(download)
    assert restored["sha256"] == receipt["sha256"]
    assert (download / output.name).read_bytes() == output.read_bytes()


def test_default_volume_build_still_materializes_all_verified_parts(tmp_path, package):
    root, output, _ = _project(tmp_path)
    receipt = package.build(root, output, volume_bytes=1024)
    assert receipt["volume_storage"] == "materialized_parts"
    assert len(list(output.parent.glob("*.part*"))) == receipt["volume_count"]


def test_manifest_only_requires_explicit_per_asset_size_before_creating_any_output(tmp_path, package):
    root, output, _ = _project(tmp_path)
    with pytest.raises(ValueError, match="explicit volume size"):
        package.build(root, output, volume_manifest_only=True)
    assert not output.exists()
    assert not list(output.parent.iterdir())


def test_large_total_allowed_only_with_bounded_verified_manifest_parts(tmp_path, package, monkeypatch):
    root, output, _ = _project(tmp_path)
    _write(root, "data/archive/random.bin", random.Random(7).randbytes(100_000))
    monkeypatch.setattr(package, "RELEASE_ASSET_LIMIT", 32 * 1024)
    receipt = package.build(root, output, volume_bytes=4096, volume_manifest_only=True)
    assert receipt["bytes"] >= package.RELEASE_ASSET_LIMIT
    manifest = json.loads((output.parent / package.VOLUME_MANIFEST).read_text(encoding="utf-8"))
    assert sum(part["bytes"] for part in manifest["parts"]) == receipt["bytes"]
    assert all(0 < part["bytes"] <= 4096 < package.RELEASE_ASSET_LIMIT for part in manifest["parts"])
    assert not list(output.parent.glob("*.part*"))


@pytest.mark.parametrize("volume_bytes", [True, 0, -1, 2 * 1024**3])
def test_manifest_only_does_not_bypass_asset_size_guards(tmp_path, package, volume_bytes):
    root, output, _ = _project(tmp_path)
    with pytest.raises(ValueError, match="Each volume"):
        package.build(root, output, volume_bytes=volume_bytes, volume_manifest_only=True)
    assert not output.exists()


def test_manifest_only_keeps_sqlite_consistency_and_active_job_rejection(tmp_path, package):
    root, output, _ = _project(tmp_path)
    source = root / "data/archive/history.sqlite3"
    with sqlite3.connect(source) as database:
        database.execute("CREATE TABLE runs (id TEXT, status TEXT)")
        database.execute("INSERT INTO runs VALUES ('fixture','running')")
    with pytest.raises(ValueError, match="active analysis/import"):
        package.build(root, output, volume_bytes=4096, volume_manifest_only=True)
    assert not output.exists() and not list(output.parent.glob("*.part*"))
    with sqlite3.connect(source) as database:
        database.execute("UPDATE runs SET status='completed'")
    receipt = package.build(root, output, volume_bytes=4096, volume_manifest_only=True)
    assert receipt["sqlite_backups"] == 1
    with zipfile.ZipFile(output) as archive:
        copy = tmp_path / "synthetic-backup.sqlite3"
        copy.write_bytes(archive.read("data/archive/history.sqlite3"))
    with sqlite3.connect(copy) as database:
        assert database.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        assert database.execute("SELECT * FROM runs").fetchall() == [("fixture", "completed")]


def test_manifest_only_does_not_bypass_credential_scan_or_print_values(tmp_path, package, capsys):
    root, output, _ = _project(tmp_path)
    secret = "sk-" + "Z" * 35
    _write(root, "data/fixture-sensitive.txt", secret.encode())
    with pytest.raises(ValueError, match="Credential-like") as error:
        package.build(root, output, volume_bytes=4096, volume_manifest_only=True)
    assert secret not in str(error.value) + capsys.readouterr().out
    assert not output.exists() and not (output.parent / package.VOLUME_MANIFEST).exists()


def test_crc_valid_but_wrong_zip_member_is_rejected_before_manifest_publication(tmp_path, package, monkeypatch):
    root, output, _ = _project(tmp_path)
    original = package.zipfile.ZipFile.write

    def corrupt_member(archive, filename, arcname=None, **kwargs):
        if arcname == "app.py":
            archive.writestr(arcname, b"different CRC-valid member")
            return
        return original(archive, filename, arcname=arcname, **kwargs)

    monkeypatch.setattr(package.zipfile.ZipFile, "write", corrupt_member)
    with pytest.raises(ValueError, match="ZIP member size or SHA256"):
        package.build(root, output, volume_bytes=4096, volume_manifest_only=True)
    assert not output.exists() and not (output.parent / package.VOLUME_MANIFEST).exists()


def test_planner_rejects_wrong_whole_sha_and_does_not_overwrite_other_metadata(tmp_path, package):
    root, output, _ = _project(tmp_path)
    package.build(root, output)
    with pytest.raises(ValueError, match="changed while planning"):
        package.plan_snapshot_volumes(output, "0" * 64, volume_bytes=4096)
    metadata = output.parent / package.VOLUME_MANIFEST
    metadata.write_text('{"fixture":"preserve"}', encoding="utf-8")
    with pytest.raises(ValueError, match="overwrite different snapshot metadata"):
        package.plan_snapshot_volumes(output, hashlib.sha256(output.read_bytes()).hexdigest(), volume_bytes=4096)
    assert metadata.read_text(encoding="utf-8") == '{"fixture":"preserve"}'


def test_optional_metadata_capacity_is_enforced_before_zip_creation(tmp_path, package):
    root, output, _ = _project(tmp_path)
    with pytest.raises(ValueError, match="explicit publication metadata limit"):
        package.build(root, output, volume_bytes=4096, volume_manifest_only=True, manifest_limit_bytes=20)
    assert not output.exists() and not output.with_suffix(".zip.partial").exists()


@pytest.mark.parametrize("limit", [True, 0, -1, 2 * 1024**3])
def test_optional_metadata_capacity_rejects_invalid_limits_before_build(tmp_path, package, limit):
    root, output, _ = _project(tmp_path)
    with pytest.raises(ValueError, match="Manifest limit"):
        package.build(root, output, manifest_limit_bytes=limit)
    assert not output.exists()


def test_all_logical_sqlite_fingerprints_finish_before_zip_and_sources_keep_original_bytes(tmp_path, package, monkeypatch):
    root, output, _ = _project(tmp_path)
    source = root / "data/archive/history.sqlite3"
    with sqlite3.connect(source) as connection:
        connection.execute("CREATE TABLE fixture (value TEXT)")
        connection.executemany("INSERT INTO fixture VALUES (?)", [("b",), ("a",)])
    connection.close()
    before = source.read_bytes()
    fingerprint, write = package.database_fingerprint, package.zipfile.ZipFile.write
    zip_started, checked = False, []

    def checked_fingerprint(connection):
        assert not zip_started, "SQL fingerprint must never sort after ZIP writing starts"
        checked.append(True)
        return fingerprint(connection)

    def zip_write(archive, filename, arcname=None, **kwargs):
        nonlocal zip_started
        zip_started = True
        return write(archive, filename, arcname=arcname, **kwargs)

    monkeypatch.setattr(package, "database_fingerprint", checked_fingerprint)
    monkeypatch.setattr(package.zipfile.ZipFile, "write", zip_write)
    receipt = package.build(root, output, volume_bytes=4096, volume_manifest_only=True)
    assert len(checked) == 4  # source, copied, source again, final pre-ZIP source.
    assert source.read_bytes() == before
    assert receipt["sqlite_source_byte_verification"] == "before/after DB+WAL SHA256 passed; empty WAL equivalence"


@pytest.mark.parametrize("mutation", ["source", "wal"])
def test_late_database_or_wal_byte_changes_block_publication_without_late_sql_sort(tmp_path, package, monkeypatch, mutation):
    root, output, _ = _project(tmp_path)
    source = root / "data/archive/history.sqlite3"
    with sqlite3.connect(source) as connection:
        connection.execute("CREATE TABLE fixture (value TEXT)")
        connection.execute("INSERT INTO fixture VALUES ('initial')")
    connection.close()
    original = package.zipfile.ZipFile.write
    changed = False

    def mutate_during_zip(archive, filename, arcname=None, **kwargs):
        nonlocal changed
        result = original(archive, filename, arcname=arcname, **kwargs)
        if arcname == "data/archive/history.sqlite3" and not changed:
            changed = True
            if mutation == "source":
                with sqlite3.connect(source) as database:
                    database.execute("UPDATE fixture SET value='late change'")
                database.close()
            else:
                Path(str(source) + "-wal").write_bytes(b"synthetic new WAL bytes")
        return result

    monkeypatch.setattr(package.zipfile.ZipFile, "write", mutate_during_zip)
    with pytest.raises(ValueError, match="source or WAL bytes changed during ZIP"):
        package.build(root, output, volume_bytes=4096, volume_manifest_only=True)
    assert not output.exists() and not (output.parent / "build-receipt.json").exists()


@pytest.mark.parametrize("heap_bytes", [128 * 1024**2, 1])
def test_opt_in_memory_sort_keeps_logical_fingerprint_or_fails_before_zip_in_isolated_process(tmp_path, package, heap_bytes):
    root, output, _ = _project(tmp_path)
    source = root / "data/archive/history.sqlite3"
    with sqlite3.connect(source) as connection:
        connection.execute("CREATE TABLE fixture (payload TEXT)")
        connection.executemany("INSERT INTO fixture VALUES (?)", [(f"{index:04d}" + "x" * 4000,) for index in range(120, 0, -1)])
    connection.close()
    before = source.read_bytes()
    # SQLite's hard heap limit is process-wide and cannot be raised by PRAGMA;
    # a dedicated child keeps this test from constraining the test runner.
    code = '''
import json,sqlite3,sys
from pathlib import Path
sys.path.insert(0,sys.argv[1])
import package_github_snapshot as package
root,output,source=map(Path,sys.argv[2:5]);limit=int(sys.argv[5])
with sqlite3.connect(source) as connection:
    expected=package.database_fingerprint(connection)
connection.close()
original=package.database_fingerprint
def checked(connection):
    assert connection.execute("PRAGMA temp_store").fetchone()[0]==2
    assert 0<connection.execute("PRAGMA hard_heap_limit").fetchone()[0]<=limit
    return original(connection)
package.database_fingerprint=checked
try:
    receipt=package.build(root,output,volume_bytes=4096,volume_manifest_only=True,fingerprint_memory_bytes=limit)
except (MemoryError,sqlite3.Error,ValueError):
    assert limit==1 and not output.exists()
else:
    assert limit>1 and receipt["sqlite_fingerprint_temp"]=={"storage":"memory","heap_limit_bytes":limit}
    manifest=json.loads((output.parent/package.MANIFEST).read_text(encoding="utf-8"))
    assert manifest["sqlite_backups"]["data/archive/history.sqlite3"]==expected
'''
    result = subprocess.run([sys.executable, "-X", "utf8", "-c", code, str(Path(package.__file__).parent),
                             str(root), str(output), str(source), str(heap_bytes)], capture_output=True, text=True, timeout=40)
    assert result.returncode == 0, result.stderr
    assert source.read_bytes() == before


def test_closed_wal_database_empty_journal_creation_does_not_fail_source_consistency(tmp_path, package):
    root, output, _ = _project(tmp_path)
    source = root / "data/archive/closed-wal.sqlite3"
    connection = sqlite3.connect(source)
    connection.execute("PRAGMA journal_mode=WAL")
    connection.execute("CREATE TABLE fixture (id INTEGER PRIMARY KEY, value TEXT)")
    connection.execute("INSERT INTO fixture VALUES (1,'stable original')")
    connection.commit()
    connection.close()
    assert not Path(str(source) + "-wal").exists()
    before = source.read_bytes()
    receipt = package.build(root, output, volume_bytes=4096, volume_manifest_only=True)
    assert output.exists() and receipt["sqlite_backups"] == 1
    assert source.read_bytes() == before
    manifest = json.loads((output.parent / package.MANIFEST).read_text(encoding="utf-8"))
    assert manifest["sqlite_source_byte_fingerprints"]["data/archive/closed-wal.sqlite3"]["wal"] == {"exists": False}
    assert "nonempty WAL changes are rejected" in manifest["sqlite_empty_wal_rule"]


def test_empty_wal_normalization_never_hides_nonempty_journal_changes(package):
    database = {"exists": True, "bytes": 8192, "sha256": "a" * 64}
    absent = {"database": database, "wal": {"exists": False}}
    empty = {"database": database, "wal": {"exists": True, "bytes": 0, "sha256": hashlib.sha256(b"").hexdigest()}}
    nonempty = {"database": database, "wal": {"exists": True, "bytes": 1, "sha256": "b" * 64}}
    assert package._same_database_source_bytes(absent, empty)
    assert package._same_database_source_bytes(empty, absent)
    assert not package._same_database_source_bytes(nonempty, empty)
    assert not package._same_database_source_bytes(absent, nonempty)
    assert not package._same_database_source_bytes(empty, {"database": {**database, "sha256": "c" * 64}, "wal": empty["wal"]})
