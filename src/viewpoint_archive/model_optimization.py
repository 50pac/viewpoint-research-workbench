"""Step 4: Exact SQLite model cache index, tiered routing, and incremental quarter updates.

Guarantees:
- Exact 6-field cache key: model + reasoning_effort + task + prompt_version +
  input_evidence_digest + output_schema_digest.
- Reopening reports, switching charts, or expanding evidence incurs 0 model calls.
- Routine extraction routes to light tier ('low'); key disagreements, thesis tracking,
  and comprehensive writing route to strong tier ('medium'/'high'); explicit high-effort
  re-reviews always resolve to their own distinct cache entries.
- Adding a new quarter reuses unchanged prior originals and unaffected judgments,
  updating only impacted judgments and final prose, with SQLite checkpoint recovery
  on cancellation or retry.
"""
from __future__ import annotations

import hashlib
import json
import sqlite3
import threading
import time
from collections.abc import Callable, Sequence
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Literal

from pydantic import Field

from .domain import Record
from .provider import TASKS, ModelProvider, _strict_schema, cache_model_id
from .research_outlines import ResearchOutline, select_research_outline

ReasoningEffort = Literal["low", "medium", "high"]
TaskTier = Literal["light", "strong"]

LIGHT_TASKS = frozenset({"select", "extract", "chart", "pdf_review", "routine_extraction"})
STRONG_TASKS = frozenset({
    "align",
    "assess",
    "revise",
    "verify",
    "synthesize",
    "financial_review",
    "financial_two_year_review",
    "broker_review",
    "broker_thesis_tracker",
    "valuation_context",
    "industry_ir_insights",
    "incremental_quarter_update",
    "comprehensive_write",
})


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def canonical_digest(value: Any) -> str:
    """Deterministic SHA256 over canonical JSON."""
    encoded = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


def task_prompt_version(task: str, *, outline: ResearchOutline | None = None) -> str:
    """Compute a deterministic prompt version from task instructions + merged outline."""
    selected = outline or select_research_outline(task)
    base_instruction = TASKS.get(task, "")
    return canonical_digest({"task": task, "instruction": base_instruction, "outline": selected.prompt_version})[:24]


class ExactCacheKey(Record):
    """Exact 6-dimensional cache key for structured model outputs."""

    model: str = Field(min_length=1)
    reasoning_effort: ReasoningEffort
    task: str = Field(min_length=1)
    prompt_version: str = Field(min_length=1)
    input_evidence_digest: str = Field(min_length=64, max_length=64)
    output_schema_digest: str = Field(min_length=64, max_length=64)

    @property
    def digest(self) -> str:
        return canonical_digest(self.model_dump(mode="json"))


def build_exact_cache_key(
    *,
    model: str,
    reasoning_effort: ReasoningEffort,
    task: str,
    prompt_version: str,
    input_evidence: Any,
    output_schema: dict[str, Any],
    image_digests: Sequence[str] = (),
) -> ExactCacheKey:
    """Build a validated ExactCacheKey covering all 6 required cache dimensions."""
    strict = _strict_schema(output_schema)
    evidence_envelope = (
        {"payload": input_evidence, "images": list(image_digests)}
        if image_digests else input_evidence
    )
    return ExactCacheKey(
        model=model,
        reasoning_effort=reasoning_effort,
        task=task,
        prompt_version=prompt_version,
        input_evidence_digest=canonical_digest(evidence_envelope),
        output_schema_digest=canonical_digest(strict),
    )


