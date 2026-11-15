"""Synthetic-only safety tests for SQLite credential scanning."""

from __future__ import annotations

import io
import json
import os
import random
import re
import sqlite3
import subprocess
import sys
from contextlib import closing
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))
import sqlite_secret_scan as scanner  # noqa: E402
from package_handoff import SECRET_PATTERNS  # noqa: E402


def _plain(path, value=b"ordinary financial data", *, column="value", extra_sql=None):
    with closing(sqlite3.connect(path)) as db:
        if extra_sql:
            db.executescript(extra_sql)
        db.execute('CREATE TABLE fixture ("' + column.replace('"', '""') + '" )')
        db.execute('INSERT INTO fixture VALUES (?)', (value,))
        db.commit()
    return path


def _overflow(path, *, kind="blob", mode="false", rule="provider_key"):
    alphabet = b"ABCDEFGHJKLMNPQRSTUVWXYZ23456789"
    rng = random.Random(93)
    logical = bytes(alphabet[rng.randrange(len(alphabet))] for _ in range(130_000))
    prefix = {"provider_key": b"s", "private_key": b"-", "jwt": b"e"}[rule][0]
    with closing(sqlite3.connect(path)) as db:
        db.execute("PRAGMA page_size=512")
        db.execute("PRAGMA auto_vacuum=NONE")
        db.execute("CREATE TABLE fixture (value)")
        db.execute("INSERT INTO fixture VALUES (?)", (logical.decode("ascii") if kind == "text" else logical,))
        db.commit()
        raw = path.read_bytes()
        pages = [row[0] for row in db.execute(
            "SELECT pageno FROM dbstat WHERE name='fixture' AND pagetype='overflow'")]
        page = next(p for p in pages if raw[(p - 1) * 512 + 3] == prefix
                    and int.from_bytes(raw[(p - 1) * 512:(p - 1) * 512 + 4], "big") in pages)
        physical = (page - 1) * 512 + 4
        fragment = raw[physical:physical + 32]
        offset = logical.find(fragment)
        assert offset >= 0 and logical.find(fragment, offset + 1) == -1
        with db.blobopen("fixture", "value", 1) as blob:
            if mode == "cross":
                offset += 508 - 10
                payload = b"sk-" + b"Z" * 30
            elif rule == "provider_key":
                payload = b"k-" + b"A" * 30
            elif rule == "private_key":
                payload = b"----BEGIN " + b"PRIVATE KEY-----"
            else:
                payload = b"yJ" + b"A" * 20 + b"." + b"B" * 15 + b"." + b"C" * 15
            blob.seek(offset)
            blob.write(payload)
        db.commit()
        assert db.execute("PRAGMA integrity_check").fetchall() == [("ok",)]
    return path


def _rules(result):
    return {row["rule"] for row in result["findings"]}


def test_empty_valid_database_scans_schema_and_is_unchanged(tmp_path):
    path = _plain(tmp_path / "plain.db")
    before = (path.read_bytes(), path.stat().st_mtime_ns)
    result = scanner.scan_sqlite_secret_findings(path, SECRET_PATTERNS)
    assert result["findings"] == []
    assert result["audit"]["logical_cells_scanned"] >= 5
    assert result["audit"]["source_unchanged"] is True
    assert (path.read_bytes(), path.stat().st_mtime_ns) == before
    assert not list(tmp_path.glob("*-*"))


@pytest.mark.skipif(os.name != "nt", reason="Windows namespace paths")
def test_windows_long_path_uses_correct_readonly_uri(tmp_path):
    path = _plain(tmp_path / "space #database.db")
    namespace = Path("\\\\?\\" + str(path.resolve()))
    assert scanner._readonly_database_uri(namespace) == path.as_uri() + "?mode=ro"
    result = scanner.scan_sqlite_secret_findings(namespace, SECRET_PATTERNS)
    assert result["findings"] == []
    assert result["audit"]["source_sha256"] == scanner._digest(path)


@pytest.mark.skipif(os.name != "nt", reason="Windows UNC URI normalization")
def test_windows_unc_namespace_normalizes_uri_only_without_network_access():
    normal = Path(r"\\server\share\folder\database.db")
    namespace = Path(r"\\?\UNC\server\share\folder\database.db")
    assert scanner._readonly_database_uri(namespace) == normal.as_uri() + "?mode=ro"
    assert "%3F" not in scanner._readonly_database_uri(namespace)


