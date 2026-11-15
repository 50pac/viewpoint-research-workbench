"""Exact SQLite compression plans over tiny, isolated synthetic projects only."""
from __future__ import annotations

import hashlib
import json
import random
import sqlite3
import subprocess
import sys
import zipfile
from contextlib import closing
from pathlib import Path

import pytest
from test_github_snapshot_package import _manifest, _project
from test_github_snapshot_sequential import database
from test_handoff_build import load_script


@pytest.fixture
def modules(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "scripts"))
    return load_script("package_github_snapshot"), load_script("sqlite_snapshot_plan")


def prepare(tmp_path, modules):
    package, planner = modules
    root, output, contents = _project(tmp_path)
    database(root, size=800)
    database(root, "data/archive/smaller.db", size=2)
    path = root / "tmp/exact-sqlite.json"
    result = planner.prepare_sqlite_compression_plan(root, path, package)
    return package, planner, root, output, contents, result


def build(package, root, output, result, **options):
    return package.build(root, output, sequential_sqlite_backups=True,
        sqlite_compression_plan=result["path"], sqlite_compression_plan_sha256=result["sha256"], **options)


def save_modified(result, change):
    value = json.loads(Path(result["path"]).read_text(encoding="utf-8"))
    change(value)
    data = json.dumps(value, ensure_ascii=False, indent=2).encode()
    Path(result["path"]).write_bytes(data)
    return {**result, "sha256": hashlib.sha256(data).hexdigest()}


def test_exact_plan_single_live_backup_and_complete_verified_restore(tmp_path, modules, monkeypatch):
    package, planner = modules
    root, output, contents = _project(tmp_path)
    sources = [database(root, size=800), database(root, "data/archive/smaller.db", size=2)]
    original = {source: source.read_bytes() for source in sources}
    saved = package.backup_database
    live = []

    def one_backup(source, target, **options):
        assert not list(target.parent.iterdir())
        result = saved(source, target, **options)
        live.append(len(list(target.parent.iterdir())))
        return result

    monkeypatch.setattr(package, "backup_database", one_backup)
    result = planner.prepare_sqlite_compression_plan(root, root / "tmp/exact.json", package)
    assert live == [1, 1] and not list((root / "tmp").glob("github-sqlite-plan-*"))
    plan = result["plan"]
    assert plan["schema_version"] == planner.SCHEMA
    assert plan["environment"]["sqlite_fingerprint_temp"]["heap_limit_bytes"] == 512 * 1024**2
    assert set(plan["source_versions"]) == set(contents) | {s.relative_to(root).as_posix() for s in sources}
    assert planner.load_sqlite_compression_plan(root, result["path"], result["sha256"], package) == plan
    receipt = build(package, root, output, result, volume_bytes=4096, volume_manifest_only=True)
    assert live == [1, 1, 1, 1]
    manifest = _manifest(package, output)
    assert receipt["sqlite_exact_compression_policy"] == manifest["sqlite_exact_compression_policy"] == planner.SCHEMA
    assert receipt["sqlite_compression_plan_sha256"] == manifest["sqlite_compression_plan_sha256"] == result["sha256"]
    assert receipt["sqlite_backup_order"] == plan["sqlite_backup_order"]
    assert receipt["sqlite_backup_mode"] == package.SEQUENTIAL_SQLITE_MODE
    assert receipt["live_backup_max"] == 1 and receipt["zip_member_sha256"] == "passed"
    with zipfile.ZipFile(output) as archive:
        assert archive.testzip() is None
        for name, row in plan["databases"].items():
            entry = archive.getinfo(name)
            assert entry.compress_size == row["backup"]["deflate_bytes"]
            assert hashlib.sha256(archive.read(name)).hexdigest() == row["backup"]["sha256"]
            assert manifest["sqlite_backups"][name] == row["logical_fingerprint"]
    assert all(source.read_bytes() == before for source, before in original.items())
    restore = load_script("restore_runtime_snapshot")
    target = tmp_path / "restored"
    target.mkdir()
    restore.restore_snapshot(output, target)
    for name, row in plan["databases"].items():
        with closing(sqlite3.connect(target / name)) as connection:
            assert package.database_fingerprint(connection) == row["logical_fingerprint"]


