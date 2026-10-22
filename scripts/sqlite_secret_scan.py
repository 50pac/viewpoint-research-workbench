"""Read-only SQLite credential scan with a narrow overflow-header exception.

The caller supplies its unchanged credential expressions.  Raw matches remain
findings except provider matches intersecting a dbstat-proven overflow pointer.
Every logical TEXT/BLOB cell (including schema) is independently scanned, even
when the raw file has no match.  No matched bytes or cell contents are returned.
"""

from __future__ import annotations

import codecs
import hashlib
import json
import mmap
import os
import re
import sqlite3
import stat
import subprocess
import sys
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

MAGIC = b"SQLite format 3\x00"
SCHEMA_VERSION = "sqlite-logical-secret-scan-v1"
CHUNK_BYTES = 1024 * 1024
SQLITE_HEAP_BYTES = 512 * 1024 * 1024
_MAX_CANDIDATES = 100_000
_EXPECTED_PATTERNS = {
    "private_key": rb"-----BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY-----",
    "provider_key": rb"(?:sk-[A-Za-z0-9_-]{24,}|gh[pousr]_[A-Za-z0-9]{24,})",
    "jwt": rb"eyJ[A-Za-z0-9_-]{20,}\.[A-Za-z0-9_-]{15,}\.[A-Za-z0-9_-]{15,}",
}
_URL_CHARACTERS = frozenset(b"ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789_-")
_JWT_PARTS = re.compile(rb"[A-Za-z0-9_-]+|[.]+|[^A-Za-z0-9_.-]+")


class SQLiteSecretScanError(ValueError):
    """A safe scan could not be proved; packaging must stop."""


def _state(path: Path) -> tuple[int, int, int, int]:
    value = path.stat()
    if (not stat.S_ISREG(value.st_mode) or path.is_symlink()
            or getattr(value, "st_file_attributes", 0) & 0x400):
        raise SQLiteSecretScanError("SQLite scan requires an ordinary file")
    return value.st_size, value.st_mtime_ns, value.st_dev, value.st_ino


def _digest(path: Path) -> str:
    value = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(CHUNK_BYTES), b""):
            value.update(block)
    return value.hexdigest()


def _range_digest(data: mmap.mmap, start: int, end: int) -> str:
    value = hashlib.sha256()
    for position in range(start, end, CHUNK_BYTES):
        value.update(data[position:min(end, position + CHUNK_BYTES)])
    return value.hexdigest()


def _quote(identifier: str) -> str:
    return '"' + identifier.replace('"', '""') + '"'


def _readonly_database_uri(path: Path) -> str:
    value = str(path)
    # Windows filesystem namespace prefixes must not become a %3F URI host.
    # Keep filesystem operations on the original path; normalize only the URI.
    if value.startswith("\\\\?\\UNC\\"):
        value = "\\\\" + value[8:]
    elif value.startswith("\\\\?\\"):
        value = value[4:]
    return Path(value).as_uri() + "?mode=ro"


def _patterns(patterns: Mapping[str, re.Pattern[bytes]]) -> dict[str, re.Pattern[bytes]]:
    if set(patterns) != set(_EXPECTED_PATTERNS):
        raise SQLiteSecretScanError("Unsupported credential rule set")
    result = dict(patterns)
    for name, expected in _EXPECTED_PATTERNS.items():
        pattern = result[name]
        if (not isinstance(pattern, re.Pattern) or pattern.pattern != expected
                or pattern.flags != 0):
            raise SQLiteSecretScanError("Unsupported credential rule expression")
    return result


