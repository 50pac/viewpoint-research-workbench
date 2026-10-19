"""Snapshot the development project, then create a complete, credential-free ZIP."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import sqlite3
import zipfile
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
MANIFEST = "交接/文件清单.json"
SKIP_DIRS = {".venv", "__pycache__", ".pytest_cache", ".ruff_cache", ".cache", "tmp",
             ".git", ".codex", ".agents", "node_modules"}
SENSITIVE_NAMES = {"auth.json", "credentials.json", "credentials", "cookies.txt", "cookies.json"}
SECRET_PATTERNS = {
    "private_key": re.compile(rb"-----BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY-----"),
    "provider_key": re.compile(rb"(?:sk-[A-Za-z0-9_-]{24,}|gh[pousr]_[A-Za-z0-9]{24,})"),
    "jwt": re.compile(rb"eyJ[A-Za-z0-9_-]{20,}\.[A-Za-z0-9_-]{15,}\.[A-Za-z0-9_-]{15,}"),
}


def digest(path: Path) -> str:
    result = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            result.update(block)
    return result.hexdigest()


def write_json(path: Path, value) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def skip_directory(relative: Path) -> str | None:
    name = relative.name
    if name in SKIP_DIRS:
        return "rebuildable environment, cache, local account configuration or temporary work"
    if name.startswith(("pytest-", "tmp-", "review-interrupted-save-fixed-")) or "-tests-" in name:
        return "test temporary directory; durable test reports are retained"
    if relative.as_posix() == "outputs/claude-windows-starter-20261015":
        return "unrelated software starter kit"
    return None


def skip_file(relative: Path) -> str | None:
    name = relative.name.lower()
    if name in SENSITIVE_NAMES or name == ".env" or name.startswith(".env."):
        return "local account or environment configuration"
    if name == "service.lock" or name.endswith((".pid", ".pyc", ".pyo", ".tmp", ".partial")):
        return "process state or temporary file"
    if name.endswith((".sqlite3-wal", ".sqlite3-shm", ".sqlite3-journal")):
        return "SQLite sidecar merged through the backup API"
    if relative.parts[0] == "outputs" and (
        name.startswith("观点变迁档案_完整开发交接_") or "claude_windows_" in name
    ):
        return "handoff output itself or unrelated software starter kit"
    return None


def database_content(connection: sqlite3.Connection) -> dict:
    result = {}
    tables = [row[0] for row in connection.execute(
        "SELECT name FROM sqlite_master WHERE type='table' ORDER BY name"
    )]
    for table in tables:
        quoted = '"' + table.replace('"', '""') + '"'
        rows = connection.execute(f"SELECT * FROM {quoted} ORDER BY rowid").fetchall()
        encoded = json.dumps(rows, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        result[table] = {"rows": len(rows), "logical_sha256": hashlib.sha256(encoded).hexdigest()}
    return result


def backup_database(source: Path, target: Path) -> dict:
    with sqlite3.connect(source.as_uri() + "?mode=ro", uri=True) as original:
        active = original.execute("SELECT COUNT(*) FROM runs WHERE status IN ('queued','running')").fetchone()[0]
        if active:
            raise ValueError(f"Active analysis would make this snapshot incomplete: {source.name}")
        before = database_content(original)
        with sqlite3.connect(target) as copied:
            original.backup(copied)
            copied.execute("PRAGMA journal_mode=DELETE")
            integrity = copied.execute("PRAGMA integrity_check").fetchone()[0]
            same = database_content(copied) == before == database_content(original)
        if integrity != "ok" or not same:
            raise ValueError(f"SQLite backup failed logical verification: {source.name}")
    return {"method": "sqlite-backup", "integrity": integrity, "logical_content": before}


def secret_hits(data: bytes) -> list[str]:
    return [name for name, pattern in SECRET_PATTERNS.items() if pattern.search(data)]


def scan_file(path: Path) -> list[dict]:
    """Report only rule and member names, never matched credential values."""
    result = [{"member": None, "rule": rule} for rule in secret_hits(path.read_bytes())]
    if path.suffix.lower() in {".zip", ".xlsx"}:
        with zipfile.ZipFile(path) as archive:
            for member in archive.infolist():
                if member.is_dir():
                    continue
                if member.file_size > 100 * 1024 * 1024:
                    raise ValueError(f"Oversized nested member requires review: {path.name}")
                result.extend({"member": member.filename, "rule": rule}
                              for rule in secret_hits(archive.read(member)))
    return result


def build(output: Path, staging: Path, review_files: list[Path]) -> dict:
    output, staging = output.resolve(), staging.resolve()
    if not output.is_relative_to(ROOT) or not staging.is_relative_to(ROOT / "tmp"):
        raise ValueError("Output must be in the project and staging must be under project/tmp")
    partial = output.with_suffix(output.suffix + ".partial")
    if output.exists() or partial.exists() or staging.exists():
        raise ValueError("Refusing to overwrite a previous package, temporary archive or staging directory")
    staging.mkdir(parents=True)
    project = staging / "观点变迁档案"
    project.mkdir()
    excluded, backups, copied_hashes, pending = [], {}, {}, []

    def record_exclusion(path: Path, reason: str) -> None:
        excluded.append({"path": path.as_posix(), "reason": reason})

    def walk_error(error: OSError) -> None:
        raise error

    for base, directories, files in os.walk(ROOT, onerror=walk_error):
        base = Path(base)
        retained = []
        for name in sorted(directories):
            path = base / name
            relative = path.relative_to(ROOT)
            reason = skip_directory(relative)
            if path.is_symlink() or path.is_junction():
                reason = "external or linked directory is not followed"
            if reason:
                record_exclusion(relative, reason)
            else:
                retained.append(name)
        directories[:] = retained
        for name in sorted(files):
            source = base / name
            relative = source.relative_to(ROOT)
            reason = skip_file(relative)
            if source.is_symlink():
                reason = "linked file is not followed"
            if reason:
                record_exclusion(relative, reason)
                continue
            target = project / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            if source.suffix == ".sqlite3":
                backups[relative.as_posix()] = backup_database(source, target)
            else:
                original_hash = digest(source)
                shutil.copy2(source, target)
                if digest(target) != original_hash or digest(source) != original_hash:
                    raise ValueError(f"File changed during snapshot: {relative}")
                copied_hashes[relative.as_posix()] = original_hash

    for source in review_files:
        source = source.resolve(strict=True)
        target = project / "交接/待处理审核" / source.name
        if target.exists():
            raise ValueError("Duplicate pending review filename")
        target.parent.mkdir(parents=True, exist_ok=True)
        original_hash = digest(source)
        shutil.copy2(source, target)
        if digest(target) != original_hash or digest(source) != original_hash:
            raise ValueError("Pending review file changed while copying")
        pending.append({"name": source.name, "path": target.relative_to(project).as_posix(),
                        "sha256": original_hash, "state": "copied_only_not_imported"})

    # Generated build reports are separate from the immutable historical source evidence.
    scope = {"created_at": datetime.now(timezone.utc).isoformat(),
             "included": "source, dependencies, local documents, databases, results and durable audit evidence",
             "excluded": excluded, "sqlite_backups": backups, "pending_review": pending,
             "credential_scan": "known private-key/provider-key/JWT patterns including nested ZIP/XLSX members",
             "credential_scan_limit": "pattern scan is not a guarantee that arbitrary sensitive prose is absent",
             "machine_path_note": "Historical logs retain old paths as evidence; current financial config is relative."}
    write_json(project / "交接/打包范围.json", scope)
    issues = []
    for path in sorted(project.rglob("*")):
        if path.is_file():
            issues.extend({"path": path.relative_to(project).as_posix(), **issue} for issue in scan_file(path))
    if issues:
        write_json(staging / "credential-pattern-findings.json", issues)
        raise ValueError("Credential-like patterns require review; no ZIP was published")
    # Check source files again after the entire copy, so a late edit cannot silently enter the bundle.
    for relative, expected in copied_hashes.items():
        if digest(ROOT / relative) != expected:
            raise ValueError(f"Source changed during packaging: {relative}")
    entries = [{"path": p.relative_to(project).as_posix(), "bytes": p.stat().st_size,
                "sha256": digest(p)} for p in sorted(project.rglob("*"))
               if p.is_file() and p.relative_to(project).as_posix() != MANIFEST]
    manifest = {"schema": "development-handoff-v1", "created_at": scope["created_at"],
                "manifest_excludes_itself": True, "files": entries}
    write_json(project / MANIFEST, manifest)
    output.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(partial, "x", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as archive:
        for path in sorted(project.rglob("*")):
            if path.is_file():
                archive.write(path, path.relative_to(staging).as_posix())
    with zipfile.ZipFile(partial) as archive:
        if archive.testzip() is not None:
            raise ValueError("ZIP CRC verification failed")
    if os.name == "nt":
        # Windows rename is atomic and refuses an existing destination; hard links may be denied.
        os.rename(partial, output)
    else:
        os.link(partial, output)
        partial.unlink()
    result = {"zip": output.relative_to(ROOT).as_posix(), "bytes": output.stat().st_size,
              "sha256": digest(output), "files": len(entries) + 1,
              "uncompressed_bytes": sum(e["bytes"] for e in entries),
              "sqlite_backups": len(backups), "pending_review": pending,
              "secret_pattern_findings": 0, "zip_crc": "passed",
              "staged_project": project.relative_to(ROOT).as_posix()}
    write_json(output.with_suffix(".build.json"), result)
    return result


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--staging", type=Path, required=True)
    parser.add_argument("--review-file", type=Path, action="append", default=[])
    args = parser.parse_args()
    print(json.dumps(build(args.output, args.staging, args.review_file), ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