@pytest.mark.parametrize("change", ["missing_database", "extra_database", "missing_source", "source_bool",
    "backup_bool", "compressed_bool", "order", "environment", "root", "context", "pages"])
def test_malformed_or_incomplete_plan_rejected_before_backup(tmp_path, modules, monkeypatch, change):
    package, _, root, output, _, result = prepare(tmp_path, modules)

    def mutate(plan):
        first = plan["sqlite_backup_order"][0]
        row = plan["databases"][first]
        if change == "missing_database":
            plan["databases"].pop(first)
        elif change == "extra_database":
            plan["databases"]["data/unselected.sqlite3"] = row
        elif change == "missing_source":
            plan["source_versions"].pop("app.py")
        elif change == "source_bool":
            plan["source_versions"]["app.py"]["bytes"] = True
        elif change == "backup_bool":
            row["backup"]["bytes"] = True
        elif change == "compressed_bool":
            row["backup"]["deflate_bytes"] = True
        elif change == "order":
            plan["sqlite_backup_order"].reverse()
        elif change == "environment":
            plan["environment"]["zlib_runtime"] = "unknown"
        elif change == "root":
            plan["root"] += "-different-project"
        elif change == "context":
            plan["include_context"] = 1
        else:
            row["page_information"]["page_count"] += 1

    result = save_modified(result, mutate)
    calls = []
    monkeypatch.setattr(package, "backup_database", lambda *a, **k: calls.append(True))
    with pytest.raises(ValueError):
        build(package, root, output, result)
    assert not calls and not output.exists()
    assert not list((root / "tmp").glob("github-sequential-*"))


def test_forged_small_count_even_with_new_trusted_sha_is_recounted_before_write(tmp_path, modules, monkeypatch):
    package, _, root, output, _, result = prepare(tmp_path, modules)
    result = save_modified(result, lambda plan: plan["databases"][plan["sqlite_backup_order"][0]]["backup"].update(deflate_bytes=1))
    written = []
    monkeypatch.setattr(package, "_write_sequential_member", lambda *a, **k: written.append(True))
    with pytest.raises(ValueError, match="exact deflate count differ"):
        build(package, root, output, result)
    assert not written and not output.exists()
    assert len(list((root / "tmp").glob("github-sequential-*/database-*.sqlite3"))) == 1


def test_trusted_plan_sha_is_required_and_is_not_replaced_by_file_self_hash(tmp_path, modules):
    package, _, root, output, _, result = prepare(tmp_path, modules)
    Path(result["path"]).write_bytes(Path(result["path"]).read_bytes() + b" ")
    with pytest.raises(ValueError, match="trusted SHA256"):
        build(package, root, output, result)
    assert not output.exists()


@pytest.mark.parametrize("what", ["source", "non_sql", "new_file", "wal"])
def test_source_change_between_phases_rejects_without_backup(tmp_path, modules, monkeypatch, what):
    package, _, root, output, _, result = prepare(tmp_path, modules)
    if what == "source":
        with closing(sqlite3.connect(root / "data/archive/history.sqlite3")) as connection:
            connection.execute("INSERT INTO records VALUES(2,'new row',NULL)")
            connection.commit()
    elif what == "non_sql":
        (root / "app.py").write_bytes(b"changed between phases")
    elif what == "new_file":
        (root / "data/new-original.txt").write_bytes(b"new evidence")
    else:
        (root / "data/archive/history.sqlite3-wal").write_bytes(b"different nonempty WAL")
    calls = []
    monkeypatch.setattr(package, "backup_database", lambda *a, **k: calls.append(True))
    with pytest.raises((ValueError, sqlite3.DatabaseError)):
        build(package, root, output, result)
    assert not calls and not output.exists()


def test_rebuilt_backup_must_be_physically_identical_not_only_logically_equal(tmp_path, modules, monkeypatch):
    package, _, root, output, _, result = prepare(tmp_path, modules)
    backup = package.backup_database

    def physical_header_changed(source, target, **options):
        logical = backup(source, target, **options)
        with closing(sqlite3.connect(target)) as connection:
            connection.execute("PRAGMA user_version=77")
        return logical

    monkeypatch.setattr(package, "backup_database", physical_header_changed)
    with pytest.raises(ValueError, match="Rebuilt SQLite bytes"):
        build(package, root, output, result)
    assert not output.exists() and not (output.parent / "build-receipt.json").exists()


