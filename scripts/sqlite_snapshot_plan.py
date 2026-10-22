"""Measure exact, source-bound SQLite backup compression one database at a time.

This helper never controls the service. Its CLI requires the caller's explicit
stopped/idle acknowledgement; byte stability and existing backup guards remain
mandatory. Only temporary copies made by this invocation may be released.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import shutil
import sqlite3
import sys
import tempfile
import zipfile
import zlib
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path

SCHEMA = "workbench-sqlite-exact-compression-plan-v1"
COMPRESSION = "zip-raw-deflate-level6-no-flush-1MiB-Z_FINISH-v1"
CHUNK_BYTES = 1024 * 1024
MEMORY_BYTES = 512 * 1024**2
MAX_JSON_BYTES = 32 * 1024**2
MARGIN_BYTES = 512 * 1024**2
SHA = re.compile(r"[0-9a-f]{64}")


def _canonical_root(root):
    value = str(root)
    if value.startswith("\\\\?\\UNC\\"):
        value = "\\\\" + value[8:]
    elif value.startswith("\\\\?\\"):
        value = value[4:]
    return Path(value).resolve()


def _integer(value, name, *, positive=False):
    if type(value) is not int or not (0 < value if positive else 0 <= value) or value >= 2**63:
        raise ValueError("Invalid exact SQLite plan integer: " + name)
    return value


def _fingerprint(value, name):
    if (not isinstance(value, dict) or set(value) != {"bytes", "sha256"}
            or not isinstance(value["sha256"], str) or not SHA.fullmatch(value["sha256"])):
        raise ValueError("Invalid exact SQLite byte fingerprint: " + name)
    _integer(value["bytes"], name)


def environment(package):
    """Pin the actual engines and code that count and write the same stream."""
    with closing(sqlite3.connect(":memory:")) as connection:
        sqlite_id = connection.execute("SELECT sqlite_source_id()").fetchone()[0]
        options = sorted(row[0] for row in connection.execute("PRAGMA compile_options"))
    return {"python": sys.version, "sqlite_version": sqlite3.sqlite_version,
        "sqlite_source_id": sqlite_id, "sqlite_compile_options": options,
        "zlib_runtime": zlib.ZLIB_RUNTIME_VERSION, "zlib_compile": zlib.ZLIB_VERSION,
        "zipfile_sha256": package.digest(Path(zipfile.__file__)),
        "packager_sha256": package.digest(Path(package.__file__)),
        "planner_sha256": package.digest(Path(__file__)),
        "compression": COMPRESSION, "method": zipfile.ZIP_DEFLATED, "level": 6,
        "chunk_bytes": CHUNK_BYTES, "wbits": -15, "flush": "Z_FINISH",
        "sqlite_fingerprint_temp": {"storage": "memory", "heap_limit_bytes": MEMORY_BYTES}}


def raw_deflate_fingerprint(path, package):
    """Count a complete raw stream without storing compressed output."""
    package._reject_reparse_ancestors(path)
    before = path.stat()
    encoder = zipfile._get_compressor(zipfile.ZIP_DEFLATED, 6)
    value, size, compressed = hashlib.sha256(), 0, 0
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(CHUNK_BYTES), b""):
            value.update(block)
            size += len(block)
            compressed += len(encoder.compress(block))
    compressed += len(encoder.flush(zlib.Z_FINISH))
    after = path.stat()
    if ((before.st_dev, before.st_ino, before.st_size, before.st_mtime_ns)
            != (after.st_dev, after.st_ino, after.st_size, after.st_mtime_ns) or size != after.st_size):
        raise ValueError("SQLite backup changed during complete compression count")
    return {"bytes": size, "sha256": value.hexdigest(), "deflate_bytes": compressed}


class BoundedCompressor:
    """Refuse compressed output before writing beyond the proven member cap."""
    def __init__(self, compressor, limit):
        self.compressor = compressor
        self.limit = _integer(limit, "member compressed limit", positive=True)
        self.written = 0

    def _bounded(self, data):
        if self.written + len(data) > self.limit:
            raise ValueError("SQLite member would exceed its exact compressed bound")
        self.written += len(data)
        return data

    def compress(self, data):
        return self._bounded(self.compressor.compress(data))

    def flush(self):
        return self._bounded(self.compressor.flush())


def _inventory(package, root, context):
    selected, _ = package.inventory(package._windows_long_path(root), include_context=context)
    rows = [{"path": name, "channel": channel, "sqlite": path.suffix.lower() in {".sqlite3", ".db"}}
            for name, path, channel in selected]
    return selected, rows


def freeze_sources(package, selected):
    initial, sql = {}, {}
    for name, source, _ in selected:
        package._reject_reparse_ancestors(source)
        if source.suffix.lower() in {".db", ".sqlite3"}:
            sql[name] = package._database_source_bytes(source)
            initial[name] = {key: sql[name]["database"][key] for key in ("bytes", "sha256")}
        else:
            initial[name] = package._file_byte_fingerprint(source)
    return initial, sql


def page_information(package, source):
    with closing(sqlite3.connect(package._readonly_database_uri(source), uri=True, timeout=30)) as connection:
        connection.execute("PRAGMA query_only=ON")
        package._configure_fingerprint_temp(connection, MEMORY_BYTES)
        size = connection.execute("PRAGMA page_size").fetchone()[0]
        count = connection.execute("PRAGMA page_count").fetchone()[0]
    return {"page_size": size, "page_count": count, "logical_bytes": size * count}


def _validate_source_states(package, planned, actual):
    if not isinstance(planned, dict) or set(planned) != set(actual):
        raise ValueError("Exact SQLite plan must cover every selected database and WAL")
    for name, states in planned.items():
        if not isinstance(states, dict) or set(states) != {"database", "wal"}:
            raise ValueError("Invalid exact SQLite source state")
        for role, value in states.items():
            if not isinstance(value, dict) or type(value.get("exists")) is not bool:
                raise ValueError("Invalid exact SQLite source existence")
            if value["exists"]:
                _fingerprint({key: value.get(key) for key in ("bytes", "sha256")}, name)
                if set(value) != {"exists", "bytes", "sha256"}:
                    raise ValueError("Invalid exact SQLite source fields")
            elif set(value) != {"exists"} or role == "database":
                raise ValueError("Missing exact SQLite database source")
        if not package._same_database_source_bytes(states, actual[name]):
            raise ValueError("Database or WAL changed since the exact compression plan: " + name)


def _validate_records(plan, package, root, context, selected, initial, source_sql):
    _, rows = _inventory(package, root, context)
    if (plan.get("schema_version") != SCHEMA or plan.get("root") != str(_canonical_root(root))
            or type(plan.get("include_context")) is not bool or plan["include_context"] != context
            or plan.get("environment") != environment(package) or plan.get("selected_files") != rows):
        raise ValueError("Exact SQLite plan environment, context or complete inventory differs")
    if [(name, str(path), kind) for name, path, kind in selected] != [
            (name, str(path), kind) for name, path, kind in _inventory(package, root, context)[0]]:
        raise ValueError("Source inventory changed while validating exact SQLite plan")
    versions = plan.get("source_versions")
    if not isinstance(versions, dict) or set(versions) != set(initial):
        raise ValueError("Exact SQLite plan must freeze all selected file versions")
    for name, value in versions.items():
        _fingerprint(value, name)
    if versions != initial:
        raise ValueError("Selected source bytes differ from the exact SQLite plan")
    _validate_source_states(package, plan.get("sqlite_source_byte_fingerprints"), source_sql)
    databases = plan.get("databases")
    if not isinstance(databases, dict) or set(databases) != set(source_sql):
        raise ValueError("Exact SQLite compression plan must contain the complete database set")
    paths = {name: path for name, path, _ in selected}
    for name, row in databases.items():
        if not isinstance(row, dict) or set(row) != {"backup", "page_information", "logical_fingerprint"}:
            raise ValueError("Invalid exact SQLite database record")
        backup = row["backup"]
        if not isinstance(backup, dict) or set(backup) != {"bytes", "sha256", "deflate_bytes"}:
            raise ValueError("Invalid exact SQLite backup compression record")
        _fingerprint({key: backup[key] for key in ("bytes", "sha256")}, name)
        _integer(backup["bytes"], name, positive=True)
        _integer(backup["deflate_bytes"], name, positive=True)
        info = row["page_information"]
        if not isinstance(info, dict) or set(info) != {"page_size", "page_count", "logical_bytes"}:
            raise ValueError("Invalid exact SQLite page information")
        for key, value in info.items():
            _integer(value, key, positive=True)
        if (info["page_size"] * info["page_count"] != info["logical_bytes"]
                or backup["bytes"] != info["logical_bytes"] or info != page_information(package, paths[name])):
            raise ValueError("Exact SQLite backup size is not the frozen source logical page size")
        logical = row["logical_fingerprint"]
        if not isinstance(logical, dict):
            raise ValueError("Missing exact SQLite logical fingerprints")
        for table in logical.values():
            if not isinstance(table, dict) or set(table) != {"rows", "logical_sha256"}:
                raise ValueError("Invalid exact SQLite logical table fingerprint")
            _integer(table["rows"], "logical rows")
            if not isinstance(table["logical_sha256"], str) or not SHA.fullmatch(table["logical_sha256"]):
                raise ValueError("Invalid exact SQLite logical SHA256")
    order = sorted(databases, key=lambda name: (-databases[name]["backup"]["bytes"], name))
    if plan.get("sqlite_backup_order") != order:
        raise ValueError("Exact SQLite plan order differs from descending measured backup sizes")
    return plan


def load_sqlite_compression_plan(root, path, trusted_sha256, package, *, context=False,
                                 selected=None, initial=None, source_sql=None):
    if not isinstance(trusted_sha256, str) or not SHA.fullmatch(trusted_sha256):
        raise ValueError("Exact SQLite plan requires its independently pinned SHA256")
    path = Path(path)
    package._reject_reparse_ancestors(path)
    if not path.is_file() or path.stat().st_size > MAX_JSON_BYTES:
        raise ValueError("Missing or oversized exact SQLite compression plan")
    raw = path.read_bytes()
    if hashlib.sha256(raw).hexdigest() != trusted_sha256 or package.digest(path) != trusted_sha256:
        raise ValueError("Exact SQLite plan differs from its trusted SHA256")
    plan = json.loads(raw)
    if not isinstance(plan, dict):
        raise ValueError("Exact SQLite plan must be a JSON object")
    selected = _inventory(package, root, context)[0] if selected is None else selected
    if initial is None or source_sql is None:
        if initial is not None or source_sql is not None:
            raise ValueError("Supply both complete frozen source maps, never a partial map")
        initial, source_sql = freeze_sources(package, selected)
    return _validate_records(plan, package, root, context, selected, initial, source_sql)


def prepare_sqlite_compression_plan(root, output, package, *, context=False, progress=None):
    """Create a no-clobber plan; the caller must keep the service stopped."""
    if type(context) is not bool:
        raise ValueError("Exact SQLite context policy must be a boolean")
    root, output = Path(root).absolute(), Path(output).absolute()
    for path in (root, root / "tmp", output, output.parent):
        package._reject_reparse_ancestors(path)
    if not output.resolve().is_relative_to((root / "tmp").resolve()):
        raise ValueError("Exact SQLite plans must use a new path inside this project's temporary directory")
    if output.exists():
        raise ValueError("Refusing to overwrite an existing exact SQLite compression plan")
    selected, rows = _inventory(package, root, context)
    initial, source_sql = freeze_sources(package, selected)
    if not source_sql:
        raise ValueError("No SQLite databases selected for an exact compression plan")
    upper = {name: sum(value.get("bytes", 0) for value in source_sql[name].values()) for name in source_sql}
    if shutil.disk_usage(root).free < max(upper.values()) + MARGIN_BYTES:
        raise ValueError("Insufficient disk space for one complete planning backup and the reserved margin")
    (root / "tmp").mkdir(exist_ok=True)
    owned = Path(tempfile.mkdtemp(prefix="github-sqlite-plan-", dir=root / "tmp"))
    package._reject_reparse_ancestors(owned)
    databases = {}
    sql = sorted((item for item in selected if item[0] in source_sql), key=lambda item: (-upper[item[0]], item[0]))
    for index, (name, source, _) in enumerate(sql):
        package._reject_reparse_ancestors(owned)
        if list(owned.iterdir()) or not package._same_database_source_bytes(source_sql[name], package._database_source_bytes(source)):
            raise ValueError("Planning source changed or a prior temporary backup is still live")
        info = page_information(package, source)
        if info["logical_bytes"] > upper[name]:
            raise ValueError("Planning logical pages exceed the complete source DB+WAL bound")
        target = owned / f"database-{index}.sqlite3"
        logical = package.backup_database(source, target, fingerprint_memory_bytes=MEMORY_BYTES)
        expected = package._file_byte_fingerprint(target)
        if expected["bytes"] != info["logical_bytes"] or expected["bytes"] > upper[name]:
            raise ValueError("Planning backup physical size differs from frozen source pages")
        if package.secret_findings(target):
            raise ValueError("Credential-like content requires review; exact SQLite plan not published: " + name)
        measured = raw_deflate_fingerprint(target, package)
        if ({key: measured[key] for key in ("bytes", "sha256")} != expected
                or not package._same_database_source_bytes(source_sql[name], package._database_source_bytes(source))):
            raise ValueError("Planning backup or source changed during compression measurement")
        databases[name] = {"backup": measured, "page_information": info, "logical_fingerprint": logical}
        package._release_owned_backup(target, owned, expected)
        if progress:
            progress({"sqlite_planned": index + 1, "sqlite_total": len(sql), "path": name,
                "backup_bytes": measured["bytes"], "exact_deflate_bytes": measured["deflate_bytes"]})
    package._verify_sequential_sources(package._windows_long_path(root), selected, initial, source_sql, context)
    plan = {"schema_version": SCHEMA, "created_at": datetime.now(timezone.utc).isoformat(),
        "root": str(root.resolve()), "include_context": context, "environment": environment(package),
        "selected_files": rows, "source_versions": initial, "sqlite_source_byte_fingerprints": source_sql,
        "databases": databases, "sqlite_backup_order": sorted(databases,
            key=lambda name: (-databases[name]["backup"]["bytes"], name)),
        "scope": "Complete source-bound backup streams, not sampled ratios. Planning is not publication or a full-disk-space authorization; all sources must remain idle/stopped through the actual build."}
    _validate_records(plan, package, root, context, selected, initial, source_sql)
    package._reject_reparse_ancestors(owned)
    owned.rmdir()
    encoded = json.dumps(plan, ensure_ascii=False, indent=2).encode("utf-8")
    if len(encoded) > MAX_JSON_BYTES:
        raise ValueError("Exact SQLite compression plan exceeds its metadata limit")
    output.parent.mkdir(parents=True, exist_ok=True)
    package._reject_reparse_ancestors(output.parent)
    with output.open("xb") as stream:
        stream.write(encoded)
        stream.flush()
        import os
        os.fsync(stream.fileno())
    trusted_sha256 = hashlib.sha256(encoded).hexdigest()
    if package.digest(output) != trusted_sha256:
        raise ValueError("Exact SQLite plan failed its final file SHA256 verification")
    return {"path": str(output), "sha256": trusted_sha256, "plan": plan}


def verify_planned_backup(path, logical, planned, package):
    """Recount before writing, so a forged small compressed cap cannot spend disk."""
    measured = raw_deflate_fingerprint(path, package)
    if measured != planned["backup"] or logical != planned["logical_fingerprint"]:
        raise ValueError("Rebuilt SQLite bytes, logical records or exact deflate count differ from the plan")
    return measured


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=Path(__file__).resolve().parents[1])
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--include-project-context", action="store_true")
    parser.add_argument("--confirm-idle-stopped", action="store_true",
                        help="Caller has stopped the service and will keep it stopped through build")
    args = parser.parse_args()
    if not args.confirm_idle_stopped:
        parser.error("Exact SQLite planning requires --confirm-idle-stopped; this helper never stops the service")
    import package_github_snapshot as package
    result = prepare_sqlite_compression_plan(args.root, args.output, package,
        context=args.include_project_context, progress=lambda value: print(json.dumps(value), flush=True))
    print(json.dumps({key: value for key, value in result.items() if key != "plan"}, ensure_ascii=False))


if __name__ == "__main__":
    main()
