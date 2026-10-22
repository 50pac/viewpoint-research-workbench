"""Opt-in low-peak packaging over isolated synthetic sources only."""
from __future__ import annotations

import hashlib
import json
import sqlite3
import subprocess
import sys
import zipfile
import zlib
from contextlib import closing
from pathlib import Path

import pytest
from test_github_snapshot_package import _manifest, _project, _write
from test_handoff_build import load_script


@pytest.fixture
def package(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "scripts"))
    return load_script("package_github_snapshot")


def database(root, name="data/archive/history.sqlite3", size=100, *, active=False):
    source = root / name
    source.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(source)) as connection:
        connection.execute("CREATE TABLE records (id INTEGER PRIMARY KEY, text TEXT, payload BLOB)")
        connection.execute("INSERT INTO records VALUES(1,?,?)", ("独立合成资料", bytes(range(256)) * size))
        if active:
            connection.execute("CREATE TABLE runs(id TEXT,status TEXT)")
            connection.execute("INSERT INTO runs VALUES('fixture','running')")
        connection.commit()
    return source


def build(package, root, output, **kwargs):
    return package.build(root, output, sequential_sqlite_backups=True, **kwargs)


def test_sqlite_descending_size_then_path_one_live_backup_and_complete_restore(tmp_path, package, monkeypatch):
    root, output, contents = _project(tmp_path)
    sources = [database(root, name="data/archive/甲.sqlite3", size=2000),
               database(root, name="data/archive/tie-b.db", size=2),
               database(root, name="data/archive/tie-a.db", size=2)]
    original = {source:source.read_bytes() for source in sources}
    backup, verify, release = package.backup_database, package._verify_zip_member, package._release_owned_backup
    logical = package.database_fingerprint
    live, order, immediate = [], [], []

    def backed_up(source, target, **kwargs):
        assert not list(target.parent.iterdir())
        order.append(source.relative_to(package._windows_long_path(root)).as_posix())
        result = backup(source, target, **kwargs)
        live.append(len(list(target.parent.iterdir())))
        return result

    def checked(archive, entry):
        result = verify(archive, entry)
        if archive.mode == "x":
            immediate.append(entry["path"])
        return result

    def released(path, owned, expected):
        assert len(immediate) == len(order)
        release(path, owned, expected)
        assert not list(owned.iterdir())

    def memory_only(connection):
        assert connection.execute("PRAGMA temp_store").fetchone()[0] == 2
        assert connection.execute("PRAGMA threads").fetchone()[0] == 0
        assert 0 < connection.execute("PRAGMA hard_heap_limit").fetchone()[0] <= 512*1024**2
        return logical(connection)

    monkeypatch.setattr(package, "backup_database", backed_up)
    monkeypatch.setattr(package, "_verify_zip_member", checked)
    monkeypatch.setattr(package, "_release_owned_backup", released)
    monkeypatch.setattr(package, "database_fingerprint", memory_only)
    receipt = build(package, root, output)
    manifest = _manifest(package, output)
    expected_order = sorted((s.relative_to(root).as_posix() for s in sources),
                            key=lambda name:(-len(original[root / name]), name))
    assert order == immediate == receipt["sqlite_backup_order"] == expected_order
    assert live == [1,1,1] and receipt["live_backup_max"] == 1
    assert receipt["immediate_member_verification"] is True
    assert receipt["sqlite_backup_mode"] == package.SEQUENTIAL_SQLITE_MODE
    assert receipt["sqlite_fingerprint_temp"] == {"storage":"memory", "heap_limit_bytes":512*1024**2}
    assert list((root / "tmp").iterdir()) == []
    with zipfile.ZipFile(output) as archive:
        assert archive.namelist()[:3] == expected_order
        assert len(archive.namelist()) == len(contents) + 4
        assert archive.testzip() is None
    for source in sources:
        assert source.read_bytes() == original[source]
    assert (output.parent / package.MANIFEST).read_bytes() == json.dumps(manifest,ensure_ascii=False,indent=2).encode()
    restore = load_script("restore_runtime_snapshot")
    target = tmp_path / "restored"
    target.mkdir()
    restore.restore_snapshot(output, target)
    for source in sources:
        copied = target / source.relative_to(root)
        with closing(sqlite3.connect(copied)) as connection:
            assert logical(connection) == manifest["sqlite_backups"][source.relative_to(root).as_posix()]


