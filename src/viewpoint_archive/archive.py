"""One local service owns sources, budgets and immutable analysis revisions."""

from __future__ import annotations

import copy
import hashlib
import json
import os
import re
import sqlite3
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path

from pydantic import ValidationError

from .analysis_planning import (
    MODEL_LIMITS,
    SelectedExtraction,
    exact_alignment,
    extraction_pages,
    finding_conclusion,
    report_period_context,
    selected_extraction,
    source_candidates,
)
from .chart_analysis import (
    ChartReview,
    accept_chart_review,
    chart_payload,
    prepare_charts,
    verify_chart_sources,
)
from .conclusion_groups import classify_finding, group_results
from .domain import (
    EXTRACTION_LIMITS,
    Alignment,
    Assessments,
    ChangeProposal,
    Document,
    DocumentMeta,
    Extraction,
    Revision,
    VerifiedQuote,
    compare_quantities,
    resolve_evidence,
    text_digest,
    verify_quote,
)
from .pairing import check_alignment
from .provider import (
    CLI_PROVIDERS,
    ModelFailure,
    ModelProvider,
    _strict_schema,
    cache_model_id,
    default_provider,
    provider_for_spec,
)
from .provider import (
    CodexProvider as CodexProvider,
)
from .research_review import (
    analysis_revision,
    bind_forecast_finding,
    classify_evidence,
    compare_report_forecasts,
    evidence_target,
    gap_for,
    research_summary,
    retrieval_point,
)
from .source_rules import ground_point, is_ambiguous_revenue


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _json(value) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True)


def _progress_file_revision(root):
    """Cheap invalidation for an external edit or replacement of the database."""
    result = []
    for filename in ("archive.sqlite3", "archive.sqlite3-wal"):
        try:
            stat = (Path(root) / filename).stat()
            result.append((stat.st_dev, stat.st_ino, stat.st_size,
                           stat.st_mtime_ns, stat.st_ctime_ns))
        except FileNotFoundError:
            result.append(None)
    return tuple(result)


def _progress_projection(snapshot):
    """Presentation failure must never invalidate a successfully saved result."""
    try:
        from .workflow_progress import compact_progress_snapshot
        result = compact_progress_snapshot(snapshot)
        if not isinstance(result, dict):
            raise TypeError("Optional progress projection is not a mapping")
    except Exception:
        # Keep this boundary outside serialization, DB writes and verified
        # source reads. A future poll can retry the optional detailed view.
        result = {key: snapshot[key] for key in ("id", "status", "stage", "created_at",
            "started_at", "finished_at", "elapsed_seconds") if key in snapshot}
        result["progress_notice"] = "进度详情暂时无法整理，任务存档与结果仍保留。可刷新进度，或在结果与复核中查看已保存内容。"
    # Retain immutable routing identities even when optional projection fails.
    # This lets a company/mode page reject an unrelated stale draft task.
    result.update({key: copy.deepcopy(snapshot[key]) for key in ("company", "mode",
        "research_submode", "result_version", "legacy", "parent", "old_document_id",
        "new_document_id") if key in snapshot})
    return result


def _source_gap(point, evidence):
    gap = gap_for(point, evidence)
    reused = evidence.get("fact_reuse") or {}
    if reused.get("fact_ids"):
        remaining = reused.get("unproven_components", [])
        gap.update(missing="；".join(remaining) or "本期数字已经复用核对，仅复核原句其他限定范围。",
            where="已有统一事实证明见 fact_ids；仅查阅未闭合的口径定义、同比基期及经营解释。",
            query=" ".join([reused.get("period", ""), reused.get("metric", ""), "剩余限定范围"]),
            note="本期金额或比率水平已核对，不重复要求查找同一原格。")
    return gap


TERMINAL = {"completed", "partial", "failed", "cancelled", "interrupted"}


@dataclass(frozen=True)
class DocumentSummary:
    """A picker entry: deliberately has no parsed pages or source proof."""

    id: str
    meta: DocumentMeta
    format: str
    acquired_at: str


def _number_result(before: dict | None, after: dict | None) -> dict:
    from .domain import Quantity
    left = Quantity.model_validate(before["quantity"]) if before and before.get("quantity") else None
    right = Quantity.model_validate(after["quantity"]) if after and after.get("quantity") else None
    result = compare_quantities(left, right)
    if result["status"] == "computed":
        return {"status": "needs_source_review", "proposed_old": str(left.value),
                "proposed_new": str(right.value), "unit": left.unit,
                "reason": "模型抽取的指标、年份与数值绑定尚未经人工或表格规则核验，暂不输出修订幅度。"}
    return result


def _quantity_is_located(point, company: str) -> bool:
    """A lexical guard only; passing does not prove financial row/column binding."""
    quantity = point.quantity
    if quantity is None:
        return True
    tokens = re.findall(r"[-+]?\d+(?:\.\d+)?", point.quote.text.replace(",", ""))
    return quantity.company == company and quantity.value in [Decimal(n) for n in tokens]


