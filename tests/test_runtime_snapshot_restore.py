import hashlib
import importlib.util
import json
import os
import stat
import struct
import subprocess
import zipfile
from pathlib import Path

import pytest

MODULE_PATH = Path(__file__).resolve().parents[1] / "scripts" / "restore_runtime_snapshot.py"
_spec = importlib.util.spec_from_file_location("runtime_restore_test_module", MODULE_PATH)
restore = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(restore)


def write_snapshot(tmp_path, files=None, *, extra=None, omit=(), alter=None, record_changes=None, directories=()):
    files = files or {"data/archive/history.json": (b'{"result":1}', "runtime")}
    records = [{"path": path, "bytes": len(value), "sha256": hashlib.sha256(value).hexdigest(), "channel": channel}
               for path, (value, channel) in files.items()]
    manifest = {"schema_version": restore.SCHEMA_VERSION, "files": records, "excluded": [".venv", "tmp"]}
    if record_changes:
        record_changes(manifest)
    target = tmp_path / "snapshot.zip"
    with zipfile.ZipFile(target, "w", compression=zipfile.ZIP_STORED) as archive:
        archive.writestr(restore.MANIFEST, json.dumps(manifest))
        for directory in directories:
            archive.writestr(directory.rstrip("/") + "/", b"")
        for path, (value, _) in files.items():
            if path not in omit:
                archive.writestr(path, (alter or {}).get(path, value))
        for path, value in (extra or {}).items():
            archive.writestr(path, value)
    return target


def project(tmp_path):
    directory = tmp_path / "project"
    directory.mkdir()
    return directory


def test_restores_runtime_only_and_does_not_overwrite_or_create_git_sources(tmp_path):
    target = project(tmp_path)
    (target / "app.py").write_bytes(b"my local edit")
    archive = write_snapshot(tmp_path, {
        "app.py": (b"snapshot code", "git"), "src/new.py": (b"new code", "git"),
        "data/archive/record.json": (b"runtime payload", "runtime"),
        "outputs/results/report.pdf": (b"report bytes", "runtime")}, directories=("data", "data/archive"))
    receipt = restore.restore_snapshot(archive, target)
    assert receipt["verified_files"] == 4 and receipt["git_files_untouched"] == 2
    assert receipt["runtime_restored"] == 2
    assert (target / "app.py").read_bytes() == b"my local edit"
    assert not (target / "src/new.py").exists()
    assert (target / "data/archive/record.json").read_bytes() == b"runtime payload"
    assert not list(target.glob(".runtime-restore-*"))
    assert not (target / restore.MANIFEST).exists()


def test_verify_only_does_not_create_directories_or_files(tmp_path):
    target = project(tmp_path)
    archive = write_snapshot(tmp_path)
    receipt = restore.restore_snapshot(archive, target, verify_only=True)
    assert receipt["runtime_to_restore"] == 1 and receipt["runtime_restored"] == 0
    assert list(target.iterdir()) == []


def test_identical_existing_runtime_is_reused_without_touching_mtime(tmp_path):
    target = project(tmp_path)
    existing = target / "file.json"
    existing.write_bytes(b"identical")
    timestamp = existing.stat().st_mtime_ns
    archive = write_snapshot(tmp_path, {"file.json": (b"identical", "runtime")})
    receipt = restore.restore_snapshot(archive, target)
    assert receipt["runtime_reused"] == 1 and receipt["runtime_restored"] == 0
    assert existing.stat().st_mtime_ns == timestamp and list(target.iterdir()) == [existing]


def test_one_collision_rejects_entire_preflight_without_any_partial_write(tmp_path):
    target = project(tmp_path)
    existing = target / "current.sqlite3"
    existing.write_bytes(b"new local work")
    archive = write_snapshot(tmp_path, {"data/new.json": (b"new", "runtime"),
                                        "current.sqlite3": (b"older backup", "runtime")})
    with pytest.raises(restore.SnapshotRestoreError, match="拒绝覆盖"):
        restore.restore_snapshot(archive, target)
    assert existing.read_bytes() == b"new local work"
    assert list(target.iterdir()) == [existing]


@pytest.mark.parametrize("name", ["../escaped.txt", "/absolute.txt", "C:/outside.txt",
                                "a/../../escape.txt", "a\\..\\escape.txt", "a//b.txt", "./dot.txt",
                                "data/file.txt:ads", "NUL.txt", "data/trailing. ", ".git/config", "a?.txt"])
