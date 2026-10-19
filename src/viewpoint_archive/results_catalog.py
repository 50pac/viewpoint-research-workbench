"""Read-only access to the five explicitly published acceptance runs.

Trial results remain separate from the user's archive. Opening this catalogue
does not acquire a service lease, recover jobs, create tables, or emit events.
"""
from __future__ import annotations

import json
import re
import sqlite3
from contextlib import contextmanager
from functools import lru_cache
from pathlib import Path

from .archive import RunArchive
from .domain import Document, text_digest
from .limits import hash_file

TRIAL_MANIFEST = Path(".audit/five-scenario-final-20261018.json")
TRIAL_ARCHIVES = (
    Path(".audit/three-mode-trial-20261018/workspace-f1108b63/archive"),
    Path(".audit/five-mode-comparisons-20261018/workspace-79864e4f/archive"),
)


class ReadOnlyResultArchive:
    """Minimal archive reader; write operations are intentionally unavailable."""

    readonly = True
    read_only = True
    financial_config = None
    catalog = None

    def __init__(self, root: Path, allowed_ids: set[str]):
        self.root = Path(root).resolve()
        self._allowed_ids = frozenset(allowed_ids)
        if not (self.root / "archive.sqlite3").is_file():
            raise ValueError("试运行档案不存在")

    @contextmanager
    def _db(self):
        connection = sqlite3.connect((self.root / "archive.sqlite3").as_uri() + "?mode=ro", uri=True, timeout=15)
        try:
            connection.execute("PRAGMA query_only=ON")
            yield connection
        finally:
            connection.close()

    def read(self, run_id: str) -> dict:
        if run_id not in self._allowed_ids:
            raise ValueError("该任务不在已发布的试运行结果清单内")
        snapshot = RunArchive.read(self, run_id)
        if snapshot.get("id") != run_id:
            raise ValueError("试运行结果编号与历史索引不一致")
        return snapshot

    def analysis_runs(self, *, company=None, mode=None) -> list[dict]:
        return [row for row in RunArchive.analysis_runs(self, company=company, mode=mode)
                if row["id"] in self._allowed_ids]

    def runs(self) -> list[dict]:
        return [self.read(row["id"]) for row in self.analysis_runs()]

    def documents(self, ids=None) -> list[Document]:
        # Only expose immutable documents belonging to one of the published runs.
        if not self._allowed_ids:
            return []
        marks = ",".join("?" for _ in self._allowed_ids)
        with self._db() as db:
            revision = (db.execute("SELECT COUNT(*),MAX(seq) FROM snapshots").fetchone(), self._allowed_ids)
            cached = getattr(self, "_document_ids_cache", None)
            if cached is not None and cached[0] == revision:
                available = cached[1]
            else:
                rows = db.execute("SELECT json_extract(s.value,'$.source_ids') FROM snapshots s "
                                  "WHERE s.seq IN (SELECT MAX(seq) FROM snapshots WHERE run_id IN ("
                                  + marks + ") GROUP BY run_id)", tuple(self._allowed_ids)).fetchall()
                available = frozenset(identifier for row in rows for identifier in json.loads(row[0] or "[]"))
                self._document_ids_cache = (revision, available)
            selected = available if ids is None else available.intersection(ids)
            if not selected:
                return []
            values = db.execute("SELECT value FROM documents WHERE id IN ("
                                + ",".join("?" for _ in selected) + ") ORDER BY rowid DESC", tuple(selected)).fetchall()
        return [Document.model_validate_json(row[0]) for row in values]

    def source_path(self, document: Document) -> Path:
        if not re.fullmatch(r"[0-9a-f]{64}", document.sha256):
            raise ValueError("原件内容指纹格式无效")
        path = (self.root / "sources" / f"{document.sha256}.{document.format}").resolve()
        path.relative_to(self.root / "sources")
        return path

    def reading_record(self, document_id: str):
        if document_id not in {document.id for document in self.documents()}:
            raise ValueError("该原件不属于已发布试运行结果")
        return RunArchive.reading_record(self, document_id)

    def _check_source(self, document: Document, run_id: str) -> None:
        # RunArchive.replay normally emits source_read events; trials must not.
        if hash_file(self.source_path(document)) != document.sha256 or text_digest(document.pages) != document.text_sha256:
            raise ValueError("资料原件或冻结文本被改变")

    def replay(self, run_id: str) -> dict:
        snapshot = self.read(run_id)
        for pending in snapshot.get("pending_imports", []):
            Path(pending["path"]).resolve().relative_to(self.root)
        return RunArchive.replay(self, run_id)

    def export_snapshot(self, run_id: str) -> dict:
        return RunArchive.export_snapshot(self, run_id)


def _file_revision(path):
    try:
        stat = path.stat()
    except FileNotFoundError:
        return None
    return stat.st_mtime_ns, stat.st_ctime_ns, stat.st_size


@lru_cache(maxsize=4)
def _cached_trial_catalog(project: str, revision: tuple) -> tuple:
    return tuple(_load_trial_catalog(Path(project)))


def load_trial_catalog(project_root: Path) -> list[tuple[ReadOnlyResultArchive, dict]]:
    """Cache only the small public index, never replay or verified source bytes.

    A changed manifest, database, or WAL creates a different cache entry. Each
    caller receives its own summary dictionaries; its filters cannot alter the
    next user's history. Source integrity is always checked on demand as before.
    """
    root = Path(project_root).resolve()
    files = [root / TRIAL_MANIFEST]
    for relative in TRIAL_ARCHIVES:
        files.extend([root / relative / "archive.sqlite3", root / relative / "archive.sqlite3-wal"])
    revision = tuple(_file_revision(path) for path in files)
    return [(owner, dict(row, company=dict(row.get("company") or {})))
            for owner, row in _cached_trial_catalog(str(root), revision)]


def _load_trial_catalog(project_root: Path) -> list[tuple[ReadOnlyResultArchive, dict]]:
    """Return only final-manifest runs from the two fixed acceptance archives.

    Paths from manifest artifact strings are never opened. Missing optional
    trial data simply produces an empty catalogue on another installation.
    Corrupt existing records raise a visible error instead of being hidden.
    """
    root = Path(project_root).resolve()
    manifest = (root / TRIAL_MANIFEST).resolve()
    manifest.relative_to(root)
    if not manifest.is_file():
        return []
    scenarios = json.loads(manifest.read_text(encoding="utf-8")).get("scenarios", [])
    metadata = {}
    for scenario in scenarios:
        run_id = scenario.get("run_id", "")
        if not re.fullmatch(r"[0-9a-f]{32}", run_id):
            raise ValueError("试运行结果清单包含无效任务编号")
        if run_id in metadata:
            raise ValueError("试运行结果清单包含重复任务编号")
        metadata[run_id] = scenario
    results = []
    seen = set()
    for relative in TRIAL_ARCHIVES:
        folder = (root / relative).resolve()
        folder.relative_to(root)
        if not (folder / "archive.sqlite3").is_file():
            continue
        adapter = ReadOnlyResultArchive(folder, set(metadata))
        summaries = adapter.analysis_runs()
        adapter._allowed_ids = frozenset(row["id"] for row in summaries)
        for row in summaries:
            run_id = row["id"]
            if run_id in seen:
                raise ValueError("同一试运行编号出现在多个结果档案中")
            seen.add(run_id)
            row.update(result_source="trial", readonly=True, scenario=metadata[run_id].get("scenario", "试运行"))
            results.append((adapter, row))
    order = {run_id: i for i, run_id in enumerate(metadata)}
    results.sort(key=lambda item: order[item[1]["id"]])
    return results