class RunArchive:
    def __init__(self, root: Path, provider: ModelProvider | None = None, *, timeout: float = 600, catalog=None,
                 financial_config: Path | None = None):
        self.root = Path(root).resolve()
        self.root.mkdir(parents=True, exist_ok=True)
        self.provider = provider or default_provider()
        self.alignment_strategy = os.environ.get("VIEWPOINT_ALIGNMENT") or (
            "exact" if isinstance(self.provider, CLI_PROVIDERS) else "model")
        if self.alignment_strategy not in {"exact", "model"}:
            raise ValueError("配对方式须为exact或model")
        self.timeout = timeout
        self.financial_config = financial_config
        self.catalog = catalog
        self._guard = threading.RLock()
        self._progress_cache = {}
        self._progress_cache_guard = threading.RLock()
        self._closed = False
        self._lease = (self.root / "service.lock").open("a+b")
        try:
            self._lease.seek(0)
            if self._lease.read(1) == b"":
                self._lease.write(b"0")
                self._lease.flush()
            self._lease.seek(0)
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(self._lease.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(self._lease.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as error:
            self._lease.close()
            raise RuntimeError("此资料库已有运行中的服务，请使用原网页") from error
        self._pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="viewpoint")
        with self._db() as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS documents (id TEXT PRIMARY KEY, value TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS reading_records (document_id TEXT PRIMARY KEY, value TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS runs (
                  id TEXT PRIMARY KEY, request_id TEXT UNIQUE NOT NULL, spec TEXT NOT NULL,
                  budget_root TEXT NOT NULL, status TEXT NOT NULL, cancelled INTEGER NOT NULL DEFAULT 0);
                CREATE TABLE IF NOT EXISTS snapshots (
                  seq INTEGER PRIMARY KEY AUTOINCREMENT, run_id TEXT NOT NULL, value TEXT NOT NULL,
                  sha256 TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS attempts (
                  id INTEGER PRIMARY KEY AUTOINCREMENT, run_id TEXT NOT NULL, budget_root TEXT NOT NULL,
                  task TEXT NOT NULL, created_at TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS events (
                  seq INTEGER PRIMARY KEY AUTOINCREMENT, run_id TEXT NOT NULL, kind TEXT NOT NULL,
                  value TEXT NOT NULL, created_at TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS lookups (
                  id INTEGER PRIMARY KEY AUTOINCREMENT, run_id TEXT NOT NULL,
                  budget_root TEXT NOT NULL, created_at TEXT NOT NULL);
            """)
            interrupted = db.execute("SELECT id FROM runs WHERE status IN ('queued','running')").fetchall()
        for (run_id,) in interrupted:
            snapshot = self.read(run_id)
            snapshot["status"] = "interrupted"
            snapshot["errors"].append("上次服务中断。保留已预留调用和部分结果，未自动重试。")
            self._save(snapshot)
        # Freeze the compatibility index before new workflow steps can write
        # their own receipts; those internal steps must not become public tasks.
        if self.financial_config is not None:
            from .analysis_workflow import legacy_financial_runs
            legacy_financial_runs(self)

    @contextmanager
    def _db(self):
        db = sqlite3.connect(self.root / "archive.sqlite3", timeout=30)
        try:
            db.execute("PRAGMA journal_mode=WAL")
            with db:
                yield db
        finally:
            db.close()

    def _event(self, run_id: str, kind: str, value: dict) -> None:
        with self._db() as db:
            db.execute("INSERT INTO events(run_id,kind,value,created_at) VALUES(?,?,?,?)",
                       (run_id, kind, _json(value), _now()))

    def ingest(self, path: Path, metadata: DocumentMeta, *, deadline=None, cancelled=None, progress=None) -> Document:
        from .corpus import ParsingStopped, _parsing_checkpoint, parse_pdf
        from .materials import NATIVE_RECIPE, parse_native, save_original
        from .pdf_reading import ReadingReceipt, ReadingWriter, recipe_identity
        with self._guard:
            if self._closed:
                raise RuntimeError("服务已关闭")
            if not hasattr(self, "_ingest_guard"):
                self._ingest_guard = threading.RLock()
        with self._ingest_guard:
            try:
                _parsing_checkpoint(deadline, cancelled)
                location, digest, _ = save_original(self.root / "sources", Path(path).name,
                                                    path=path, cancelled=cancelled)
                extension = location.suffix.lstrip(".")
                reading = None
                document = None
                with self._db() as db:
                    cached = db.execute("SELECT d.value,r.value FROM documents d LEFT JOIN reading_records r ON r.document_id=d.id WHERE json_extract(d.value,'$.sha256')=?", (digest,)).fetchall()
                for cached_document, cached_reading in cached:
                    candidate = Document.model_validate_json(cached_document)
                    if extension == "pdf":
                        usable = f"recipe/{recipe_identity()};" in candidate.parser and cached_reading is not None
                    else:
                        usable = candidate.parser == f"{NATIVE_RECIPE};{extension}"
                    if usable:
                        if text_digest(candidate.pages) != candidate.text_sha256 or candidate.sha256 != digest:
                            raise ValueError("资料解析缓存的冻结文本摘要不一致")
                        if cached_reading:
                            reading = ReadingReceipt.model_validate_json(cached_reading)
                            if reading.source_sha256 != digest or reading.text_sha256 != candidate.text_sha256:
                                raise ValueError("阅读缓存与原件或冻结文本版本不一致")
                            from .pdf_reading import verify_packet
                            verify_packet(self.root / "readings", reading)
                        document = candidate.model_copy(update={"meta": metadata})
                        break
                options = {"deadline": deadline, "cancelled": cancelled} if deadline is not None or cancelled else {}
                if document is None:
                    if extension == "pdf":
                        with ReadingWriter(self.root / "readings", source_sha256=digest) as writer:
                            document = parse_pdf(location, metadata, reading_sink=writer.add_page,
                                                 **({"progress": progress} if progress is not None else {}), **options)
                            reading = writer.finish(document)
                    else:
                        document = parse_native(location, metadata, **options)
                _parsing_checkpoint(deadline, cancelled)
            except ParsingStopped as error:
                raise ModelFailure(error.status, str(error)) from error
            # Metadata is versioned: correcting a date must not alter an old run's source.
            identity = hashlib.sha256((digest + metadata.model_dump_json() + document.parser
                                       + document.text_sha256).encode()).hexdigest()[:24]
            document = document.model_copy(update={"id": identity})
            with self._db() as db:
                existing = db.execute("SELECT value FROM documents WHERE id=?", (identity,)).fetchone()
                if existing:
                    if reading is not None:
                        db.execute("INSERT OR IGNORE INTO reading_records VALUES(?,?)",
                                   (identity, reading.model_dump_json()))
                    return Document.model_validate_json(existing[0])
                db.execute("INSERT INTO documents VALUES(?,?)", (identity, document.model_dump_json()))
                if reading is not None:
                    db.execute("INSERT INTO reading_records VALUES(?,?)", (identity, reading.model_dump_json()))
            self._event("library", "file_import", {"id": identity, "sha256": digest,
                                                  "text_sha256": document.text_sha256})
            return document

    def source_path(self, document: Document) -> Path:
        from .materials import source_path
        return source_path(self, document)

    def reading_record(self, document_id: str):
        from .pdf_reading import ReadingReceipt, verify_packet

        with self._db() as db:
            row = db.execute("SELECT value FROM reading_records WHERE document_id=?", (document_id,)).fetchone()
        if row is None:
            return None
        reading = ReadingReceipt.model_validate_json(row[0])
        verify_packet(self.root / "readings", reading)
        return reading

    def ensure_reading_version(self, document_id: str) -> Document:
        """Use current reading for a new analysis; never rewrite an old document or run."""
        from .pdf_reading import recipe_identity

        document = next((d for d in self.documents() if d.id == document_id), None)
        if document is None:
            raise ValueError("要重读的文档不存在")
        from .limits import hash_file
        source = self.source_path(document)
        if hash_file(source) != document.sha256:
            raise ValueError("要重读的原件散列不符，不能当作新原件继续")
        if document.format != "pdf":
            from .materials import NATIVE_RECIPE
            if document.parser == f"{NATIVE_RECIPE};{document.format}":
                return document
            return self.ingest(source, document.meta)
        if (f"recipe/{recipe_identity()};" in document.parser
                and self.reading_record(document.id) is not None):
            return document
        return self.ingest(source, document.meta)

    def documents(self, ids=None) -> list[Document]:
        """Read only requested originals; omitted ids preserve the existing API."""
        identifiers = list(dict.fromkeys(ids)) if ids is not None else None
        if identifiers == []:
            return []
        with self._db() as db:
            if identifiers is None:
                rows = db.execute("SELECT value FROM documents ORDER BY rowid DESC").fetchall()
            else:
                rows = db.execute("SELECT value FROM documents WHERE id IN ("
                    + ",".join("?" for _ in identifiers) + ") ORDER BY rowid DESC", identifiers).fetchall()
        return [Document.model_validate_json(row[0]) for row in rows]

    def document_summaries(self) -> list[DocumentSummary]:
        """Select identity metadata without transferring every page to a picker."""
        with self._db() as db:
            rows = db.execute("SELECT id,json_extract(value,'$.meta'),"
                "coalesce(json_extract(value,'$.format'),'pdf'),json_extract(value,'$.acquired_at') "
                "FROM documents ORDER BY rowid DESC").fetchall()
        return [DocumentSummary(row[0], DocumentMeta.model_validate_json(row[1]), row[2], row[3])
                for row in rows]

    def runs(self) -> list[dict]:
        with self._db() as db:
            ids = db.execute("SELECT id FROM runs ORDER BY rowid DESC").fetchall()
        return [self.read(row[0]) for row in ids]

    def submit_analysis(self, spec: dict) -> str:
        from .analysis_workflow import submit_analysis
        return submit_analysis(self, spec)

    def analysis_runs(self, *, company=None, mode=None) -> list[dict]:
        from .analysis_workflow import analysis_runs
        return analysis_runs(self, company=company, mode=mode)

    def analysis_progress(self, run_id: str) -> dict:
        """Return a small, current execution view without rereading large results.

        Cache only the pure progress projection, keyed by the latest persisted
        checkpoint, task state and database-file revision. Full result reads, replay and exports keep their
        existing content and source verification. An external appended stage
        or status update is observed on the next poll.
        """
        if run_id.startswith("legacy-financial-"):
            return _progress_projection(self.read(run_id))
        with self._db() as db:
            # sha256 follows the potentially huge value in the SQLite record.
            # Selecting it even on cache hits traverses the result's overflow
            # pages. Use seq plus cheap DB/WAL metadata instead; an external
            # edit to an existing row also invalidates the cache. The verified
            # full read remains the cold-path authority.
            row = db.execute("SELECT s.seq,r.status FROM snapshots s "
                "JOIN runs r ON r.id=s.run_id WHERE s.run_id=? ORDER BY s.seq DESC LIMIT 1",
                (run_id,)).fetchone()
        if row is None:
            raise ValueError("任务不存在")
        revision = (*row, _progress_file_revision(self.root))
        with self._progress_cache_guard:
            cached = self._progress_cache.get(run_id)
            if cached is not None and cached[0] == revision:
                return copy.deepcopy(cached[1])
        # Cold reads verify the complete checkpoint once. If a newer one is
        # saved during this read, the following poll will see a different key.
        snapshot = self.read(run_id)
        projected = _progress_projection(snapshot)
        if snapshot.get("status") != row[1]:
            projected["progress_notice"] = "任务状态刚有更新，当前展示最近存档的进度；下一次刷新会继续核对。"
        if _progress_file_revision(self.root) == revision[-1]:
            self._remember_progress(run_id, revision, projected)
        return copy.deepcopy(projected)

    def _remember_progress(self, run_id, revision, projected):
        with self._progress_cache_guard:
            self._progress_cache.pop(run_id, None)
            if projected.get("progress_notice"):
                return
            while len(self._progress_cache) >= 8:
                self._progress_cache.pop(next(iter(self._progress_cache)))
            self._progress_cache[run_id] = (revision, projected)

    def revise_analysis(self, run_id: str, reason: str, request_id: str) -> str:
        from .analysis_workflow import revise_analysis
        return revise_analysis(self, run_id, reason, request_id)

    def record_analysis_review(self, run_id: str, review: dict, reason: str, request_id: str) -> str:
        from .workflow_reviews import record_review
        return record_review(self, run_id, review, reason, request_id)

    def read(self, run_id: str) -> dict:
        if run_id.startswith("legacy-financial-"):
            from .analysis_workflow import read_legacy
            return read_legacy(self, run_id)
        with self._db() as db:
            row = db.execute("SELECT value,sha256 FROM snapshots WHERE run_id=? ORDER BY seq DESC LIMIT 1",
                             (run_id,)).fetchone()
        if row is None:
            raise ValueError("任务不存在")
        if hashlib.sha256(row[0].encode()).hexdigest() != row[1]:
            raise ValueError("运行快照校验失败")
        return json.loads(row[0])

    def _save(self, snapshot: dict) -> None:
        value = _json(snapshot)
        with self._db() as db:
            digest = hashlib.sha256(value.encode()).hexdigest()
            cursor = db.execute("INSERT INTO snapshots(run_id,value,sha256) VALUES(?,?,?)",
                       (snapshot["id"], value, digest))
            db.execute("UPDATE runs SET status=? WHERE id=?", (snapshot["status"], snapshot["id"]))
        # The worker already has this checkpoint in memory. Pollers need only
        # its small execution projection, never a second 60 MB JSON copy.
        projected = _progress_projection(snapshot)
        try:
            revision = _progress_file_revision(self.root)
            # Another connection can replace this very checkpoint after our
            # commit. Read its stored hash once when prewarming (never on hot
            # polls), so an old projection is not bound to a newer file stamp.
            with self._db() as db:
                stored = db.execute("SELECT sha256 FROM snapshots WHERE seq=? AND run_id=?",
                                    (cursor.lastrowid, snapshot["id"])).fetchone()
            if stored == (digest,) and _progress_file_revision(self.root) == revision:
                self._remember_progress(snapshot["id"],
                    (cursor.lastrowid, snapshot["status"], revision), projected)
        except (sqlite3.Error, OSError):
            # This is optional UI prewarming after a successful commit. A cold
            # progress read can retry; core serialization/DB errors above still
            # propagate normally and are never swallowed here.
            pass

    def _validate_pair(self, old_id: str, new_id: str) -> tuple[Document, Document]:
        docs = {d.id: d for d in self.documents()}
        if old_id not in docs or new_id not in docs:
            raise ValueError("请先导入两份研报")
        old, new = docs[old_id], docs[new_id]
        if old.meta.kind != "report" or new.meta.kind != "report":
            raise ValueError("只能比较两份研报")
        if (old.meta.company, old.meta.institution) != (new.meta.company, new.meta.institution):
            raise ValueError("请使用同公司、同券商研报")
        if not old.meta.company.strip() or not old.meta.institution.strip():
            raise ValueError("公司与券商不能为空")
        if (old.meta.date_conflict or new.meta.date_conflict or old.meta.published_at is None
                or new.meta.published_at is None or old.meta.published_at >= new.meta.published_at):
            raise ValueError("研报日期须已确认，旧报告必须早于新报告")
        return old, new

    def submit(self, old_id: str, new_id: str, request_id: str) -> str:
        self._validate_pair(old_id, new_id)
        spec = {"old_id": old_id, "new_id": new_id}
        return self._enqueue(spec, request_id)

    def reanalyze(self, run_id: str, request_id: str) -> str:
        previous = self.read(run_id)
        if previous.get("analysis_spec"):
            return self.revise_analysis(run_id, "按原选材重新核对并保留历史版本", request_id)
        old = self.ensure_reading_version(previous["old_document_id"])
        new = self.ensure_reading_version(previous["new_document_id"])
        self._validate_pair(old.id, new.id)
        eligible = {}
        for document in self.documents():
            meta = document.meta
            if (meta.kind == "disclosure" and meta.company == new.meta.company and not meta.date_conflict
                    and meta.published_at is not None and meta.published_at < new.meta.published_at):
                eligible.setdefault((document.sha256, meta.model_dump_json()), document)
        for document in eligible.values():
            self.ensure_reading_version(document.id)
        return self._enqueue({"old_id": old.id, "new_id": new.id, "supersedes": run_id}, request_id)

    def refresh_research_layers(self, run_id: str, request_id: str, *, rebuild_financial: bool = False) -> str:
        """Create an immutable offline child; inherited model extraction is identified.

        Replays all original source proofs first. This method makes no provider call,
        changes no document/reading version and never rewrites a historical snapshot.
        """
        if self.read(run_id).get("analysis_spec"):
            raise ValueError("新版统一任务请使用本次结果中的重新核对入口；旧版离线升级不适用于综合流程。")
        if not request_id or len(request_id) > 128:
            raise ValueError("无效请求编号")
        spec = {"parent": run_id, "processing_mode": "deterministic_research_refresh", "rebuild_financial": rebuild_financial}
        with self._guard:
            if self._closed:
                raise RuntimeError("服务已关闭")
            with self._db() as db:
                prior = db.execute("SELECT id,spec FROM runs WHERE request_id=?", (request_id,)).fetchone()
            if prior:
                if prior[1] != _json(spec):
                    raise ValueError("同一请求编号对应了不同输入")
                return prior[0]
            parent = self.replay(run_id)
            if parent["status"] not in TERMINAL:
                raise ValueError("请等待原任务结束再进行确定性复核")
            docs = {d.id: d for d in self.documents()}
            snapshot = copy.deepcopy(parent)
            identifier = uuid.uuid4().hex
            started = time.monotonic()
            from .chart_coverage import build_chart_coverage
            from .critical_topics import build_critical_topic_review
            from .fact_registry import attach_fact_checks
            from .investment_research import build_research_chain
            snapshot.update(id=identifier, parent=run_id, supersedes=None,
                processing_mode="deterministic_research_refresh", created_at=_now(),
                stage="离线复核完成：必检主题、事实复用与投资研究链已更新",
                inherited_analysis={"run_id": run_id, "analysis_revision": parent.get("analysis_revision"),
                    "status": parent["status"], "model": parent.get("model"),
                    "new_model_attempts": parent.get("model_new_attempts", parent.get("budget_used", 0)),
                    "cache_hits": parent.get("model_cache_hits", 0), "errors": parent.get("errors", []),
                    "note": "正文观点、配对、视觉读图及阅读版本沿用已回放父记录；本次没有重新提取或调用模型。"},
                model_new_attempts=0, model_cache_hits=0, model_cache_tasks=[], call_timings=[],
                analysis_revision=analysis_revision())
            if rebuild_financial:
                if self.financial_config is None:
                    raise ValueError("未配置财务工作区，不能重新核验财务维度")
                from .chart_grounding import ground_chart_review
                from .chart_value_inference import build_chart_value_readouts
                from .research_financial_bridge import build_financial_bundle
                deadline = time.monotonic()+self.timeout
                snapshot["financial_analysis"] = build_financial_bundle(self.root, self.financial_config,
                    [docs[snapshot["old_document_id"]], docs[snapshot["new_document_id"]]], docs,
                    lambda: self._checkpoint(snapshot, deadline))
                self._extend_chart_history(snapshot, docs,
                    [docs[snapshot["old_document_id"]], docs[snapshot["new_document_id"]]], deadline)
                financial_bundle = snapshot["financial_analysis"]
                used = [r["filing_document_id"] for r in financial_bundle.get("reports", [])]
                used += [r["filing_document_id"] for r in financial_bundle.get("supplemental_reports", [])]
                used += [q["document_id"] for q in financial_bundle.get("quarterly_facts", [])]
                snapshot["source_ids"] = list(dict.fromkeys([*snapshot["source_ids"], *used]))
                if financial_bundle.get("status") != "completed":
                    snapshot["status"] = "partial"
                    snapshot.setdefault("limitations", []).append("财务维度更新存在局部缺口，详见财务证明中的issues。")
                if snapshot.get("chart_review"):
                    snapshot["chart_review"] = ground_chart_review(snapshot["chart_review"], snapshot["financial_analysis"], docs)
                    snapshot["chart_review"]["value_readouts"] = build_chart_value_readouts(snapshot["financial_analysis"], docs)
                snapshot["inherited_analysis"]["financial_rebuilt"] = True
                snapshot["inherited_analysis"]["note"] += "财报原格与维度已按本机当前规则重新计算；原始视觉读数保持不变。"
            snapshot["critical_topic_review"] = build_critical_topic_review(
                docs[snapshot["old_document_id"]], docs[snapshot["new_document_id"]])
            attach_fact_checks(snapshot, docs)
            from .shared_evidence import attach_shared_evidence
            attach_shared_evidence(snapshot, docs)
            for finding in snapshot.get("findings", []):
                finding["conclusion"] = finding_conclusion(finding)
                finding["certainty"] = classify_finding(finding, snapshot.get("forecast_comparisons", []))
                finding["evidence_gaps"] = [_source_gap(finding[e["side"]], e) for e in finding.get("evidence", [])
                    if e["status"] != "supports" and finding.get(e["side"])]
            snapshot["research_summary"] = research_summary(snapshot)
            snapshot["research_summary"]["gaps"] = [{"finding_id": f["id"], **gap}
                for f in snapshot.get("findings", []) for gap in f.get("evidence_gaps", [])]
            snapshot["result_groups"] = group_results(snapshot)
            snapshot["chart_coverage"] = build_chart_coverage(snapshot.get("chart_review", {}))
            snapshot["investment_research"] = build_research_chain(snapshot, docs)
            snapshot["elapsed_seconds"] = round(time.monotonic() - started, 3)
            snapshot["finished_at"] = _now()
            snapshot.setdefault("limitations", []).append("本次仅更新确定性研究层；没有重新进行模型抽取、视觉读图或冷启动研究。")
            with self._db() as db:
                budget_root = db.execute("SELECT budget_root FROM runs WHERE id=?", (run_id,)).fetchone()[0]
                snapshot["budget_used"] = db.execute("SELECT COUNT(*) FROM attempts WHERE budget_root=?", (budget_root,)).fetchone()[0]
                value = _json(snapshot)
                db.execute("INSERT INTO runs(id,request_id,spec,budget_root,status) VALUES(?,?,?,?,?)",
                    (identifier, request_id, _json(spec), budget_root, snapshot["status"]))
                db.execute("INSERT INTO snapshots(run_id,value,sha256) VALUES(?,?,?)",
                    (identifier, value, hashlib.sha256(value.encode()).hexdigest()))
            return identifier

    def fork(self, run_id: str, finding_id: str, correction: str, request_id: str) -> str:
        parent = self.read(run_id)
        if parent.get("analysis_spec"):
            from .analysis_workflow import fork_analysis
            return fork_analysis(self, run_id, finding_id, correction, request_id)
        if parent.get("schema_version") != 4 or parent.get("viewpoint_contract") != "atomic-v2":
            raise ValueError("旧版未执行本次来源与量度检查；请从分析研报启动新版完整分析，原结果仍可查看和导出。")
        if parent["status"] not in TERMINAL:
            raise ValueError("请等待原任务结束再复核")
        if not correction.strip() or len(correction) > 4000:
            raise ValueError("请填写 1–4000 字的具体复核意见")
        if not any(f["id"] == finding_id for f in parent["findings"]):
            raise ValueError("复核对象不存在")
        with self._db() as db:
            budget_root = db.execute("SELECT budget_root FROM runs WHERE id=?", (run_id,)).fetchone()[0]
        spec = {"old_id": parent["old_document_id"], "new_id": parent["new_document_id"],
                "parent": run_id, "finding_id": finding_id, "correction": correction}
        return self._enqueue(spec, request_id, budget_root)

    def _enqueue(self, spec: dict, request_id: str, budget_root: str | None = None) -> str:
        if not request_id or len(request_id) > 128:
            raise ValueError("无效请求编号")
        with self._guard, self._db() as db:
            if self._closed:
                raise RuntimeError("服务已关闭")
            previous = db.execute("SELECT id,spec FROM runs WHERE request_id=?", (request_id,)).fetchone()
            if previous:
                if previous[1] != _json(spec):
                    raise ValueError("同一请求编号对应了不同输入")
                return previous[0]
            run_id = uuid.uuid4().hex
            db.execute("INSERT INTO runs(id,request_id,spec,budget_root,status) VALUES(?,?,?,?,?)",
                       (run_id, request_id, _json(spec), budget_root or run_id, "queued"))
            snapshot = {"id": run_id, "status": "queued", "stage": "等待分析",
                        "old_document_id": spec["old_id"], "new_document_id": spec["new_id"],
                        "findings": [], "errors": [], "coverage": {}, "budget_used": 0,
                        "model_new_attempts": 0, "model_cache_hits": 0, "model_cache_tasks": [],
                        "created_at": _now(), "model": self.provider.model,
                        "timeout_seconds": self.timeout,
                        "alignment_strategy": self.alignment_strategy,
                        "analysis_revision": analysis_revision(), "supersedes": spec.get("supersedes"),
                        "limitations": ["模型判断需人工复核；精确引用校验不代表语义已证实。",
                                        "官网补查仅限已核验目录，目录无命中不等于全网无证据。" if self.catalog
                                        else "当前任务未启用官网目录补查，只检索已导入资料。"],
                        "source_ids": [], "parent": spec.get("parent"), "schema_version": 4,
                        "viewpoint_contract": "atomic-v2", "pairing_rejections": [], "source_checks": []}
            value = _json(snapshot)
            db.execute("INSERT INTO snapshots(run_id,value,sha256) VALUES(?,?,?)",
                       (run_id, value, hashlib.sha256(value.encode()).hexdigest()))
        self._pool.submit(self._work, run_id, spec)
        return run_id

    def cancel(self, run_id: str) -> None:
        with self._db() as db:
            db.execute("UPDATE runs SET cancelled=1 WHERE id=? AND status IN ('queued','running')", (run_id,))

    def _cancelled(self, run_id: str) -> bool:
        with self._db() as db:
            row = db.execute("SELECT cancelled FROM runs WHERE id=?", (run_id,)).fetchone()
        return bool(row and row[0])

    def _checkpoint(self, snapshot: dict, deadline: float) -> None:
        if self._cancelled(snapshot["id"]):
            raise ModelFailure("cancelled", "用户取消了任务")
        if time.monotonic() >= deadline:
            limit = snapshot.get("timeout_seconds", self.timeout)
            raise ModelFailure("timeout", f"任务已达{limit:g}秒执行上限，保留部分结果")

    def _model_cache(self):
        from .model_optimization import ModelCallCacheStore

        lock = getattr(self, "_exact_model_cache_lock", None)
        if lock is None:
            lock = threading.Lock()
            self._exact_model_cache_lock = lock
        with lock:
            cache = getattr(self, "_exact_model_cache", None)
            if cache is None:
                cache = ModelCallCacheStore(self.root / "model-cache.sqlite3")
                self._exact_model_cache = cache
            return cache

    def _resolve_call_effort(self, snapshot: dict, task: str) -> str:
        from .model_optimization import STRONG_TASKS

        spec = snapshot.get("analysis_spec") or {}
        explicit = snapshot.get("reasoning_effort") or (spec.get("reasoning_effort") if isinstance(spec, dict) else None)
        if explicit in {"low", "medium", "high"}:
            return explicit
        if snapshot.get("high_intensity_review") or (isinstance(spec, dict) and spec.get("high_intensity_review")):
            return "high"
        active_provider = self._provider_for_snapshot(snapshot)
        provider_effort = getattr(active_provider, "reasoning_effort", "low")
        if provider_effort in {"high", "xhigh", "max"}:
            return provider_effort
        if task in STRONG_TASKS:
            return "medium" if provider_effort == "low" else provider_effort
        return provider_effort

    def _provider_for_snapshot(self, snapshot: dict) -> ModelProvider:
        spec = snapshot.get("analysis_spec") if isinstance(snapshot, dict) else None
        return provider_for_spec(self.provider, spec if isinstance(spec, dict) else {})

    def _call(self, snapshot: dict, task: str, payload: dict, schema_type, deadline: float):
        import inspect

        from .model_optimization import build_exact_cache_key, task_prompt_version
        from .provider import _validated_images

        self._checkpoint(snapshot, deadline)
        schema = schema_type.model_json_schema()
        effective_effort = self._resolve_call_effort(snapshot, task)
        exact_key = None
        active_provider = self._provider_for_snapshot(snapshot)
        if isinstance(active_provider, CLI_PROVIDERS):
            schema = _strict_schema(schema)
            image_paths = _validated_images(task, payload, self.root)
            image_digests = [hashlib.sha256(path.read_bytes()).hexdigest() for path in image_paths]
            exact_key = build_exact_cache_key(
                model=cache_model_id(active_provider),
                reasoning_effort=effective_effort,
                task=task,
                prompt_version=task_prompt_version(task),
                input_evidence=payload,
                output_schema=schema,
                image_digests=image_digests,
            )
            sqlite_hit = self._model_cache().get(exact_key)
            if sqlite_hit is not None:
                try:
                    result = schema_type.model_validate(sqlite_hit)
                except ValidationError:
                    pass
                else:
                    self._checkpoint(snapshot, deadline)
                    self._event(snapshot["id"], "model_cache", {"cache": "sqlite", "cache_key": exact_key.digest[:16],
                        "task": task, "reasoning_effort": effective_effort,
                        "result_sha256": hashlib.sha256(_json(sqlite_hit).encode()).hexdigest()})
                    snapshot["model_cache_hits"] = snapshot.get("model_cache_hits", 0) + 1
                    snapshot.setdefault("model_cache_tasks", []).append(task)
                    return result
            cached = active_provider.cached_response(
                task, payload, schema, self.root / "calls", reasoning_effort=effective_effort
            )
            if cached:
                try:
                    result = schema_type.model_validate(cached[0])
                except ValidationError:
                    pass
                else:
                    self._model_cache().put(exact_key, cached[0], elapsed_ms=0)
                    self._checkpoint(snapshot, deadline)
                    self._event(snapshot["id"], "model_cache", {"attempt": cached[1], "task": task,
                        "reasoning_effort": effective_effort,
                        "result_sha256": hashlib.sha256(_json(cached[0]).encode()).hexdigest()})
                    snapshot["model_cache_hits"] = snapshot.get("model_cache_hits", 0) + 1
                    snapshot.setdefault("model_cache_tasks", []).append(task)
                    return result
        with self._db() as db:
            db.execute("BEGIN IMMEDIATE")
            budget_root = db.execute("SELECT budget_root FROM runs WHERE id=?", (snapshot["id"],)).fetchone()[0]
            from .analysis_workflow import model_attempt_limit
            root_spec = json.loads(db.execute("SELECT spec FROM runs WHERE id=?", (budget_root,)).fetchone()[0])
            limit = model_attempt_limit(root_spec)
            count = db.execute("SELECT COUNT(*) FROM attempts WHERE budget_root=?", (budget_root,)).fetchone()[0]
            snapshot["budget_used"] = count
            snapshot["budget_limit"] = limit
            if count >= limit:
                allowance = "八" if limit == 8 else str(limit)
                raise ModelFailure("budget_exhausted", f"该任务及其纠正后代已用满{allowance}次模型尝试")
            attempt = db.execute("INSERT INTO attempts(run_id,budget_root,task,created_at) VALUES(?,?,?,?)",
                                 (snapshot["id"], budget_root, task, _now())).lastrowid
        snapshot["budget_used"] = count + 1
        snapshot["budget_limit"] = limit
        snapshot["model_new_attempts"] = snapshot.get("model_new_attempts", 0) + 1
        self._save(snapshot)
        output = self.root / "calls" / f"{attempt:06d}"
        self._event(snapshot["id"], "model_reserved", {"attempt": attempt, "task": task,
                    "reasoning_effort": effective_effort,
                    "input_sha256": hashlib.sha256(_json(payload).encode()).hexdigest(),
                    "schema_sha256": hashlib.sha256(_json(schema).encode()).hexdigest()})
        started = time.monotonic()
        if effective_effort in {"high", "xhigh", "max"}:
            timeouts = {"extract": 180, "select": 180, "align": 120, "assess": 120, "revise": 120, "chart": 240,
                        "pdf_review": 120, "financial_two_year_review": 180, "broker_thesis_tracker": 180,
                        "valuation_context": 150, "incremental_quarter_update": 150}
        else:
            timeouts = {"extract": 120, "select": 120, "align": 90, "assess": 90, "revise": 90, "chart": 210,
                        "pdf_review": 90, "financial_two_year_review": 150, "broker_thesis_tracker": 150,
                        "valuation_context": 120, "incremental_quarter_update": 120}
        call_deadline = min(deadline, started + timeouts.get(task, 120))
        propose_kwargs = (
            {"reasoning_effort": effective_effort}
            if "reasoning_effort" in inspect.signature(active_provider.propose).parameters else {}
        )
        try:
            response = active_provider.propose(task, payload, schema, output,
                                               call_deadline, lambda: self._cancelled(snapshot["id"]),
                                               **propose_kwargs)
            result = schema_type.model_validate(response)
            self._checkpoint(snapshot, deadline)
            if exact_key is not None:
                self._model_cache().put(exact_key, response, elapsed_ms=int((time.monotonic() - started) * 1000))
            self._event(snapshot["id"], "model_validated", {"attempt": attempt, "reasoning_effort": effective_effort})
            return result
        except (ValidationError, ModelFailure) as error:
            self._event(snapshot["id"], "model_rejected", {"attempt": attempt, "error": str(error)})
            raise
        finally:
            snapshot.setdefault("call_timings", []).append({"task": task,
                "reasoning_effort": effective_effort,
                "elapsed_seconds": round(time.monotonic() - started, 3),
                "allocated_seconds": round(max(0, call_deadline - started), 3)})

    def _check_source(self, doc: Document, run_id: str) -> None:
        from .analysis_workflow import _hash
        from .materials import source_path
        path = source_path(self, doc)
        if _hash(path) != doc.sha256 or text_digest(doc.pages) != doc.text_sha256:
            raise ValueError("资料原件或冻结文本被改变")
        self._event(run_id, "source_read", {"document_id": doc.id, "sha256": doc.sha256})

    def _extract(self, doc: Document, snapshot: dict, deadline: float) -> list[dict]:
        sent, truncated = extraction_pages(doc)
        if doc.format != "pdf":
            locations = {page.number: page.location for page in doc.pages}
            sent = [{**page, "location": locations.get(page["page"], {})} for page in sent]
        native_context = {"source_format": doc.format,
            "native_location_note": "page 为原PDF物理页。" if doc.format == "pdf" else
                "page 是原生文档内部证据块编号，必须原样引用；其含义由 location 指明，不是PDF物理页。"}
        if not sent:
            raise ValueError("研报没有可读取文字，需要 OCR 或人工转录")
        complete = len(sent) == len(doc.pages) and not truncated
        snapshot["coverage"][doc.id] = {"pages_sent": [p["page"] for p in sent],
                                       "total_pages": len(doc.pages), "complete": complete,
                                       "extraction_complete": False,
                                       "group_limits": MODEL_LIMITS, "truncated_pages": truncated,
                                       "pages_not_sent": [p.number for p in doc.pages if p.number not in {s['page'] for s in sent}],
                                       "note": "保留开头及经营、财务、风险线索页；最多8页、合计20000字符，单页8000字符；最多18条核心原子，不保证穷尽"}
        if isinstance(self._provider_for_snapshot(snapshot), CLI_PROVIDERS):
            candidates = source_candidates(sent)
            contexts = report_period_context(sent)
            snapshot["coverage"][doc.id]["period_context"] = contexts
            selected = self._call(snapshot, "select", {**native_context, "metadata": doc.meta.model_dump(mode="json"),
                "candidates": candidates, "limits": MODEL_LIMITS}, SelectedExtraction, deadline)
            result = Extraction.model_validate(selected_extraction(selected, candidates, doc.id,
                period_context=contexts, company=doc.meta.company))
            snapshot["coverage"][doc.id]["extraction_mode"] = "source-selection-v1"
        else:
            result = self._call(snapshot, "extract", {**native_context, "document_id": doc.id,
                "metadata": doc.meta.model_dump(mode="json"), "pages": sent,
                "limits": MODEL_LIMITS}, Extraction, deadline)
        snapshot["coverage"][doc.id]["groups"] = {
            group: {"returned": len(getattr(result, group)), "accepted": 0, "limit": limit}
            for group, limit in MODEL_LIMITS.items()}
        snapshot["coverage"][doc.id]["model_coverage_notes"] = [
            note.model_dump(mode="json") for note in result.coverage]
        accepted, ids = [], set()
        for group, point in ((g, p) for g in EXTRACTION_LIMITS for p in getattr(result, g)):
            try:
                if snapshot["coverage"][doc.id]["groups"][group]["accepted"] >= MODEL_LIMITS[group]:
                    snapshot["limitations"].append(f"{doc.meta.title}/{point.id} 超出本组核心观点预算，未纳入比较；原文全页保留。")
                    continue
                if point.id in ids:
                    raise ValueError("观点编号重复")
                if point.quote.document_id != doc.id:
                    raise ValueError("抽取引用了另一份报告")
                exact = verify_quote(point.quote, {doc.id: doc})
                provided = next((p["text"] for p in sent if p["page"] == point.quote.page), "")
                if point.quote.text not in provided:
                    raise ValueError("引用不在本次提供的页面片段中")
                point = self._ground(point, doc, snapshot)
                data = point.model_dump(mode="json")
                if not _quantity_is_located(point, doc.meta.company):
                    data["quantity"] = None
                    snapshot["errors"].append(f"{doc.meta.title}/{point.id} 数值未定位到引用，已禁用计算")
                data["verified_quote"] = exact.model_dump(mode="json")
                accepted.append(data)
                ids.add(point.id)
                snapshot["coverage"][doc.id]["groups"][group]["accepted"] += 1
            except ValueError as error:
                snapshot["errors"].append(f"{doc.meta.title}/{point.id} 引用拒绝：{error}")
        snapshot["limitations"].extend(result.limitations)
        if not accepted:
            raise ValueError("没有通过原文校验的观点")
        return accepted

    def _ground(self, point, doc: Document, snapshot: dict):
        grounded, notes = ground_point(point)
        if notes:
            check = {"document_id": doc.id, "viewpoint_id": point.id, "notes": notes,
                     "proposed_claim": point.claim.model_dump(mode="json"),
                     "accepted_claim": grounded.claim.model_dump(mode="json"),
                     "proposed_statement": point.statement, "accepted_statement": grounded.statement,
                     "proposed_rationale": point.rationale, "accepted_rationale": grounded.rationale}
            snapshot["source_checks"].append(check)
            self._event(snapshot["id"], "source_binding", check)
        return grounded

    def _work(self, run_id: str, spec: dict) -> None:
        snapshot = self.read(run_id)
        started = time.monotonic()
        deadline = spec.get("deadline", started + self.timeout)
        docs = {}
        try:
            self._checkpoint(snapshot, deadline)
            docs = {d.id: d for d in self.documents()}
            if spec.get("workflow"):
                from .analysis_workflow import task_documents
                docs = task_documents(snapshot, docs)
            workflow_docs = {key: doc for key, doc in docs.items() if key in spec.get("evidence_ids", [])}
            target = docs[spec["new_id"]]
            latest_disclosures = {}
            for doc in docs.values():
                if doc.meta.kind == "disclosure":
                    latest_disclosures.setdefault((doc.sha256, doc.meta.model_dump_json()), doc.id)
            docs = {key: d for key, d in docs.items() if key in (spec["old_id"], spec["new_id"])
                    or (d.meta.kind == "disclosure" and d.meta.company == target.meta.company
                        and not d.meta.date_conflict and d.meta.published_at is not None
                        and d.meta.published_at < target.meta.published_at
                        and latest_disclosures[(d.sha256, d.meta.model_dump_json())] == key)}
            if spec.get("workflow"):
                docs = workflow_docs
            snapshot["source_ids"] = list(docs)
            old, new = docs[spec["old_id"]], docs[spec["new_id"]]
            for doc in docs.values():
                self._check_source(doc, run_id)
            from .critical_topics import build_critical_topic_review
            snapshot["critical_topic_review"] = build_critical_topic_review(old, new)
            snapshot["status"] = "running"
            if self.financial_config is not None and not spec.get("parent") and not spec.get("skip_financial"):
                from .research_financial_bridge import build_financial_bundle
                snapshot["stage"] = "核验财报并生成经营变化结论"
                self._save(snapshot)
                snapshot["financial_analysis"] = build_financial_bundle(
                    self.root, self.financial_config, [old, new], docs,
                    lambda: self._checkpoint(snapshot, deadline))
                self._extend_chart_history(snapshot, docs, [old, new], deadline)
                self._save(snapshot)
            snapshot["forecast_comparisons"] = compare_report_forecasts(old, new)
            snapshot["status"] = "running"
            if spec.get("parent"):
                parent = self.replay(spec["parent"])
                # A local viewpoint correction preserves the paired financial
                # proof and chart calculations from its parent as one unit.
                workflow_financial = (spec.get("workflow") and spec.get("skip_financial")
                                      and snapshot.get("financial_analysis"))
                if parent.get("financial_analysis") and not workflow_financial:
                    snapshot["financial_analysis"] = parent["financial_analysis"]
                snapshot["source_ids"] = list(dict.fromkeys([*snapshot["source_ids"], *parent["source_ids"]]))
                snapshot["findings"] = parent["findings"]
                snapshot["coverage"] = parent["coverage"]
                snapshot["parent_errors"] = list(parent["errors"])
                retained_errors = snapshot.get("errors", []) if workflow_financial else []
                snapshot["errors"] = list(dict.fromkeys([*retained_errors, *[e for e in parent["errors"]
                    if not e.startswith(spec["finding_id"] + " ") and not e.startswith(spec["finding_id"] + "/")]]))
                snapshot["limitations"].append("本修订只重算所选条目；原任务的错误保存在 parent_errors 和原记录中。")
                selected = [f for f in snapshot["findings"] if f["id"] == spec["finding_id"]]
                selected[0]["correction"] = spec["correction"]
                selected[0]["previous_version"] = dict(selected[0])
                selected[0].pop("conclusion", None)
                selected[0].pop("reported_forecast_comparison", None)
                selected[0].update({"old": None, "new": None, "quotes": [], "number": {},
                                    "kind": "uncertain", "explanation": "等待按人工意见重新判断",
                                    "evidence": [], "questions": [], "verification": "candidate"})
                selected[0]["review_status"] = "pending"
                snapshot["stage"] = "按人工意见重新判断该条观点"
                self._save(snapshot)
                self._revise(selected[0], old, new, docs, snapshot, deadline)
            else:
                snapshot["stage"] = "抽取旧研报"
                self._save(snapshot)
                old_points = self._extract(old, snapshot, deadline)
                snapshot["extractions"] = {old.id: old_points}
                snapshot["stage"] = "抽取新研报"
                self._save(snapshot)
                new_points = self._extract(new, snapshot, deadline)
                snapshot["extractions"][new.id] = new_points
                snapshot["stage"] = "对齐观点变化"
                self._save(snapshot)
                alignment_payload = {
                    "old": [{k: p[k] for k in ("id", "claim", "topic", "statement", "stance", "rationale", "quantity")}
                            for p in old_points],
                    "new": [{k: p[k] for k in ("id", "claim", "topic", "statement", "stance", "rationale", "quantity")}
                            for p in new_points],
                                        "coverage": snapshot["coverage"]}
                if self.alignment_strategy == "exact":
                    alignment = Alignment(changes=exact_alignment(old_points, new_points))
                    snapshot["limitations"].append("本次使用唯一要素规则配对；语义不明和多义候选保留待核，未强制归并。")
                else:
                    try:
                        alignment = self._call(snapshot, "align", alignment_payload, Alignment, deadline)
                    except ModelFailure as error:
                        if error.status not in {"timeout", "budget_exhausted", "provider_error", "unavailable"}:
                            raise
                        snapshot["errors"].append(f"配对模型未完成：{error}；已保留程序可确认的对应和未决项。")
                        alignment = Alignment(changes=exact_alignment(old_points, new_points))
                old_map, new_map = {p["id"]: p for p in old_points}, {p["id"]: p for p in new_points}
                checked = check_alignment(alignment.changes, old_points, new_points, snapshot["coverage"])
                snapshot["pairing_rejections"] = [r.model_dump(mode="json") for r in checked.rejections]
                self._event(run_id, "pairing_checked", {"accepted": len(checked.pairs),
                            "rejections": snapshot["pairing_rejections"]})
                for rejection in checked.rejections:
                    if rejection.disposition == "rejected":
                        snapshot["errors"].append(f"配对拒绝 {rejection.code}: {rejection.reason}")
                for change in checked.pairs:
                    before, after = old_map.get(change.old_id), new_map.get(change.new_id)
                    kind = change.kind
                    number = _number_result(before, after)
                    finding = {"id": f"f{len(snapshot['findings']) + 1}", "kind": kind,
                               "explanation": change.explanation, "old": before, "new": after,
                               "quotes": [p["verified_quote"] for p in (before, after) if p],
                               "number": number, "questions": change.questions, "evidence": [],
                               "verification": "quoted", "review_status": "unreviewed"}
                    snapshot["findings"].append(finding)
                    self._event(run_id, "quantity_comparison", {"finding_id": finding["id"], **number})
                if not snapshot["findings"]:
                    raise ValueError("没有通过校验的观点配对")
                selected = snapshot["findings"]
                self._save(snapshot)
            snapshot["stage"] = "检索公告并核查证据"
            self._save(snapshot)

            errors_before = len(snapshot["errors"])
            self._assess(selected, old, new, docs, snapshot, deadline)
            if not spec.get("parent") and isinstance(self._provider_for_snapshot(snapshot), CLI_PROVIDERS):
                self._review_charts(old, new, snapshot, deadline, docs)
            elif spec.get("parent"):
                snapshot["chart_review"] = parent.get("chart_review", {})
            if self.catalog and not spec.get("workflow"):
                self._supplement(selected, old, new, docs, snapshot, deadline)
            for finding in selected:
                if spec.get("parent"):
                    finding["review_status"] = ("reassessed" if len(snapshot["errors"]) == errors_before
                                                else "evidence_incomplete")
            self._checkpoint(snapshot, deadline)
            snapshot["status"] = "partial" if snapshot["errors"] else "completed"
            snapshot["stage"] = "分析完成，可查看确认结论、经营含义与证据"
        except ModelFailure as error:
            snapshot["status"] = "cancelled" if error.status == "cancelled" else (
                "partial" if snapshot["findings"] or snapshot.get("extractions") else "failed")
            snapshot["errors"].append(f"{error.status}: {error}")
            snapshot["stage"] = "已保留当前结果"
        except Exception as error:
            snapshot["status"] = "partial" if snapshot["findings"] or snapshot.get("extractions") else "failed"
            snapshot["errors"].append(f"{type(error).__name__}: {error}")
            snapshot["stage"] = "流程未完整完成，已保留当前结果"
        finally:
            extractions = snapshot.get("extractions", {})
            if not snapshot["findings"] and extractions:
                a = extractions.get(spec["old_id"], [])
                b = extractions.get(spec["new_id"], [])
                checked = check_alignment(exact_alignment(a, b), a, b, snapshot["coverage"])
                maps = ({p["id"]: p for p in a}, {p["id"]: p for p in b})
                for pair in checked.pairs:
                    before, after = maps[0].get(pair.old_id), maps[1].get(pair.new_id)
                    snapshot["findings"].append({"id": f"f{len(snapshot['findings']) + 1}",
                        "kind": "uncertain", "explanation": "模型流程未完成，保留已核对原文的条目，不能确认变化。",
                        "old": before, "new": after, "quotes": [p["verified_quote"] for p in (before, after) if p],
                        "number": _number_result(before, after), "questions": [], "evidence": [],
                        "verification": "quoted", "review_status": "unreviewed"})
                if snapshot["findings"] and snapshot["status"] == "failed":
                    snapshot["status"] = "partial"
            if docs:
                from .fact_registry import attach_fact_checks
                attach_fact_checks(snapshot, docs)
                from .shared_evidence import attach_shared_evidence
                attach_shared_evidence(snapshot, docs)
            for finding in snapshot["findings"]:
                for side in ("old", "new"):
                    if finding.get(side) and not any(e.get("side") == side for e in finding["evidence"]):
                        finding["evidence"].append({"side": side, "status": "insufficient",
                            "explanation": "本侧证据核查未完成，不能确认相关解释。", "citations": [], "follow_up": []})
                bind_forecast_finding(finding, snapshot.get("forecast_comparisons", []))
                finding["conclusion"] = finding_conclusion(finding)
                finding["certainty"] = classify_finding(finding, snapshot.get("forecast_comparisons", []))
                finding["evidence_gaps"] = [_source_gap(finding[e["side"]], e) for e in finding["evidence"]
                    if e["status"] != "supports" and finding.get(e["side"])]
            snapshot["research_summary"] = research_summary(snapshot)
            snapshot["research_summary"]["gaps"] = [{"finding_id": f["id"], **gap}
                for f in snapshot.get("findings", []) for gap in f.get("evidence_gaps", [])]
            snapshot["result_groups"] = group_results(snapshot)
            if not spec.get("workflow"):
                from .investment_research import build_research_chain
                snapshot["investment_research"] = build_research_chain(snapshot, docs)
            from .chart_coverage import build_chart_coverage
            snapshot["chart_coverage"] = build_chart_coverage(snapshot.get("chart_review", {}))
            snapshot["conclusion"] = ("已逐项给出比较结论和历史依据状态，未决项保留具体核查方向。"
                                       if snapshot["findings"] else "本次没有完成有效观点抽取，不能解释为没有变化。")
            snapshot["elapsed_seconds"] = round(time.monotonic() - started, 3)
            snapshot["finished_at"] = _now()
            with self._db() as db:
                root = db.execute("SELECT budget_root FROM runs WHERE id=?", (run_id,)).fetchone()[0]
                snapshot["budget_used"] = db.execute("SELECT COUNT(*) FROM attempts WHERE budget_root=?",
                                                     (root,)).fetchone()[0]
            if spec.get("workflow"):
                snapshot["research_stage_status"] = snapshot["status"]
                snapshot["status"] = "running"
            self._save(snapshot)

    def _extend_chart_history(self, snapshot, docs, reports, deadline):
        """Add bounded qualified local history only to newly built proof bundles."""
        from .historical_quarterly import extend_historical_quarters
        try:
            extra = extend_historical_quarters(self.root, self.financial_config, reports, docs,
                snapshot["financial_analysis"], checkpoint=lambda: self._checkpoint(snapshot, deadline),
                ingest_document=lambda path, meta: self.ingest(path, meta, deadline=deadline,
                    cancelled=lambda: self._cancelled(snapshot["id"])))
            snapshot["financial_analysis"] = extra["bundle"]
            docs.update((d.id, d) for d in extra["added_documents"])
            snapshot["source_ids"] = list(dict.fromkeys([*snapshot["source_ids"], *extra["added_document_ids"]]))
        except (OSError, ValueError, KeyError) as error:
            snapshot.setdefault("limitations", []).append("历史季度原格补充未完成，未扩大核验范围：" + str(error))

    def _review_charts(self, old, new, snapshot, deadline, docs=None, *, report_documents=None):
        snapshot["stage"] = "读取图表系列并核对原表，生成经营含义"
        self._save(snapshot)
        from .chart_batches import (
            CHART_BATCH_TIMEOUT,
            chart_batch,
            completed_chart_ids,
            merge_chart_batch,
            pending_chart_batches,
            refresh_batch_status,
            resume_chart_batches,
        )
        from .materials import source_path
        documents = {document.id: document for document in (report_documents or (old, new))}
        supported = [document for document in documents.values() if source_path(self, document).suffix.lower() == ".pdf"]
        if len(supported) != len(documents):
            snapshot["limitations"].append("非PDF资料的正文和原生单元格已保留；嵌入图片未执行视觉图表读取。")
        review = prepare_charts(self.root, supported, lambda: self._checkpoint(snapshot, deadline))
        verify_chart_sources(self.root, review, documents)
        resume_chart_batches(review, snapshot.get("chart_review", {}))
        review["batching_version"] = "chart-page-batches-v1"
        snapshot["chart_review"] = review
        self._save(snapshot)
        if not review["charts"]:
            return
        stopped = None
        try:
            # Complete every first-pass page before retrying a failed page.
            # Calls and cache hits use the existing shared task budget; neither
            # a retry nor this stage acquires an independent execution window.
            for round_number in (1, 2):
                batches = pending_chart_batches(review)
                if not batches:
                    break
                for batch_index, identities in enumerate(batches):
                    self._checkpoint(snapshot, deadline)
                    remaining = deadline - time.monotonic()
                    if remaining < 5:
                        raise ModelFailure("timeout", "任务剩余时间不足以启动下一批图表读取")
                    allocation = min(CHART_BATCH_TIMEOUT, remaining / (len(batches) - batch_index))
                    if allocation < 5:
                        raise ModelFailure("timeout", "任务剩余时间不足以为下一批图表分配有效读取时限")
                    batch = chart_batch(review, identities)
                    snapshot["stage"] = (f"分批读取图表：已保留{len(completed_chart_ids(review))}／"
                        f"{len(review['charts'])}幅，第{round_number}轮")
                    attempt = {"chart_ids": identities, "round": round_number, "status": "running",
                        "allocated_seconds": round(allocation, 3)}
                    review.setdefault("batch_attempts", []).append(attempt)
                    self._save(snapshot)
                    try:
                        result = self._call(snapshot, "chart", chart_payload(batch), ChartReview,
                            min(deadline, time.monotonic() + allocation))
                        accept_chart_review(batch, result)
                        verify_chart_sources(self.root, batch, documents)
                        merge_chart_batch(review, batch)
                        attempt.update(status="completed" if not batch["unreviewed_chart_ids"]
                            and not batch.get("rejected_ids") else "partial",
                            completed_chart_ids=sorted(completed_chart_ids(batch)))
                    except (ModelFailure, ValidationError) as error:
                        status = error.status if isinstance(error, ModelFailure) else "invalid_response"
                        attempt.update(status=status, reason=str(error))
                        # A page timeout is local; later pages can still finish.
                        # Cancellation, budget exhaustion and the total deadline
                        # stop further calls, without erasing successful pages.
                        if status in {"cancelled", "budget_exhausted"}:
                            raise
                        self._checkpoint(snapshot, deadline)
                        if status not in {"timeout", "provider_error", "unavailable", "invalid_response"}:
                            raise
                    finally:
                        refresh_batch_status(review)
                        self._save(snapshot)
        except ModelFailure as error:
            stopped = error
        finally:
            refresh_batch_status(review)
            missing = review["unreviewed_chart_ids"]
            if missing or review.get("rejected_ids"):
                reason = str(stopped) if stopped else "部分图页未返回有效读取结果"
                snapshot["errors"].append(f"图表分批读取未完成：{reason}；已保留"
                    f"{len(completed_chart_ids(review))}／{len(review['charts'])}幅的读取结果，"
                    "仅未完成图表仍待核。")
            # The source-table calculations remain useful for unread figures,
            # but explicit placeholders must never count as completed batches.
            observed = {o["chart_id"] for o in review["observations"]}
            images = {image["image_id"]: image for image in review["images"]}
            for chart in review["charts"]:
                if chart["chart_id"] not in observed:
                    review["observations"].append({"chart_id": chart["chart_id"], "title": chart["title"],
                        "source": images[chart["image_id"]], "series": [], "points": [], "trends": [],
                        "readable": False, "reading": "图像读取未完成，以下仅为对应原表的独立计算。",
                        "verification_status": "unreadable", "reading_status": "not_completed",
                        "scope": review["scope"]})
            if snapshot.get("financial_analysis"):
                from .chart_grounding import ground_chart_review
                from .chart_value_inference import build_chart_value_readouts
                review = ground_chart_review(review, snapshot["financial_analysis"], docs)
                review["value_readouts"] = build_chart_value_readouts(snapshot["financial_analysis"], docs)
                snapshot["chart_review"] = review
            self._save(snapshot)
        if stopped and stopped.status == "cancelled":
            raise stopped

    def _supplement(self, findings: list[dict], old: Document, new: Document,
                    docs: dict[str, Document], snapshot: dict, deadline: float) -> None:
        from .sources import SourceFetchError
        for _ in range(2):
            pending = [f for f in findings if any(e["status"] == "insufficient" for e in f["evidence"])]
            if not pending:
                return
            self._checkpoint(snapshot, deadline)
            with self._db() as db:
                db.execute("BEGIN IMMEDIATE")
                root = db.execute("SELECT budget_root FROM runs WHERE id=?", (snapshot["id"],)).fetchone()[0]
                used = db.execute("SELECT COUNT(*) FROM lookups WHERE budget_root=?", (root,)).fetchone()[0]
                if used >= 2:
                    return
                db.execute("INSERT INTO lookups(run_id,budget_root,created_at) VALUES(?,?,?)",
                           (snapshot["id"], root, _now()))
            snapshot["lookup_rounds"] = used + 1
            snapshot["stage"] = f"官网目录补查，第 {used + 1} 轮"
            self._save(snapshot)
            imported = 0
            for side, report in (("old", old), ("new", new)):
                targets = [f for f in pending if any(e["side"] == side and e["status"] == "insufficient"
                                                    for e in f["evidence"])]
                if not targets or imported == 3:
                    continue
                query = " ".join(q for f in targets for e in f["evidence"] if e["side"] == side
                                 for q in (e.get("follow_up") or f["questions"]))
                self._event(snapshot["id"], "official_lookup", {"round": used + 1, "side": side,
                    "query": query, "cutoff": str(report.meta.published_at), "limit": 3 - imported})
                try:
                    fetched = self.catalog.fetch(query, report.meta.company, report.meta.published_at,
                        {d.meta.source_url for d in docs.values()}, self.root / "downloads", deadline,
                        lambda: self._cancelled(snapshot["id"]), limit=3 - imported)
                except SourceFetchError as error:
                    if error.status in {"cancelled", "timeout"}:
                        snapshot.setdefault("pending_imports", []).extend({
                            "path": str(path.resolve()), "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
                            "metadata": meta.model_dump(mode="json"), "status": "downloaded_not_parsed"}
                            for path, meta in error.completed)
                        self._event(snapshot["id"], "downloads_preserved", {
                            "pending_imports": snapshot.get("pending_imports", [])})
                        raise ModelFailure(error.status, str(error)) from error
                    fetched = error.completed
                    snapshot["errors"].append(str(error))
                    self._event(snapshot["id"], "official_lookup_failed", {"failures": error.failures})
                for path, metadata in fetched:
                    pending_import = {"path": str(path.resolve()), "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
                                      "metadata": metadata.model_dump(mode="json"), "status": "downloaded_not_parsed"}
                    snapshot.setdefault("pending_imports", []).append(pending_import)
                    self._save(snapshot)
                    self._checkpoint(snapshot, deadline)
                    doc = self.ingest(path, metadata, deadline=deadline,
                                      cancelled=lambda: self._cancelled(snapshot["id"]))
                    docs[doc.id] = doc
                    snapshot["pending_imports"].remove(pending_import)
                    snapshot["source_ids"] = list(docs)
                    self._save(snapshot)
                    imported += 1
                    self._event(snapshot["id"], "official_import", {"document_id": doc.id,
                                "sha256": doc.sha256, "url": doc.meta.source_url})
            snapshot["source_ids"] = list(docs)
            self._save(snapshot)
            if imported == 0:
                snapshot["limitations"].append("本轮官网目录没有可加入的新材料，待核查问题仍保留。")
                return
            for finding in pending:
                finding["evidence"] = []
            self._assess(pending, old, new, docs, snapshot, deadline)

    def _revise(self, finding: dict, old: Document, new: Document, docs: dict[str, Document],
                snapshot: dict, deadline: float) -> None:
        pages = {doc.id: [{"page": p.number, "text": p.text[:12000]}
                         for p in doc.pages[:4] if p.status == "text"] for doc in (old, new)}
        revised = self._call(snapshot, "revise", {"current": finding["previous_version"],
            "correction": finding["correction"], "old_document_id": old.id,
            "new_document_id": new.id, "pages": pages, "coverage": snapshot["coverage"]}, Revision, deadline)
        points = {}
        for side, point, doc in (("old", revised.old, old), ("new", revised.new, new)):
            if point is None:
                points[side] = None
                continue
            if point.quote.document_id != doc.id:
                raise ValueError("修订引用了错误侧的研报")
            supplied = next((p["text"] for p in pages[doc.id] if p["page"] == point.quote.page), "")
            if point.quote.text not in supplied:
                raise ValueError("修订引用不在所给页面原文中")
            point = self._ground(point, doc, snapshot)
            data = point.model_dump(mode="json")
            if not _quantity_is_located(point, doc.meta.company):
                data["quantity"] = None
                snapshot["errors"].append(f"{finding['id']} {side}修订数值未定位到引用，已禁用计算")
            data["verified_quote"] = verify_quote(point.quote, docs).model_dump(mode="json")
            points[side] = data
        others = [f for f in snapshot["findings"] if f["id"] != finding["id"]]
        checked = check_alignment([ChangeProposal(
            old_id=points["old"]["id"] if points["old"] else None,
            new_id=points["new"]["id"] if points["new"] else None,
            kind=revised.kind, explanation=revised.explanation, questions=revised.questions)],
            [points["old"]] if points["old"] else [], [points["new"]] if points["new"] else [],
            snapshot["coverage"], occupied={side: [f[side] for f in others if f.get(side)]
                                           for side in ("old", "new")})
        snapshot["pairing_rejections"].extend(r.model_dump(mode="json") for r in checked.rejections)
        rejected = [r for r in checked.rejections if r.disposition == "rejected"]
        if rejected or len(checked.pairs) != 1:
            raise ValueError("修订配对未通过原子约束：" + "; ".join(r.reason for r in rejected))
        kind = checked.pairs[0].kind
        finding.update({"old": points["old"], "new": points["new"], "kind": kind,
                        "explanation": checked.pairs[0].explanation, "questions": revised.questions,
                        "quotes": [p["verified_quote"] for p in points.values() if p],
                        "number": _number_result(points["old"], points["new"]), "verification": "quoted",
                        "review_status": "evidence_pending"})

    def _assess(self, findings: list[dict], old: Document, new: Document,
                docs: dict[str, Document], snapshot: dict, deadline: float, *, report_documents=None) -> None:
        from .corpus import search_for_claim
        requests, allowed, evidence_pool, evidence_ids = [], {}, {}, {}
        for finding in findings:
            for side, report in (("old", old), ("new", new)):
                self._checkpoint(snapshot, deadline)
                point = finding.get(side)
                if not point:
                    continue
                if report_documents is not None:
                    report = report_documents[finding["id"]]
                    origin = (point.get("verified_quote") or point.get("quote") or {}).get("document_id")
                    if origin != report.id:
                        raise ValueError("本条研报核查对象与原文所属报告不一致")
                claim = point["claim"]
                query = " ".join(str(claim[k]) for k in ("subject", "metric", "period") if claim[k])
                query += " " + point["statement"] + " " + point["rationale"]
                target = evidence_target(point)
                if is_ambiguous_revenue(point):
                    target = ("收入口径待核。只按研报原词和引文核查，不将其解释成另一会计科目；"
                              f"原词：{claim.get('raw_metric')}，量度：{claim.get('measure')}；"
                              + point["quote"]["text"])
                    query = " ".join(str(claim[k]) for k in ("subject", "raw_metric", "period") if claim.get(k))
                    query += " " + point["quote"]["text"]
                query_point = retrieval_point(point)
                hits = search_for_claim(list(docs.values()), query_point, report.meta.company, report.meta.published_at, limit=3)
                self._event(snapshot["id"], "retrieval", {"finding_id": finding["id"], "side": side,
                            "cutoff": str(report.meta.published_at), "query": query, "target": target,
                            "search_claim": query_point["claim"],
                            "hits": [h.model_dump(mode="json") for h in hits]})
                if not hits:
                    finding["evidence"].append({"side": side, "status": "insufficient",
                        "explanation": "资料库没有找到符合历史时点的相关公告证据。", "citations": [],
                        "follow_up": finding["questions"]})
                    continue
                key = (finding["id"], side)
                references = []
                for hit in hits:
                    key_text = _json(hit.quote.model_dump(mode="json"))
                    if key_text not in evidence_ids:
                        evidence_id = f"e{len(evidence_pool) + 1}"
                        evidence_ids[key_text] = evidence_id
                        evidence_pool[evidence_id] = hit.model_dump(mode="json")
                    references.append(evidence_ids[key_text])
                allowed[key] = set(references)
                requests.append({"finding_id": finding["id"], "side": side,
                                 "viewpoint": {**{k: point[k] for k in ("claim", "statement", "rationale")},
                                               "report_quote": point["quote"]["text"]},
                                 "evidence_target": target,
                                 "correction": finding.get("correction", ""),
                                 "evidence_ids": references})
        if not requests:
            return
        found = {f["id"]: f for f in findings}
        covered = set()
        # A batch whose single call hits the per-call time limit is split in half
        # and retried, down to one item, while the task deadline and call budget
        # allow. The first full-size attempt is unchanged, so earlier cached calls
        # keep matching; only the timed-out batch costs extra, smaller calls.
        pending = [(offset, requests[offset:offset + 8]) for offset in range(0, len(requests), 8)]
        while pending:
            offset, batch = pending.pop(0)
            needed = {ref for item in batch for ref in item["evidence_ids"]}
            try:
                self._checkpoint(snapshot, deadline)
                snapshot["stage"] = f"核查历史依据：第{offset + 1}至{offset + len(batch)}项，共{len(requests)}项"
                self._save(snapshot)
                result = self._call(snapshot, "assess", {"items": batch,
                    "evidence_pool": {ref: evidence_pool[ref] for ref in sorted(needed)}}, Assessments, deadline)
                batch_keys = {(item["finding_id"], item["side"]) for item in batch}
                self._accept_assessments(result.assessments, {k: v for k, v in allowed.items() if k in batch_keys},
                                         evidence_pool, docs, findings, snapshot, covered)
                self._save(snapshot)
            except ModelFailure as error:
                if error.status == "cancelled":
                    raise
                if error.status == "budget_exhausted" or time.monotonic() >= deadline:
                    snapshot["errors"].append(f"本批历史依据核查未完成：{error.status}: {error}")
                    break
                if error.status == "timeout" and len(batch) > 1:
                    half = len(batch) // 2
                    pending[:0] = [(offset, batch[:half]), (offset + half, batch[half:])]
                    # A note, not an error: the items are retried and may all succeed.
                    snapshot.setdefault("limitations", []).append(
                        f"第{offset + 1}至{offset + len(batch)}项历史依据核查超过单次时限，已拆成两批重试")
                    continue
                snapshot["errors"].append(f"本批历史依据核查未完成：{error.status}: {error}")
        for key in allowed.keys() - covered:
            found[key[0]]["evidence"].append({"side": key[1], "status": "insufficient",
                "explanation": "未取得通过引用核验的模型评价。", "citations": [], "follow_up": []})
            snapshot["errors"].append(f"{key[0]}/{key[1]} 的证据评价未完成")

    def _accept_assessments(self, assessments, allowed, evidence_pool, docs, findings, snapshot, covered):
        from .numeric_language import requires_unproved_derivation
        found = {f["id"]: f for f in findings}
        for assessment in assessments:
            key = (assessment.finding_id, assessment.side)
            if key not in allowed or key in covered:
                snapshot["errors"].append("证据评价包含多余或重复的对象")
                continue
            try:
                citations = [q.model_dump(mode="json") for q in resolve_evidence(
                    assessment.citations, allowed[key], evidence_pool, docs)]
                if assessment.status in {"supports", "conflicts"} and not citations:
                    raise ValueError("支持或冲突判断缺少有效引文")
                data = assessment.model_dump(mode="json")
                data["citations"] = citations
                point = found[assessment.finding_id][assessment.side]
                claim = point["claim"]
                if (assessment.status in {"supports", "conflicts"} and claim["kind"] == "fact"
                        and claim.get("measure") in {"amount", "growth_rate", "ratio"}
                        and requires_unproved_derivation(assessment.explanation)):
                    data["status"] = "insufficient"
                    data["model_status"] = assessment.status
                    data["model_explanation"] = assessment.explanation
                    data["explanation"] = ("该意见依赖派生数值或另一量度的推算，未有本条原格算术证明，暂不能确认支持或冲突。")
                    data["follow_up"] = ["将金额、增速与利润率分项，绑定原格与对应期间后再计算。"]
                if assessment.status == "conflicts" and is_ambiguous_revenue(point):
                    data["status"] = "insufficient"
                    data["model_status"] = assessment.status
                    data["model_explanation"] = assessment.explanation
                    data["explanation"] = ("研报使用的收入原词未明确会计口径，暂不能据公告的另一口径判为冲突。"
                                           + "模型原意见：" + assessment.explanation)
                    data["follow_up"] = ["先核实研报所称收入的会计口径，再比对公告。"]
                data = classify_evidence(data, point)
                self._event(snapshot["id"], "evidence_resolved", {
                    "finding_id": assessment.finding_id, "side": assessment.side,
                    "references": [r.model_dump(mode="json") for r in assessment.citations],
                    "citations": citations, "model_status": assessment.status,
                    "accepted_status": data["status"]})
                found[assessment.finding_id]["evidence"].append(data)
                covered.add(key)
            except ValueError as error:
                snapshot["errors"].append(f"{assessment.finding_id} 证据评价拒绝：{error}")

    def replay(self, run_id: str) -> dict:
        snapshot = self.read(run_id)
        if snapshot.get("legacy_reference"):
            return snapshot
        for pending in snapshot.get("pending_imports", []):
            if hashlib.sha256(Path(pending["path"]).read_bytes()).hexdigest() != pending["sha256"]:
                raise ValueError("待解析下载原件校验失败")
        docs = {d.id: d for d in self.documents()}
        if snapshot.get("analysis_spec"):
            from .analysis_workflow import task_documents
            docs = task_documents(snapshot, docs)
        if snapshot.get("critical_topic_review"):
            from .critical_topics import (
                DISCLOSURE_VERSION,
                verify_critical_disclosure_review,
                verify_critical_topic_review,
            )
            if snapshot["critical_topic_review"].get("schema_version") == DISCLOSURE_VERSION:
                identifiers = (snapshot.get("analysis_spec") or {}).get("report_document_ids", [])
                verify_critical_disclosure_review(snapshot["critical_topic_review"], [docs[key] for key in identifiers])
            else:
                verify_critical_topic_review(snapshot["critical_topic_review"],
                    docs[snapshot["old_document_id"]], docs[snapshot["new_document_id"]])
        verify_chart_sources(self.root, snapshot.get("chart_review", {}), docs)
        if snapshot.get("financial_analysis"):
            from .research_financial_bridge import verify_financial_bundle
            verify_financial_bundle(self.root, snapshot["financial_analysis"], docs)
        if snapshot.get("financial_result"):
            from .analysis_workflow import verify_business_segment_proofs, verify_preparation_proofs
            verify_preparation_proofs(self.financial_config, snapshot)
            verify_business_segment_proofs(self, snapshot, docs)
        if (snapshot.get("financial_result") or {}).get("period_analysis"):
            from .analysis_integrity import validate_operating_period_analysis
            validate_operating_period_analysis(snapshot, docs)
        review = snapshot.get("chart_review", {})
        if review.get("grounding", {}).get("schema_version") == "chart-grounding-v1":
            from .chart_grounding import ground_chart_review
            from .chart_value_inference import build_chart_value_readouts
            recomputed = ground_chart_review(review, snapshot["financial_analysis"], docs,
                legacy_period_wording=review["grounding"].get("wording_version") != "chart-wording-v2")
            if (recomputed["chart_conclusions"] != review.get("chart_conclusions")
                    or recomputed["grounding"] != review["grounding"]
                    or [o.get("grounding") for o in recomputed["observations"]]
                    != [o.get("grounding") for o in review["observations"]]
                    or review.get("value_readouts") != build_chart_value_readouts(snapshot["financial_analysis"], docs)):
                raise ValueError("图表结论与原表计算证明不一致")
        if snapshot.get("fact_registry"):
            from .fact_registry import verify_fact_registry
            verify_fact_registry(snapshot, docs)
        if snapshot.get("shared_fact_ledger"):
            from .shared_evidence import verify_shared_evidence
            verify_shared_evidence(snapshot, docs)
        if snapshot.get("investment_research"):
            from .investment_research import build_research_chain
            if snapshot["investment_research"] != build_research_chain(snapshot, docs):
                raise ValueError("投资研究链与既有分析依据不一致")
        if snapshot.get("chart_coverage"):
            from .chart_coverage import build_chart_coverage
            if snapshot["chart_coverage"] != build_chart_coverage(snapshot.get("chart_review", {}),
                    schema_version=snapshot["chart_coverage"].get("schema_version", "chart-coverage-v1")):
                raise ValueError("图表覆盖记录与实际可核查范围不一致")
        for doc_id in snapshot["source_ids"]:
            self._check_source(docs[doc_id], run_id)
        for finding in snapshot["findings"]:
            quoted = list(finding["quotes"])
            for assessment in finding["evidence"]:
                quoted.extend(assessment["citations"])
            for citation in quoted:
                quote = VerifiedQuote.model_validate(citation)
                if verify_quote(quote, docs).model_dump(mode="json") != citation:
                    raise ValueError("归档引用与冻结文本不一致")
        for row in snapshot.get("forecast_comparisons", []):
            for candidates in row["candidates"].values():
                for value in candidates:
                    citation = value["quote"]
                    if verify_quote(VerifiedQuote.model_validate(citation), docs).model_dump(mode="json") != citation:
                        raise ValueError("预测正文引用与保存原文不一致")
        if any(snapshot.get(key) for key in ("financial_interpretation", "research_synthesis", "comprehensive_interpretation")):
            from .analysis_integrity import validate_analysis_interpretations
            validate_analysis_interpretations(snapshot, docs)
        return snapshot

    def export_snapshot(self, run_id: str) -> dict:
        snapshot = self.replay(run_id)
        original_digest = hashlib.sha256(_json(snapshot).encode()).hexdigest()
        docs = {d.id: d for d in self.documents()}
        snapshot["sources"] = {key: {
            **docs[key].meta.model_dump(mode="json"), "sha256": docs[key].sha256,
            "text_sha256": docs[key].text_sha256, "parser": docs[key].parser,
            "acquired_at": docs[key].acquired_at,
            "format": docs[key].format,
            "locations": {str(page.number): page.location for page in docs[key].pages if page.location},
            "gaps": docs[key].gaps,
        } for key in snapshot["source_ids"]}
        snapshot["export_provenance"] = {"snapshot_sha256": original_digest,
                                         "note": "来源目录来自相同不可变文档版本；原运行快照未改写。"}
        return snapshot

    def close(self) -> None:
        with self._guard:
            if self._closed:
                return
        # Retrieval workers may still use the parser and archive while they
        # acknowledge cancellation. Drain them before closing either resource.
        if getattr(self, "_online_analysis", None) is not None:
            self._online_analysis.close(wait=True)
        if getattr(self, "_materials", None) is not None:
            self._materials.close()
        with self._guard:
            if self._closed:
                return
            self._closed = True
            with self._db() as db:
                db.execute("UPDATE runs SET cancelled=1 WHERE status IN ('queued','running')")
        self._pool.shutdown(wait=True)
        self._lease.close()


class ArchiveReader:
    """Replay stored evidence without starting or mutating the archive service.

    These methods share RunArchive's verification code. The deliberately smaller
    surface has no ingest, submit, cancellation, provider or recovery lifecycle.
    """

    documents = RunArchive.documents
    read = RunArchive.read
    runs = RunArchive.runs
    source_path = RunArchive.source_path
    replay = RunArchive.replay
    _check_source = RunArchive._check_source

    def __init__(self, root: Path, *, financial_config: Path | None = None):
        self.root = Path(root).resolve()
        self.financial_config = Path(financial_config).resolve() if financial_config is not None else None
        if not (self.root / "archive.sqlite3").is_file():
            raise ValueError("只读资料库不存在，未创建新库")

    @contextmanager
    def _db(self):
        db = sqlite3.connect((self.root / "archive.sqlite3").as_uri() + "?mode=ro", uri=True, timeout=30)
        try:
            db.execute("PRAGMA query_only=ON")
            yield db
        finally:
            db.close()

    def _event(self, run_id: str, kind: str, value: dict) -> None:
        """Read-side verification never appends service audit events."""

    def run_for_request(self, request_id: str) -> str | None:
        with self._db() as db:
            row = db.execute("SELECT id FROM runs WHERE request_id=?", (request_id,)).fetchone()
        return row[0] if row else None
