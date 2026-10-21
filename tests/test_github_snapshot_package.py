"""Private snapshot packaging checks using isolated, synthetic fixture roots.

No production archive, account file, model or remote repository is touched.
Credential-shaped strings are assembled only inside temporary test fixtures.
"""
from __future__ import annotations

import hashlib
import json
import random
import shutil
import sqlite3
import zipfile
from pathlib import Path

import pytest
from test_handoff_build import load_script


@pytest.fixture
def tools(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "scripts"))
    return load_script("package_github_snapshot"), load_script("restore_runtime_snapshot")


def _write(root, relative, content=b"fixture content"):
    target = root / relative
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(content)
    return target


def _project(tmp_path):
    root = tmp_path / "isolated-project"
    root.mkdir()
    (root / "tmp").mkdir()
    content = {
        "README.md": b"# Explicit synthetic fixture",
        "app.py": b"# synthetic entry",
        "pyproject.toml": b'[project]\nname="synthetic-fixture"',
        "requirements.lock": b"# synthetic requirements",
        "financial-workspace.json": b'{"schema":"synthetic-only"}',
        "Start.ps1": b"# synthetic PowerShell launcher",
        "Start-Background.cmd": b"@echo synthetic launcher",
        "Stop-Background.cmd": b"@echo synthetic stop",
        ".streamlit/config.toml": b'[server]\nfileWatcherType="none"',
        "src/viewpoint_archive/research_synthesis.py": b"# complete source module",
        "src/viewpoint_archive/research_table_facts.py": b"# annual table module",
        "src/viewpoint_archive/financial_interpretation.py": b"# financial module",
        "src/viewpoint_archive/comprehensive_interpretation.py": b"# comprehensive module",
        "scripts/workbench_service.py": b"# supervised background service",
        "scripts/start_background.py": b"# complete background entry",
        "scripts/restore_runtime_snapshot.py": b"# synthetic restore source",
        "tests/test_fixture.py": b"# all tests are retained",
        "docs/collaboration.md": b"# source collaboration",
        "data/sample_manifest.json": b'{"fixture":"source catalogue"}',
        "data/pairing_checks.json": b"[]",
        "data/archive/sources/original.pdf": b"%PDF-synthetic-original",
        "data/archive/frozen-result.json": b'{"fixture":"immutable result"}',
        "outputs/reading/report.pdf": b"%PDF-synthetic-result",
        ".audit/durable-check/receipt.json": b'{"synthetic":true}',
        "project-materials/plan.txt": b"synthetic project materials",
    }
    for name, data in content.items():
        _write(root, name, data)
    output = root / "outputs/github-release-20261019/foo.zip"
    output.parent.mkdir(parents=True)
    return root, output, content


def _manifest(package, output):
    with zipfile.ZipFile(output) as archive:
        return json.loads(archive.read(package.MANIFEST))


def test_complete_two_channel_manifest_sha_crc_and_source_entry_coverage(tmp_path, tools):
    package, _ = tools
    root, output, content = _project(tmp_path)
    selected, excluded = package.inventory(root)
    assert {name for name, _, _ in selected} == set(content)
    assert any(row["path"] == "outputs/github-release-20261019/" for row in excluded)
    receipt = package.build(root, output, context=False)
    manifest = _manifest(package, output)
    entries = {record["path"]: record for record in manifest["files"]}
    assert receipt["zip_crc"] == "passed" and receipt["file_set"] == "passed"
    assert receipt["files"] == len(content) == len(entries)
    assert receipt["sha256"] == hashlib.sha256(output.read_bytes()).hexdigest()
    with zipfile.ZipFile(output) as archive:
        assert archive.testzip() is None
        assert set(archive.namelist()) == set(content) | {package.MANIFEST}
        for name, expected in content.items():
            data = archive.read(name)
            assert data == expected
            assert entries[name]["bytes"] == len(data)
            assert entries[name]["sha256"] == hashlib.sha256(data).hexdigest()
    for name in ("src/viewpoint_archive/research_table_facts.py", ".streamlit/config.toml",
                 "scripts/start_background.py", "scripts/workbench_service.py", "Start-Background.cmd",
                 "Stop-Background.cmd", "Start.ps1", "tests/test_fixture.py", "project-materials/plan.txt",
                 "data/sample_manifest.json", "data/pairing_checks.json"):
        assert entries[name]["channel"] == "git"
    for name in ("data/archive/sources/original.pdf", "data/archive/frozen-result.json",
                 "outputs/reading/report.pdf", ".audit/durable-check/receipt.json"):
        assert entries[name]["channel"] == "runtime"
    assert receipt["git_files"] + receipt["runtime_files"] == receipt["files"]
    assert (output.parent / package.MANIFEST).read_bytes() == json.dumps(
        manifest, ensure_ascii=False, indent=2).encode("utf-8")
    assert (output.parent / "SHA256SUMS.txt").read_text(encoding="utf-8").split()[0] == receipt["sha256"]


