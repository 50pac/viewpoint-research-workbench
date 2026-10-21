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

ROOT = Path(__file__).resolve().parents[1]
MANIFEST = "snapshot-manifest.json"
GIT_DIRS = {"src", "scripts", "tests", "docs", ".github", ".streamlit", "project-materials"}
GIT_DATA = {"data/sample_manifest.json", "data/pairing_checks.json"}
ACCOUNT_FILES = {"auth.json", "credentials.json", "credentials", "cookies.txt", "cookies.json", "secrets.toml"}
RELEASE_ASSET_LIMIT = 2 * 1024**3
VOLUME_MANIFEST = "snapshot-volumes.json"
ASSEMBLY_SCRIPT = "assemble_snapshot.py"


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
    connection.execute("PRAGMA threads=0")
    if not storage or storage[0] != 2 or not limit or not 0 < limit[0] <= memory_bytes:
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


def build(root, output, *, context=False, volume_bytes=None, volume_manifest_only=False,
          manifest_limit_bytes=None, fingerprint_memory_bytes=None):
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
    args = parser.parse_args()
    volume_bytes = args.volume_size_mib * 1024**2 if args.volume_size_mib is not None else None
    (ROOT / "tmp").mkdir(exist_ok=True)
    print(json.dumps(build(ROOT, args.output, context=args.include_project_context,
                           volume_bytes=volume_bytes, volume_manifest_only=args.volume_manifest_only,
                           manifest_limit_bytes=args.manifest_limit_mib * 1024**2 if args.manifest_limit_mib is not None else None,
                           fingerprint_memory_bytes=args.sqlite_temp_memory_mib * 1024**2 if args.sqlite_temp_memory_mib is not None else None),
                     ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
