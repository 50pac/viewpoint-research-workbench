"""Tests for Step 4: exact 6-field SQLite model cache, tiered routing, outlines, and incremental updates."""
from __future__ import annotations

import json

import pytest

from viewpoint_archive.model_optimization import (
    IncrementalUpdateEngine,
    ModelCallCacheStore,
    PriorJudgmentRecord,
    SourceDocDescriptor,
    TieredModelRouter,
    build_exact_cache_key,
    plan_incremental_update,
)
from viewpoint_archive.provider import CodexProvider, make_prompt
from viewpoint_archive.research_outlines import RESEARCH_OUTLINES, select_research_outline


class _CountingProvider:
    def __init__(self, model: str = "gpt-6-astra"):
        self.model = model
        self.calls: list[dict] = []

    def propose(self, task, payload, schema, output_dir, deadline, cancelled, *, reasoning_effort="low"):
        self.calls.append({
            "task": task,
            "effort": reasoning_effort,
            "outline_id": (payload.get("_research_outline") or {}).get("outline_id"),
        })
        return {"task": task, "effort": reasoning_effort, "call_index": len(self.calls)}


def test_exact_six_field_cache_key_separates_model_effort_task_prompt_input_and_schema(tmp_path):
    base_kwargs = dict(
        model="gpt-6-astra",
        reasoning_effort="low",
        task="extract",
        prompt_version="v1",
        input_evidence={"doc_sha": "aaa", "page": 1},
        output_schema={"type": "object", "properties": {"a": {"type": "string"}}},
    )
    k0 = build_exact_cache_key(**base_kwargs)
    assert k0.digest == build_exact_cache_key(**base_kwargs).digest

    # Changing ANY of the 6 fields produces a distinct digest
    assert build_exact_cache_key(**{**base_kwargs, "model": "other-model"}).digest != k0.digest
    assert build_exact_cache_key(**{**base_kwargs, "reasoning_effort": "high"}).digest != k0.digest
    assert build_exact_cache_key(**{**base_kwargs, "task": "align"}).digest != k0.digest
    assert build_exact_cache_key(**{**base_kwargs, "prompt_version": "v2"}).digest != k0.digest
    assert build_exact_cache_key(**{**base_kwargs, "input_evidence": {"doc_sha": "bbb", "page": 1}}).digest != k0.digest
    assert (
        build_exact_cache_key(
            **{**base_kwargs, "output_schema": {"type": "object", "properties": {"b": {"type": "integer"}}}}
        ).digest
        != k0.digest
    )


def test_tiered_router_uses_light_for_extraction_strong_for_synthesis_and_zero_calls_on_reopen(tmp_path):
    cache = ModelCallCacheStore(tmp_path / "model-cache.sqlite3")
    router = TieredModelRouter(cache, light_effort="low", strong_effort="medium", high_review_effort="high")
    provider = _CountingProvider()
    schema = {"type": "object", "properties": {"task": {"type": "string"}, "effort": {"type": "string"}}}

    # 1. Routine extraction -> light tier ('low')
    r1 = router.execute("extract", {"doc": "2025FY"}, schema, provider=provider, output_dir=tmp_path / "c1")
    assert r1.tier == "light" and r1.reasoning_effort == "low"
    assert r1.cached is False and r1.model_calls == 1
    assert r1.outline_id == "routine_extraction"

    # 2. Reopening / repeating exact same extraction -> 0 model calls!
    r1_reopen = router.execute("extract", {"doc": "2025FY"}, schema, provider=provider, output_dir=tmp_path / "c2")
    assert r1_reopen.cached is True and r1_reopen.model_calls == 0
    assert r1_reopen.result == r1.result

    # 3. High-intensity re-review -> runs at 'high' and does NOT reuse the 'low' cache entry!
    r1_high = router.execute(
        "extract", {"doc": "2025FY"}, schema, provider=provider, output_dir=tmp_path / "c3", high_intensity=True
    )
    assert r1_high.reasoning_effort == "high"
    assert r1_high.cached is False and r1_high.model_calls == 1
    assert r1_high.result["effort"] == "high"

    # 4. Key disagreement / comprehensive synthesis -> strong tier ('medium') with merged Anthropic outline
    r_align = router.execute("align", {"pair": "p1"}, schema, provider=provider, output_dir=tmp_path / "c4")
    assert r_align.tier == "strong" and r_align.reasoning_effort == "medium"
    assert r_align.outline_id == "broker_thesis_tracker"
    assert "thesis-tracker" in select_research_outline("align").skills_merged

    stats = cache.stats()
    assert stats["entries"] == 3
    assert stats["hits"] == 1
    assert set(stats["by_effort"]) == {"low", "medium", "high"}