def test_sqlite_without_runs_table_backed_up_with_all_records_and_blob_values(tmp_path, tools):
    package, _ = tools
    root, output, _ = _project(tmp_path)
    source = root / "data/independent.sqlite3"
    with sqlite3.connect(source) as db:
        db.execute('CREATE TABLE "original records" (id INTEGER PRIMARY KEY, note TEXT, payload BLOB)')
        db.executemany('INSERT INTO "original records" VALUES (?,?,?)',
                       [(2, "中文历史", b"\x00\xff"), (1, None, b"fixture")])
        db.execute("CREATE TABLE settings (key TEXT PRIMARY KEY, value TEXT) WITHOUT ROWID")
        db.execute("INSERT INTO settings VALUES ('mode','synthetic-only')")
        expected = package.database_fingerprint(db)
    original_bytes = source.read_bytes()
    receipt = package.build(root, output)
    manifest = _manifest(package, output)
    assert receipt["sqlite_backups"] == 1
    assert manifest["sqlite_backups"]["data/independent.sqlite3"] == expected
    restored = tmp_path / "backed-up.sqlite3"
    with zipfile.ZipFile(output) as archive:
        restored.write_bytes(archive.read("data/independent.sqlite3"))
    with sqlite3.connect(restored) as db:
        assert db.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        assert package.database_fingerprint(db) == expected
        assert db.execute('SELECT id,note,payload FROM "original records" ORDER BY id').fetchall() == [
            (1, None, b"fixture"), (2, "中文历史", b"\x00\xff")]
    assert source.read_bytes() == original_bytes


@pytest.mark.parametrize("outcome", ("success", "active-job", "copy-validation-failure"))
def test_sqlite_handles_close_and_temporary_backup_cleans_on_every_exit(tmp_path, tools, monkeypatch, outcome):
    package, _ = tools
    root, output, _ = _project(tmp_path)
    source = root / "data/handle-check.sqlite3"
    original_connect = sqlite3.connect
    with original_connect(source) as db:
        db.execute("CREATE TABLE runs (id TEXT, status TEXT)")
        db.execute("INSERT INTO runs VALUES (?,?)", ("fixture", "running" if outcome == "active-job" else "completed"))
    db.close()
    connections = []

    def tracked_connect(*args, **kwargs):
        connection = original_connect(*args, **kwargs)
        connections.append(connection)
        return connection

    monkeypatch.setattr(package.sqlite3, "connect", tracked_connect)
    if outcome == "copy-validation-failure":
        fingerprint = package.database_fingerprint
        calls = 0

        def fail_copied_fingerprint(connection):
            nonlocal calls
            calls += 1
            if calls == 2:
                raise ValueError("forced copied database verification failure")
            return fingerprint(connection)

        monkeypatch.setattr(package, "database_fingerprint", fail_copied_fingerprint)
    if outcome == "success":
        assert package.build(root, output)["sqlite_backups"] == 1
        assert len(connections) == 3  # Original, temporary copy and the final source recheck.
    else:
        message = "active analysis/import" if outcome == "active-job" else "forced copied database"
        with pytest.raises(ValueError, match=message):
            package.build(root, output)
        assert not output.exists()
        assert len(connections) == (1 if outcome == "active-job" else 2)
    for connection in connections:
        with pytest.raises(sqlite3.ProgrammingError, match="closed"):
            connection.execute("SELECT 1")
    assert list((root / "tmp").iterdir()) == []


@pytest.mark.parametrize("table,status", [("runs", "queued"), ("runs", "running"),
    ("material_jobs", "queued"), ("material_jobs", "running"), ("import_jobs", "parsing"),
    ("uploads", "saving"), ("material_tasks", "uploading"),
    ("online_analysis_jobs", "queued"), ("online_analysis_jobs", "running")])
