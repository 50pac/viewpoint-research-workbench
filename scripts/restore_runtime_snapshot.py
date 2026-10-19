"""Verify a private project snapshot and restore only its runtime channel.

Existing different files are never overwritten. Source files in the git channel
are verified inside the ZIP, then left untouched on disk. No model or network
calls are made. A JSON receipt is printed; verify-only writes nothing.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import stat
import tempfile
import zipfile
from pathlib import Path, PurePosixPath

SCHEMA_VERSION = "github-private-project-snapshot-v1"
MANIFEST = "snapshot-manifest.json"
CHUNK = 1024 * 1024
MAX_MANIFEST_BYTES = 32 * 1024 * 1024
_RESERVED = {"con", "prn", "aux", "nul", "conin$", "conout$",
             *(f"com{i}" for i in range(1, 10)), *(f"lpt{i}" for i in range(1, 10))}


class SnapshotRestoreError(ValueError):
    """The archive or destination failed validation; no force mode is available."""


def _relative_path(value: str) -> PurePosixPath:
    if not isinstance(value, str) or not value or "\\" in value or ":" in value:
        raise SnapshotRestoreError("快照包含无效或绝对路径")
    if any(ord(character) < 32 or character in '<>"|?*' for character in value):
        raise SnapshotRestoreError("快照路径包含控制字符")
    parts = value.split("/")
    if (value.startswith("/") or any(part in {"", ".", ".."} for part in parts)
            or any(part.endswith((" ", ".")) for part in parts)
            or any(part.split(".", 1)[0].casefold() in _RESERVED for part in parts)
            or any(part.casefold() == ".git" for part in parts)):
        raise SnapshotRestoreError("快照路径越界、含保留名称或指向 Git 内部目录")
    return PurePosixPath(*parts)


def _member_path(info: zipfile.ZipInfo):
    if info.orig_filename != info.filename:
        raise SnapshotRestoreError("快照成员名称包含被截断的字符")
    if info.flag_bits & 1:
        raise SnapshotRestoreError("不支持加密的快照条目")
    if info.external_attr & 0x400:
        raise SnapshotRestoreError("快照不得包含 Windows 重解析链接条目")
    value = info.filename[:-1] if info.is_dir() else info.filename
    relative = _relative_path(value)
    kind = stat.S_IFMT(info.external_attr >> 16)
    if kind not in {0, stat.S_IFREG, stat.S_IFDIR} or kind == stat.S_IFLNK:
        raise SnapshotRestoreError("快照不得包含符号链接或特殊文件")
    if info.is_dir() and kind == stat.S_IFREG or not info.is_dir() and kind == stat.S_IFDIR:
        raise SnapshotRestoreError("快照的文件与目录类型标记不一致")
    if info.is_dir() and (info.file_size != 0 or info.CRC != 0):
        raise SnapshotRestoreError("快照目录条目含有异常内容或 CRC")
    return relative


def _hash_file(path: Path) -> tuple[int, str]:
    digest, length = hashlib.sha256(), 0
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(CHUNK), b""):
            length += len(block)
            digest.update(block)
    return length, digest.hexdigest()


def _stream_member(archive, info, expected, output=None):
    """Reading through EOF verifies ZIP CRC as well as the manifest SHA."""
    digest, length = hashlib.sha256(), 0
    with archive.open(info, "r") as handle:
        for block in iter(lambda: handle.read(CHUNK), b""):
            length += len(block)
            digest.update(block)
            if output is not None:
                output.write(block)
    if length != expected["bytes"] or digest.hexdigest() != expected["sha256"]:
        raise SnapshotRestoreError("快照文件的长度或 SHA-256 校验失败：" + expected["path"])


def _unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise SnapshotRestoreError("快照 JSON 清单包含重复字段")
        result[key] = value
    return result


def _read_and_verify(archive):
    members, directories, folded = {}, set(), set()
    for info in archive.infolist():
        relative = _member_path(info)
        name = relative.as_posix()
        identity = name.casefold()
        if identity in folded:
            raise SnapshotRestoreError("快照包含重复成员或大小写冲突：" + name)
        folded.add(identity)
        if info.is_dir():
            directories.add(name)
        else:
            members[name] = info
    info = members.get(MANIFEST)
    if info is None or info.file_size > MAX_MANIFEST_BYTES:
        raise SnapshotRestoreError("缺少有效的快照清单，或清单超过32MiB")
    try:
        raw_manifest = archive.read(info)
        manifest = json.loads(raw_manifest.decode("utf-8"), object_pairs_hook=_unique_object)
    except (UnicodeError, json.JSONDecodeError) as error:
        raise SnapshotRestoreError("快照清单不是有效 UTF-8 JSON") from error
    if not isinstance(manifest, dict) or manifest.get("schema_version") != SCHEMA_VERSION:
        raise SnapshotRestoreError("快照清单版本不受支持")
    records = manifest.get("files")
    if not isinstance(records, list):
        raise SnapshotRestoreError("快照清单缺少文件列表")
    expected, identities = {}, set()
    for record in records:
        if not isinstance(record, dict):
            raise SnapshotRestoreError("快照文件记录格式无效")
        relative = _relative_path(record.get("path"))
        name = relative.as_posix()
        identity = name.casefold()
        if name == MANIFEST or identity in identities:
            raise SnapshotRestoreError("快照清单包含重复路径或自引用")
        identities.add(identity)
        if (type(record.get("bytes")) is not int or record["bytes"] < 0
                or not isinstance(record.get("sha256"), str)
                or re.fullmatch(r"[0-9a-f]{64}", record["sha256"]) is None
                or not isinstance(record.get("channel"), str) or record["channel"] not in {"git", "runtime"}):
            raise SnapshotRestoreError("快照文件记录的大小、指纹或通道无效：" + name)
        expected[name] = record
    if set(members) != set(expected) | {MANIFEST}:
        raise SnapshotRestoreError("ZIP 实际文件集合与清单不完全一致")
    file_keys = {name.casefold() for name in members}
    allowed_directories = set()
    for name in expected:
        path = PurePosixPath(name)
        for parent in path.parents:
            if parent == PurePosixPath("."):
                continue
            allowed_directories.add(parent.as_posix())
            if parent.as_posix().casefold() in file_keys:
                raise SnapshotRestoreError("快照中文件路径与父目录互相冲突")
    if not directories <= allowed_directories:
        raise SnapshotRestoreError("快照包含清单之外的目录")
    for name, record in expected.items():
        if members[name].file_size != record["bytes"]:
            raise SnapshotRestoreError("ZIP 标记的文件长度与清单不一致：" + name)
        _stream_member(archive, members[name], record)
    return expected, members, hashlib.sha256(raw_manifest).hexdigest()


def _is_link(path):
    return path.is_symlink() or path.is_junction()


def _target(project, name):
    relative = _relative_path(name)
    target = project.joinpath(*relative.parts)
    cursor = project
    for part in relative.parts:
        cursor = cursor / part
        if _is_link(cursor):
            raise SnapshotRestoreError("恢复目标包含链接或目录联接，已拒绝：" + name)
        if cursor != target and cursor.exists() and not cursor.is_dir():
            raise SnapshotRestoreError("恢复目标的父路径是文件：" + name)
    try:
        target.resolve().relative_to(project)
    except ValueError as error:
        raise SnapshotRestoreError("恢复目标越过指定项目目录") from error
    if target.exists() and not target.is_file():
        raise SnapshotRestoreError("恢复目标已被目录或特殊对象占用：" + name)
    return target


def _preflight(project, records):
    pending, reused = [], []
    for name, record in records.items():
        if record["channel"] != "runtime":
            continue
        target = _target(project, name)
        if target.exists():
            if _hash_file(target) != (record["bytes"], record["sha256"]):
                raise SnapshotRestoreError("已有运行资料内容不同，拒绝覆盖或合并：" + name)
            reused.append(name)
        else:
            pending.append(name)
    return pending, reused


def _make_parents(project, parent, created):
    parts = parent.relative_to(project).parts
    current = project
    for part in parts:
        current = current / part
        if _is_link(current):
            raise SnapshotRestoreError("恢复期间发现目标目录被替换为链接")
        try:
            current.mkdir()
            created.append(current)
        except FileExistsError:
            if not current.is_dir() or _is_link(current):
                raise SnapshotRestoreError("恢复期间目标目录发生冲突") from None
        current.resolve().relative_to(project)


def _publish_new_file(staged, target):
    if os.name == "nt":
        # Windows rename is atomic on one volume and refuses existing targets.
        os.rename(staged, target)
    else:
        # POSIX rename would overwrite. Hard-link creation is atomic/no-clobber.
        os.link(staged, target)


def restore_snapshot(archive_path, project, *, verify_only=False):
    """Validate everything first; restore runtime only, or fail without clobber."""
    project = Path(project).expanduser().resolve(strict=True)
    archive_path = Path(archive_path).expanduser().resolve(strict=True)
    if not project.is_dir():
        raise SnapshotRestoreError("指定的项目目录不存在")
    created_files, created_directories = [], []
    try:
        with zipfile.ZipFile(archive_path, "r") as archive:
            records, members, manifest_sha = _read_and_verify(archive)
            pending, reused = _preflight(project, records)
            receipt = {"schema_version": SCHEMA_VERSION, "verified_files": len(records),
                "manifest_sha256": manifest_sha, "git_files_untouched": sum(
                    record["channel"] == "git" for record in records.values()),
                "runtime_reused": len(reused), "runtime_restored": 0, "verify_only": bool(verify_only)}
            if verify_only:
                receipt["runtime_to_restore"] = len(pending)
                return receipt
            if not pending:
                return receipt
            # Same-volume staging makes the final no-clobber operation atomic.
            with tempfile.TemporaryDirectory(prefix=".runtime-restore-", dir=project) as staging_name:
                staging = Path(staging_name)
                for index, name in enumerate(pending):
                    temporary = staging / str(index)
                    with temporary.open("xb") as handle:
                        _stream_member(archive, members[name], records[name], handle)
                        handle.flush()
                        os.fsync(handle.fileno())
                # An external write during verification must fail before commits.
                _, reused_after = _preflight(project, records)
                for index, name in enumerate(pending):
                    target = _target(project, name)
                    if target.exists():
                        if _hash_file(target) != (records[name]["bytes"], records[name]["sha256"]):
                            raise SnapshotRestoreError("恢复提交前目标内容发生变化：" + name)
                        continue
                    _make_parents(project, target.parent, created_directories)
                    _target(project, name)
                    _publish_new_file(staging / str(index), target)
                    identity = target.stat(follow_symlinks=False)
                    created_files.append((target, identity.st_dev, identity.st_ino))
                receipt["runtime_reused"] = len(reused_after)
                receipt["runtime_restored"] = len(created_files)
                return receipt
    except Exception as error:
        # Only remove objects created by this invocation, never an existing file.
        for target, device, inode in reversed(created_files):
            try:
                current = target.stat(follow_symlinks=False)
                if (current.st_dev, current.st_ino) == (device, inode):
                    target.unlink()
            except FileNotFoundError:
                pass
        for directory in reversed(created_directories):
            try:
                directory.rmdir()
            except OSError:
                pass
        if isinstance(error, SnapshotRestoreError):
            raise
        if isinstance(error, (OSError, UnicodeError, zipfile.BadZipFile, RuntimeError, NotImplementedError)):
            raise SnapshotRestoreError("快照校验或恢复失败：" + str(error)) from error
        raise


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("snapshot", type=Path, help="私有项目快照 ZIP")
    parser.add_argument("--project", type=Path, default=Path("."), help="已克隆的项目根目录")
    parser.add_argument("--verify-only", action="store_true", help="完整校验，不恢复任何文件")
    args = parser.parse_args(argv)
    try:
        result = restore_snapshot(args.snapshot, args.project, verify_only=args.verify_only)
    except (SnapshotRestoreError, OSError, ValueError) as error:
        print(json.dumps({"ok": False, "error": str(error)}, ensure_ascii=False))
        return 1
    print(json.dumps({"ok": True, **result}, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