def test_zip_slip_nonportable_and_git_internal_paths_are_rejected(tmp_path, name):
    target = project(tmp_path)
    archive = write_snapshot(tmp_path, {name: (b"payload", "runtime")})
    with pytest.raises(restore.SnapshotRestoreError):
        restore.restore_snapshot(archive, target)
    assert list(target.iterdir()) == [] and not (tmp_path / "escaped.txt").exists()


def test_zip_members_must_exactly_match_manifest_including_git_channel(tmp_path):
    target = project(tmp_path)
    archive = write_snapshot(tmp_path, extra={"unexpected.json": b"extra"})
    with pytest.raises(restore.SnapshotRestoreError, match="文件集合"):
        restore.restore_snapshot(archive, target)
    archive = write_snapshot(tmp_path, {"app.py": (b"code", "git")}, omit=("app.py",))
    with pytest.raises(restore.SnapshotRestoreError, match="文件集合"):
        restore.restore_snapshot(archive, target)
    assert list(target.iterdir()) == []


def test_tampered_git_or_runtime_payload_fails_before_runtime_writes(tmp_path):
    target = project(tmp_path)
    files = {"data/new": (b"new", "runtime"), "app.py": (b"original", "git")}
    archive = write_snapshot(tmp_path, files, alter={"app.py": b"tampered"})
    with pytest.raises(restore.SnapshotRestoreError, match="SHA-256"):
        restore.restore_snapshot(archive, target)
    assert list(target.iterdir()) == []


def test_duplicate_members_and_case_fold_collisions_are_rejected(tmp_path):
    target = project(tmp_path)
    archive = write_snapshot(tmp_path, {"data/a": (b"a", "runtime")})
    with pytest.warns(UserWarning, match="Duplicate name"):
        with zipfile.ZipFile(archive, "a") as handle:
            handle.writestr("data/a", b"a")
    with pytest.raises(restore.SnapshotRestoreError, match="重复成员"):
        restore.restore_snapshot(archive, target)
    archive = write_snapshot(tmp_path, {"Data/A": (b"a", "runtime"), "data/a": (b"a", "runtime")})
    with pytest.raises(restore.SnapshotRestoreError, match="大小写冲突"):
        restore.restore_snapshot(archive, target)
    assert list(target.iterdir()) == []


def test_symlink_member_is_rejected(tmp_path):
    target = project(tmp_path)
    archive = write_snapshot(tmp_path, {"data/file": (b"payload", "runtime")})
    link = zipfile.ZipInfo("data/link")
    link.create_system = 3
    link.external_attr = (stat.S_IFLNK | 0o777) << 16
    with zipfile.ZipFile(archive, "a") as handle:
        handle.writestr(link, "../../outside")
    with pytest.raises(restore.SnapshotRestoreError, match="符号链接"):
        restore.restore_snapshot(archive, target)
    assert list(target.iterdir()) == []


def test_existing_symlink_target_or_parent_is_never_followed(tmp_path):
    target = project(tmp_path)
    outside = tmp_path / "outside"
    outside.mkdir()
    try:
        (target / "data").symlink_to(outside, target_is_directory=True)
    except OSError:
        pytest.skip("本机不允许创建符号链接；ZIP符号链接拒绝测试仍执行")
    archive = write_snapshot(tmp_path)
    with pytest.raises(restore.SnapshotRestoreError, match="链接"):
        restore.restore_snapshot(archive, target)
    assert list(outside.iterdir()) == []


@pytest.mark.skipif(os.name != "nt", reason="Windows目录联接专用检查")
def test_windows_junction_parent_is_rejected_without_admin_symlink_rights(tmp_path):
    target = project(tmp_path)
    outside = tmp_path / "outside-junction"
    outside.mkdir()
    result = subprocess.run(["cmd.exe", "/d", "/c", "mklink", "/J", str(target / "data"), str(outside)],
                            capture_output=True, creationflags=subprocess.CREATE_NO_WINDOW, check=False)
    if result.returncode:
        pytest.skip("测试文件系统不支持目录联接")
    assert (target / "data").is_junction()
    archive = write_snapshot(tmp_path)
    with pytest.raises(restore.SnapshotRestoreError, match="链接"):
        restore.restore_snapshot(archive, target)
    assert list(outside.iterdir()) == []