@pytest.mark.parametrize("kind", ["blob", "text"])
def test_only_dbstat_proven_provider_pointer_collision_can_be_excluded(tmp_path, kind):
    path = _overflow(tmp_path / "collision.db", kind=kind)
    result = scanner.scan_sqlite_secret_findings(path, SECRET_PATTERNS)
    assert _rules(result) == set()
    audit = result["audit"]
    assert audit["raw_rule_counts"]["provider_key"] == 1
    assert audit["logical_rule_counts"]["provider_key"] == 0
    assert audit["excluded_provider_matches"] == 1
    candidate = audit["verified_overflow_candidates"][0]
    assert candidate["offset"] % 512 == 3
    assert candidate["overflow_headers"][0]["header_bytes"] == 4
    assert set(candidate) == {"offset", "length", "sha256", "overflow_headers"}


@pytest.mark.parametrize("kind", ["blob", "text"])
def test_real_provider_split_by_overflow_header_is_found_logically(tmp_path, kind):
    path = _overflow(tmp_path / "cross.db", kind=kind, mode="cross")
    result = scanner.scan_sqlite_secret_findings(path, SECRET_PATTERNS)
    assert _rules(result) == {"provider_key"}
    assert result["audit"]["raw_rule_counts"]["provider_key"] == 0
    assert result["audit"]["logical_rule_counts"]["provider_key"] == 1


def test_false_candidate_does_not_suppress_separate_genuine_key(tmp_path):
    path = _overflow(tmp_path / "mixed.db")
    with closing(sqlite3.connect(path)) as db:
        db.execute("INSERT INTO fixture VALUES (?)", (b"sk-" + b"Y" * 30,))
        db.commit()
    result = scanner.scan_sqlite_secret_findings(path, SECRET_PATTERNS)
    assert _rules(result) == {"provider_key"}
    assert result["audit"]["excluded_provider_matches"] == 1
    assert result["audit"]["raw_rule_counts"]["provider_key"] == 2
    assert result["audit"]["logical_rule_counts"]["provider_key"] == 1


@pytest.mark.parametrize("rule", ["private_key", "jwt"])
def test_nonprovider_raw_match_touching_pointer_is_never_excluded(tmp_path, rule):
    path = _overflow(tmp_path / "other.db", rule=rule)
    result = scanner.scan_sqlite_secret_findings(path, SECRET_PATTERNS)
    assert rule in _rules(result)
    assert result["audit"]["raw_rule_counts"][rule] >= 1
    assert result["audit"]["excluded_provider_matches"] == 0


@pytest.mark.parametrize("prefix", [b"", b"x", b"{\"api_key\":\"", b"Bearer ", b"API_KEY="])
def test_original_no_left_boundary_provider_behavior_is_preserved(tmp_path, prefix):
    value = prefix + b"sk-" + b"A" * 30
    result = scanner.scan_sqlite_secret_findings(_plain(tmp_path / "key.db", value), SECRET_PATTERNS)
    assert _rules(result) == {"provider_key"}
    assert result["audit"]["logical_rule_counts"]["provider_key"] == 1
    assert value.decode("ascii") not in json.dumps(result)


def test_freepage_key_is_still_a_raw_finding(tmp_path):
    path = tmp_path / "deleted.db"
    with closing(sqlite3.connect(path)) as db:
        db.execute("PRAGMA secure_delete=OFF")
        db.execute("CREATE TABLE fixture (value)")
        db.execute("INSERT INTO fixture VALUES (?)", (b"sk-" + b"A" * 30 + b" " * 5000,))
        db.commit()
        db.execute("DELETE FROM fixture")
        db.commit()
    result = scanner.scan_sqlite_secret_findings(path, SECRET_PATTERNS)
    assert _rules(result) == {"provider_key"}
    assert result["audit"]["logical_rule_counts"]["provider_key"] == 0
    assert result["audit"]["excluded_provider_matches"] == 0


@pytest.mark.parametrize("encoding", ["UTF-8", "UTF-16le", "UTF-16be"])
def test_logical_text_encoding_and_embedded_nul_are_fully_scanned(tmp_path, encoding):
    path = tmp_path / "encoded.db"
    with closing(sqlite3.connect(path)) as db:
        db.execute("PRAGMA encoding='" + encoding + "'")
        db.execute("CREATE TABLE fixture (value)")
        db.execute("INSERT INTO fixture VALUES (?)", ("before\x00" + "sk-" + "A" * 30,))
        db.commit()
    result = scanner.scan_sqlite_secret_findings(path, SECRET_PATTERNS)
    assert _rules(result) == {"provider_key"}
    assert result["audit"]["logical_rule_counts"]["provider_key"] == 1