class ModelCallCacheStore:
    """SQLite-backed O(1) exact model output cache & call/hit statistics ledger."""

    def __init__(self, db_path: Path):
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self._init_schema()

    @contextmanager
    def _connect(self):
        conn = sqlite3.connect(self.db_path, timeout=30)
        try:
            conn.execute("PRAGMA busy_timeout=30000")
            conn.execute("PRAGMA journal_mode=WAL")
            conn.execute("PRAGMA synchronous=NORMAL")
            with conn:
                yield conn
        finally:
            conn.close()

    def _init_schema(self) -> None:
        with self._lock, self._connect() as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS model_call_cache (
                    cache_key TEXT PRIMARY KEY,
                    model TEXT NOT NULL,
                    reasoning_effort TEXT NOT NULL,
                    task TEXT NOT NULL,
                    prompt_version TEXT NOT NULL,
                    input_evidence_digest TEXT NOT NULL,
                    output_schema_digest TEXT NOT NULL,
                    result_json TEXT NOT NULL,
                    elapsed_ms INTEGER NOT NULL DEFAULT 0,
                    hit_count INTEGER NOT NULL DEFAULT 0,
                    created_at TEXT NOT NULL,
                    last_hit_at TEXT NOT NULL
                )
                """
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_model_cache_lookup "
                "ON model_call_cache(task, model, reasoning_effort, prompt_version)"
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS incremental_checkpoints (
                    run_id TEXT NOT NULL,
                    step_key TEXT NOT NULL,
                    status TEXT NOT NULL,
                    result_json TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    PRIMARY KEY (run_id, step_key)
                )
                """
            )

    def get(self, key: ExactCacheKey) -> dict[str, Any] | None:
        digest = key.digest
        with self._connect() as conn:
            row = conn.execute(
                "SELECT result_json FROM model_call_cache WHERE cache_key = ?",
                (digest,),
            ).fetchone()
            if row is None:
                return None
            conn.execute(
                "UPDATE model_call_cache SET hit_count = hit_count + 1, last_hit_at = ? WHERE cache_key = ?",
                (_utc_now(), digest),
            )
            return json.loads(row[0])

    def put(self, key: ExactCacheKey, result: dict[str, Any], *, elapsed_ms: int = 0) -> None:
        now = _utc_now()
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO model_call_cache (
                    cache_key, model, reasoning_effort, task, prompt_version,
                    input_evidence_digest, output_schema_digest, result_json,
                    elapsed_ms, hit_count, created_at, last_hit_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 0, ?, ?)
                ON CONFLICT(cache_key) DO UPDATE SET
                    result_json = excluded.result_json,
                    elapsed_ms = excluded.elapsed_ms,
                    last_hit_at = excluded.last_hit_at
                """,
                (
                    key.digest,
                    key.model,
                    key.reasoning_effort,
                    key.task,
                    key.prompt_version,
                    key.input_evidence_digest,
                    key.output_schema_digest,
                    json.dumps(result, ensure_ascii=False, sort_keys=True),
                    int(elapsed_ms),
                    now,
                    now,
                ),
            )

    def stats(self) -> dict[str, Any]:
        with self._connect() as conn:
            total, hits = conn.execute(
                "SELECT COUNT(*), COALESCE(SUM(hit_count), 0) FROM model_call_cache"
            ).fetchone()
            by_effort = {
                effort: {"entries": count, "hits": h}
                for effort, count, h in conn.execute(
                    "SELECT reasoning_effort, COUNT(*), COALESCE(SUM(hit_count), 0) "
                    "FROM model_call_cache GROUP BY reasoning_effort"
                ).fetchall()
            }
        return {"entries": int(total), "hits": int(hits), "by_effort": by_effort}

    # --- Resumable checkpoint helpers for cancel/retry preservation ---

    def save_checkpoint(self, run_id: str, step_key: str, result: Any, *, status: str = "completed") -> None:
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO incremental_checkpoints (run_id, step_key, status, result_json, updated_at)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(run_id, step_key) DO UPDATE SET
                    status = excluded.status,
                    result_json = excluded.result_json,
                    updated_at = excluded.updated_at
                """,
                (run_id, step_key, status, json.dumps(result, ensure_ascii=False, sort_keys=True), _utc_now()),
            )

    def load_checkpoints(self, run_id: str) -> dict[str, Any]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT step_key, result_json FROM incremental_checkpoints WHERE run_id = ? AND status = 'completed'",
                (run_id,),
            ).fetchall()
        return {step_key: json.loads(raw) for step_key, raw in rows}


class RoutedCallResult(Record):
    """Structured result + telemetry from one routed & cached model call."""

    task: str
    model: str
    tier: TaskTier
    reasoning_effort: ReasoningEffort
    outline_id: str
    prompt_version: str
    cache_key: str
    cached: bool
    model_calls: int = Field(ge=0)
    elapsed_ms: int = Field(ge=0)
    result: dict[str, Any]