def test_active_analysis_or_import_jobs_block_complete_publication(tmp_path, tools, table, status):
    package, _ = tools
    root, output, _ = _project(tmp_path)
    source = root / "data/active.sqlite3"
    with sqlite3.connect(source) as db:
        db.execute(f'CREATE TABLE "{table}" (id TEXT, status TEXT)')
        db.execute(f'INSERT INTO "{table}" VALUES (?,?)', ("synthetic-active-job", status))
    with pytest.raises(ValueError, match="active analysis/import"):
        package.build(root, output)
    assert not output.exists()
    with sqlite3.connect(source) as db:
        assert db.execute(f'SELECT status FROM "{table}"').fetchone()[0] == status


@pytest.mark.parametrize("kind", ("provider", "private-key", "jwt", "nested-docx"))
@pytest.mark.parametrize("volume_bytes", (None, 64 * 1024))
def test_credential_shapes_block_without_printing_or_recording_values(tmp_path, tools, capsys, kind, volume_bytes):
    package, _ = tools
    root, output, _ = _project(tmp_path)
    if kind in {"provider", "nested-docx"}:
        secret = "sk-" + "A" * 30
    elif kind == "private-key":
        secret = "-----BEGIN " + "PRIVATE KEY-----"
    else:
        secret = "eyJ" + "A" * 24 + "." + "B" * 20 + "." + "C" * 20
    if kind == "nested-docx":
        source = root / "data/nested.docx"
        with zipfile.ZipFile(source, "w") as archive:
            archive.writestr("word/document.xml", "synthetic sensitive value: " + secret)
    else:
        # Split a matching token across the 1 MiB streaming chunk boundary.
        prefix = b"x" * (1024*1024-4) if kind == "provider" else b"synthetic fixture: "
        _write(root, "data/sensitive-fixture.txt", prefix + secret.encode())
    with pytest.raises(ValueError, match="Credential-like") as error:
        package.build(root, output, volume_bytes=volume_bytes)
    blocker = (output.parent / "credential-review-blocker.json").read_text(encoding="utf-8")
    capture = capsys.readouterr()
    assert secret not in blocker and secret not in str(error.value)
    assert secret not in capture.out and secret not in capture.err
    assert json.loads(blocker)["rules"]
    assert not output.exists() and not (output.parent / "build-receipt.json").exists()


def test_environment_account_cache_service_and_prior_packages_excluded_with_reasons(tmp_path, tools):
    package, _ = tools
    root, output, _ = _project(tmp_path)
    excluded_paths = [".venv/fixture.py", "tmp/scratch.txt", "tests/pytest-fixture/work.txt",
        ".audit/service/supervisor.json", ".audit/ui-fixture/cache.json", ".git/config", ".codex/auth.json",
        ".env", ".env.local", "data/auth.json", "data/secrets.toml", "data/service.pid", "service.lock",
        "data/unused.sqlite3-wal", "tmp-local-settings.json", "outputs/观点变迁档案_完整开发交接_previous.zip"]
    for path in excluded_paths:
        _write(root, path, b"synthetic excluded fixture")
    _write(root, ".env.example", b"EXAMPLE_OPTION=replace-locally")
    selected, excluded = package.inventory(root)
    selected_names = {name for name, _, _ in selected}
    assert ".env.example" in selected_names
    assert not set(excluded_paths) & selected_names
    for path in excluded_paths:
        assert any(path == row["path"] or path.startswith(row["path"]) for row in excluded), path
    assert all(row["reason"] for row in excluded)
    package.build(root, output)
    manifest = _manifest(package, output)
    assert manifest["excluded"] == excluded


@pytest.mark.parametrize("relative,excluded", [
    ("outputs/github-release-20261019", True),
    ("outputs/github-release-20261020", True),
    ("outputs/github-slim-20261020", True),
    ("outputs/github-slim-20240229", True),
    ("outputs/github-slim-20260229", False),
    ("outputs/github-release-20261301", False),
    ("outputs/github-release-20261000", False),
    ("outputs/github-slim-2026102", False),
    ("outputs/github-slim-202610200", False),
    ("outputs/github-release-20261020-notes", False),
    ("outputs/github-release-analysis", False),
    ("outputs/github-slim-2026-10-20", False),
    ("github-release-20261020", False),
    ("data/github-release-20261020", False),
    ("outputs/research/github-slim-20261020", False),
    ("project-context/outputs/github-slim-20261020", False),
])
def test_generated_snapshot_directory_rule_is_date_validated_and_exactly_two_levels(tools, relative, excluded):
    package, _ = tools
    assert bool(package.directory_exclusion(Path(relative))) is excluded