def test_schema_sql_and_identifiers_are_scanned(tmp_path):
    path = tmp_path / "schema.db"
    key = "sk-" + "A" * 30
    with closing(sqlite3.connect(path)) as db:
        db.execute('CREATE TABLE "' + key + '" (value) /* ' + key + " */")
        db.commit()
    result = scanner.scan_sqlite_secret_findings(path, SECRET_PATTERNS)
    assert result["audit"]["logical_rule_counts"]["provider_key"] >= 3
    assert key not in json.dumps(result)


@pytest.mark.parametrize("definition", [
    "CREATE TABLE fixture(value BLOB PRIMARY KEY) WITHOUT ROWID",
    "CREATE TABLE fixture(rowid INTEGER, _rowid_ TEXT, oid TEXT, value BLOB)",
])
def test_without_rowid_and_all_aliases_shadowed_use_complete_fallback(tmp_path, monkeypatch, definition):
    monkeypatch.setattr(scanner, "CHUNK_BYTES", 19)
    path = tmp_path / "rows.db"
    key = b"sk-" + b"A" * 30
    with closing(sqlite3.connect(path)) as db:
        db.execute(definition)
        if "WITHOUT" in definition:
            db.executemany("INSERT INTO fixture VALUES (?)", [(b"small",), (b"x" * 100 + key + b" " * 100,)])
        else:
            db.execute("INSERT INTO fixture VALUES (1,'alias','other',?)", (b"x" * 100 + key + b" " * 100,))
        db.commit()
    result = scanner.scan_sqlite_secret_findings(path, SECRET_PATTERNS)
    assert _rules(result) == {"provider_key"}
    assert result["audit"]["logical_rule_counts"]["provider_key"] == 1


@pytest.mark.parametrize("size", [1, 2, 17, 128, 513, 4096])
def test_streaming_detector_matches_original_expressions_for_long_segments(size):
    values = [
        b" " + b"sk-" + b"A" * 3000 + b" ",
        b"eyJ" + b"A" * 9000 + b"." + b"B" * 10000 + b"." + b"C" * 30,
        b"eyJ" + b"A" * 19 + b"." + b"B" * 15 + b"." + b"C" * 15,
        b"eyJ" + b"A" * 20 + b"." + b"B" * 14 + b"." + b"C" * 15,
        b"eyJ" + b"A" * 20 + b"." + b"B" * 15 + b"." + b"C" * 14,
        b"---" + b"-----BEGIN " + b"RSA PRIVATE KEY-----" + b" ending",
        b"eyJ" + b"A" * 20 + b".." + b"B" * 15 + b"." + b"C" * 30,
        b"eyJ" + b"A" * 20 + b"." + b"eyJ" + b"B" * 20 + b"." + b"C" * 15,
    ]
    for value in values:
        detector = scanner._LogicalDetector(SECRET_PATTERNS)
        for offset in range(0, len(value), size):
            detector.feed(value[offset:offset + size])
        assert detector.hits == {rule for rule, pattern in SECRET_PATTERNS.items() if pattern.search(value)}


def test_one_megabyte_boundary_and_large_cell_are_scanned_in_bounded_reads(tmp_path):
    path = _plain(tmp_path / "large.db", b"x" * (1024 * 1024 - 2) + b"sk-" + b"A" * 30 + b" " * 4000)
    result = scanner.scan_sqlite_secret_findings(path, SECRET_PATTERNS)
    assert _rules(result) == {"provider_key"}
    assert result["audit"]["logical_rule_counts"]["provider_key"] == 1


@pytest.mark.parametrize("content", [b"not sqlite", scanner.MAGIC + b"\x00" * 1000])
def test_invalid_or_unknown_database_fails_closed(tmp_path, content):
    path = tmp_path / "bad.db"
    path.write_bytes(content)
    with pytest.raises(scanner.SQLiteSecretScanError):
        scanner.scan_sqlite_secret_findings(path, SECRET_PATTERNS)


def test_unknown_rule_or_changed_expression_cannot_authorize_exception(tmp_path):
    path = _plain(tmp_path / "plain.db")
    for patterns in ({"provider_key": SECRET_PATTERNS["provider_key"]},
                     {**SECRET_PATTERNS, "provider_key": re.compile(b"never")}):
        with pytest.raises(scanner.SQLiteSecretScanError):
            scanner.scan_sqlite_secret_findings(path, patterns)