def test_committed_wal_records_preserved_without_source_checkpoint(tmp_path, package):
    root, output, _ = _project(tmp_path)
    source = root / "data/archive/live-wal.sqlite3"
    with closing(sqlite3.connect(source)) as writer:
        writer.execute("PRAGMA journal_mode=WAL")
        writer.execute("CREATE TABLE records(value TEXT,payload BLOB)")
        writer.execute("INSERT INTO records VALUES('committed WAL',?)", (b"\x00\xff",))
        writer.commit()
        before = package._database_source_bytes(source)
        assert before["wal"]["bytes"] > 0
        build(package, root, output)
        assert package._database_source_bytes(source) == before
        copied = tmp_path / "restored-wal.sqlite3"
        with zipfile.ZipFile(output) as archive:
            copied.write_bytes(archive.read("data/archive/live-wal.sqlite3"))
        with closing(sqlite3.connect(copied)) as connection:
            assert connection.execute("SELECT * FROM records").fetchall() == [("committed WAL",b"\x00\xff")]


def test_closed_wal_absent_empty_equivalence_keeps_original_bytes(tmp_path, package):
    root, output, _ = _project(tmp_path)
    source = database(root)
    with closing(sqlite3.connect(source)) as connection:
        connection.execute("PRAGMA journal_mode=WAL")
    before = package._database_source_bytes(source)
    build(package, root, output)
    assert package._same_database_source_bytes(before, package._database_source_bytes(source))


def test_non_sql_initial_fingerprint_precedes_long_sql_stage(tmp_path, package, monkeypatch):
    root, output, _ = _project(tmp_path)
    database(root)
    original = package.backup_database

    def changed(source, target, **kwargs):
        result = original(source,target,**kwargs)
        (root / "app.py").write_bytes(b"changed during SQL backup")
        return result

    monkeypatch.setattr(package,"backup_database",changed)
    with pytest.raises(ValueError,match="initial full-inventory"):
        build(package,root,output)
    assert not output.exists() and not (output.parent / "build-receipt.json").exists()


def test_active_jobs_and_sql_secret_scan_are_not_bypassed(tmp_path, package):
    root, output, _ = _project(tmp_path)
    source = database(root,active=True)
    before = source.read_bytes()
    with pytest.raises(ValueError,match="active analysis/import"):
        build(package,root,output)
    assert source.read_bytes() == before and not output.exists()


@pytest.mark.parametrize("nested", [False,True])
def test_credentials_block_without_recording_the_value(tmp_path, package, nested, capsys):
    root, output, _ = _project(tmp_path)
    secret = "sk-" + "Q"*35
    source = database(root)
    if nested:
        with zipfile.ZipFile(root / "data/fixture.docx","w") as archive:
            archive.writestr("word/document.xml",secret)
    else:
        with closing(sqlite3.connect(source)) as connection:
            connection.execute("INSERT INTO records VALUES(2,?,?)",(secret,b"synthetic"))
            connection.commit()
    before = source.read_bytes()
    with pytest.raises(ValueError,match="Credential-like") as error:
        build(package,root,output)
    blocker = (output.parent / "credential-review-blocker.json").read_text(encoding="utf8")
    assert secret not in str(error.value)+blocker+capsys.readouterr().out
    assert source.read_bytes() == before and not output.exists()


def test_bad_just_written_sql_member_does_not_release_backup_or_publish(tmp_path, package, monkeypatch):
    root, output, _ = _project(tmp_path)
    source = database(root)
    original = source.read_bytes()
    write = package._write_sequential_member

    def corrupt(archive, filename, arcname, expected):
        if arcname.endswith(".sqlite3"):
            return archive.writestr(arcname,b"wrong bytes with valid CRC")
        return write(archive,filename,arcname,expected)

    monkeypatch.setattr(package,"_write_sequential_member",corrupt)
    with pytest.raises(ValueError,match="member size or SHA256"):
        build(package,root,output)
    assert source.read_bytes() == original and not output.exists()
    assert len(list((root / "tmp").glob("github-sequential-*/database-*.sqlite3"))) == 1
    assert not (output.parent / "build-receipt.json").exists()