def test_repeated_release_and_slim_snapshots_do_not_nest_but_business_materials_are_preserved(tmp_path, tools):
    package, _ = tools
    root, _, content = _project(tmp_path)
    prior = ["outputs/github-release-20261018/prior.zip", "outputs/github-slim-20261020/slim.zip"]
    business = ["outputs/research/github-slim-20261020/review.txt",
                "outputs/github-release-20261020-notes/review.txt",
                "outputs/github-slim-20261320/review.txt"]
    for relative in prior + business:
        _write(root, relative)
    output = root / "outputs/github-slim-20261021/current.zip"
    output.parent.mkdir(parents=True)
    receipt = package.build(root, output)
    manifest = _manifest(package, output)
    assert {entry["path"] for entry in manifest["files"]} == set(content) | set(business)
    for relative in prior + ["outputs/github-release-20261019/foo.zip", str(output.relative_to(root)).replace("\\", "/")]:
        assert any(relative.startswith(row["path"]) and row["reason"] for row in manifest["excluded"])
    assert receipt["zip_crc"] == "passed" and receipt["file_set"] == "passed"


def test_service_and_pytest_fixture_databases_excluded_but_durable_history_preserved(tmp_path, tools):
    package, _ = tools
    root, output, content = _project(tmp_path)
    fixtures = [
        ".audit/service-final-temp-20261018/test_active_runs_reads_persist0/project with spaces/relative archive/archive.sqlite3",
        ".audit/service-regression-temp-20261018/test_active_analysis0/archive.sqlite3",
        ".audit/service-test-temp-final-20261018/test_active_analysis0/archive.sqlite3",
        ".audit/financial-padding-pytest-20261018-a/test_large_file0/fixture.pdf",
        ".audit/another-regression/test_active_analysis0/archive.sqlite3",
    ]
    # Invalid SQLite bytes ensure a missed exclusion fails instead of looking like a valid snapshot.
    for relative in fixtures:
        _write(root, relative, b"rebuildable synthetic fixture, not a real SQLite archive")
    durable = [
        ".audit/service-repair-20261018/acceptance.json",
        ".audit/service-final-20261018/receipt.json",
        ".audit/five-mode-comparisons-20261018/workspace-79864e4f/archive/result.json",
        ".audit/three-mode-trial-20261018/workspace-f1108b63/archive/result.json",
        ".audit/another-regression/durable-receipt.json",
        "data/test_active_analysis0/original.json",
    ]
    for relative in durable:
        _write(root, relative)
    selected, excluded = package.inventory(root)
    assert {relative for relative, _, _ in selected} == set(content) | set(durable)
    for relative in fixtures:
        assert any(relative.startswith(row["path"]) and row["reason"] for row in excluded)
    package.build(root, output)
    assert {entry["path"] for entry in _manifest(package, output)["files"]} == set(content) | set(durable)


def test_built_snapshot_verifies_and_restores_runtime_without_touching_git_sources(tmp_path, tools):
    package, restore = tools
    root, output, content = _project(tmp_path)
    package.build(root, output)
    target = tmp_path / "new-clone"
    target.mkdir()
    local_code = _write(target, "app.py", b"local clone source version")
    before = local_code.stat().st_mtime_ns
    verification = restore.restore_snapshot(output, target, verify_only=True)
    assert verification["verify_only"] and verification["runtime_restored"] == 0
    assert set(p.relative_to(target).as_posix() for p in target.rglob("*") if p.is_file()) == {"app.py"}
    receipt = restore.restore_snapshot(output, target)
    runtime = [row for row in _manifest(package, output)["files"] if row["channel"] == "runtime"]
    assert receipt["runtime_restored"] == len(runtime) == verification["runtime_to_restore"]
    for entry in runtime:
        assert (target / entry["path"]).read_bytes() == content[entry["path"]]
    assert local_code.read_bytes() == b"local clone source version" and local_code.stat().st_mtime_ns == before
    assert not (target / "src").exists() and not (target / ".streamlit").exists()
    repeated = restore.restore_snapshot(output, target)
    assert repeated["runtime_restored"] == 0 and repeated["runtime_reused"] == len(runtime)
    (target / runtime[0]["path"]).write_bytes(b"independent newer local result")
    with pytest.raises(restore.SnapshotRestoreError, match="拒绝覆盖"):
        restore.restore_snapshot(output, target)


def test_existing_output_is_never_replaced(tmp_path, tools):
    package, _ = tools
    root, output, _ = _project(tmp_path)
    package.build(root, output)
    before = output.read_bytes()
    with pytest.raises(ValueError, match="overwrite"):
        package.build(root, output)
    assert output.read_bytes() == before