def test_duplicate_json_fields_and_windows_reparse_members_are_rejected(tmp_path):
    target = project(tmp_path)
    archive = tmp_path / "duplicate-json.zip"
    with zipfile.ZipFile(archive, "w") as handle:
        handle.writestr(restore.MANIFEST, '{"schema_version":"' + restore.SCHEMA_VERSION +
                        '","schema_version":"' + restore.SCHEMA_VERSION + '","files":[]}')
    with pytest.raises(restore.SnapshotRestoreError, match="重复字段"):
        restore.restore_snapshot(archive, target)
    archive = write_snapshot(tmp_path)
    link = zipfile.ZipInfo("windows-link")
    link.create_system = 0
    link.external_attr = 0x400
    with zipfile.ZipFile(archive, "a") as handle:
        handle.writestr(link, b"target")
    with pytest.raises(restore.SnapshotRestoreError, match="重解析"):
        restore.restore_snapshot(archive, target)
    assert list(target.iterdir()) == []


def test_crc_corruption_is_rejected_before_any_write(tmp_path):
    target = project(tmp_path)
    archive = write_snapshot(tmp_path, {"data/a": (b"abcdefgh", "runtime")})
    with zipfile.ZipFile(archive) as handle:
        info = handle.getinfo("data/a")
        offset = info.header_offset
    contents = bytearray(archive.read_bytes())
    name_length, extra_length = struct.unpack_from("<HH", contents, offset + 26)
    data_offset = offset + 30 + name_length + extra_length
    contents[data_offset] ^= 1
    archive.write_bytes(contents)
    with pytest.raises(restore.SnapshotRestoreError, match="CRC"):
        restore.restore_snapshot(archive, target)
    assert list(target.iterdir()) == []


def test_manifest_duplicates_bad_schema_and_bad_channel_fail(tmp_path):
    target = project(tmp_path)
    def duplicate(manifest):
        manifest["files"].append(dict(manifest["files"][0]))
    archive = write_snapshot(tmp_path, record_changes=duplicate)
    with pytest.raises(restore.SnapshotRestoreError, match="重复路径"):
        restore.restore_snapshot(archive, target)
    archive = write_snapshot(tmp_path, record_changes=lambda m: m.update(schema_version="unknown"))
    with pytest.raises(restore.SnapshotRestoreError, match="版本"):
        restore.restore_snapshot(archive, target)
    archive = write_snapshot(tmp_path, record_changes=lambda m: m["files"][0].update(channel=["runtime"]))
    with pytest.raises(restore.SnapshotRestoreError, match="通道"):
        restore.restore_snapshot(archive, target)
    assert list(target.iterdir()) == []


def test_file_parent_conflicts_are_rejected_without_partial_restore(tmp_path):
    target = project(tmp_path)
    archive = write_snapshot(tmp_path, {"data": (b"file", "runtime"), "data/file": (b"child", "runtime")})
    with pytest.raises(restore.SnapshotRestoreError, match="父目录"):
        restore.restore_snapshot(archive, target)
    (target / "data").write_bytes(b"existing file")
    archive = write_snapshot(tmp_path)
    with pytest.raises(restore.SnapshotRestoreError, match="父路径"):
        restore.restore_snapshot(archive, target)
    assert list(target.iterdir()) == [target / "data"]


def test_commit_failure_rolls_back_only_new_files_and_preserves_existing(tmp_path, monkeypatch):
    target = project(tmp_path)
    keep = target / "keep.json"
    keep.write_bytes(b"keep")
    archive = write_snapshot(tmp_path, {"keep.json": (b"keep", "runtime"),
        "data/first.json": (b"first", "runtime"), "data/second.json": (b"second", "runtime")})
    publish = restore._publish_new_file
    calls = []
    def fail_second(staged, destination):
        calls.append(destination)
        if len(calls) == 2:
            raise OSError("模拟磁盘故障")
        publish(staged, destination)
    monkeypatch.setattr(restore, "_publish_new_file", fail_second)
    with pytest.raises(restore.SnapshotRestoreError, match="模拟磁盘故障"):
        restore.restore_snapshot(archive, target)
    assert keep.read_bytes() == b"keep" and list(target.iterdir()) == [keep]


def test_cli_receipt_and_verify_only(tmp_path, capsys):
    target = project(tmp_path)
    archive = write_snapshot(tmp_path)
    assert restore.main([str(archive), "--project", str(target), "--verify-only"]) == 0
    receipt = json.loads(capsys.readouterr().out)
    assert receipt["ok"] and receipt["verify_only"]
    assert list(target.iterdir()) == []
    (target / "data").write_bytes(b"file conflicts with parent")
    assert restore.main([str(archive), "--project", str(target)]) == 1
    assert not json.loads(capsys.readouterr().out)["ok"]