def test_codex_provider_cached_response_separates_low_and_high_reasoning_effort(tmp_path):
    folder = tmp_path / "000001"
    folder.mkdir()
    payload, schema = {"text": "sample"}, {"type": "object"}
    (folder / "status.json").write_text(
        json.dumps({"status": "received", "model": "test", "task": "extract", "reasoning_effort": "low"}),
        encoding="utf-8",
    )
    (folder / "schema.json").write_text(json.dumps(schema), encoding="utf-8")
    (folder / "input.txt").write_text(make_prompt("extract", payload), encoding="utf-8")
    (folder / "result.json").write_text('{"ok": true}', encoding="utf-8")

    low_p = CodexProvider(model="test", executable="unavailable", reasoning_effort="low")
    high_p = CodexProvider(model="test", executable="unavailable", reasoning_effort="high")
    assert low_p.cached_response("extract", payload, schema, tmp_path) is not None
    # High-intensity review MUST NOT hit a low-effort cache entry
    assert high_p.cached_response("extract", payload, schema, tmp_path) is None
    assert low_p.cached_response("extract", payload, schema, tmp_path, reasoning_effort="high") is None


def test_incremental_quarter_update_reuses_old_docs_and_resumes_after_cancellation(tmp_path):
    prior_docs = [
        SourceDocDescriptor(doc_id="d-25fy", source_sha256="s1", kind="disclosure", report_period="2025FY", topics=("光模块", "激光")),
        SourceDocDescriptor(doc_id="d-26q1", source_sha256="s2", kind="disclosure", report_period="2026Q1", topics=("光模块",)),
        SourceDocDescriptor(doc_id="d-26h1", source_sha256="s3", kind="disclosure", report_period="2026H1", topics=("光模块", "海外")),
    ]
    prior_judgments = [
        PriorJudgmentRecord(judgment_id="j-optical-2026", topic="光模块", target_periods=("2026FY", "2026Q3"), evidence_doc_ids=("d-26h1",)),
        PriorJudgmentRecord(judgment_id="j-laser-2025", topic="激光", target_periods=("2025FY",), evidence_doc_ids=("d-25fy",)),
    ]

    # 1. Zero changes (reopen report) -> 0 calls!
    reopen_plan = plan_incremental_update(prior_docs, prior_docs, prior_judgments)
    assert reopen_plan.new_or_changed_doc_ids == ()
    assert reopen_plan.impacted_judgment_ids == ()
    assert reopen_plan.rebuild_final_prose is False

    # 2. Add one new quarter (2026Q3) -> reuse 3 prior docs & unaffected 2025 laser judgment
    current_docs = [
        *prior_docs,
        SourceDocDescriptor(doc_id="d-26q3", source_sha256="s4", kind="disclosure", report_period="2026Q3", topics=("光模块", "回款")),
    ]
    plan = plan_incremental_update(prior_docs, current_docs, prior_judgments)
    assert plan.reused_doc_ids == ("d-25fy", "d-26h1", "d-26q1")
    assert plan.new_or_changed_doc_ids == ("d-26q3",)
    assert plan.reused_judgment_ids == ("j-laser-2025",)
    assert plan.impacted_judgment_ids == ("j-optical-2026",)
    assert plan.rebuild_final_prose is True

    # 3. Cancel mid-run after extraction completes -> checkpoint preserves extraction; retry finishes with 0 duplicate extract calls!
    cache = ModelCallCacheStore(tmp_path / "inc.sqlite3")
    engine = IncrementalUpdateEngine(cache)
    extract_calls: list[str] = []
    judge_calls: list[str] = []
    prose_calls: int = 0
    cancel_after_extract = {"flag": False}

    def extract_fn(doc_id: str):
        extract_calls.append(doc_id)
        cancel_after_extract["flag"] = True  # Cancel right before judgment phase
        return {"doc_id": doc_id, "summary": "2026Q3新事实"}, False

    def judge_fn(jid: str, exts: dict):
        judge_calls.append(jid)
        return {"jid": jid, "status": "销量兑现、回款待观察", "used_docs": sorted(exts)}, False

    def prose_fn(exts: dict, juds: dict):
        nonlocal prose_calls
        prose_calls += 1
        return {"prose": f"覆盖{len(exts)}份资料与{len(juds)}条判断"}, False

    with pytest.raises(InterruptedError):
        engine.execute(
            "run-q3-update",
            plan,
            prior_extractions={"d-25fy": {"old": 1}, "d-26q1": {"old": 2}, "d-26h1": {"old": 3}},
            prior_judgments={"j-laser-2025": {"kept": True}, "j-optical-2026": {"old": True}},
            prior_prose={"prose": "old"},
            extract_fn=extract_fn,
            judge_fn=judge_fn,
            prose_fn=prose_fn,
            cancelled=lambda: cancel_after_extract["flag"],
        )
    assert extract_calls == ["d-26q3"]
    assert judge_calls == []

    # Retry same run_id without cancellation -> skips already-extracted d-26q3!
    output, report = engine.execute(
        "run-q3-update",
        plan,
        prior_extractions={"d-25fy": {"old": 1}, "d-26q1": {"old": 2}, "d-26h1": {"old": 3}},
        prior_judgments={"j-laser-2025": {"kept": True}, "j-optical-2026": {"old": True}},
        prior_prose={"prose": "old"},
        extract_fn=extract_fn,
        judge_fn=judge_fn,
        prose_fn=prose_fn,
        cancelled=lambda: False,
    )
    assert extract_calls == ["d-26q3"]  # Not re-called!
    assert "extract:d-26q3" in report.resumed_checkpoints
    assert judge_calls == ["j-optical-2026"]
    assert prose_calls == 1
    assert report.model_calls_made == 2  # Only 1 impacted judgment + 1 final prose on retry
    assert report.calls_saved == report.full_recompute_estimated_calls - report.model_calls_made
    assert output["judgments"]["j-laser-2025"] == {"kept": True}
    assert "d-26q3" in output["judgments"]["j-optical-2026"]["used_docs"]