def test_dbstat_failure_fails_closed_even_without_any_raw_match(tmp_path, monkeypatch):
    path = _plain(tmp_path / "plain.db")
    original = scanner.sqlite3.connect

    class Connection:
        def __init__(self, actual):
            self.actual = actual

        def execute(self, sql, *args):
            if "dbstat(" in sql:
                raise sqlite3.OperationalError("unavailable")
            return self.actual.execute(sql, *args)

        def close(self):
            self.actual.close()

    monkeypatch.setattr(scanner.sqlite3, "connect", lambda *a, **k: Connection(original(*a, **k)))
    with pytest.raises(scanner.SQLiteSecretScanError):
        scanner.scan_sqlite_secret_findings(path, SECRET_PATTERNS)


@pytest.mark.parametrize("setting", ["query_only", "trusted_schema", "temp_store", "threads", "hard_heap_limit"])
def test_unconfirmed_sqlite_safety_option_fails_closed(tmp_path, monkeypatch, setting):
    path = _plain(tmp_path / "plain.db")
    original = scanner.sqlite3.connect

    class Missing:
        def fetchone(self):
            return None

    class Connection:
        def __init__(self, actual):
            self.actual = actual

        def execute(self, sql, *args):
            if sql == "PRAGMA " + setting:
                return Missing()
            return self.actual.execute(sql, *args)

        def close(self):
            self.actual.close()

    monkeypatch.setattr(scanner.sqlite3, "connect", lambda *a, **k: Connection(original(*a, **k)))
    with pytest.raises(scanner.SQLiteSecretScanError, match="verified"):
        scanner.scan_sqlite_secret_findings(path, SECRET_PATTERNS)


def test_readonly_uri_and_verified_query_only_reject_writes(tmp_path, monkeypatch):
    path = _plain(tmp_path / "plain.db")
    original_connect = scanner.sqlite3.connect
    original_scan = scanner._logical_scan

    def connect(database, **kwargs):
        assert database.endswith("?mode=ro")
        assert kwargs["uri"] is True
        return original_connect(database, **kwargs)

    def scan(connection, *args):
        with pytest.raises(sqlite3.OperationalError):
            connection.execute("CREATE TABLE forbidden (value)")
        return original_scan(connection, *args)

    monkeypatch.setattr(scanner.sqlite3, "connect", connect)
    monkeypatch.setattr(scanner, "_logical_scan", scan)
    assert scanner.scan_sqlite_secret_findings(path, SECRET_PATTERNS)["findings"] == []


def test_logical_failure_does_not_release_a_proven_raw_collision(tmp_path, monkeypatch):
    path = _overflow(tmp_path / "false.db")
    secret = "sk-" + "A" * 30

    def failure(*args):
        raise RuntimeError(secret)

    monkeypatch.setattr(scanner, "_logical_scan", failure)
    with pytest.raises(scanner.SQLiteSecretScanError) as error:
        scanner.scan_sqlite_secret_findings(path, SECRET_PATTERNS)
    assert secret not in str(error.value)


def test_source_stat_change_during_scan_fails_closed(tmp_path):
    path = _plain(tmp_path / "plain.db")
    before = path.stat()

    def progress(_):
        os.utime(path, ns=(before.st_atime_ns, before.st_mtime_ns + 1_000_000_000))

    with pytest.raises(scanner.SQLiteSecretScanError, match="changed"):
        scanner.scan_sqlite_secret_findings(path, SECRET_PATTERNS, progress=progress)


def test_source_bytes_change_with_same_size_and_mtime_fails_closed(tmp_path):
    path = _plain(tmp_path / "plain.db")
    before = path.stat()
    modified = False

    def progress(_):
        nonlocal modified
        if not modified:
            with path.open("r+b") as stream:
                stream.seek(before.st_size - 1)
                value = stream.read(1)
                stream.seek(before.st_size - 1)
                stream.write(bytes((value[0] ^ 1,)))
            os.utime(path, ns=(before.st_atime_ns, before.st_mtime_ns))
            modified = True

    with pytest.raises(scanner.SQLiteSecretScanError, match="changed"):
        scanner.scan_sqlite_secret_findings(path, SECRET_PATTERNS, progress=progress)