class _LogicalDetector:
    """Bounded streaming checks; JWT's unbounded segments use a finite state.

    The original expressions still scan every block with overlap.  Provider
    and private-key expressions have bounded *minimum* matches, so 128 bytes
    suffice. JWT can have arbitrarily long first/second segments: the state
    below recognizes exactly its three URL-safe segments without retaining a
    large value or changing the supplied regular expression.
    """

    def __init__(self, patterns: Mapping[str, re.Pattern[bytes]]) -> None:
        self.patterns = patterns
        self.hits: set[str] = set()
        self.tail = b""
        self.run_length = 0
        self.run_tail = b""
        self.first_start: int | None = None
        self.first_valid = False
        self.previous_first = False
        self.previous_second = False

    def feed(self, block: bytes) -> None:
        sample = self.tail + block
        for name, pattern in self.patterns.items():
            if name not in self.hits and pattern.search(sample):
                self.hits.add(name)
        self.tail = sample[-128:]
        if "jwt" in self.hits:
            return
        if (self.first_start is None and not self.previous_first and not self.previous_second
                and b"eyJ" not in self.run_tail + block):
            # Most financial cells have no JWT prefix. Keep only a possible
            # split prefix, avoiding a Python loop over every ordinary byte.
            suffix = re.search(rb"[A-Za-z0-9_-]{0,2}$", self.run_tail + block)
            self.run_tail = suffix.group() if suffix else b""
            self.run_length = len(self.run_tail)
            self.first_valid = False
            return
        for match in _JWT_PARTS.finditer(block):
            piece = match.group()
            if piece[0] in _URL_CHARACTERS:
                combined = self.run_tail + piece
                if self.first_start is None:
                    position = combined.find(b"eyJ")
                    if position >= 0:
                        self.first_start = self.run_length - len(self.run_tail) + position
                self.run_length += len(piece)
                self.run_tail = combined[-2:]
                if self.first_start is not None and self.run_length - self.first_start >= 23:
                    self.first_valid = True
                if self.previous_second and self.run_length >= 15:
                    self.hits.add("jwt")
                    return
            else:
                if piece[0] == 46 and len(piece) == 1:
                    self.previous_second = self.previous_first and self.run_length >= 15
                    self.previous_first = self.first_valid
                else:
                    self.previous_first = self.previous_second = False
                self.run_length = 0
                self.run_tail = b""
                self.first_start = None
                self.first_valid = False


def _sidecars(path: Path) -> tuple[tuple[str, int, str], ...]:
    result = []
    for suffix in ("-wal", "-journal", "-shm"):
        candidate = Path(str(path) + suffix)
        if candidate.exists():
            state = _state(candidate)
            result.append((suffix, state[0], _digest(candidate)))
            if state[0]:
                raise SQLiteSecretScanError("SQLite scan requires a settled standalone database")
    return tuple(result)


def _configure(connection: sqlite3.Connection) -> dict[str, int]:
    expected = {"query_only": 1, "trusted_schema": 0, "temp_store": 2, "threads": 0}
    for name, value in expected.items():
        connection.execute("PRAGMA " + name + "=" + str(value))
        actual = connection.execute("PRAGMA " + name).fetchone()
        if actual != (value,):
            raise SQLiteSecretScanError("SQLite safety setting could not be verified")
    connection.execute("PRAGMA hard_heap_limit=" + str(SQLITE_HEAP_BYTES))
    heap = connection.execute("PRAGMA hard_heap_limit").fetchone()
    if not heap or not isinstance(heap[0], int) or not 0 < heap[0] <= SQLITE_HEAP_BYTES:
        raise SQLiteSecretScanError("SQLite memory limit could not be verified")
    return {**expected, "hard_heap_limit": heap[0]}


def _overflow_proof(connection: sqlite3.Connection, data: mmap.mmap,
                    page: int, page_size: int, usable: int,
                    page_count: int) -> dict[str, Any] | None:
    rows = connection.execute(
        "SELECT name,path,pageno,pagetype,ncell,payload,pgsize "
        "FROM dbstat('main') WHERE pageno=?", (page,),
    ).fetchall()
    if len(rows) != 1 or rows[0][3] != "overflow":
        return None
    name, path, _, _, cells, payload, size = rows[0]
    if (cells != 0 or size != page_size or not 0 < payload <= usable - 4
            or not isinstance(path, str)):
        raise SQLiteSecretScanError("Unverifiable SQLite overflow geometry")
    section, separator, index = path.rpartition("+")
    if not separator or not re.fullmatch(r"/[0-9a-f/]+", section) or not re.fullmatch(r"[0-9a-f]+", index):
        raise SQLiteSecretScanError("Unverifiable SQLite overflow ownership")
    next_page = int.from_bytes(data[(page - 1) * page_size:(page - 1) * page_size + 4], "big")
    next_path = section + "+" + format(int(index, 16) + 1, "0" + str(len(index)) + "x")
    following = connection.execute(
        "SELECT pageno,pagetype FROM dbstat('main') WHERE name=? AND path=?",
        (name, next_path),
    ).fetchall()
    if next_page:
        if not 1 <= next_page <= page_count or following != [(next_page, "overflow")]:
            raise SQLiteSecretScanError("Unverifiable SQLite overflow pointer")
    elif following:
        raise SQLiteSecretScanError("Unverifiable SQLite overflow terminal page")
    return {"page": page, "header_offset": (page - 1) * page_size,
            "header_bytes": 4, "next_page": next_page,
            "ownership_sha256": hashlib.sha256((name + "\x00" + path).encode("utf-8")).hexdigest()}


