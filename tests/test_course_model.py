"""Offline checks of task-level model choices. No credentials or live CLI needed."""
from __future__ import annotations

import json
import tempfile
import time
import unittest
from datetime import date
from pathlib import Path
from unittest.mock import MagicMock, patch

from viewpoint_archive.analysis_workflow import _review_generator
from viewpoint_archive.archive import RunArchive
from viewpoint_archive.broker_thesis_tracker import BrokerThesisTracker
from viewpoint_archive.domain import Document, DocumentMeta, Record
from viewpoint_archive.model_optimization import ModelCallCacheStore
from viewpoint_archive.provider import (
    AntigravityProvider,
    CodexProvider,
    make_prompt,
    normalize_model_options,
    provider_for_spec,
)
from viewpoint_archive.two_year_financial_review import TwoYearFinancialReviewGenerator
from viewpoint_archive.valuation_context import ValuationContextGenerator


class _Output(Record):
    effort: str


class _Recorder(CodexProvider):
    def __init__(self, name="local-codex"):
        super().__init__(model=name, executable="unused", reasoning_effort="low")
        self.calls = []

    def propose(self, task, payload, schema, output_dir, deadline, cancelled, *, reasoning_effort=None):
        self.calls.append((task, reasoning_effort))
        return {"effort": reasoning_effort}


class ModelSettingsTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)

    def test_default_and_invalid_choices(self):
        self.assertEqual(normalize_model_options({}), {})
        self.assertEqual(normalize_model_options({"reasoning_effort": "auto"}), {})
        for option in [{"model_provider": "other"}, {"reasoning_effort": "max"}, {"reasoning_effort": 1}]:
            with self.assertRaises(ValueError):
                normalize_model_options(option)
        injected = object()
        self.assertIs(provider_for_spec(injected, {"model_provider": "codex"}), injected)

    def test_top_bar_overrides_stale_draft_and_auto_drops_override(self):
        from viewpoint_archive.workflow_page import _modern_layer_options

        store = MagicMock()
        store.read.return_value = {"model_provider": "antigravity", "reasoning_effort": "low"}
        with patch("viewpoint_archive.workflow_page.st") as ui:
            ui.checkbox.side_effect = lambda label, **options: options["value"]
            ui.session_state = {"wb-model-provider": "codex", "wb-reasoning-effort": "high"}
            extra, invalid = _modern_layer_options("research", store, "draft")
            self.assertFalse(invalid)
            self.assertEqual(extra["model_provider"], "codex")
            self.assertEqual(extra["reasoning_effort"], "high")
            ui.session_state["wb-reasoning-effort"] = "auto"
            updated, _ = _modern_layer_options("research", store, "draft")
            self.assertNotIn("reasoning_effort", updated)
            self.assertEqual(extra["reasoning_effort"], "high")

    def test_online_job_retains_explicit_settings(self):
        from viewpoint_archive.online_analysis import OnlineAnalysisManager, _normalize

        spec = {"request_id": "test-online", "mode": "research", "cutoff": "2024-11-01",
                "company": {"name": "示例公司", "code": "000001", "exchange": "深交所"},
                "model_provider": "CODEX", "reasoning_effort": " HIGH "}
        normalized = _normalize(spec)
        self.assertEqual(normalized["model_provider"], "codex")
        self.assertEqual(normalized["reasoning_effort"], "high")
        self.assertNotIn("reasoning_effort", _normalize({**spec, "reasoning_effort": "auto"}))
        with self.assertRaises(ValueError):
            _normalize({**spec, "reasoning_effort": "unbounded"})
        archive = RunArchive(self.root, provider=_Recorder())
        self.addCleanup(archive.close)
        queue = OnlineAnalysisManager(archive, library=None, discovery=object())
        self.addCleanup(queue.close)
        with (patch.object(queue, "_collect", return_value=["r1"]),
              patch.object(queue, "_historical_evidence", return_value=[]),
              patch.object(archive, "submit_analysis", return_value="run-1") as submit):
            identifier = queue.submit(spec)
            queue.wait_idle(timeout=10)
            self.assertEqual(queue.get(identifier)["analysis_run_id"], "run-1")
            forwarded = submit.call_args.args[0]
            self.assertEqual(forwarded["model_provider"], "codex")
            self.assertEqual(forwarded["reasoning_effort"], "high")
            self.assertEqual(forwarded["report_document_ids"], ["r1"])

    def test_real_archive_request_identity_and_effort_specific_cache(self):
        default = AntigravityProvider("local-gemini", executable="unused", reasoning_effort="high")
        codex = _Recorder()
        archive = RunArchive(self.root, provider=default)
        self.addCleanup(archive.close)
        report = Document(id="r1", sha256="a" * 64, text_sha256="b" * 64, pages=[], parser="test",
                          acquired_at="2024-10-01", meta=DocumentMeta(
                              company="示例公司", institution="示例机构", title="业绩跟踪",
                              kind="report", published_at=date(2024, 9, 30)))
        spec = {"request_id": "test-local", "mode": "research", "company": "示例公司",
                "cutoff": "2024-11-01", "report_document_ids": ["r1"], "model_provider": "codex",
                "reasoning_effort": "high"}
        with (patch.object(archive, "documents", return_value=[report]),
              patch.object(archive._pool, "submit") as submit,
              patch("viewpoint_archive.provider.build_provider", return_value=codex)):
            run = archive.submit_analysis(spec)
            self.assertEqual(run, archive.submit_analysis(spec))
            for change in [{"reasoning_effort": "low"}, {"model_provider": "antigravity"}]:
                with self.assertRaisesRegex(ValueError, "不同输入"):
                    archive.submit_analysis({**spec, **change})
            second = archive.submit_analysis({**spec, "request_id": "test-2", "reasoning_effort": "low"})
            self.assertEqual(submit.call_count, 2)
            high, low = archive.read(run), archive.read(second)
            self.assertEqual(high["model"], codex.model)
            self.assertEqual(high["analysis_spec"]["reasoning_effort"], "high")
            for snapshot, expected in [(high, "high"), (low, "low"), (high, "high")]:
                answer = archive._call(snapshot, "extract", {"text": "A"}, _Output, time.monotonic() + 20)
                self.assertEqual(answer.effort, expected)
            self.assertEqual(codex.calls, [("extract", "high"), ("extract", "low")])
            self.assertEqual(high["model_cache_hits"], 1)
            self.assertIs(archive.provider, default)
            self.assertIs(archive._provider_for_snapshot({"analysis_spec": {}}), default)
            self.assertEqual(default.reasoning_effort, "high")
            self.assertEqual(codex.reasoning_effort, "low")

    def test_all_writing_layers_use_private_router(self):
        cache = ModelCallCacheStore(self.root / "cache.sqlite")
        provider = _Recorder()
        for cls, task in [(BrokerThesisTracker, "broker_thesis_tracker"),
                          (TwoYearFinancialReviewGenerator, "financial_two_year_review"),
                          (ValuationContextGenerator, "valuation_context")]:
            first = _review_generator(cls, cache=cache, provider=provider, spec={"reasoning_effort": "high"})
            second = _review_generator(cls, cache=cache, provider=provider, spec={"reasoning_effort": "low"})
            for obj, expected in [(first, "high"), (second, "low"), (first, "high")]:
                result = obj.router.execute(task, {"text": "A"}, _Output.model_json_schema(),
                                            provider=provider, output_dir=self.root / task)
                self.assertEqual(result.result, {"effort": expected})
            self.assertTrue(result.cached)
        self.assertEqual(len(provider.calls), 6)

    def test_same_model_alias_different_cli_cannot_reuse_answers(self):
        codex = _Recorder("alias")
        agy = AntigravityProvider("alias", executable="unused", reasoning_effort="low")
        cache = ModelCallCacheStore(self.root / "cache.sqlite")
        router = _review_generator(BrokerThesisTracker, cache=cache, provider=codex, spec={}).router
        payload, schema = {"text": "A"}, _Output.model_json_schema()
        for cli in [codex, agy]:
            with patch.object(cli, "propose", return_value={"effort": "low"}):
                call = router.execute("extract", payload, schema, provider=cli, output_dir=self.root)
                self.assertFalse(call.cached)
        folder = self.root / "calls" / "entry"
        folder.mkdir(parents=True)
        (folder / "input.txt").write_text(make_prompt("extract", payload), encoding="utf-8")
        (folder / "result.json").write_text('{"effort": "low"}', encoding="utf-8")
        (folder / "schema.json").write_text(json.dumps(schema), encoding="utf-8")
        status = {"model": "alias", "task": "extract", "status": "received", "reasoning_effort": "low"}
        for cli, other, marker in [(codex, agy, {}), (agy, codex, {"provider": "antigravity"})]:
            (folder / "status.json").write_text(json.dumps({**status, **marker}), encoding="utf-8")
            self.assertIsNotNone(cli.cached_response("extract", payload, schema, folder.parent))
            self.assertIsNone(other.cached_response("extract", payload, schema, folder.parent))