def test_anthropic_financial_skills_merged_into_task_outlines():
    all_skills = {skill for outline in RESEARCH_OUTLINES.values() for skill in outline.skills_merged}
    expected = {
        "initiating-coverage",
        "earnings-analysis",
        "3-statement-model",
        "model-update",
        "thesis-tracker",
        "earnings-preview",
        "catalyst-calendar",
        "comps-analysis",
        "dcf-model",
    }
    assert expected <= all_skills


def test_run_archive_call_uses_sqlite_exact_cache_and_tiered_effort_end_to_end(tmp_path):
    import time

    from viewpoint_archive.archive import RunArchive
    from viewpoint_archive.domain import Record

    class _MiniOut(Record):
        tag: str
        effort_seen: str

    class _RecordingCodex(CodexProvider):
        def __init__(self):
            super().__init__(model="gpt-6-astra", executable="fake-codex", reasoning_effort="low")
            self.invocations: list[tuple[str, str]] = []

        def propose(self, task, payload, schema, output_dir, deadline, cancelled, *, reasoning_effort=None):
            eff = reasoning_effort or self.reasoning_effort
            self.invocations.append((task, eff))
            return {"tag": task, "effort_seen": eff}

    provider = _RecordingCodex()
    archive = RunArchive(tmp_path / "archive", provider=provider)
    with archive._db() as db:
        db.execute(
            "INSERT INTO runs(id,request_id,spec,budget_root,status) VALUES(?,?,?,?,?)",
            ("run-1", "req-1", json.dumps({"mode": "research"}), "run-1", "running"),
        )
    snap = {"id": "run-1", "status": "running", "analysis_spec": {"mode": "research"}}
    deadline = time.monotonic() + 60

    # 1. Routine extract -> light tier ('low'), populates SQLite exact cache
    out1 = archive._call(snap, "extract", {"text": "doc-A"}, _MiniOut, deadline)
    assert out1.effort_seen == "low"
    assert provider.invocations == [("extract", "low")]

    # 2. Repeat exact same extract -> SQLite O(1) hit, 0 new model calls!
    out2 = archive._call(snap, "extract", {"text": "doc-A"}, _MiniOut, deadline)
    assert out2 == out1
    assert provider.invocations == [("extract", "low")]
    assert snap["model_cache_hits"] == 1

    # 3. Critical disagreement task 'align' -> automatically routes to strong tier ('medium')
    out_align = archive._call(snap, "align", {"pair": "p1"}, _MiniOut, deadline)
    assert out_align.effort_seen == "medium"
    assert provider.invocations[-1] == ("align", "medium")

    # 4. High-intensity review on same extract payload -> escalates to 'high' & does NOT hit 'low' cache!
    snap_high = {"id": "run-1", "status": "running", "high_intensity_review": True, "analysis_spec": {"mode": "research"}}
    out_high = archive._call(snap_high, "extract", {"text": "doc-A"}, _MiniOut, deadline)
    assert out_high.effort_seen == "high"
    assert provider.invocations[-1] == ("extract", "high")
    assert archive._model_cache().stats()["entries"] == 3
