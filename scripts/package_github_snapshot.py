"""Build a complete, credential-free private GitHub handoff with exact inventory."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sqlite3
import tempfile
import zipfile
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path

from package_handoff import SECRET_PATTERNS, skip_directory, skip_file
from sqlite_secret_scan import MAGIC as SQLITE_MAGIC, scan_sqlite_secret_findings_isolated as scan_sqlite_secret_findings

ROOT = Path(__file__).resolve().parents[1]
MANIFEST = "snapshot-manifest.json"
GIT_DIRS = {"src", "scripts", "tests", "docs", ".github", ".streamlit", "project-materials"}
GIT_DATA = {"data/sample_manifest.json", "data/pairing_checks.json"}
ACCOUNT_FILES = {"auth.json", "credentials.json", "credentials", "cookies.txt", "cookies.json", "secrets.toml"}
RELEASE_ASSET_LIMIT = 2 * 1024**3
VOLUME_MANIFEST = "snapshot-volumes.json"
ASSEMBLY_SCRIPT = "assemble_snapshot.py"
SEQUENTIAL_SQLITE_MODE = "sequential-verified-members-v1"
SEQUENTIAL_SQLITE_MEMORY_BYTES = 512 * 1024**2
SEQUENTIAL_MANIFEST_LIMIT_BYTES = 32 * 1024**2


def _windows_long_path(path):
    path = Path(path).resolve()
    value = str(path)
    if os.name == "nt" and not value.startswith("\\\\?\\"):
        return Path("\\\\?\\UNC\\" + value[2:] if value.startswith("\\\\") else "\\\\?\\" + value)
    return path


def _readonly_database_uri(path):
    value = str(path)
    # The filesystem namespace prefix is not part of SQLite's URI path. Quoting
    # it as %3F makes SQLite look for a different file on Windows.
    if value.startswith("\\\\?\\UNC\\"):
        value = "\\\\" + value[8:]
    elif value.startswith("\\\\?\\"):
        value = value[4:]
    return Path(value).as_uri() + "?mode=ro"


def digest(path):
    result = hashlib.sha256()
    with Path(path).open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            result.update(block)
    return result.hexdigest()


def _publish_new_file(source, target):
    if os.name == "nt":
        os.rename(source, target)  # Atomic and refuses existing Windows targets.
    else:
        os.link(source, target)  # POSIX rename would replace a concurrently created file.
        source.unlink()


def channel(relative):
    parts = Path(relative).parts
    if parts[0] in GIT_DIRS or str(relative).replace("\\", "/") in GIT_DATA or len(parts) == 1:
        return "git"
    return "runtime"


def directory_exclusion(relative):
    name = relative.name
    posix = relative.as_posix()
    if posix == ".audit/service":
        return "machine service state or this publication's generated output"
    if len(relative.parts) == 2 and relative.parts[0] == "outputs" and re.fullmatch(r"github-(?:release|slim)-20\d{6}", name):
        try:
            datetime.strptime(name.rsplit("-", 1)[1], "%Y%m%d")
        except ValueError:
            pass
        else:
            return "generated private snapshot publication; exclude previous archives and this publication's output"
    if relative.parts[0] == ".audit" and name.startswith(("result-center-ui-", "ui-", "trial-pref-")):
        return "temporary isolated UI preference store"
    if relative.parts[0] == ".audit" and (
        name.startswith("service-") and "-temp-" in name
        or "-pytest-" in name
        or re.fullmatch(r"test_.+\d+", name)
    ):
        return "rebuildable pytest/service test fixture; durable audit reports are retained"
    return skip_directory(relative)


def file_exclusion(relative):
    name = relative.name.lower()
    if name == ".env.example":
        return None
    if name in ACCOUNT_FILES or name.endswith((".key", ".p12", ".pfx")):
        return "account credentials or private key container; configure independently on each device"
    if len(relative.parts) == 1 and name.startswith(("tmp-", "tmp_")):
        return "temporary local configuration"
    return skip_file(relative)


def inventory(root, *, include_context=False):
    selected, excluded = [], []
    roots = [(root, Path())]
    if include_context:
        outer = root.parent.parent
        roots += [(outer / name, Path("project-context") / name) for name in
                  ("audit_evidence_20261017", "output", "现状审计工作稿", "项目计划书工作稿") if (outer / name).is_dir()]
    for source_root, prefix in roots:
        for base, directories, files in os.walk(source_root, onerror=lambda error: (_ for _ in ()).throw(error)):
            base = Path(base)
            retained = []
            for name in sorted(directories):
                path = base / name
                relative = prefix / path.relative_to(source_root)
                reason = directory_exclusion(relative)
                if path.is_symlink() or path.is_junction():
                    reason = "linked directory not followed"
                if reason:
                    excluded.append({"path": relative.as_posix() + "/", "reason": reason})
                else:
                    retained.append(name)
            directories[:] = retained
            for name in sorted(files):
                path = base / name
                relative = prefix / path.relative_to(source_root)
                reason = file_exclusion(relative)
                if path.is_symlink():
                    reason = "linked file not followed"
                if reason:
                    excluded.append({"path": relative.as_posix(), "reason": reason})
                else:
                    selected.append((relative.as_posix(), path.resolve(), "runtime" if prefix.parts else channel(relative)))
    paths = [row[0] for row in selected]
    if len({path.casefold() for path in paths}) != len(paths):
        raise ValueError("Snapshot contains case-insensitive path collisions")
    return sorted(selected), sorted(excluded, key=lambda row: row["path"])


def stream_secret_rules(stream):
    tail, found = b"", set()
    while block := stream.read(1024 * 1024):
        data = tail + block
        found.update(name for name, pattern in SECRET_PATTERNS.items() if pattern.search(data))
        tail = data[-4096:]
    return sorted(found)


def secret_findings(path):
    with path.open("rb") as stream:
        sqlite_file = stream.read(len(SQLITE_MAGIC)) == SQLITE_MAGIC
        if sqlite_file:
            findings = scan_sqlite_secret_findings(path, SECRET_PATTERNS)["findings"]
        else:
            stream.seek(0)
            findings = [{"rule": rule} for rule in stream_secret_rules(stream)]
    if path.suffix.lower() in {".zip", ".docx", ".xlsx"}:
        with zipfile.ZipFile(path) as archive:
            for entry in archive.infolist():
                if entry.is_dir():
                    continue
                if Path(entry.filename).name.lower() in ACCOUNT_FILES:
                    findings.append({"member": entry.filename, "rule": "account_filename"})
                with archive.open(entry) as stream:
                    findings.extend({"member": entry.filename, "rule": rule} for rule in stream_secret_rules(stream))
    return findings


def database_fingerprint(connection):
    result = {}
    for (table,) in connection.execute("SELECT name FROM sqlite_master WHERE type='table' ORDER BY name"):
        quoted = '"' + table.replace('"', '""') + '"'
        columns = connection.execute(f"PRAGMA table_info({quoted})").fetchall()
        order = ",".join('"' + column[1].replace('"', '""') + '"' for column in columns)
        value, count = hashlib.sha256(), 0
        for row in connection.execute(f"SELECT * FROM {quoted} ORDER BY {order}"):
            encoded = json.dumps(row, ensure_ascii=False, default=lambda item: {"bytes": item.hex()}).encode("utf-8")
            value.update(len(encoded).to_bytes(8, "big"))
            value.update(encoded)
            count += 1
        result[table] = {"rows": count, "logical_sha256": value.hexdigest()}
    return result


def _configure_fingerprint_temp(connection, memory_bytes):
    if memory_bytes is None:
        return
    connection.execute("PRAGMA temp_store=MEMORY")
    storage = connection.execute("PRAGMA temp_store").fetchone()
    limit = connection.execute("PRAGMA hard_heap_limit=" + str(memory_bytes)).fetchone()
    threads = connection.execute("PRAGMA threads=0").fetchone()
    if (not storage or storage[0] != 2 or not limit or not 0 < limit[0] <= memory_bytes
            or not threads or threads[0] != 0):
        raise ValueError("SQLite fingerprint memory policy could not be enforced")


def _database_source_bytes(source):
    result = {}
    for role, path in (("database", source), ("wal", Path(str(source) + "-wal"))):
        if path.is_symlink() or path.is_junction():
            raise ValueError("Linked SQLite source or WAL cannot be snapshotted")
        if not path.exists():
            result[role] = {"exists": False}
            continue
        before = path.stat()
        fingerprint = digest(path)
        after = path.stat()
        if (before.st_size, before.st_mtime_ns, before.st_ino) != (after.st_size, after.st_mtime_ns, after.st_ino):
            raise ValueError("SQLite source bytes changed while fingerprinted")
        result[role] = {"exists": True, "bytes": after.st_size, "sha256": fingerprint}
    return result


def _same_database_source_bytes(before, after):
    # SQLite may create an empty WAL when opening a normally closed WAL-mode
    # database read-only. Both states contain zero commit bytes. Raw existence
    # observations remain in the manifest; never normalize a non-empty WAL.
    def wal_state(value):
        wal = value.get("wal") or {}
        if not wal.get("exists") or wal.get("bytes") == 0 and wal.get("sha256") == hashlib.sha256(b"").hexdigest():
            return ("empty",)
        return wal
    return before.get("database") == after.get("database") and wal_state(before) == wal_state(after)


def backup_database(source, target, *, fingerprint_memory_bytes=None):
    # Connection.__exit__ ends a transaction but does not close its Windows file handle.
    with closing(sqlite3.connect(_readonly_database_uri(source), uri=True, timeout=30)) as original:
        original.execute("PRAGMA query_only=ON")
        _configure_fingerprint_temp(original, fingerprint_memory_bytes)
        tables = {row[0] for row in original.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        for table in sorted(tables & {"runs", "material_jobs", "jobs", "uploads", "import_jobs", "material_tasks", "online_analysis_jobs"}):
            quoted = '"' + table + '"'
            if "status" in {row[1] for row in original.execute(f"PRAGMA table_info({quoted})")}:
                active = original.execute(f"SELECT count(*) FROM {quoted} WHERE status IN ('queued','running','saving','parsing','uploading')").fetchone()[0]
                if active:
                    raise ValueError("Wait for active analysis/import jobs before creating a snapshot: " + str(source))
        before = database_fingerprint(original)
        with closing(sqlite3.connect(target)) as copied:
            _configure_fingerprint_temp(copied, fingerprint_memory_bytes)
            original.backup(copied)
            copied.execute("PRAGMA journal_mode=DELETE")
            if copied.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
                raise ValueError("SQLite snapshot integrity check failed")
            if database_fingerprint(copied) != before or database_fingerprint(original) != before:
                raise ValueError("SQLite logical records changed during backup")
    return before


def _validate_volume_bytes(volume_bytes):
    if (isinstance(volume_bytes, bool) or not isinstance(volume_bytes, int)
            or not 0 < volume_bytes < RELEASE_ASSET_LIMIT):
        raise ValueError("Each volume must be a positive integer smaller than the GitHub Release asset limit")


def _write_volume_artifacts(archive, expected_sha256, parts, total):
    volumes = {"schema_version": "workbench-snapshot-volumes-v1", "output_name": archive.name,
               "output_bytes": total, "output_sha256": expected_sha256, "parts": parts}
    artifacts = {
        VOLUME_MANIFEST: json.dumps(volumes, ensure_ascii=False, indent=2).encode("utf-8"),
        ASSEMBLY_SCRIPT: (Path(__file__).resolve().parent / ASSEMBLY_SCRIPT).read_bytes(),
    }
    for name, data in artifacts.items():
        path = archive.parent / name
        if len(data) >= RELEASE_ASSET_LIMIT:
            raise ValueError("Snapshot metadata exceeds the GitHub Release asset limit")
        if path.exists() or path.is_symlink():
            if path.is_symlink() or path.is_junction() or path.read_bytes() != data:
                raise ValueError("Refusing to overwrite different snapshot metadata: " + name)
        else:
            with path.open("xb") as stream:
                stream.write(data)
    return volumes


def plan_snapshot_volumes(archive, expected_sha256, *, volume_bytes):
    """Verify every ZIP range and its union without persisting a second copy.

    The standard manifest and assembler are unchanged. A publisher must verify
    each staged range against this plan and confirm the remote SHA before
    releasing its single local part. This does not publish anything.
    """
    _validate_volume_bytes(volume_bytes)
    archive = Path(archive)
    if (not re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_.-]{0,160}\.zip", archive.name)
            or archive.is_symlink() or archive.is_junction()):
        raise ValueError("Volume archives need a plain ASCII .zip filename and cannot be links")
    parts, whole, total = [], hashlib.sha256(), 0
    expected_bytes = archive.stat().st_size
    with archive.open("rb") as source:
        while total < expected_bytes:
            size, fingerprint = 0, hashlib.sha256()
            while size < volume_bytes:
                block = source.read(min(1024 * 1024, volume_bytes - size))
                if not block:
                    break
                fingerprint.update(block)
                whole.update(block)
                size += len(block)
            if not 0 < size < RELEASE_ASSET_LIMIT:
                raise ValueError("Snapshot range size exceeds the Release asset limit")
            parts.append({"name": archive.name + f".part{len(parts) + 1:02d}",
                          "bytes": size, "sha256": fingerprint.hexdigest()})
            total += size
        if source.read(1):
            raise ValueError("Snapshot grew while planning verified ranges")
    if total != expected_bytes or whole.hexdigest() != expected_sha256 or digest(archive) != expected_sha256:
        raise ValueError("Snapshot changed while planning verified ranges")
    return _write_volume_artifacts(archive, expected_sha256, parts, total)


def prepare_snapshot_volumes(archive, expected_sha256, *, volume_bytes):
    """Split an already verified ZIP; verify both the persisted parts and full stream.

    The whole ZIP is a local reconstruction artifact, not an upload asset. Existing
    matching parts can be reused after an interrupted publication; different files
    are never overwritten. This does not replace build()'s credential/source checks.
    """
    _validate_volume_bytes(volume_bytes)
    archive = Path(archive)
    if (not re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_.-]{0,160}\.zip", archive.name)
            or archive.is_symlink() or archive.is_junction()):
        raise ValueError("Volume archives need a plain ASCII .zip filename and cannot be links")
    parts, whole = [], hashlib.sha256()
    total = 0
    with archive.open("rb") as source:
        while total < archive.stat().st_size:
            name = archive.name + f".part{len(parts) + 1:02d}"
            target = archive.parent / name
            fingerprint, size = hashlib.sha256(), 0
            # A unique sibling temporary file allows no-clobber publication on
            # Windows and keeps memory bounded regardless of the volume size.
            with tempfile.NamedTemporaryFile(prefix=name + ".", suffix=".partial",
                                             dir=archive.parent, delete=False) as stream:
                temporary = Path(stream.name)
                try:
                    while size < volume_bytes:
                        block = source.read(min(1024 * 1024, volume_bytes - size))
                        if not block:
                            break
                        stream.write(block)
                        size += len(block)
                        fingerprint.update(block)
                        whole.update(block)
                except BaseException:
                    stream.close()
                    temporary.unlink(missing_ok=True)
                    raise
            try:
                expected = fingerprint.hexdigest()
                if target.exists() or target.is_symlink():
                    if (target.is_symlink() or target.is_junction()
                            or target.stat().st_size != size or digest(target) != expected):
                        raise ValueError("Refusing to overwrite a different snapshot volume: " + name)
                else:
                    _publish_new_file(temporary, target)
                if not 0 < size < RELEASE_ASSET_LIMIT or digest(target) != expected:
                    raise ValueError("Snapshot volume size or SHA256 verification failed: " + name)
                parts.append({"name": name, "bytes": size, "sha256": expected})
                total += size
            finally:
                temporary.unlink(missing_ok=True)
    if total != archive.stat().st_size or whole.hexdigest() != expected_sha256 or digest(archive) != expected_sha256:
        raise ValueError("Snapshot changed while preparing verified volumes")
    return _write_volume_artifacts(archive, expected_sha256, parts, total)


def _reject_reparse_ancestors(path):
    """Check before resolve(), which would hide a Windows junction ancestor."""
    path = Path(path).absolute()
    for ancestor in (path, *path.parents):
        if ancestor.is_symlink() or ancestor.is_junction():
            raise ValueError("Sequential snapshot paths cannot traverse links or junctions")
        if ancestor.exists() and getattr(ancestor.lstat(), "st_file_attributes", 0) & 0x400:
            raise ValueError("Sequential snapshot paths cannot traverse reparse points")


def _file_byte_fingerprint(path):
    if path.is_symlink() or path.is_junction():
        raise ValueError("Linked snapshot source cannot be fingerprinted")
    before = path.stat()
    value = digest(path)
    after = path.stat()
    if (before.st_size, before.st_mtime_ns, before.st_ino) != (after.st_size, after.st_mtime_ns, after.st_ino):
        raise ValueError("Source bytes changed while fingerprinted")
    return {"bytes": after.st_size, "sha256": value}


def _verify_zip_member(archive, entry):
    """Use this same open writer only after its member writer has closed."""
    fingerprint, size = hashlib.sha256(), 0
    with archive.open(entry["path"], "r") as member:
        for block in iter(lambda: member.read(1024 * 1024), b""):
            fingerprint.update(block)
            size += len(block)
    # Reading through EOF also runs ZipExtFile's CRC check.
    if size != entry["bytes"] or fingerprint.hexdigest() != entry["sha256"]:
        raise ValueError("ZIP member size or SHA256 verification failed: " + entry["path"])


def _write_sequential_member(archive, path, relative, expected, *, compressed_limit=None):
    # ZipInfo.from_file/ZipFile.write normalize the stored filename on Windows
    # but can retain backslashes in orig_filename until a fresh reopen. Build
    # the slash-only identity explicitly so same-writer verification is valid.
    info = zipfile.ZipInfo(relative)
    info.file_size = expected["bytes"]
    info.compress_type = archive.compression
    info._compresslevel = archive.compresslevel
    info.external_attr = (path.stat().st_mode & 0xFFFF) << 16
    with path.open("rb") as stream, archive.open(info, "w", force_zip64=True) as member:
        if compressed_limit is not None:
            from sqlite_snapshot_plan import BoundedCompressor
            member._compressor = BoundedCompressor(member._compressor, compressed_limit)
        size = 0
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            size += len(block)
            if compressed_limit is not None and size > expected["bytes"]:
                raise ValueError("SQLite member grew beyond its exact uncompressed bound")
            member.write(block)


def _release_owned_backup(path, owned, expected):
    _reject_reparse_ancestors(path)
    if (path.parent != owned or path.resolve().parent != owned.resolve()
            or path.is_symlink() or path.is_junction() or path.stat().st_nlink != 1
            or _file_byte_fingerprint(path) != expected):
        raise ValueError("Temporary backup is not the unchanged exclusively owned file")
    path.unlink()  # Failure must stop before the next database is allocated.
    if path.exists() or list(owned.iterdir()):
        raise ValueError("Temporary backup release did not finish; stopping sequential snapshot")


def _sequential_volume_plan(partial, output, expected_sha256, volume_bytes):
    """Validate standard ranges before the no-clobber final ZIP publication."""
    parts, whole, total = [], hashlib.sha256(), 0
    expected_size = partial.stat().st_size
    with partial.open("rb") as stream:
        while total < expected_size:
            size, value = 0, hashlib.sha256()
            while size < volume_bytes:
                block = stream.read(min(1024 * 1024, volume_bytes - size))
                if not block:
                    break
                whole.update(block)
                value.update(block)
                size += len(block)
            if not 0 < size < RELEASE_ASSET_LIMIT:
                raise ValueError("Snapshot range exceeds the Release asset limit")
            parts.append({"name": output.name + f".part{len(parts) + 1:02d}",
                          "bytes": size, "sha256": value.hexdigest()})
            total += size
        if stream.read(1):
            raise ValueError("Snapshot grew during sequential range verification")
    if total != expected_size or whole.hexdigest() != expected_sha256 or digest(partial) != expected_sha256:
        raise ValueError("Snapshot changed during sequential range verification")
    return _write_volume_artifacts(output, expected_sha256, parts, total)


def _verify_sequential_sources(root, selected, initial, source_sql, context):
    after, _ = inventory(root, include_context=context)
    if [(r,str(s),c) for r,s,c in after] != [(r,str(s),c) for r,s,c in selected]:
        raise ValueError("Project file set changed during snapshot; rerun after work settles")
    final_sql = {}
    for relative, source, _ in selected:
        _reject_reparse_ancestors(source)
        if relative in source_sql:
            final_sql[relative] = _database_source_bytes(source)
            if not _same_database_source_bytes(source_sql[relative], final_sql[relative]):
                raise ValueError("Database source or WAL bytes changed during ZIP creation: " + relative)
        elif _file_byte_fingerprint(source) != initial[relative]:
            raise ValueError("Source content changed after being archived: " + relative)
    return final_sql


def _build_sequential(root, output, *, context, volume_bytes, volume_manifest_only,
                      manifest_limit_bytes, fingerprint_memory_bytes,
                      sqlite_compression_plan=None, sqlite_compression_plan_sha256=None):
    if fingerprint_memory_bytes not in (None, SEQUENTIAL_SQLITE_MEMORY_BYTES) or isinstance(fingerprint_memory_bytes, bool):
        raise ValueError("Sequential SQLite backups require the 512 MiB memory-only fingerprint policy")
    memory_bytes = SEQUENTIAL_SQLITE_MEMORY_BYTES
    manifest_limit_bytes = SEQUENTIAL_MANIFEST_LIMIT_BYTES if manifest_limit_bytes is None else manifest_limit_bytes
    if (type(manifest_limit_bytes) is not int or not 0 < manifest_limit_bytes <= SEQUENTIAL_MANIFEST_LIMIT_BYTES
            or manifest_limit_bytes >= RELEASE_ASSET_LIMIT):
        raise ValueError("Sequential snapshot manifest limit must be at most 32 MiB and below the asset limit")
    if volume_manifest_only and volume_bytes is None:
        raise ValueError("Manifest-only publication requires an explicit volume size")
    if volume_bytes is not None:
        _validate_volume_bytes(volume_bytes)
        if not volume_manifest_only:
            raise ValueError("Sequential snapshot volumes require --volume-manifest-only to avoid storing all parts")
        if not re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_.-]{0,160}\.zip", Path(output).name):
            raise ValueError("Volume archives need a plain ASCII .zip filename")
    for path in (Path(root), Path(root) / "tmp", Path(output), Path(output).parent):
        _reject_reparse_ancestors(path)
    root, output = _windows_long_path(root), Path(output).resolve()
    partial = output.with_suffix(".zip.partial")
    if output.exists() or partial.exists() or partial.is_symlink():
        raise ValueError("Refusing to overwrite a prior snapshot")
    metadata = [MANIFEST, "SHA256SUMS.txt", "build-receipt.json", "build-receipt.json.partial"]
    if volume_bytes is not None:
        metadata += [VOLUME_MANIFEST, ASSEMBLY_SCRIPT]
    if any((output.parent / name).exists() or (output.parent / name).is_symlink() for name in metadata):
        raise ValueError("Sequential snapshot requires unused publication metadata targets")
    selected, excluded = inventory(root, include_context=context)
    initial, source_sql = {}, {}
    for relative, source, _ in selected:
        _reject_reparse_ancestors(source)
        if source.suffix.lower() in {".sqlite3", ".db"}:
            source_sql[relative] = _database_source_bytes(source)
            initial[relative] = {key:source_sql[relative]["database"][key] for key in ("bytes", "sha256")}
        else:
            initial[relative] = _file_byte_fingerprint(source)
    sql = sorted((row for row in selected if row[0] in source_sql), key=lambda row: (
        -sum(item.get("bytes", 0) for item in source_sql[row[0]].values()), row[0]))
    non_sql = [row for row in selected if row[0] not in source_sql]
    exact_plan, exact_proof, package_view = None, {}, None
    if sqlite_compression_plan is not None:
        from types import SimpleNamespace

        from sqlite_snapshot_plan import SCHEMA, load_sqlite_compression_plan
        package_view = SimpleNamespace(**globals())
        exact_plan = load_sqlite_compression_plan(root, sqlite_compression_plan,
            sqlite_compression_plan_sha256, package_view, context=context,
            selected=selected, initial=initial, source_sql=source_sql)
        by_name = {row[0]: row for row in sql}
        sql = [by_name[name] for name in exact_plan["sqlite_backup_order"]]
        exact_proof = {"sqlite_exact_compression_policy": SCHEMA,
            "sqlite_compression_plan_sha256": sqlite_compression_plan_sha256,
            "sqlite_exact_compression_members": {name: row["backup"] for name, row in exact_plan["databases"].items()},
            "sqlite_exact_compression_verification": "rebuilt bytes/SHA256/logical records and full deflate recount matched before member write; actual compressed bytes matched"}
    upper = {relative:sum(item.get("bytes", 0) for item in source_sql[relative].values()) for relative, _, _ in sql}
    output.parent.mkdir(parents=True, exist_ok=True)
    (root / "tmp").mkdir(exist_ok=True)
    # Unlike the legacy temporary-directory context, failed runs preserve their
    # incomplete partial and current owned backup for diagnosis. No recursive
    # cleanup can accidentally release an unverified member's only temp copy.
    owned = Path(tempfile.mkdtemp(prefix="github-sequential-", dir=root / "tmp"))
    _reject_reparse_ancestors(owned)
    entries, database_receipts, final_sql = [], {}, {}

    def scan(path, relative, expected):
        findings = secret_findings(path)
        if findings:
            report = {"path":relative, "rules":findings, "note":"Matched values are never printed or published."}
            (output.parent / "credential-review-blocker.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
            raise ValueError("Credential-like content requires review; snapshot not published: " + relative)
        if _file_byte_fingerprint(path) != expected:
            raise ValueError("File changed during credential scanning: " + relative)

    with zipfile.ZipFile(partial, "x", compression=zipfile.ZIP_DEFLATED, compresslevel=6, allowZip64=True) as archive:
        for index, (relative, source, kind) in enumerate(sql):
            _reject_reparse_ancestors(owned)
            if list(owned.iterdir()):
                raise ValueError("Another temporary backup is still live")
            if not _same_database_source_bytes(source_sql[relative], _database_source_bytes(source)):
                raise ValueError("Database source or WAL bytes changed before backup: " + relative)
            with closing(sqlite3.connect(_readonly_database_uri(source), uri=True)) as connection:
                connection.execute("PRAGMA query_only=ON")
                _configure_fingerprint_temp(connection, memory_bytes)
                logical_bytes = connection.execute("PRAGMA page_size").fetchone()[0] * connection.execute("PRAGMA page_count").fetchone()[0]
                if logical_bytes > upper[relative]:
                    raise ValueError("SQLite logical backup size exceeds its frozen DB+WAL upper bound")
            path = owned / f"database-{index}.sqlite3"
            database_receipts[relative] = backup_database(source, path, fingerprint_memory_bytes=memory_bytes)
            expected = _file_byte_fingerprint(path)
            if expected["bytes"] > upper[relative]:
                raise ValueError("SQLite backup exceeds its frozen DB+WAL upper bound")
            scan(path, relative, expected)
            if not _same_database_source_bytes(source_sql[relative], _database_source_bytes(source)):
                raise ValueError("Database source or WAL bytes changed during backup: " + relative)
            entry = {"path":relative, **expected, "channel":kind}
            if exact_plan is not None:
                from sqlite_snapshot_plan import verify_planned_backup
                planned = exact_plan["databases"][relative]
                verify_planned_backup(path, database_receipts[relative], planned, package_view)
                _write_sequential_member(archive, path, relative, expected,
                    compressed_limit=planned["backup"]["deflate_bytes"])
                info = archive.getinfo(relative)
                if (info.compress_type != zipfile.ZIP_DEFLATED or info.file_size != expected["bytes"]
                        or info.compress_size != planned["backup"]["deflate_bytes"]):
                    raise ValueError("SQLite ZIP member compressed bytes differ from its exact plan")
            else:
                _write_sequential_member(archive, path, relative, expected)
            _verify_zip_member(archive, entry)
            if not _same_database_source_bytes(source_sql[relative], _database_source_bytes(source)):
                raise ValueError("Database source or WAL bytes changed during member verification: " + relative)
            _release_owned_backup(path, owned, expected)
            entries.append(entry)
        for relative, source, kind in non_sql:
            expected = initial[relative]
            if _file_byte_fingerprint(source) != expected:
                raise ValueError("Source changed after the initial full-inventory freeze: " + relative)
            scan(source, relative, expected)
            _write_sequential_member(archive, source, relative, expected)
            if _file_byte_fingerprint(source) != expected:
                raise ValueError("File changed during packaging: " + relative)
            entries.append({"path":relative, **expected, "channel":kind})
        entries.sort(key=lambda item:item["path"])
        manifest = {"schema_version":"github-private-project-snapshot-v1", "created_at":datetime.now(timezone.utc).isoformat(),
            "repository":"50pac/viewpoint-research-workbench", "files":entries, "excluded":excluded,
            "sqlite_backups":database_receipts, "sqlite_source_byte_fingerprints":source_sql,
            "sqlite_backup_mode":SEQUENTIAL_SQLITE_MODE, "sqlite_backup_order":[row[0] for row in sql],
            "sqlite_backup_upper_bytes":upper,
            "sqlite_empty_wal_rule":"Absent WAL and verified zero-byte WAL are equivalent; nonempty WAL changes are rejected.",
            "source_control":"git files are versioned; runtime files are restored from this private snapshot",
            "credential_scan":"private key/provider token/JWT patterns; never share per-device login credentials",
            "history":"No source originals or archived results are rewritten. Database physical bytes may differ after a verified SQLite backup."}
        manifest.update(exact_proof)
        encoded_manifest = json.dumps(manifest, ensure_ascii=False, indent=2).encode("utf-8")
        if len(encoded_manifest) > manifest_limit_bytes:
            raise ValueError("Snapshot manifest exceeds the explicit publication metadata limit")
        archive.writestr(MANIFEST, encoded_manifest)
    with zipfile.ZipFile(partial) as archive:
        names = archive.namelist()
        if (archive.testzip() is not None or len(names) != len(entries) + 1
                or set(names) != {entry["path"] for entry in entries} | {MANIFEST}
                or archive.read(MANIFEST) != encoded_manifest):
            raise ValueError("ZIP CRC, manifest or exact file-set verification failed")
        for entry in entries:
            _verify_zip_member(archive, entry)
    final_sql = _verify_sequential_sources(root, selected, initial, source_sql, context)
    if volume_bytes is None and partial.stat().st_size >= RELEASE_ASSET_LIMIT:
        raise ValueError("Snapshot exceeds GitHub Release asset limit; rerun with --volume-size-mib 64")
    fingerprint = digest(partial)
    volumes = _sequential_volume_plan(partial, output, fingerprint, volume_bytes) if volume_bytes is not None else None
    # Range verification can be long. Do not certify the earlier source check
    # as final if an original changed while the ZIP ranges were being read.
    final_sql = _verify_sequential_sources(root, selected, initial, source_sql, context)
    if exact_plan is not None:
        _reject_reparse_ancestors(sqlite_compression_plan)
        if digest(sqlite_compression_plan) != sqlite_compression_plan_sha256:
            raise ValueError("Exact SQLite compression plan changed during the build")
    # Publish external metadata only after source and whole-ZIP checks. Existing
    # metadata is never overwritten, including metadata from another ZIP name.
    with (output.parent / MANIFEST).open("xb") as stream:
        stream.write(encoded_manifest)
    if (output.parent / MANIFEST).read_bytes() != encoded_manifest:
        raise ValueError("External snapshot manifest differs from the verified ZIP")
    with (output.parent / "SHA256SUMS.txt").open("x", encoding="utf-8") as stream:
        stream.write(f"{fingerprint}  {output.name}\n")
    _reject_reparse_ancestors(owned)
    owned.rmdir()  # All released backups are gone; never recursively remove.
    if digest(partial) != fingerprint:
        raise ValueError("Snapshot changed after whole-ZIP verification")
    receipt = {"zip":str(output), "bytes":partial.stat().st_size, "sha256":fingerprint, "files":len(entries),
        "git_files":sum(e["channel"] == "git" for e in entries), "runtime_files":sum(e["channel"] == "runtime" for e in entries),
        "sqlite_backups":len(sql), "uncompressed_bytes":sum(e["bytes"] for e in entries),
        "secret_pattern_findings":0, "zip_crc":"passed", "file_set":"passed", "zip_member_sha256":"passed",
        "sqlite_backup_mode":SEQUENTIAL_SQLITE_MODE, "sqlite_backup_order":[row[0] for row in sql],
        "sqlite_backup_upper_bytes":upper, "live_backup_max":1 if sql else 0,
        "immediate_member_verification":True,
        "sqlite_immediate_member_verification":"same-writer EOF size/SHA256/CRC passed before temporary backup release",
        "all_source_initial_byte_verification":"all selected sources frozen before backup; final SHA256 passed",
        "sqlite_fingerprint_temp":{"storage":"memory", "heap_limit_bytes":memory_bytes},
        "sqlite_source_byte_verification":"before/after DB+WAL SHA256 passed; empty WAL equivalence",
        "sqlite_source_final_byte_fingerprints":final_sql}
    receipt.update(exact_proof)
    if volumes is not None:
        receipt.update({"publication_mode":"volumes", "volume_bytes":volume_bytes,
            "volume_count":len(volumes["parts"]), "volume_manifest":VOLUME_MANIFEST,
            "release_asset_limit_bytes":RELEASE_ASSET_LIMIT, "volume_verification":"per-part and reconstructed ZIP SHA256 passed",
            "volume_storage":"zip_ranges"})
    receipt_path = output.parent / "build-receipt.json"
    pending_receipt = output.parent / "build-receipt.json.partial"
    encoded_receipt = json.dumps(receipt, ensure_ascii=False, indent=2).encode("utf-8")
    with pending_receipt.open("xb") as stream:
        stream.write(encoded_receipt)
        stream.flush()
        os.fsync(stream.fileno())
    if pending_receipt.read_bytes() != encoded_receipt:
        raise ValueError("Sequential snapshot receipt failed write verification")
    published_identities = {
        output:(partial.stat().st_dev, partial.stat().st_ino, {"bytes":partial.stat().st_size, "sha256":fingerprint}),
        receipt_path:(pending_receipt.stat().st_dev, pending_receipt.stat().st_ino,
                      {"bytes":len(encoded_receipt), "sha256":hashlib.sha256(encoded_receipt).hexdigest()}),
    }
    try:
        _publish_new_file(partial, output)
        if digest(output) != fingerprint:
            raise ValueError("Published snapshot differs from the verified ZIP")
        _publish_new_file(pending_receipt, receipt_path)
    except BaseException:
        # Revert only this invocation's new artifacts to their vacant partial
        # names. Keep bytes for diagnosis; never delete or overwrite releases.
        for final, pending in ((receipt_path,pending_receipt),(output,partial)):
            if pending.exists() or not final.exists():
                continue
            _reject_reparse_ancestors(final)
            device, inode, expected = published_identities[final]
            actual = final.stat()
            if ((actual.st_dev,actual.st_ino) != (device,inode)
                    or _file_byte_fingerprint(final) != expected):
                raise ValueError("Publication failed; artifact ownership or SHA256 changed, so it was left untouched")
            _publish_new_file(final,pending)
        raise
    return receipt


def build(root, output, *, context=False, volume_bytes=None, volume_manifest_only=False,
          manifest_limit_bytes=None, fingerprint_memory_bytes=None, sequential_sqlite_backups=False,
          sqlite_compression_plan=None, sqlite_compression_plan_sha256=None):
    if type(sequential_sqlite_backups) is not bool:
        raise ValueError("Sequential SQLite backup mode must be explicitly enabled with a boolean")
    if ((sqlite_compression_plan is None) != (sqlite_compression_plan_sha256 is None)
            or sqlite_compression_plan is not None and not sequential_sqlite_backups):
        raise ValueError("An exact SQLite compression plan and trusted SHA256 require each other and sequential mode")
    if sqlite_compression_plan is not None:
        if (not isinstance(sqlite_compression_plan_sha256, str)
                or not re.fullmatch(r"[0-9a-f]{64}", sqlite_compression_plan_sha256)):
            raise ValueError("Exact SQLite compression requires an independently pinned plan SHA256")
        sqlite_compression_plan = Path(sqlite_compression_plan)
    if sequential_sqlite_backups:
        return _build_sequential(root, output, context=context, volume_bytes=volume_bytes,
            volume_manifest_only=volume_manifest_only, manifest_limit_bytes=manifest_limit_bytes,
            fingerprint_memory_bytes=fingerprint_memory_bytes,
            sqlite_compression_plan=sqlite_compression_plan,
            sqlite_compression_plan_sha256=sqlite_compression_plan_sha256)
    if fingerprint_memory_bytes is not None and (type(fingerprint_memory_bytes) is not int or fingerprint_memory_bytes <= 0):
        raise ValueError("SQLite fingerprint heap limit must be a positive byte count")
    if manifest_limit_bytes is not None and (type(manifest_limit_bytes) is not int or not 0 < manifest_limit_bytes < RELEASE_ASSET_LIMIT):
        raise ValueError("Manifest limit must be a positive byte count below the asset limit")
    if volume_manifest_only and volume_bytes is None:
        raise ValueError("Manifest-only publication requires an explicit volume size")
    if volume_bytes is not None:
        _validate_volume_bytes(volume_bytes)
    root, output = _windows_long_path(root), output.resolve()
    if output.exists() or output.with_suffix(".zip.partial").exists():
        raise ValueError("Refusing to overwrite a prior snapshot")
    selected, excluded = inventory(root, include_context=context)
    output.parent.mkdir(parents=True, exist_ok=True)
    partial = output.with_suffix(".zip.partial")
    entries, database_receipts = [], {}
    database_final_source_bytes = {}
    database_source_bytes = {relative: _database_source_bytes(source) for relative, source, _ in selected
                             if source.suffix.lower() in {".sqlite3", ".db"}}
    with tempfile.TemporaryDirectory(prefix="github-snapshot-", dir=root / "tmp") as temporary:
        temporary = Path(temporary)
        prepared = []
        for index, (relative, source, kind) in enumerate(selected):
            path = source
            if source.suffix.lower() in {".sqlite3", ".db"}:
                path = temporary / f"database-{index}.sqlite3"
                database_receipts[relative] = (backup_database(source, path) if fingerprint_memory_bytes is None else
                    backup_database(source, path, fingerprint_memory_bytes=fingerprint_memory_bytes))
            findings = secret_findings(path)
            if findings:
                report = {"path": relative, "rules": findings, "note": "Matched values are never printed or published."}
                (output.parent / "credential-review-blocker.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
                raise ValueError("Credential-like content requires review; snapshot not published: " + relative)
            fingerprint = digest(path)
            entries.append({"path": relative, "bytes": path.stat().st_size, "sha256": fingerprint, "channel": kind})
            prepared.append((relative, source, path, fingerprint))
            if (index + 1) % 500 == 0:
                print(json.dumps({"prepared": index + 1, "total": len(selected)}), flush=True)
        # Finish every SQL ORDER BY fingerprint before a ZIP coexists with all
        # backups. Under the opt-in policy, temporary sorting is memory-only
        # and SQLite's process heap is hard-limited; exhaustion fails safely.
        for relative, source, path, _ in prepared:
            if path != source:
                with closing(sqlite3.connect(_readonly_database_uri(source), uri=True)) as connection:
                    connection.execute("PRAGMA query_only=ON")
                    _configure_fingerprint_temp(connection, fingerprint_memory_bytes)
                    if database_fingerprint(connection) != database_receipts[relative]:
                        raise ValueError("Database changed after its verified backup: " + relative)
                if not _same_database_source_bytes(database_source_bytes[relative], _database_source_bytes(source)):
                    raise ValueError("Database source or WAL bytes changed before ZIP creation: " + relative)
        manifest = {"schema_version": "github-private-project-snapshot-v1", "created_at": datetime.now(timezone.utc).isoformat(),
            "repository": "50pac/viewpoint-research-workbench", "files": entries, "excluded": excluded,
            "sqlite_backups": database_receipts, "sqlite_source_byte_fingerprints": database_source_bytes,
            "sqlite_empty_wal_rule": "Absent WAL and verified zero-byte WAL are equivalent; nonempty WAL changes are rejected.", "source_control": "git files are versioned; runtime files are restored from this private snapshot",
            "credential_scan": "private key/provider token/JWT patterns; never share per-device login credentials",
            "history": "No source originals or archived results are rewritten. Database physical bytes may differ after a verified SQLite backup."}
        encoded_manifest = json.dumps(manifest, ensure_ascii=False, indent=2).encode("utf-8")
        if manifest_limit_bytes is not None and len(encoded_manifest) > manifest_limit_bytes:
            raise ValueError("Snapshot manifest exceeds the explicit publication metadata limit")
        with zipfile.ZipFile(partial, "x", compression=zipfile.ZIP_DEFLATED, compresslevel=6, allowZip64=True) as archive:
            for index, (relative, source, path, expected) in enumerate(prepared):
                archive.write(path, relative)
                if digest(path) != expected or path == source and digest(source) != expected:
                    raise ValueError("File changed during packaging: " + relative)
                if (index + 1) % 1000 == 0:
                    print(json.dumps({"archived": index + 1, "total": len(prepared)}), flush=True)
            archive.writestr(MANIFEST, encoded_manifest)
        with zipfile.ZipFile(partial) as archive:
            if archive.testzip() is not None or set(archive.namelist()) != {entry["path"] for entry in entries} | {MANIFEST}:
                raise ValueError("ZIP CRC or exact file-set verification failed")
            for entry in entries:
                fingerprint, size = hashlib.sha256(), 0
                with archive.open(entry["path"]) as member:
                    for block in iter(lambda: member.read(1024 * 1024), b""):
                        fingerprint.update(block)
                        size += len(block)
                if size != entry["bytes"] or fingerprint.hexdigest() != entry["sha256"]:
                    raise ValueError("ZIP member size or SHA256 verification failed: " + entry["path"])
        # A second inventory makes a late-added source or evidence file visible.
        after, _ = inventory(root, include_context=context)
        if [(r, str(s), c) for r, s, c in after] != [(r, str(s), c) for r, s, c in selected]:
            raise ValueError("Project file set changed during snapshot; rerun after work settles")
        for relative, source, path, expected in prepared:
            if path == source:
                if digest(source) != expected:
                    raise ValueError("Source content changed after being archived: " + relative)
            else:
                final_bytes = _database_source_bytes(source)
                if not _same_database_source_bytes(database_source_bytes[relative], final_bytes):
                    # Logical source/copy equality was proved before writing ZIP;
                    # unchanged commit bytes preserve it without late SQL sorting.
                    raise ValueError("Database source or WAL bytes changed during ZIP creation: " + relative)
                database_final_source_bytes[relative] = final_bytes
        if volume_bytes is None and partial.stat().st_size >= RELEASE_ASSET_LIMIT:
            raise ValueError("Snapshot exceeds GitHub Release asset limit; rerun with --volume-size-mib 64")
        _publish_new_file(partial, output)
    (output.parent / MANIFEST).write_bytes(encoded_manifest)
    sha = digest(output)
    (output.parent / "SHA256SUMS.txt").write_text(f"{sha}  {output.name}\n", encoding="utf-8")
    receipt = {"zip": str(output), "bytes": output.stat().st_size, "sha256": sha, "files": len(entries),
        "git_files": sum(e["channel"] == "git" for e in entries), "runtime_files": sum(e["channel"] == "runtime" for e in entries),
        "sqlite_backups": len(database_receipts), "uncompressed_bytes": sum(e["bytes"] for e in entries),
        "secret_pattern_findings": 0, "zip_crc": "passed", "file_set": "passed", "zip_member_sha256": "passed",
        "sqlite_fingerprint_temp": {"storage": "memory", "heap_limit_bytes": fingerprint_memory_bytes}
            if fingerprint_memory_bytes is not None else {"storage": "sqlite_default"},
        "sqlite_source_byte_verification": "before/after DB+WAL SHA256 passed; empty WAL equivalence",
        "sqlite_source_final_byte_fingerprints": database_final_source_bytes}
    if volume_bytes is not None:
        prepare = plan_snapshot_volumes if volume_manifest_only else prepare_snapshot_volumes
        volumes = prepare(output, sha, volume_bytes=volume_bytes)
        receipt.update({"publication_mode": "volumes", "volume_bytes": volume_bytes,
                        "volume_count": len(volumes["parts"]), "volume_manifest": VOLUME_MANIFEST,
                        "release_asset_limit_bytes": RELEASE_ASSET_LIMIT,
                        "volume_verification": "per-part and reconstructed ZIP SHA256 passed",
                        "volume_storage": "zip_ranges" if volume_manifest_only else "materialized_parts"})
    (output.parent / "build-receipt.json").write_text(json.dumps(receipt, ensure_ascii=False, indent=2), encoding="utf-8")
    return receipt


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--include-project-context", action="store_true")
    parser.add_argument("--volume-size-mib", type=int,
                        help="Prepare verified Release volumes (for example 64); the full ZIP may exceed 2 GiB")
    parser.add_argument("--volume-manifest-only", action="store_true",
                        help="Verify ZIP ranges and write standard volume metadata without saving all parts")
    parser.add_argument("--manifest-limit-mib", type=int, help="Optional explicit upper bound for snapshot manifest size")
    parser.add_argument("--sqlite-temp-memory-mib", type=int,
                        help="Optional memory-only SQLite fingerprint sorting with a process heap hard limit")
    parser.add_argument("--sequential-sqlite-backups", action="store_true",
                        help="Opt-in single-backup mode; requires 512 MiB SQLite memory and manifest-only volumes")
    parser.add_argument("--sqlite-compression-plan", type=Path,
                        help="Optional source-bound exact SQLite compression plan; sequential mode only")
    parser.add_argument("--sqlite-compression-plan-sha256",
                        help="Independently pinned SHA256 returned when the exact plan was created")
    args = parser.parse_args()
    volume_bytes = args.volume_size_mib * 1024**2 if args.volume_size_mib is not None else None
    (ROOT / "tmp").mkdir(exist_ok=True)
    print(json.dumps(build(ROOT, args.output, context=args.include_project_context,
                           volume_bytes=volume_bytes, volume_manifest_only=args.volume_manifest_only,
                           manifest_limit_bytes=args.manifest_limit_mib * 1024**2 if args.manifest_limit_mib is not None else None,
                           fingerprint_memory_bytes=args.sqlite_temp_memory_mib * 1024**2 if args.sqlite_temp_memory_mib is not None else None,
                           sequential_sqlite_backups=args.sequential_sqlite_backups,
                           sqlite_compression_plan=args.sqlite_compression_plan,
                           sqlite_compression_plan_sha256=args.sqlite_compression_plan_sha256),
                     ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