class TieredModelRouter:
    """Route routine tasks to light effort and critical reasoning/synthesis to strong effort."""

    def __init__(
        self,
        cache: ModelCallCacheStore,
        *,
        light_effort: ReasoningEffort = "low",
        strong_effort: ReasoningEffort = "medium",
        high_review_effort: ReasoningEffort = "high",
    ):
        self.cache = cache
        self.light_effort: ReasoningEffort = light_effort
        self.strong_effort: ReasoningEffort = strong_effort
        self.high_review_effort: ReasoningEffort = high_review_effort

    def resolve_tier_and_effort(
        self,
        task: str,
        *,
        reasoning_effort: ReasoningEffort | None = None,
        high_intensity: bool = False,
    ) -> tuple[TaskTier, ReasoningEffort]:
        outline = select_research_outline(task)
        tier: TaskTier = "strong" if (task in STRONG_TASKS or outline.default_tier == "strong") else "light"
        if reasoning_effort is not None:
            return tier, reasoning_effort
        if high_intensity:
            return "strong", self.high_review_effort
        if tier == "strong":
            return tier, self.strong_effort
        return tier, self.light_effort

    def execute(
        self,
        task: str,
        payload: dict[str, Any],
        schema: dict[str, Any],
        *,
        provider: ModelProvider,
        output_dir: Path,
        deadline: float | None = None,
        cancelled: Callable[[], bool] | None = None,
        reasoning_effort: ReasoningEffort | None = None,
        high_intensity: bool = False,
        outline_task: str | None = None,
    ) -> RoutedCallResult:
        started = time.perf_counter()
        outline = select_research_outline(outline_task or task)
        tier, effort = self.resolve_tier_and_effort(
            outline_task or task,
            reasoning_effort=reasoning_effort,
            high_intensity=high_intensity,
        )
        p_ver = task_prompt_version(task, outline=outline)
        enriched_payload = {
            **payload,
            "_research_outline": {
                "outline_id": outline.outline_id,
                "skills_merged": list(outline.skills_merged),
                "sections": list(outline.sections),
                "rules": list(outline.rules),
                "prompt_version": outline.prompt_version,
            },
        }
        cache_key = build_exact_cache_key(
            model=cache_model_id(provider),
            reasoning_effort=effort,
            task=task,
            prompt_version=p_ver,
            input_evidence=enriched_payload,
            output_schema=schema,
        )

        hit = self.cache.get(cache_key)
        if hit is not None:
            return RoutedCallResult(
                task=task,
                model=provider.model,
                tier=tier,
                reasoning_effort=effort,
                outline_id=outline.outline_id,
                prompt_version=p_ver,
                cache_key=cache_key.digest,
                cached=True,
                model_calls=0,
                elapsed_ms=int((time.perf_counter() - started) * 1000),
                result=hit,
            )

        default_budget = float(getattr(provider, "call_timeout", 180.0) or 180.0)
        effective_deadline = deadline if deadline is not None else time.monotonic() + max(default_budget, 150.0)
        check_cancel = cancelled or (lambda: False)
        call_kwargs: dict[str, Any] = {}
        # Pass reasoning_effort when the provider accepts it (upgraded CodexProvider or compatible)
        import inspect

        if "reasoning_effort" in inspect.signature(provider.propose).parameters:
            call_kwargs["reasoning_effort"] = effort
        raw = provider.propose(task, enriched_payload, schema, output_dir, effective_deadline, check_cancel, **call_kwargs)
        elapsed_ms = int((time.perf_counter() - started) * 1000)
        self.cache.put(cache_key, raw, elapsed_ms=elapsed_ms)
        return RoutedCallResult(
            task=task,
            model=provider.model,
            tier=tier,
            reasoning_effort=effort,
            outline_id=outline.outline_id,
            prompt_version=p_ver,
            cache_key=cache_key.digest,
            cached=False,
            model_calls=1,
            elapsed_ms=elapsed_ms,
            result=raw,
        )


# --- Incremental Quarter Update & Resumable Execution ---


class SourceDocDescriptor(Record):
    """Lightweight immutable descriptor used for incremental quarter diffing."""

    doc_id: str = Field(min_length=1)
    source_sha256: str = Field(min_length=1)
    kind: Literal["disclosure", "report"]
    report_period: str = ""
    published_at: str = ""
    topics: tuple[str, ...] = ()