def test_unsettled_wal_and_corrupt_overflow_are_rejected(tmp_path):
    path = _plain(tmp_path / "wal.db")
    Path(str(path) + "-wal").write_bytes(b"unsettled")
    with pytest.raises(scanner.SQLiteSecretScanError):
        scanner.scan_sqlite_secret_findings(path, SECRET_PATTERNS)
    corrupt = _overflow(tmp_path / "corrupt.db")
    raw = bytearray(corrupt.read_bytes())
    with closing(sqlite3.connect(corrupt)) as db:
        page = db.execute("SELECT pageno FROM dbstat WHERE pagetype='overflow' LIMIT 1").fetchone()[0]
    raw[(page - 1) * 512:(page - 1) * 512 + 4] = (len(raw) // 512 + 1).to_bytes(4, "big")
    corrupt.write_bytes(raw)
    with pytest.raises(scanner.SQLiteSecretScanError):
        scanner.scan_sqlite_secret_findings(corrupt, SECRET_PATTERNS)


def test_virtual_table_is_unknown_structure_not_a_silent_skip(tmp_path):
    path = tmp_path / "virtual.db"
    with closing(sqlite3.connect(path)) as db:
        try:
            db.execute("CREATE VIRTUAL TABLE fixture USING fts5(value)")
        except sqlite3.OperationalError:
            pytest.skip("FTS5 unavailable")
        db.commit()
    with pytest.raises(scanner.SQLiteSecretScanError, match="Virtual"):
        scanner.scan_sqlite_secret_findings(path, SECRET_PATTERNS)


def test_ordinary_packager_rule_source_and_scanner_use_identical_expressions():
    assert {name: pattern.pattern for name, pattern in SECRET_PATTERNS.items()} == scanner._EXPECTED_PATTERNS


@pytest.mark.parametrize("mode", ["clean", "false", "cross"])
def test_isolated_worker_preserves_results_without_changing_parent_heap(tmp_path, mode):
    path = (_plain(tmp_path / "clean.db") if mode == "clean"
            else _overflow(tmp_path / "overflow.db", mode=mode))
    with closing(sqlite3.connect(":memory:")) as connection:
        before = connection.execute("PRAGMA hard_heap_limit").fetchone()
        result = scanner.scan_sqlite_secret_findings_isolated(path, SECRET_PATTERNS)
        after = connection.execute("PRAGMA hard_heap_limit").fetchone()
    assert after == before
    assert _rules(result) == ({"provider_key"} if mode == "cross" else set())
    assert result["audit"]["isolated_process"] is True
    assert result["audit"]["source_stat_verified"] is True


@pytest.mark.skipif(os.name != "nt", reason="Windows namespace paths")
def test_isolated_worker_handles_real_windows_namespace_path(tmp_path):
    path = _plain(tmp_path / "long path #.db")
    namespace = Path("\\\\?\\" + str(path.resolve()))
    assert scanner.scan_sqlite_secret_findings_isolated(namespace, SECRET_PATTERNS)["findings"] == []


def test_isolated_worker_failure_is_redacted(tmp_path):
    path = tmp_path / "bad.db"
    secret = b"sk-" + b"Z" * 30
    path.write_bytes(secret)
    with pytest.raises(scanner.SQLiteSecretScanError) as error:
        scanner.scan_sqlite_secret_findings_isolated(path, SECRET_PATTERNS)
    assert secret.decode("ascii") not in str(error.value)


@pytest.mark.parametrize("change", ["not_json", "shape", "sha", "counts", "settings", "geometry", "exit"])
def test_isolated_invalid_child_output_or_failure_is_not_accepted(tmp_path, monkeypatch, change):
    path = _plain(tmp_path / "clean.db")
    result = scanner.scan_sqlite_secret_findings(path, SECRET_PATTERNS)
    if change == "shape":
        result = {"findings": []}
    elif change == "sha":
        result["audit"]["source_sha256"] = "0" * 64
    elif change == "counts":
        result["audit"]["logical_rule_counts"]["provider_key"] = 1
    elif change == "settings":
        result["audit"]["sqlite_settings"]["query_only"] = 0
    elif change == "geometry":
        result["audit"]["page_count"] = 1

    class Process:
        returncode = 1 if change == "exit" else 0
        stdin = stderr = None

        def __init__(self):
            self.stdout = io.BytesIO()

        def communicate(self, **kwargs):
            return (b"invalid" if change == "not_json" else json.dumps(result).encode("utf-8")), None

        def poll(self):
            return self.returncode

    process = Process()

    def start(arguments, **kwargs):
        assert arguments[1] == "-I"
        assert arguments[2] == str(Path(scanner.__file__).resolve())
        assert arguments[3] == "--sqlite-secret-scan-worker"
        assert arguments[4] == str(path)
        assert kwargs["shell"] is False
        assert kwargs["cwd"] == Path(scanner.__file__).resolve().parent
        assert kwargs["stdin"] == subprocess.DEVNULL
        assert kwargs["stderr"] == subprocess.DEVNULL
        return process

    monkeypatch.setattr(scanner.subprocess, "Popen", start)
    with pytest.raises(scanner.SQLiteSecretScanError):
        scanner.scan_sqlite_secret_findings_isolated(path, SECRET_PATTERNS)
    assert process.stdout.closed


def test_isolated_timeout_kills_and_reaps_child_and_closes_handles(tmp_path, monkeypatch):
    path = _plain(tmp_path / "clean.db")

    class Process:
        returncode = None
        stdin = stderr = None
        killed = False
        calls = 0

        def __init__(self):
            self.stdout = io.BytesIO()

        def communicate(self, **kwargs):
            self.calls += 1
            if self.calls == 1:
                raise subprocess.TimeoutExpired(["fixed-helper"], 1)
            return b"", None

        def kill(self):
            self.killed = True
            self.returncode = -1

        def poll(self):
            return self.returncode

    process = Process()
    monkeypatch.setattr(scanner.subprocess, "Popen", lambda *args, **kwargs: process)
    with pytest.raises(scanner.SQLiteSecretScanError, match="timed out"):
        scanner.scan_sqlite_secret_findings_isolated(path, SECRET_PATTERNS, timeout_seconds=1)
    assert process.killed and process.calls == 2 and process.stdout.closed


def test_isolated_parent_detects_post_worker_source_change(tmp_path, monkeypatch):
    path = _plain(tmp_path / "clean.db")
    result = scanner.scan_sqlite_secret_findings(path, SECRET_PATTERNS)
    before = path.stat()

    class Process:
        returncode = 0
        stdin = stderr = None

        def __init__(self):
            self.stdout = io.BytesIO()

        def communicate(self, **kwargs):
            os.utime(path, ns=(before.st_atime_ns, before.st_mtime_ns + 1_000_000_000))
            return json.dumps(result).encode("utf-8"), None

        def poll(self):
            return self.returncode

    monkeypatch.setattr(scanner.subprocess, "Popen", lambda *args, **kwargs: Process())
    with pytest.raises(scanner.SQLiteSecretScanError, match="changed"):
        scanner.scan_sqlite_secret_findings_isolated(path, SECRET_PATTERNS)


def test_isolated_worker_never_changes_initially_unlimited_parent_heap(tmp_path):
    path = _plain(tmp_path / "clean.db")
    code = ("import sys,sqlite3,json;sys.path.insert(0,sys.argv[1]);"
            "from sqlite_secret_scan import scan_sqlite_secret_findings_isolated;"
            "from package_handoff import SECRET_PATTERNS;c=sqlite3.connect(':memory:');"
            "before=c.execute('PRAGMA hard_heap_limit').fetchone()[0];"
            "r=scan_sqlite_secret_findings_isolated(sys.argv[2],SECRET_PATTERNS);"
            "after=c.execute('PRAGMA hard_heap_limit').fetchone()[0];c.close();"
            "print(json.dumps({'before':before,'after':after,'findings':r['findings']}))")
    process = subprocess.run([sys.executable, "-I", "-c", code, str(SCRIPTS), str(path)],
                             capture_output=True, check=True, timeout=30)
    assert json.loads(process.stdout) == {"before": 0, "after": 0, "findings": []}


def test_isolated_same_stat_change_before_child_hash_is_rejected(tmp_path, monkeypatch):
    path = _plain(tmp_path / "clean.db", b"ordinary data")
    before = path.stat()
    original = scanner.subprocess.Popen

    def start(*args, **kwargs):
        raw = path.read_bytes()
        assert raw.count(b"ordinary data") == 1
        path.write_bytes(raw.replace(b"ordinary data", b"modified data"))
        os.utime(path, ns=(before.st_atime_ns, before.st_mtime_ns))
        assert path.stat().st_size == before.st_size
        assert path.stat().st_mtime_ns == before.st_mtime_ns
        return original(*args, **kwargs)

    monkeypatch.setattr(scanner.subprocess, "Popen", start)
    with pytest.raises(scanner.SQLiteSecretScanError, match="changed"):
        scanner.scan_sqlite_secret_findings_isolated(path, SECRET_PATTERNS)
