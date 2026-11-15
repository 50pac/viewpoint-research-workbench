"""Build, verify and restore a cold ZIP without deleting any source files.

An operator must select inactive workspaces first. No database is opened, backed
up or repaired: SQLite files are copied as ordinary, already inactive files.

    python scripts/archive_inactive_workspaces.py build --plan plan.json \
        --archive E:/work/cold_archive/old-copies.zip
    python scripts/archive_inactive_workspaces.py verify --archive old-copies.zip \
        --plan plan.json --check-sources
    python scripts/archive_inactive_workspaces.py restore --archive old-copies.zip \
        --destination E:/restored-copies --dry-run

Plan: {"workspace_root": "E:/work", "candidates": [{"path": "E:/work/old"}],
       "protected_paths": ["E:/work/current"]}. A successful build writes a
separate .receipt.json containing identities and hashes for independent review.
This program has deliberately no source-deletion command.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import stat
import subprocess
import sys
import unicodedata
import zipfile
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath


SCHEMA = "inactive-workspace-cold-archive-v1"
MANIFEST = "__cold_archive_manifest__.json"
CHUNK = 1024 * 1024
MAX_MANIFEST = 128 * 1024 * 1024
REPARSE = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400)


def encoded(value):
    return (json.dumps(value, ensure_ascii=False, sort_keys=True, indent=2) + "\n").encode("utf-8")


def absolute(value):
    path = Path(value)
    if not path.is_absolute():
        raise ValueError("An absolute path is required: " + str(value))
    return Path(os.path.abspath(path))


def within(path, parent):
    return path == parent or parent in path.parents


def overlaps(left, right):
    return within(left, right) or within(right, left)


def checked_path(path, *, must_exist=True):
    """Check lexical ancestors, without resolving a link and losing its identity."""
    path = absolute(path)
    for item in reversed((path, *path.parents)):
        try:
            details = item.lstat()
        except FileNotFoundError:
            if item == path and must_exist:
                raise ValueError("Path does not exist: " + str(path)) from None
            continue
        if stat.S_ISLNK(details.st_mode) or getattr(details, "st_file_attributes", 0) & REPARSE:
            raise ValueError("Symlink or reparse point refused: " + str(item))
    return path


def not_in_git_tree(path):
    for parent in (path, *path.parents):
        if os.path.lexists(parent / ".git"):
            # Respect actual Git ignore rules, including later negations and
            # tracked paths, rather than guessing from .gitignore text.
            ignored = subprocess.run(
                ["git", "-C", str(parent), "check-ignore", "--quiet", "--", str(path)],
                stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, check=False,
            )
            if ignored.returncode != 0:
                raise ValueError("Output inside a Git working tree must be ignored: " + str(path))
            return


def identity(details):
    return {
        "dev": details.st_dev, "ino": details.st_ino, "mode": details.st_mode,
        # NTFS can change the reported directory allocation size after scandir
        # without changing its identity, times, attributes or children. A
        # directory ZIP entry contains no payload; keep its canonical size zero.
        "size": 0 if stat.S_ISDIR(details.st_mode) else details.st_size,
        "mtime_ns": details.st_mtime_ns,
        "ctime_ns": details.st_ctime_ns, "nlink": details.st_nlink,
        "file_attributes": getattr(details, "st_file_attributes", 0),
    }


def name_key(name):
    return unicodedata.normalize("NFC", name).casefold()


def safe_name(name):
    if not isinstance(name, str) or not name or "\\" in name or "\0" in name:
        raise ValueError("Unsafe archive member name: " + repr(name))
    raw = name[:-1] if name.endswith("/") else name
    parts = raw.split("/")
    reserved = {"CON", "PRN", "AUX", "NUL", *("COM" + str(n) for n in range(1, 10)),
                *("LPT" + str(n) for n in range(1, 10))}
    for part in parts:
        if (not part or part in {".", ".."} or part[-1:] in {" ", "."}
                or any(c in part for c in '<>:"|?*')
                or any(ord(c) < 32 for c in part)
                or part.split(".")[0].upper() in reserved):
            raise ValueError("Unsafe archive member name: " + repr(name))
    if PurePosixPath(raw).is_absolute():
        raise ValueError("Absolute archive member refused: " + name)
    return raw


def load_plan(plan_path):
    plan_path = checked_path(plan_path)
    with plan_path.open("r", encoding="utf-8-sig") as source:
        plan = json.load(source)
    root = checked_path(plan["workspace_root"])
    if not root.is_dir():
        raise ValueError("workspace_root must be a directory")
    candidates = [checked_path(item["path"]) for item in plan["candidates"]]
    protected = [checked_path(p, must_exist=False) for p in plan.get("protected_paths", [])]
    if not candidates:
        raise ValueError("No candidate files or directories")
    candidate_set = set(candidates)
    if len(candidate_set) != len(candidates):
        raise ValueError("Candidate paths overlap: duplicate candidate")
    protected_set = set(protected)
    protected_ancestors = {parent for path in protected for parent in path.parents}
    for candidate in candidates:
        mode = candidate.lstat().st_mode
        if (candidate == root or not within(candidate, root)
                or not (stat.S_ISREG(mode) or stat.S_ISDIR(mode))):
            raise ValueError("Candidate must be a regular file or directory strictly within workspace_root: " + str(candidate))
        ancestors = set(candidate.parents)
        if candidate in protected_set or candidate in protected_ancestors or ancestors & protected_set:
            raise ValueError("Candidate overlaps a protected path: " + str(candidate))
        if ancestors & candidate_set:
            raise ValueError("Candidate paths overlap: " + str(candidate))
    normalized = {
        "workspace_root": str(root), "candidates": [{"path": str(p)} for p in candidates],
        "protected_paths": [str(p) for p in protected],
    }
    return normalized, hashlib.sha256(encoded(normalized)).hexdigest()


def scan(plan):
    root = Path(plan["workspace_root"])
    entries = []
    names = set()

    def visit(path):
        checked_path(path)
        details = path.lstat()
        kind = "directory" if stat.S_ISDIR(details.st_mode) else "file"
        if kind == "file" and not stat.S_ISREG(details.st_mode):
            raise ValueError("Only regular files and directories are supported: " + str(path))
        if kind == "file" and details.st_nlink != 1:
            raise ValueError("Hard-linked source file refused: " + str(path))
        name = path.relative_to(root).as_posix()
        safe_name(name)
        key = name_key(name)
        if key in names or key == name_key(MANIFEST):
            raise ValueError("Case-colliding source paths: " + name)
        names.add(key)
        entries.append({"path": name, "type": kind, "metadata": identity(details)})
        if kind == "directory":
            with os.scandir(path) as children:
                child_paths = sorted((Path(c.path) for c in children), key=lambda p: p.name)
            for child in child_paths:
                visit(child)
            if identity(path.lstat()) != identity(details):
                raise ValueError("Source directory changed while scanning: " + str(path))

    for item in plan["candidates"]:
        visit(Path(item["path"]))
    return sorted(entries, key=lambda e: e["path"])


def open_source(path, expected):
    checked_path(path)
    if identity(path.lstat()) != expected:
        raise ValueError("Source changed: " + str(path))
    descriptor = os.open(path, os.O_RDONLY | getattr(os, "O_BINARY", 0) | getattr(os, "O_NOFOLLOW", 0))
    try:
        opened_identity = identity(os.fstat(descriptor))
        comparable = dict(opened_identity)
        expected_comparable = dict(expected)
        if os.name == "nt":
            # Python 3.12 Windows lstat reports creation time here whereas
            # fstat reports the handle's change time. Compare like with like;
            # retain the actual handle change time for the after-read check.
            comparable["ctime_ns"] = expected["ctime_ns"]
            # lstat derives execute bits from .cmd/.exe names; fstat has no
            # filename. Ignore only those synthetic bits for this comparison.
            # File type/read-write bits remain strict, as does the raw handle
            # identity before and after content reads.
            comparable["mode"] &= ~0o111
            expected_comparable["mode"] &= ~0o111
        if comparable != expected_comparable:
            raise ValueError("Source identity changed while opening: " + str(path))
        checked_path(path)
        if identity(path.lstat()) != expected:
            raise ValueError("Source path changed while opening: " + str(path))
        source = os.fdopen(descriptor, "rb")
        source._cold_open_identity = opened_identity
        return source
    except BaseException:
        os.close(descriptor)
        raise


def digest_stream(source, destination=None):
    digest = hashlib.sha256()
    size = 0
    while True:
        chunk = source.read(CHUNK)
        if not chunk:
            break
        digest.update(chunk)
        size += len(chunk)
        if destination is not None:
            destination.write(chunk)
    return digest.hexdigest(), size


def file_digest(path):
    with Path(path).open("rb") as source:
        return digest_stream(source)[0]


def zip_info(entry):
    info = zipfile.ZipInfo(entry["path"] + ("/" if entry["type"] == "directory" else ""))
    info.create_system = 3
    mode = stat.S_IFDIR | 0o700 if entry["type"] == "directory" else stat.S_IFREG | 0o600
    info.external_attr = (mode << 16) | (0x10 if entry["type"] == "directory" else 0)
    info.compress_type = zipfile.ZIP_DEFLATED
    info._compresslevel = 6
    return info


def write_source(zf, root, entry):
    path = root / entry["path"]
    with open_source(path, entry["metadata"]) as source:
        with zf.open(zip_info(entry), "w", force_zip64=True) as destination:
            digest, size = digest_stream(source, destination)
        if identity(os.fstat(source.fileno())) != source._cold_open_identity or size != entry["metadata"]["size"]:
            raise ValueError("Source changed while archiving: " + str(path))
    entry["sha256"] = digest


def validate_manifest(manifest, infos):
    if manifest.get("schema") != SCHEMA:
        raise ValueError("Unsupported archive schema")
    plan = manifest["plan"]
    root = absolute(plan["workspace_root"])
    candidate_names = []
    for item in plan["candidates"]:
        candidate = absolute(item["path"])
        if candidate == root or not within(candidate, root):
            raise ValueError("Unsafe candidate path in manifest")
        candidate_names.append(candidate.relative_to(root).as_posix())
    if not candidate_names or manifest["plan_sha256"] != hashlib.sha256(encoded(plan)).hexdigest():
        raise ValueError("Invalid manifest plan fingerprint")
    expected = {MANIFEST}
    keys = {name_key(MANIFEST)}
    records = {}
    for entry in manifest["entries"]:
        name = safe_name(entry["path"])
        if entry["path"] != name or entry["type"] not in {"file", "directory"}:
            raise ValueError("Invalid manifest entry")
        if not any(name == c or name.startswith(c + "/") for c in candidate_names):
            raise ValueError("Archive member is outside candidate roots: " + name)
        if name_key(name) in keys:
            raise ValueError("Duplicate or case-colliding archive members: " + name)
        keys.add(name_key(name))
        records[name] = entry
        expected.add(name + ("/" if entry["type"] == "directory" else ""))
        metadata = entry["metadata"]
        if (not isinstance(metadata["size"], int) or metadata["size"] < 0
                or not isinstance(metadata["mtime_ns"], int)):
            raise ValueError("Invalid file metadata: " + name)
        if entry["type"] == "file" and (not isinstance(entry.get("sha256"), str)
                                             or len(entry["sha256"]) != 64):
            raise ValueError("Missing file hash: " + name)
    for name in records:
        parent = PurePosixPath(name).parent
        while str(parent) != ".":
            if str(parent) in records and records[str(parent)]["type"] != "directory":
                raise ValueError("File used as a parent directory: " + str(parent))
            parent = parent.parent
    if len(infos) != len(expected) or {i.filename for i in infos} != expected:
        raise ValueError("ZIP members do not match the manifest")
    info_keys = set()
    for info in infos:
        name = safe_name(info.filename)
        if name_key(name) in info_keys:
            raise ValueError("Duplicate or case-colliding ZIP members")
        info_keys.add(name_key(name))
        mode = stat.S_IFMT(info.external_attr >> 16)
        if mode not in {0, stat.S_IFDIR if info.is_dir() else stat.S_IFREG} or info.external_attr & REPARSE:
            raise ValueError("Link or special ZIP member refused: " + name)
        if info.flag_bits & 1:
            raise ValueError("Encrypted ZIP members are unsupported")
        if name != MANIFEST:
            entry = records[name]
            if info.is_dir() != (entry["type"] == "directory"):
                raise ValueError("ZIP member type disagrees with manifest: " + name)
            if info.file_size != (0 if info.is_dir() else entry["metadata"]["size"]):
                raise ValueError("ZIP member size disagrees with manifest: " + name)


def read_manifest(zf):
    infos = zf.infolist()
    matches = [i for i in infos if i.filename == MANIFEST]
    if len(matches) != 1 or matches[0].file_size > MAX_MANIFEST:
        raise ValueError("Missing, duplicate or oversized archive manifest")
    with zf.open(matches[0]) as source:
        raw = source.read(MAX_MANIFEST + 1)
    if len(raw) > MAX_MANIFEST:
        raise ValueError("Archive manifest is too large")
    manifest = json.loads(raw)
    validate_manifest(manifest, infos)
    return manifest


def check_source_contents(manifest):
    plan = manifest["plan"]
    current = scan(plan)
    original = [{k: e[k] for k in ("path", "type", "metadata")} for e in manifest["entries"]]
    if current != original:
        raise ValueError("Source file set or metadata changed after capture")
    root = Path(plan["workspace_root"])
    for entry in manifest["entries"]:
        if entry["type"] == "file":
            with open_source(root / entry["path"], entry["metadata"]) as source:
                digest, size = digest_stream(source)
                unchanged = identity(os.fstat(source.fileno())) == source._cold_open_identity
            if not unchanged or digest != entry["sha256"] or size != entry["metadata"]["size"]:
                raise ValueError("Source content changed after capture: " + entry["path"])
    if scan(plan) != original:
        raise ValueError("Source file set or metadata changed during verification")


def verify(archive_path, plan_path=None, check_sources=False):
    archive_path = checked_path(archive_path)
    before = identity(archive_path.lstat())
    with zipfile.ZipFile(archive_path) as zf:
        manifest = read_manifest(zf)
        if plan_path is not None:
            plan, checksum = load_plan(plan_path)
            if plan != manifest["plan"] or checksum != manifest["plan_sha256"]:
                raise ValueError("Archive does not match the selected plan")
        for entry in manifest["entries"]:
            name = entry["path"] + ("/" if entry["type"] == "directory" else "")
            with zf.open(name) as source:
                digest, size = digest_stream(source)
            if size != (0 if entry["type"] == "directory" else entry["metadata"]["size"]):
                raise ValueError("Archive size mismatch: " + name)
            if entry["type"] == "file" and digest != entry["sha256"]:
                raise ValueError("Archive SHA-256 mismatch: " + name)
    if check_sources:
        check_source_contents(manifest)
    archive_sha256 = file_digest(archive_path)
    if identity(archive_path.lstat()) != before:
        raise ValueError("Archive changed during verification")
    return {"archive": str(archive_path), "archive_sha256": archive_sha256,
            "source_checked": check_sources, "manifest": manifest}


def publish_exclusive(part, final):
    if os.name == "nt":
        os.rename(part, final)  # Windows rename refuses to replace an existing file.
    else:
        os.link(part, final)  # Atomic no-replace publication on the same filesystem.
        part.unlink()


def build(plan_path, archive_path):
    plan, plan_sha256 = load_plan(plan_path)
    root = Path(plan["workspace_root"])
    archive_path = checked_path(archive_path, must_exist=False)
    cold_root = root / "cold_archive"
    if archive_path.suffix.lower() != ".zip" or not within(archive_path, cold_root):
        raise ValueError("Archive must be a .zip within workspace_root/cold_archive")
    if any(overlaps(archive_path, Path(i["path"])) for i in plan["candidates"]):
        raise ValueError("Archive output overlaps source candidates")
    if any(overlaps(archive_path, Path(p)) for p in plan["protected_paths"]):
        raise ValueError("Archive output overlaps a protected path")
    part = archive_path.with_name(archive_path.name + ".part")
    receipt_path = archive_path.with_name(archive_path.name + ".receipt.json")
    receipt_part = receipt_path.with_name(receipt_path.name + ".part")
    for output in (archive_path, part, receipt_path, receipt_part):
        not_in_git_tree(output)
        if os.path.lexists(output):
            raise ValueError("Refusing to overwrite an existing output: " + str(output))
    entries = scan(plan)
    # Catch platform/path metadata incompatibility before spending time or disk
    # space compressing any data. This opens every file read-only without
    # reading its body; normal write-time and final hash checks still follow.
    for entry in entries:
        if entry["type"] == "file":
            with open_source(root / entry["path"], entry["metadata"]):
                pass
    manifest = {"schema": SCHEMA, "created_utc": datetime.now(timezone.utc).isoformat(),
                "plan": plan, "plan_sha256": plan_sha256, "entries": entries}
    archive_path.parent.mkdir(parents=True, exist_ok=True)
    checked_path(archive_path.parent)
    own_part = False
    own_receipt_part = False
    try:
        with part.open("xb") as output:
            own_part = True
            with zipfile.ZipFile(output, "w", compression=zipfile.ZIP_DEFLATED,
                                 compresslevel=6, allowZip64=True) as zf:
                for entry in entries:
                    if entry["type"] == "directory":
                        zf.writestr(zip_info(entry), b"")
                    else:
                        write_source(zf, root, entry)
                zf.writestr(MANIFEST, encoded(manifest))
            output.flush()
            os.fsync(output.fileno())
        result = verify(part, plan_path=plan_path, check_sources=True)
        # Metadata in this receipt is the exact source set verified above. It is
        # evidence for a separate operator; it is never permission to delete.
        receipt = {"schema": SCHEMA + "-receipt", "verified_utc": datetime.now(timezone.utc).isoformat(),
                   "archive": str(archive_path), "archive_sha256": result["archive_sha256"],
                   "archive_size": part.stat().st_size, "source_checked": True,
                   "plan": plan, "plan_sha256": plan_sha256, "entries": entries}
        with receipt_part.open("xb") as output:
            own_receipt_part = True
            output.write(encoded(receipt))
            output.flush()
            os.fsync(output.fileno())
        publish_exclusive(part, archive_path)
        own_part = False
        publish_exclusive(receipt_part, receipt_path)
        own_receipt_part = False
        return {"archive": str(archive_path), "receipt": str(receipt_path),
                "archive_sha256": result["archive_sha256"], "entries": len(entries),
                "files": sum(e["type"] == "file" for e in entries), "source_checked": True}
    finally:
        # Only incomplete files created by this invocation can be removed.
        if own_part:
            part.unlink(missing_ok=True)
        if own_receipt_part:
            receipt_part.unlink(missing_ok=True)


def set_mtime(path, mtime_ns):
    checked_path(path)
    if os.name != "nt":
        os.utime(path, ns=(mtime_ns, mtime_ns), follow_symlinks=False)
        return
    # Windows Python does not implement no-follow utime. Open the file/directory
    # itself with OPEN_REPARSE_POINT and reject link attributes on that handle.
    import ctypes
    from ctypes import wintypes

    class AttributeTag(ctypes.Structure):
        _fields_ = [("attributes", wintypes.DWORD), ("tag", wintypes.DWORD)]

    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    create = kernel.CreateFileW
    create.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, wintypes.LPVOID,
                       wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE]
    create.restype = wintypes.HANDLE
    query = kernel.GetFileInformationByHandleEx
    query.argtypes = [wintypes.HANDLE, ctypes.c_int, wintypes.LPVOID, wintypes.DWORD]
    query.restype = wintypes.BOOL
    change = kernel.SetFileTime
    change.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.FILETIME),
                       ctypes.POINTER(wintypes.FILETIME), ctypes.POINTER(wintypes.FILETIME)]
    change.restype = wintypes.BOOL
    close = kernel.CloseHandle
    close.argtypes = [wintypes.HANDLE]
    close.restype = wintypes.BOOL
    handle = create(str(path), 0x100, 7, None, 3, 0x00200000 | 0x02000000, None)
    if handle == wintypes.HANDLE(-1).value:
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        attributes = AttributeTag()
        if not query(handle, 9, ctypes.byref(attributes), ctypes.sizeof(attributes)):
            raise ctypes.WinError(ctypes.get_last_error())
        if attributes.attributes & REPARSE:
            raise ValueError("Reparse point refused while restoring timestamps: " + str(path))
        ticks = mtime_ns // 100 + 116444736000000000
        if not 0 <= ticks < 2**64:
            raise ValueError("Timestamp is outside the Windows FILETIME range")
        value = wintypes.FILETIME(ticks & 0xFFFFFFFF, ticks >> 32)
        if not change(handle, None, ctypes.byref(value), ctypes.byref(value)):
            raise ctypes.WinError(ctypes.get_last_error())
    finally:
        close(handle)


def restore(archive_path, destination, dry_run=False):
    verified = verify(archive_path)
    destination = checked_path(destination, must_exist=False)
    not_in_git_tree(destination)
    if destination.exists() and (not destination.is_dir() or any(destination.iterdir())):
        raise ValueError("Restore destination must be a new or empty directory")
    result = {"destination": str(destination), "dry_run": dry_run,
              "archive_sha256": verified["archive_sha256"],
              "entries": len(verified["manifest"]["entries"])}
    if dry_run:
        return result
    archive_path = checked_path(archive_path)
    before = identity(archive_path.lstat())
    destination.mkdir(parents=True, exist_ok=True)
    checked_path(destination)
    restored = []
    with zipfile.ZipFile(archive_path) as zf:
        manifest = read_manifest(zf)
        if manifest != verified["manifest"]:
            raise ValueError("Archive changed before restore")
        for entry in manifest["entries"]:
            path = destination.joinpath(*PurePosixPath(entry["path"]).parts)
            checked_path(path, must_exist=False)
            if entry["type"] == "directory":
                path.mkdir(parents=True, exist_ok=True)
            else:
                path.parent.mkdir(parents=True, exist_ok=True)
                checked_path(path.parent)
                with path.open("xb") as output, zf.open(entry["path"]) as source:
                    digest, size = digest_stream(source, output)
                if digest != entry["sha256"] or size != entry["metadata"]["size"]:
                    raise ValueError("Restored content mismatch: " + entry["path"])
            restored.append((path, entry))
    if identity(archive_path.lstat()) != before or file_digest(archive_path) != verified["archive_sha256"]:
        raise ValueError("Archive changed during restore; destination is incomplete")
    # Set directories last because writing their children changes their mtime.
    for path, entry in sorted(restored, key=lambda pair: len(pair[0].parts), reverse=True):
        checked_path(path)
        mtime = entry["metadata"]["mtime_ns"]
        set_mtime(path, mtime)
        if os.name == "nt":
            # Keep restoration usable; record all original attributes in the
            # manifest, and restore read-only after files have been written.
            readonly = entry["metadata"]["file_attributes"] & getattr(stat, "FILE_ATTRIBUTE_READONLY", 1)
            if readonly:
                os.chmod(path, stat.S_IREAD)
    return result


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    create = commands.add_parser("build", help="Create a verified cold ZIP; never delete sources")
    create.add_argument("--plan", required=True)
    create.add_argument("--archive", required=True)
    check = commands.add_parser("verify", help="Stream every member and verify CRC and SHA-256")
    check.add_argument("--archive", required=True)
    check.add_argument("--plan")
    check.add_argument("--check-sources", action="store_true")
    recover = commands.add_parser("restore", help="Restore into an explicit new or empty directory")
    recover.add_argument("--archive", required=True)
    recover.add_argument("--destination", required=True)
    recover.add_argument("--dry-run", action="store_true")
    args = parser.parse_args(argv)
    try:
        if args.command == "build":
            result = build(args.plan, args.archive)
        elif args.command == "verify":
            result = verify(args.archive, args.plan, args.check_sources)
            manifest = result.pop("manifest")
            result["entries"] = len(manifest["entries"])
        else:
            result = restore(args.archive, args.destination, args.dry_run)
        print(encoded(result).decode("utf-8"), end="")
        return 0
    except (OSError, ValueError, KeyError, TypeError, zipfile.BadZipFile) as exc:
        print("Cold archive refused: " + str(exc), file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