class PriorJudgmentRecord(Record):
    """Previously produced judgment with its evidence dependencies."""

    judgment_id: str = Field(min_length=1)
    topic: str = Field(min_length=1)
    target_periods: tuple[str, ...] = ()
    evidence_doc_ids: tuple[str, ...] = ()
    institution: str = ""
    payload: dict[str, Any] = Field(default_factory=dict)


class IncrementalPlan(Record):
    """Deterministic diff plan when a new quarter or revision arrives."""

    reused_doc_ids: tuple[str, ...] = ()
    new_or_changed_doc_ids: tuple[str, ...] = ()
    removed_doc_ids: tuple[str, ...] = ()
    reused_judgment_ids: tuple[str, ...] = ()
    impacted_judgment_ids: tuple[str, ...] = ()
    rebuild_final_prose: bool = False


class IncrementalRunReport(Record):
    """Execution telemetry comparing incremental quarter update cost vs full recompute."""

    run_id: str
    plan: IncrementalPlan
    extracted_doc_ids: tuple[str, ...] = ()
    updated_judgment_ids: tuple[str, ...] = ()
    rebuilt_prose: bool = False
    resumed_checkpoints: tuple[str, ...] = ()
    model_calls_made: int = Field(ge=0)
    cache_hits: int = Field(ge=0)
    full_recompute_estimated_calls: int = Field(ge=0)
    calls_saved: int = Field(ge=0)
    elapsed_ms: int = Field(ge=0)


def plan_incremental_update(
    previous_docs: Sequence[SourceDocDescriptor],
    current_docs: Sequence[SourceDocDescriptor],
    previous_judgments: Sequence[PriorJudgmentRecord],
) -> IncrementalPlan:
    """Determine exactly which documents & judgments can be reused vs must refresh."""
    prev_by_id = {d.doc_id: d for d in previous_docs}
    curr_by_id = {d.doc_id: d for d in current_docs}

    reused_docs: list[str] = []
    changed_docs: list[str] = []
    for doc_id, doc in curr_by_id.items():
        old = prev_by_id.get(doc_id)
        if old is not None and old.source_sha256 == doc.source_sha256:
            reused_docs.append(doc_id)
        else:
            changed_docs.append(doc_id)
    removed_docs = [doc_id for doc_id in prev_by_id if doc_id not in curr_by_id]

    changed_set = set(changed_docs) | set(removed_docs)
    if not changed_set:
        return IncrementalPlan(
            reused_doc_ids=tuple(sorted(reused_docs)),
            new_or_changed_doc_ids=(),
            removed_doc_ids=(),
            reused_judgment_ids=tuple(sorted(j.judgment_id for j in previous_judgments)),
            impacted_judgment_ids=(),
            rebuild_final_prose=False,
        )

    new_docs = [curr_by_id[doc_id] for doc_id in changed_docs]
    new_topics = {topic for d in new_docs for topic in d.topics}
    new_periods = {d.report_period for d in new_docs if d.report_period}
    new_years = {p[:4] for p in new_periods if len(p) >= 4}
    has_new_disclosure = any(d.kind == "disclosure" for d in new_docs)

    reused_j: list[str] = []
    impacted_j: list[str] = []
    for judgment in previous_judgments:
        dep_changed = bool(set(judgment.evidence_doc_ids) & changed_set)
        topic_hit = judgment.topic in new_topics
        period_hit = bool(set(judgment.target_periods) & new_periods) or (
            has_new_disclosure and any(tp[:4] in new_years for tp in judgment.target_periods if len(tp) >= 4)
        )
        if dep_changed or topic_hit or period_hit:
            impacted_j.append(judgment.judgment_id)
        else:
            reused_j.append(judgment.judgment_id)

    return IncrementalPlan(
        reused_doc_ids=tuple(sorted(reused_docs)),
        new_or_changed_doc_ids=tuple(sorted(changed_docs)),
        removed_doc_ids=tuple(sorted(removed_docs)),
        reused_judgment_ids=tuple(sorted(reused_j)),
        impacted_judgment_ids=tuple(sorted(impacted_j)),
        rebuild_final_prose=True,
    )