def test_long_historical_evidence_path_is_archived_with_database_integrity(tmp_path, tools):
    package, _ = tools
    root, output, _ = _project(tmp_path)
    relative = ".audit/durable-history/" + "nested-" * 12 + "/" + "preparation-" * 14 + ".json"
    source = _write(package._windows_long_path(root), relative, b'{"historical":"immutable"}')
    assert len(str(source)) > 260
    database = root / "data/history.sqlite3"
    with sqlite3.connect(database) as connection:
        connection.execute("CREATE TABLE history (id INTEGER, value TEXT)")
        connection.execute("INSERT INTO history VALUES (1,'original')")
    receipt = package.build(root, output)
    with zipfile.ZipFile(output) as archive:
        assert archive.read(relative) == b'{"historical":"immutable"}'
        assert relative in {entry["path"] for entry in json.loads(archive.read(package.MANIFEST))["files"]}
    assert receipt["sqlite_backups"] == 1 and receipt["file_set"] == "passed"


def test_total_snapshot_can_exceed_asset_limit_only_with_verified_volumes_and_restore(tmp_path, tools, monkeypatch):
    """Exercise the old failure with real bytes and CRCs, not a mocked ZIP size.

    A smaller upload limit keeps this test fast while crossing the same boundary
    as a production ZIP above 2 GiB. Every actual upload artifact stays below it.
    """
    package, restore = tools
    assembler = load_script("assemble_snapshot")
    root, output, _ = _project(tmp_path)
    payload = random.Random(5172).randbytes(192 * 1024)
    _write(root, "data/large-original.bin", payload)
    monkeypatch.setattr(package, "RELEASE_ASSET_LIMIT", 64 * 1024)
    with pytest.raises(ValueError, match="volume-size-mib"):
        package.build(root, output)
    assert not output.exists() and not (output.parent / "build-receipt.json").exists()
    volume_output = output.parent / "complete-volumes.zip"
    receipt = package.build(root, volume_output, volume_bytes=4096)
    assert receipt["bytes"] > package.RELEASE_ASSET_LIMIT
    assert receipt["publication_mode"] == "volumes" and receipt["volume_count"] > 1
    volumes = json.loads((output.parent / package.VOLUME_MANIFEST).read_text(encoding="utf-8"))
    assert sum(p["bytes"] for p in volumes["parts"]) == receipt["bytes"]
    assert volumes["output_sha256"] == receipt["sha256"]
    download = tmp_path / "fresh-download"
    download.mkdir()
    for row in volumes["parts"]:
        source = output.parent / row["name"]
        assert 0 < source.stat().st_size == row["bytes"] < package.RELEASE_ASSET_LIMIT
        assert hashlib.sha256(source.read_bytes()).hexdigest() == row["sha256"]
        shutil.copyfile(source, download / row["name"])
    for name in (package.VOLUME_MANIFEST, package.ASSEMBLY_SCRIPT):
        assert (output.parent / name).stat().st_size < package.RELEASE_ASSET_LIMIT
        shutil.copyfile(output.parent / name, download / name)
    assembled = assembler.assemble_snapshot(download)
    assert assembled["sha256"] == receipt["sha256"] and assembled["zip_crc"] == "passed"
    target = tmp_path / "second-device"
    target.mkdir()
    restored = restore.restore_snapshot(Path(assembled["zip"]), target)
    assert restored["runtime_restored"] > 0
    assert (target / "data/large-original.bin").read_bytes() == payload
    assert not (target / "app.py").exists()
    assert assembler.assemble_snapshot(download)["reused"]
    assert package.prepare_snapshot_volumes(volume_output, receipt["sha256"], volume_bytes=4096) == volumes


@pytest.mark.parametrize("volume_bytes", (0, -1, True, 1.5, 2 * 1024**3, 3 * 1024**3))
def test_invalid_or_oversized_volume_configuration_rejected_before_packaging(tmp_path, tools, volume_bytes):
    package, _ = tools
    root, output, _ = _project(tmp_path)
    with pytest.raises(ValueError, match="Each volume"):
        package.build(root, output, volume_bytes=volume_bytes)
    assert not output.exists() and not output.with_suffix(".zip.partial").exists()
    assert not (output.parent / package.VOLUME_MANIFEST).exists()