def test_later_corruption_is_caught_by_final_fresh_reader_after_backup_release(tmp_path, package, monkeypatch):
    root, output, _ = _project(tmp_path)
    database(root)
    write = package._write_sequential_member
    damaged = False

    def corrupt_old_member(archive,filename,arcname,expected):
        nonlocal damaged
        result = write(archive,filename,arcname,expected)
        if arcname == "app.py":
            assert not list((root / "tmp").glob("github-sequential-*/database-*.sqlite3"))
            info = archive.getinfo("data/archive/history.sqlite3")
            position = archive.fp.tell()
            archive.fp.seek(info.header_offset + 26)
            import struct
            filename_size, extra_size = struct.unpack("<HH",archive.fp.read(4))
            offset = info.header_offset + 30 + filename_size + extra_size
            archive.fp.seek(offset + max(0,info.compress_size//2))
            old = archive.fp.read(1)
            archive.fp.seek(-1,1)
            archive.fp.write(bytes([old[0]^0xFF]))
            archive.fp.seek(position)
            damaged = True
        return result

    monkeypatch.setattr(package,"_write_sequential_member",corrupt_old_member)
    with pytest.raises((ValueError,zipfile.BadZipFile,zlib.error)):
        build(package,root,output)
    assert damaged and not output.exists()
    assert not (output.parent / "build-receipt.json").exists()


def test_unlink_failure_stops_before_next_database(tmp_path, package, monkeypatch):
    root, output, _ = _project(tmp_path)
    database(root,size=1000)
    database(root,name="data/archive/next.sqlite3",size=1)
    original = Path.unlink

    def denied(path,*args,**kwargs):
        if path.name == "database-0.sqlite3":
            raise PermissionError("synthetic held backup")
        return original(path,*args,**kwargs)

    monkeypatch.setattr(Path,"unlink",denied)
    with pytest.raises(PermissionError,match="synthetic held backup"):
        build(package,root,output)
    assert len(list((root / "tmp").glob("github-sequential-*/database-*.sqlite3"))) == 1
    assert not output.exists()


@pytest.mark.parametrize("stage", ["backup","scan","write","immediate","manifest","final"])
def test_failures_never_publish_success_or_modify_original(tmp_path, package, monkeypatch, stage):
    root, output, _ = _project(tmp_path)
    source = database(root)
    before = source.read_bytes()
    def fail(*args,**kwargs):
        raise ValueError("synthetic failure at " + stage)
    if stage in {"backup","scan"}:
        monkeypatch.setattr(package,"backup_database" if stage == "backup" else "secret_findings",fail)
    elif stage == "write":
        monkeypatch.setattr(package,"_write_sequential_member",fail)
    elif stage == "manifest":
        monkeypatch.setattr(package.zipfile.ZipFile,"writestr",fail)
    else:
        verify = package._verify_zip_member
        def checked(archive,entry):
            if (stage == "immediate" and archive.mode == "x") or (stage == "final" and archive.mode == "r"):
                fail()
            return verify(archive,entry)
        monkeypatch.setattr(package,"_verify_zip_member",checked)
    with pytest.raises(ValueError,match="synthetic failure"):
        build(package,root,output)
    assert source.read_bytes() == before
    assert not output.exists() and not (output.parent / "build-receipt.json").exists()


@pytest.mark.parametrize("change", ["database","new-file"])
def test_late_source_or_inventory_change_is_rejected(tmp_path, package, monkeypatch, change):
    root, output, _ = _project(tmp_path)
    source = database(root)
    release = package._release_owned_backup
    def changed(*args):
        release(*args)
        if change == "database":
            with closing(sqlite3.connect(source)) as connection:
                connection.execute("INSERT INTO records VALUES(2,'new commit',NULL)")
                connection.commit()
        else:
            _write(root,"data/new-evidence.txt",b"added while packaging")
    monkeypatch.setattr(package,"_release_owned_backup",changed)
    with pytest.raises(ValueError,match="changed during"):
        build(package,root,output)
    assert source.exists() and not output.exists()


@pytest.mark.parametrize("ancestor", ["root","tmp","output"])
def test_linked_ancestor_is_rejected_before_resolve_or_backup(tmp_path, package, monkeypatch, ancestor):
    root, output, _ = _project(tmp_path)
    denied = {"root":root,"tmp":root / "tmp","output":output.parent}[ancestor]
    original = Path.is_junction
    monkeypatch.setattr(Path,"is_junction",lambda path:path == denied or original(path))
    with pytest.raises(ValueError,match="links or junctions"):
        build(package,root,output)
    assert not output.exists()


def test_outside_owned_backup_cannot_be_released(tmp_path, package):
    owned = tmp_path / "owned"
    owned.mkdir()
    outside = _write(tmp_path,"source.sqlite3",b"original")
    with pytest.raises(ValueError,match="exclusively owned"):
        package._release_owned_backup(outside,owned,package._file_byte_fingerprint(outside))
    assert outside.read_bytes() == b"original"


def test_manifest_only_ranges_and_zip64_keep_exact_files_without_second_copy(tmp_path, package, monkeypatch):
    root, output, _ = _project(tmp_path)
    database(root)
    monkeypatch.setattr(package.zipfile,"ZIP64_LIMIT",1000)
    receipt = build(package,root,output,volume_bytes=4096,volume_manifest_only=True)
    assert receipt["volume_storage"] == "zip_ranges" and not list(output.parent.glob("*.part*"))
    volumes = json.loads((output.parent / package.VOLUME_MANIFEST).read_text(encoding="utf8"))
    assert sum(x["bytes"] for x in volumes["parts"]) == receipt["bytes"]
    assert volumes["output_sha256"] == hashlib.sha256(output.read_bytes()).hexdigest()


@pytest.mark.parametrize("options", [dict(fingerprint_memory_bytes=1),dict(manifest_limit_bytes=33*1024**2),
    dict(volume_bytes=4096),dict(volume_manifest_only=True)])
def test_incompatible_low_peak_options_fail_before_artifact_creation(tmp_path, package, options):
    root, output, _ = _project(tmp_path)
    with pytest.raises(ValueError):
        build(package,root,output,**options)
    assert not output.exists() and not list(output.parent.iterdir())


def test_old_publication_metadata_is_not_overwritten(tmp_path, package):
    root, output, _ = _project(tmp_path)
    old = output.parent / package.MANIFEST
    old.write_bytes(b"old publication manifest")
    with pytest.raises(ValueError,match="unused publication metadata"):
        build(package,root,output)
    assert old.read_bytes() == b"old publication manifest" and not output.exists()


def test_source_change_during_volume_range_read_is_caught_before_publish(tmp_path, package, monkeypatch):
    root, output, _ = _project(tmp_path)
    database(root)
    original = package._sequential_volume_plan
    def changed(*args,**kwargs):
        result = original(*args,**kwargs)
        (root / "app.py").write_bytes(b"changed during long ZIP range read")
        return result
    monkeypatch.setattr(package,"_sequential_volume_plan",changed)
    with pytest.raises(ValueError,match="Source content changed"):
        build(package,root,output,volume_bytes=4096,volume_manifest_only=True)
    assert not output.exists() and not (output.parent / "build-receipt.json").exists()


def test_manifest_cap_remains_required_after_sql_backups_are_released(tmp_path, package):
    root, output, _ = _project(tmp_path)
    database(root)
    with pytest.raises(ValueError,match="manifest exceeds"):
        build(package,root,output,manifest_limit_bytes=20)
    assert not output.exists() and not (output.parent / package.MANIFEST).exists()


def test_tiny_process_heap_aborts_without_disk_sort_or_publication(tmp_path, package):
    root, output, _ = _project(tmp_path)
    source = database(root,size=1000)
    before = source.read_bytes()
    code = r'''
import sqlite3,sys
from pathlib import Path
sys.path.insert(0,sys.argv[1])
import package_github_snapshot as package
connection=sqlite3.connect(':memory:')
try:
    connection.execute('PRAGMA hard_heap_limit=1024').fetchone()
except (MemoryError,sqlite3.Error):
    pass
connection.close()
root,output=map(Path,sys.argv[2:4])
try:
    package.build(root,output,sequential_sqlite_backups=True)
except (MemoryError,sqlite3.Error,ValueError):
    assert not output.exists()
    assert not list((root/'tmp').rglob('etilqs*'))
else:
    raise AssertionError('Tiny process heap unexpectedly passed')
'''
    result = subprocess.run([sys.executable,"-X","utf8","-c",code,str(Path(package.__file__).parent),
        str(root),str(output)],capture_output=True,text=True,timeout=30)
    assert result.returncode == 0, result.stderr
    assert source.read_bytes() == before and not output.exists()


@pytest.mark.parametrize("stage", ["receipt-write","receipt-publish"])
def test_receipt_io_failure_keeps_only_owned_partial_artifacts(tmp_path, package, monkeypatch, stage):
    root, output, _ = _project(tmp_path)
    source = database(root)
    before = source.read_bytes()
    if stage == "receipt-write":
        original = Path.open
        def failed(path,*args,**kwargs):
            if path.name == "build-receipt.json.partial" and args and args[0] == "xb":
                raise OSError("synthetic receipt write failure")
            return original(path,*args,**kwargs)
        monkeypatch.setattr(Path,"open",failed)
    else:
        original = package._publish_new_file
        def failed(source,target):
            if target.name == "build-receipt.json":
                raise OSError("synthetic receipt publish failure")
            return original(source,target)
        monkeypatch.setattr(package,"_publish_new_file",failed)
    with pytest.raises(OSError,match="synthetic receipt"):
        build(package,root,output)
    assert not output.exists() and not (output.parent / "build-receipt.json").exists()
    assert output.with_suffix(".zip.partial").exists()
    assert source.read_bytes() == before