def _raw_scan(connection: sqlite3.Connection, data: mmap.mmap,
              patterns: Mapping[str, re.Pattern[bytes]], page_size: int,
              usable: int, page_count: int) -> tuple[set[str], dict[str, int], list[dict[str, Any]]]:
    hits: set[str] = set()
    counts = dict.fromkeys(patterns, 0)
    candidates: list[dict[str, Any]] = []
    proofs: dict[int, dict[str, Any] | None] = {}
    for rule, pattern in patterns.items():
        for match in pattern.finditer(data):
            counts[rule] += 1
            start, end = match.span()
            proven = []
            if rule == "provider_key":
                for page in range(start // page_size + 1, (end - 1) // page_size + 2):
                    header = (page - 1) * page_size
                    if start < header + 4 and end > header:
                        if page not in proofs:
                            proofs[page] = _overflow_proof(connection, data, page, page_size, usable, page_count)
                        if proofs[page] is not None:
                            proven.append(proofs[page])
            if proven:
                if len(candidates) >= _MAX_CANDIDATES:
                    raise SQLiteSecretScanError("Too many SQLite overflow candidates")
                candidates.append({"offset": start, "length": end - start,
                                   "sha256": _range_digest(data, start, end),
                                   "overflow_headers": proven})
            else:
                hits.add(rule)
    return hits, counts, candidates


def _logical_scan(connection: sqlite3.Connection, patterns: Mapping[str, re.Pattern[bytes]],
                  progress: Callable[[dict[str, Any]], None] | None) -> tuple[dict[str, int], int, int]:
    encoding = connection.execute("PRAGMA encoding").fetchone()[0].lower().replace("-", "")
    codec = {"utf8": "utf-8", "utf16le": "utf-16-le", "utf16be": "utf-16-be"}.get(encoding)
    if codec is None:
        raise SQLiteSecretScanError("Unsupported SQLite text encoding")
    tables = [(row[1], row[2], bool(row[4])) for row in connection.execute("PRAGMA main.table_list")]
    if (not any(name == "sqlite_schema" and kind == "table" for name, kind, _ in tables)
            or any(kind not in {"table", "shadow", "view", "virtual"} for _, kind, _ in tables)):
        raise SQLiteSecretScanError("Unverifiable SQLite logical table inventory")
    if any(kind == "virtual" for _, kind, _ in tables):
        raise SQLiteSecretScanError("Virtual SQLite tables require separate credential review")
    counts = dict.fromkeys(patterns, 0)
    cell_count = byte_count = 0
    for table, kind, without_rowid in tables:
        if kind not in {"table", "shadow"}:
            continue
        columns = [row[1] for row in connection.execute("PRAGMA main.table_xinfo(" + _quote(table) + ")")]
        if not columns:
            raise SQLiteSecretScanError("Unverifiable SQLite logical column inventory")
        names = {name.casefold() for name in columns}
        rowid = next((name for name in ("rowid", "_rowid_", "oid") if name not in names), None)
        if without_rowid:
            rowid = None
        quoted_table = "main." + _quote(table)
        for column in columns:
            quoted_column = _quote(column)
            expression = "CAST(" + quoted_column + " AS BLOB)"
            locator = "," + rowid if rowid else ""
            query = ("SELECT typeof(" + quoted_column + "),length(" + expression + "),substr("
                     + expression + ",1,?)" + locator + " FROM " + quoted_table + " NOT INDEXED")
            for ordinal, row in enumerate(connection.execute(query, (CHUNK_BYTES,))):
                value_type, length, first = row[:3]
                if value_type not in {"text", "blob"}:
                    continue
                if not isinstance(length, int) or not isinstance(first, bytes):
                    raise SQLiteSecretScanError("Unverifiable SQLite logical cell")
                detector = _LogicalDetector(patterns)
                decoder = codecs.getincrementaldecoder(codec)(errors="strict") if value_type == "text" else None

                def feed(block: bytes, final: bool = False) -> None:
                    detector.feed(decoder.decode(block, final=final).encode("utf-8") if decoder else block)

                feed(first, final=length <= CHUNK_BYTES)
                consumed = len(first)
                if consumed != min(length, CHUNK_BYTES):
                    raise SQLiteSecretScanError("Truncated SQLite logical cell")
                blob = None
                if length > consumed and rowid:
                    try:
                        blob = connection.blobopen(table, column, row[3], readonly=True, name="main")
                    except sqlite3.OperationalError:
                        # Schema/generated columns cannot always use incremental BLOB I/O.
                        # The bounded SQL fallback still scans every byte of that cell.
                        blob = None
                try:
                    if blob is not None:
                        if len(blob) != length:
                            raise SQLiteSecretScanError("SQLite logical cell length changed")
                        blob.seek(consumed)
                    while consumed < length:
                        amount = min(CHUNK_BYTES, length - consumed)
                        if blob is not None:
                            block = blob.read(amount)
                        else:
                            item = connection.execute(
                                "SELECT substr(" + expression + ",?,?) FROM " + quoted_table
                                + " NOT INDEXED LIMIT 1 OFFSET ?", (consumed + 1, amount, ordinal),
                            ).fetchone()
                            block = None if item is None else item[0]
                        if not isinstance(block, bytes) or len(block) != amount:
                            raise SQLiteSecretScanError("Truncated SQLite logical cell")
                        consumed += len(block)
                        feed(block, final=consumed == length)
                finally:
                    if blob is not None:
                        blob.close()
                cell_count += 1
                byte_count += length
                for rule in detector.hits:
                    counts[rule] += 1
        if progress:
            progress({"phase": "logical_sqlite_scan", "cells": cell_count, "bytes": byte_count})
    return counts, cell_count, byte_count


def scan_sqlite_secret_findings(path: str | os.PathLike[str],
                                patterns: Mapping[str, re.Pattern[bytes]], *,
                                progress: Callable[[dict[str, Any]], None] | None = None) -> dict[str, Any]:
    """Scan in the current process; production callers must use the isolated API.

    This explicit low-level function lowers SQLite's process-global hard heap
    limit to at most 512 MiB, which closing a connection cannot restore. It is
    intended for the isolated worker and controlled tests only.

    ``findings`` contains unique fixed rule names only. Audit counts for logical
    rules count cells, while raw counts count physical regex occurrences.
    A candidate is excluded from *raw provider* findings only; logical matches
    of every rule always block. The source must remain byte-for-byte stable.
    """
    try:
        path = Path(path).absolute()
        checked = _patterns(patterns)
        initial_state = _state(path)
        initial_sha = _digest(path)
        sidecars = _sidecars(path)
        with path.open("rb") as source:
            header = source.read(100)
            if (len(header) != 100 or not header.startswith(MAGIC)
                    or header[18:20] != b"\x01\x01"):
                raise SQLiteSecretScanError("SQLite scan requires a valid standalone header")
            page_size = int.from_bytes(header[16:18], "big")
            page_size = 65536 if page_size == 1 else page_size
            if page_size < 512 or page_size > 65536 or page_size & (page_size - 1):
                raise SQLiteSecretScanError("Invalid SQLite page size")
            usable = page_size - header[20]
            if usable < 480 or initial_state[0] % page_size:
                raise SQLiteSecretScanError("Invalid SQLite page geometry")
            with mmap.mmap(source.fileno(), 0, access=mmap.ACCESS_READ) as data:
                connection = sqlite3.connect(_readonly_database_uri(path), uri=True)
                try:
                    settings = _configure(connection)
                    connection.execute("BEGIN")
                    if connection.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
                        raise SQLiteSecretScanError("SQLite integrity check failed")
                    page_count = connection.execute("PRAGMA page_count").fetchone()[0]
                    if page_count * page_size != initial_state[0]:
                        raise SQLiteSecretScanError("SQLite page count does not match source")
                    # Prove dbstat is available even if no physical candidate exists.
                    connection.execute("SELECT pageno FROM dbstat('main') LIMIT 1").fetchone()
                    raw_hits, raw_counts, candidates = _raw_scan(
                        connection, data, checked, page_size, usable, page_count)
                    logical_counts, cell_count, byte_count = _logical_scan(connection, checked, progress)
                finally:
                    connection.close()
        if (_state(path) != initial_state or _sidecars(path) != sidecars
                or _digest(path) != initial_sha or _state(path) != initial_state):
            raise SQLiteSecretScanError("SQLite source changed during credential scan")
        hits = raw_hits | {rule for rule, count in logical_counts.items() if count}
        return {"findings": [{"rule": rule} for rule in sorted(hits)],
                "audit": {"schema_version": SCHEMA_VERSION, "source_bytes": initial_state[0],
                          "source_sha256": initial_sha, "page_size": page_size,
                          "page_count": page_count, "raw_rule_counts": raw_counts,
                          "sqlite_settings": settings,
                          "logical_rule_counts": logical_counts, "logical_cells_scanned": cell_count,
                          "logical_bytes_scanned": byte_count,
                          "verified_overflow_candidates": candidates,
                          "excluded_provider_matches": len(candidates),
                          "source_unchanged": True}}
    except SQLiteSecretScanError:
        raise
    except Exception:
        # sqlite errors may contain user-controlled identifiers: never echo them.
        raise SQLiteSecretScanError("SQLite credential scan could not be safely completed") from None


def _validate_worker_result(value: Any, source_bytes: int) -> dict[str, Any]:
    def integer(item: Any, minimum: int = 0) -> bool:
        return type(item) is int and item >= minimum

    def sha(item: Any) -> bool:
        return isinstance(item, str) and re.fullmatch(r"[0-9a-f]{64}", item) is not None

    if not isinstance(value, dict) or set(value) != {"findings", "audit"}:
        raise SQLiteSecretScanError("Invalid isolated SQLite scan result")
    findings, audit = value["findings"], value["audit"]
    if (not isinstance(findings, list) or any(not isinstance(row, dict) or set(row) != {"rule"}
            or row["rule"] not in _EXPECTED_PATTERNS for row in findings)
            or len({row["rule"] for row in findings}) != len(findings)):
        raise SQLiteSecretScanError("Invalid isolated SQLite findings")
    keys = {"schema_version", "source_bytes", "source_sha256", "page_size", "page_count",
            "raw_rule_counts", "logical_rule_counts", "sqlite_settings", "logical_cells_scanned",
            "logical_bytes_scanned", "verified_overflow_candidates", "excluded_provider_matches",
            "source_unchanged"}
    if (not isinstance(audit, dict) or set(audit) != keys
            or audit["schema_version"] != SCHEMA_VERSION or audit["source_unchanged"] is not True
            or audit["source_bytes"] != source_bytes or not sha(audit["source_sha256"])):
        raise SQLiteSecretScanError("Invalid isolated SQLite audit")
    page_size, page_count = audit["page_size"], audit["page_count"]
    if (not integer(page_size, 512) or page_size > 65536 or page_size & (page_size - 1)
            or not integer(page_count, 1) or page_count * page_size != source_bytes
            or not integer(audit["logical_cells_scanned"]) or not integer(audit["logical_bytes_scanned"])):
        raise SQLiteSecretScanError("Invalid isolated SQLite geometry")
    settings = audit["sqlite_settings"]
    if (not isinstance(settings, dict)
            or set(settings) != {"query_only", "trusted_schema", "temp_store", "threads", "hard_heap_limit"}
            or any(type(settings[name]) is not int or settings[name] != expected
                   for name, expected in {"query_only": 1, "trusted_schema": 0, "temp_store": 2, "threads": 0}.items())
            or not integer(settings["hard_heap_limit"], 1) or settings["hard_heap_limit"] > SQLITE_HEAP_BYTES):
        raise SQLiteSecretScanError("Invalid isolated SQLite safety settings")
    for key in ("raw_rule_counts", "logical_rule_counts"):
        counts = audit[key]
        if (not isinstance(counts, dict) or set(counts) != set(_EXPECTED_PATTERNS)
                or any(not integer(count) for count in counts.values())):
            raise SQLiteSecretScanError("Invalid isolated SQLite rule counts")
    candidates = audit["verified_overflow_candidates"]
    if (not isinstance(candidates, list) or len(candidates) > _MAX_CANDIDATES
            or not integer(audit["excluded_provider_matches"])
            or audit["excluded_provider_matches"] != len(candidates)
            or len(candidates) > audit["raw_rule_counts"]["provider_key"]):
        raise SQLiteSecretScanError("Invalid isolated SQLite candidate count")
    expected_hits = {rule for rule in _EXPECTED_PATTERNS if audit["logical_rule_counts"][rule]
                     or audit["raw_rule_counts"][rule] > (len(candidates) if rule == "provider_key" else 0)}
    if {row["rule"] for row in findings} != expected_hits:
        raise SQLiteSecretScanError("Inconsistent isolated SQLite findings")
    for candidate in candidates:
        if (not isinstance(candidate, dict) or set(candidate) != {"offset", "length", "sha256", "overflow_headers"}
                or not integer(candidate["offset"]) or not integer(candidate["length"], 1)
                or candidate["offset"] + candidate["length"] > source_bytes or not sha(candidate["sha256"])
                or not isinstance(candidate["overflow_headers"], list) or not candidate["overflow_headers"]):
            raise SQLiteSecretScanError("Invalid isolated SQLite candidate geometry")
        for header in candidate["overflow_headers"]:
            if (not isinstance(header, dict) or set(header) != {"page", "header_offset", "header_bytes", "next_page", "ownership_sha256"}
                    or not integer(header["page"], 1) or header["page"] > page_count
                    or header["header_offset"] != (header["page"] - 1) * page_size
                    or header["header_bytes"] != 4 or not integer(header["next_page"])
                    or header["next_page"] > page_count or not sha(header["ownership_sha256"])
                    or not candidate["offset"] < header["header_offset"] + 4
                    or not candidate["offset"] + candidate["length"] > header["header_offset"]):
                raise SQLiteSecretScanError("Invalid isolated SQLite overflow proof")
    return value


def scan_sqlite_secret_findings_isolated(path: str | os.PathLike[str],
                                         patterns: Mapping[str, re.Pattern[bytes]], *,
                                         timeout_seconds: float = 3600) -> dict[str, Any]:
    """Scan in a fresh process so the caller's SQLite heap policy stays intact.

    Only a path is passed to the worker. It compiles the exact validated rule
    expressions above. No credentials, cell data or stderr are forwarded.
    Invalid output, timeout, source changes or worker failures stop packaging.
    """
    process = None
    try:
        _patterns(patterns)
        if not isinstance(timeout_seconds, (int, float)) or not 0 < timeout_seconds <= 86400:
            raise SQLiteSecretScanError("Invalid isolated SQLite scan timeout")
        path = Path(path).absolute()
        before = _state(path)
        initial_sha = _digest(path)
        sidecars = _sidecars(path)
        if _state(path) != before:
            raise SQLiteSecretScanError("SQLite source changed before isolated scan")
        helper = Path(__file__).resolve(strict=True)
        process = subprocess.Popen(
            [sys.executable, "-I", str(helper), "--sqlite-secret-scan-worker", str(path)],
            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            cwd=helper.parent, shell=False,
        )
        try:
            output, _ = process.communicate(timeout=timeout_seconds)
        except subprocess.TimeoutExpired:
            process.kill()
            process.communicate()
            raise SQLiteSecretScanError("Isolated SQLite scan timed out") from None
        if process.returncode != 0:
            raise SQLiteSecretScanError("Isolated SQLite scan failed")
        result = _validate_worker_result(json.loads(output), before[0])
        if (_state(path) != before or _sidecars(path) != sidecars
                or result["audit"]["source_sha256"] != initial_sha
                or _digest(path) != initial_sha or _state(path) != before):
            raise SQLiteSecretScanError("SQLite source changed around isolated scan")
        result["audit"]["isolated_process"] = True
        result["audit"]["source_stat_verified"] = True
        return result
    except SQLiteSecretScanError:
        raise
    except Exception:
        raise SQLiteSecretScanError("Isolated SQLite scan could not be safely completed") from None
    finally:
        if process is not None:
            if process.poll() is None:
                process.kill()
                process.communicate()
            for stream in (process.stdin, process.stdout, process.stderr):
                if stream is not None:
                    stream.close()


def _worker() -> int:
    if len(sys.argv) != 3 or sys.argv[1] != "--sqlite-secret-scan-worker":
        return 2
    try:
        result = scan_sqlite_secret_findings(sys.argv[2], {name: re.compile(pattern) for name, pattern in _EXPECTED_PATTERNS.items()})
        sys.stdout.write(json.dumps(result, separators=(",", ":")) + "\n")
        return 0
    except Exception:
        # Neither matched data nor user-controlled SQLite error details escape.
        sys.stdout.write('{"error":"sqlite_secret_scan_failed"}\n')
        return 1


if __name__ == "__main__":
    raise SystemExit(_worker())