def test_compressor_cap_stops_changed_copy_before_writing_excess(tmp_path, modules, monkeypatch):
    package, _, root, output, _, result = prepare(tmp_path, modules)
    write = package._write_sequential_member

    def changed_after_recount(archive, path, relative, expected, **options):
        path.write_bytes(random.Random(5).randbytes(expected["bytes"]))
        return write(archive, path, relative, expected, **options)

    monkeypatch.setattr(package, "_write_sequential_member", changed_after_recount)
    with pytest.raises(ValueError, match="exact compressed bound"):
        build(package, root, output, result)
    assert not output.exists()
    assert output.with_suffix(".zip.partial").stat().st_size < 4096


def test_post_write_compressed_size_is_verified_even_for_same_raw_data(tmp_path, modules, monkeypatch):
    package, _, root, output, _, result = prepare(tmp_path, modules)

    def wrong_method(archive, path, relative, expected, **options):
        archive.writestr(relative, path.read_bytes(), compress_type=zipfile.ZIP_STORED)

    monkeypatch.setattr(package, "_write_sequential_member", wrong_method)
    with pytest.raises(ValueError, match="compressed bytes differ"):
        build(package, root, output, result)
    assert not output.exists() and len(list((root / "tmp").glob("github-sequential-*/database-*.sqlite3"))) == 1


@pytest.mark.parametrize("kind", ["active", "secret"])
def test_planning_retains_active_job_and_secret_guards(tmp_path, modules, kind, capsys):
    package, planner = modules
    root, _, _ = _project(tmp_path)
    source = database(root, active=kind == "active")
    secret = "sk-" + "R" * 35
    if kind == "secret":
        with closing(sqlite3.connect(source)) as connection:
            connection.execute("INSERT INTO records VALUES(2,?,NULL)", (secret,))
            connection.commit()
    original = source.read_bytes()
    target = root / "tmp/never-published.json"
    with pytest.raises(ValueError) as error:
        planner.prepare_sqlite_compression_plan(root, target, package)
    assert secret not in str(error.value) + capsys.readouterr().out
    assert source.read_bytes() == original and not target.exists()


@pytest.mark.parametrize("ancestor", ["root", "tmp", "plan"])
def test_reparse_guard_before_planning_resolve(tmp_path, modules, monkeypatch, ancestor):
    package, planner = modules
    root, _, _ = _project(tmp_path)
    database(root)
    target = root / "tmp/exact.json"
    denied = {"root": root, "tmp": root / "tmp", "plan": target}[ancestor]
    original = Path.is_junction
    monkeypatch.setattr(Path, "is_junction", lambda path: path == denied or original(path))
    with pytest.raises(ValueError, match="links or junctions"):
        planner.prepare_sqlite_compression_plan(root, target, package)
    assert not target.exists()


def test_cli_requires_explicit_idle_acknowledgement_before_any_plan(tmp_path, modules):
    _, planner = modules
    root, _, _ = _project(tmp_path)
    output = root / "tmp/never.json"
    process = subprocess.run([sys.executable, str(Path(planner.__file__)), "--root", str(root),
        "--output", str(output)], capture_output=True, text=True)
    assert process.returncode and "confirm-idle-stopped" in process.stderr and not output.exists()


@pytest.mark.parametrize("options", [
    {"sqlite_compression_plan": "missing.json"},
    {"sqlite_compression_plan_sha256": "a" * 64},
    {"sqlite_compression_plan": "missing.json", "sqlite_compression_plan_sha256": "a" * 64},
    {"sequential_sqlite_backups": True, "sqlite_compression_plan": "missing.json", "sqlite_compression_plan_sha256": ""},
])
def test_plan_pair_and_mode_are_explicit_before_artifacts(tmp_path, modules, options):
    package, _ = modules
    root, output, _ = _project(tmp_path)
    with pytest.raises(ValueError):
        package.build(root, output, **options)
    assert not list(output.parent.iterdir())


def test_old_default_and_old_sequential_without_plan_keep_absent_exact_fields(tmp_path, modules):
    package, _ = modules
    root, output, _ = _project(tmp_path)
    database(root)
    receipt = package.build(root, output, sequential_sqlite_backups=True)
    assert "sqlite_compression_plan_sha256" not in receipt and "sqlite_exact_compression_policy" not in _manifest(package, output)