class IncrementalUpdateEngine:
    """Execute an IncrementalPlan with SQLite checkpoints so cancel/retry preserves finished work."""

    def __init__(self, cache: ModelCallCacheStore):
        self.cache = cache

    def execute(
        self,
        run_id: str,
        plan: IncrementalPlan,
        *,
        prior_extractions: dict[str, Any],
        prior_judgments: dict[str, Any],
        prior_prose: Any,
        extract_fn: Callable[[str], tuple[Any, bool]],
        judge_fn: Callable[[str, dict[str, Any]], tuple[Any, bool]],
        prose_fn: Callable[[dict[str, Any], dict[str, Any]], tuple[Any, bool]],
        cancelled: Callable[[], bool] | None = None,
    ) -> tuple[dict[str, Any], IncrementalRunReport]:
        """Run only the delta work, checkpointing each completed unit in SQLite.

        ``extract_fn``, ``judge_fn``, ``prose_fn`` each return ``(value, was_cache_hit)``.
        """
        started = time.perf_counter()
        check_cancel = cancelled or (lambda: False)
        saved = self.cache.load_checkpoints(run_id)
        resumed: list[str] = []
        model_calls = 0
        cache_hits = 0

        extractions = {doc_id: prior_extractions[doc_id] for doc_id in plan.reused_doc_ids if doc_id in prior_extractions}
        extracted_now: list[str] = []
        for doc_id in plan.new_or_changed_doc_ids:
            if check_cancel():
                raise InterruptedError(f"增量更新已取消，已完成 {len(extracted_now)} 份文档抽取已保留断点。")
            step_key = f"extract:{doc_id}"
            if step_key in saved:
                extractions[doc_id] = saved[step_key]
                resumed.append(step_key)
                continue
            val, was_hit = extract_fn(doc_id)
            extractions[doc_id] = val
            self.cache.save_checkpoint(run_id, step_key, val)
            extracted_now.append(doc_id)
            if was_hit:
                cache_hits += 1
            else:
                model_calls += 1

        judgments = {jid: prior_judgments[jid] for jid in plan.reused_judgment_ids if jid in prior_judgments}
        updated_j: list[str] = []
        for jid in plan.impacted_judgment_ids:
            if check_cancel():
                raise InterruptedError(f"增量更新已取消，已完成 {len(updated_j)} 条判断刷新已保留断点。")
            step_key = f"judge:{jid}"
            if step_key in saved:
                judgments[jid] = saved[step_key]
                resumed.append(step_key)
                continue
            val, was_hit = judge_fn(jid, extractions)
            judgments[jid] = val
            self.cache.save_checkpoint(run_id, step_key, val)
            updated_j.append(jid)
            if was_hit:
                cache_hits += 1
            else:
                model_calls += 1

        final_prose = prior_prose
        rebuilt_prose = False
        if plan.rebuild_final_prose:
            if check_cancel():
                raise InterruptedError("增量更新在生成最终正文前已取消，已完成抽取和判断断点已保留。")
            step_key = "prose:final"
            if step_key in saved:
                final_prose = saved[step_key]
                resumed.append(step_key)
                rebuilt_prose = True
            else:
                final_prose, was_hit = prose_fn(extractions, judgments)
                self.cache.save_checkpoint(run_id, step_key, final_prose)
                rebuilt_prose = True
                if was_hit:
                    cache_hits += 1
                else:
                    model_calls += 1

        full_est = len(plan.reused_doc_ids) + len(plan.new_or_changed_doc_ids) + len(plan.reused_judgment_ids) + len(plan.impacted_judgment_ids) + 1
        saved_calls = max(0, full_est - model_calls)
        report = IncrementalRunReport(
            run_id=run_id,
            plan=plan,
            extracted_doc_ids=tuple(extracted_now),
            updated_judgment_ids=tuple(updated_j),
            rebuilt_prose=rebuilt_prose,
            resumed_checkpoints=tuple(resumed),
            model_calls_made=model_calls,
            cache_hits=cache_hits,
            full_recompute_estimated_calls=full_est,
            calls_saved=saved_calls,
            elapsed_ms=int((time.perf_counter() - started) * 1000),
        )
        return {"extractions": extractions, "judgments": judgments, "final_prose": final_prose}, report