def test_corrupt_volume_is_never_replaced_or_reconstructed_as_a_valid_snapshot(tmp_path, tools):
    package, _ = tools
    assembler = load_script("assemble_snapshot")
    root, output, _ = _project(tmp_path)
    receipt = package.build(root, output, volume_bytes=1024)
    manifest = json.loads((output.parent / package.VOLUME_MANIFEST).read_text(encoding="utf-8"))
    first = output.parent / manifest["parts"][0]["name"]
    original = first.read_bytes()
    corrupt = bytes([original[0] ^ 1]) + original[1:]
    first.write_bytes(corrupt)
    with pytest.raises(ValueError, match="different snapshot volume"):
        package.prepare_snapshot_volumes(output, receipt["sha256"], volume_bytes=1024)
    assert first.read_bytes() == corrupt
    # Reconstruct from only the downloaded assets, with no original ZIP fallback.
    download = tmp_path / "corrupt-download"
    download.mkdir()
    for row in manifest["parts"]:
        shutil.copyfile(output.parent / row["name"], download / row["name"])
    shutil.copyfile(output.parent / package.VOLUME_MANIFEST, download / package.VOLUME_MANIFEST)
    with pytest.raises(ValueError, match="SHA256"):
        assembler.assemble_snapshot(download)
    assert not (download / output.name).exists()
    assert not (download / output.name).with_suffix(".zip.partial").exists()
    assert first.read_bytes() == corrupt and (download / first.name).read_bytes() == corrupt


def test_volume_mode_still_blocks_an_active_database_and_never_creates_parts(tmp_path, tools):
    package, _ = tools
    root, output, _ = _project(tmp_path)
    with sqlite3.connect(root / "data/active.sqlite3") as connection:
        connection.execute("CREATE TABLE online_analysis_jobs (id TEXT, status TEXT)")
        connection.execute("INSERT INTO online_analysis_jobs VALUES ('fixture','running')")
    with pytest.raises(ValueError, match="active analysis/import"):
        package.build(root, output, volume_bytes=1024)
    assert not output.exists() and not list(output.parent.glob("*.part*"))


@pytest.mark.parametrize("failure", ("missing", "sequence", "whole-sha", "existing-zip"))
def test_volume_reconstruction_rejects_incomplete_manifest_and_preserves_existing_files(tmp_path, tools, failure):
    package, _ = tools
    assembler = load_script("assemble_snapshot")
    root, output, _ = _project(tmp_path)
    package.build(root, output, volume_bytes=1024)
    manifest_path = output.parent / package.VOLUME_MANIFEST
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    download = tmp_path / "incomplete-download"
    download.mkdir()
    for index, row in enumerate(manifest["parts"]):
        if failure != "missing" or index:
            shutil.copyfile(output.parent / row["name"], download / row["name"])
    if failure == "sequence":
        manifest["parts"][0]["name"] = "../outside.zip.part01"
    elif failure == "whole-sha":
        manifest["output_sha256"] = "0" * 64
    target = download / output.name
    if failure == "existing-zip":
        target.write_bytes(b"independent file on the second device")
    (download / package.VOLUME_MANIFEST).write_text(json.dumps(manifest), encoding="utf-8")
    before = {p.name: p.read_bytes() for p in download.iterdir()}
    with pytest.raises((ValueError, FileNotFoundError)):
        assembler.assemble_snapshot(download)
    assert {p.name: p.read_bytes() for p in download.iterdir()} == before
    assert not target.with_suffix(".zip.partial").exists()


def test_volume_reconstruction_does_not_replace_zip_created_during_verification(tmp_path, tools, monkeypatch):
    package, _ = tools
    assembler = load_script("assemble_snapshot")
    root, output, _ = _project(tmp_path)
    package.build(root, output, volume_bytes=1024)
    manifest = json.loads((output.parent / package.VOLUME_MANIFEST).read_text(encoding="utf-8"))
    download = tmp_path / "concurrent-download"
    download.mkdir()
    for row in manifest["parts"]:
        shutil.copyfile(output.parent / row["name"], download / row["name"])
    shutil.copyfile(output.parent / package.VOLUME_MANIFEST, download / package.VOLUME_MANIFEST)
    publish = assembler._publish_new_file

    def publish_with_concurrent_file(source, target):
        target.write_bytes(b"another device operation completed during verification")
        publish(source, target)

    monkeypatch.setattr(assembler, "_publish_new_file", publish_with_concurrent_file)
    with pytest.raises(FileExistsError):
        assembler.assemble_snapshot(download)
    assert (download / output.name).read_bytes() == b"another device operation completed during verification"
    assert not (download / output.name).with_suffix(".zip.partial").exists()
