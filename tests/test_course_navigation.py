"""Exercise real workflow routing, SQLite drafts and online spec validation without I/O.

The widget surface is a test double. Browser-level checks live in test_workflow_page
and test_online_analysis_ui and require the project's Streamlit installation.
"""
from __future__ import annotations

import sqlite3
from dataclasses import asdict, replace
from datetime import date
from pathlib import Path
from threading import RLock
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import MagicMock, Mock, patch

from viewpoint_archive import online_analysis, provider, workbench_style
from viewpoint_archive import workflow_page as page
from viewpoint_archive.company_sources import (
    Candidate,
    Company,
    CompanyDirectory,
    CompanySearchResult,
    DiscoveryResult,
    MaterialDiscovery,
)
from viewpoint_archive.domain import DocumentMeta
from viewpoint_archive.workflow_state import DraftStore, scope_key

COMPANY = Company("600123", "测试股份有限公司", "测试股份", "上交所")
ISSUER = asdict(COMPANY)
REPORT = Candidate("eastmoney:AP123", COMPANY.id, COMPANY.name, COMPANY.code, COMPANY.exchange,
                   "report", "业绩点评", "", "2025-05-01", "甲证券", "目录",
                   "https://data.eastmoney.com/report/zw_stock.jshtml?infocode=AP123")
FILING = replace(REPORT, id="cninfo:123", kind="disclosure", title="2024年年度报告", period="2024年度",
                 source_url="https://www.cninfo.com.cn/new/disclosure/detail?announcementId=123",
                 institution=COMPANY.name, fulltext_available=True)


class _Rerun(BaseException):
    """Streamlit's rerun interrupts ordinary exception handlers."""


class NavigationTests(TestCase):
    def setUp(self):
        database = sqlite3.connect(":memory:")
        self.addCleanup(database.close)
        self.owner = SimpleNamespace(_db=lambda: database, _guard=RLock(), root=Path("."),
                                     document_summaries=lambda: [], submit_analysis=Mock())
        self.store = DraftStore(self.owner)
        self.ui = ui = MagicMock()
        self.state = ui.session_state = {}
        ui.columns.side_effect = lambda columns, **kw: [ui] * (columns if isinstance(columns, int) else len(columns))
        ui.tabs.side_effect = lambda labels: [ui] * len(labels)
        ui.expander.return_value.__enter__.return_value.open = False
        ui.fragment.side_effect = lambda **kw: lambda fn: fn
        ui.file_uploader.return_value = None
        ui.rerun.side_effect = _Rerun
        ui.button.side_effect = ui.form_submit_button.side_effect = self.button
        ui.selectbox.side_effect = ui.radio.side_effect = self.choice
        ui.text_input.side_effect = ui.date_input.side_effect = ui.checkbox.side_effect = (
            lambda label, **kw: kw.get("value", ""))
        self.start_patch(patch.object(page, "st", ui))
        self.start_patch(patch.object(workbench_style, "st", ui))
        self.start_patch(patch.object(provider, "resolve_antigravity_executable", return_value=None))
        self.start_patch(patch.object(provider, "resolve_codex_executable", return_value="codex"))
        self.start_patch(patch.object(page, "_library")).return_value.jobs.return_value = []
        self.history = self.start_patch(patch.object(page, "_query_results"))
        self.manager = self.start_patch(patch.object(online_analysis, "get_online_analysis_manager")).return_value
        self.manager.submit.return_value = "job-1"
        self.lookup = self.start_patch(patch.object(MaterialDiscovery, "search",
            side_effect=lambda company, *, kind, **kw: DiscoveryResult(
                [FILING if kind == "disclosure" else REPORT], [])))
        self.directory = self.start_patch(patch.object(CompanyDirectory, "search",
            return_value=CompanySearchResult([COMPANY], [])))

    def start_patch(self, item):
        self.addCleanup(item.stop)
        return item.start()

    def button(self, label, *, key=None, disabled=False, **kwargs):
        name = key or label
        self.assertNotIn(name, self.events, f"Duplicate button key {name}")
        self.events.append(name)
        self.disabled[name] = disabled
        return not disabled and name == self.click

    def choice(self, label, options, *, key, index=0, **kwargs):
        self.events.append(key)
        if key == "workflow-mode":
            self.mode_callback = kwargs.get("on_change")
        return self.state.setdefault(key, options[index])

    def render(self, click=None):
        self.events, self.disabled, self.click = [], {}, click
        page.workflow_page(self.owner, {})
        self.ui.error.assert_not_called()

    def enter(self):
        self.state["landing-query"] = COMPANY.code
        with self.assertRaises(_Rerun):
            self.render("搜索公司")
        self.directory.assert_called_once()
        self.assertEqual(self.store.read("global")["company"], ISSUER)
        self.store.save(scope_key("financial", ISSUER), material_start="2025-01-01",
                        material_end="2025-12-31", cutoff="2025-12-31")

    def test_history_opens_before_company_search_and_returns_to_landing(self):
        self.render()
        self.assertIn("wb-model-provider", self.events)
        self.assertIn("wb-reasoning-effort", self.events)
        self.assertNotIn("workflow-mode", self.events)
        with self.assertRaises(_Rerun):
            self.render("workflow-go-查询结果")
        self.render()
        self.history.assert_called_once()
        self.directory.assert_not_called()
        self.lookup.assert_not_called()
        with self.assertRaises(_Rerun):
            self.render("workflow-go-新建分析")
        self.render()
        self.assertIn("搜索公司", self.events)
        self.assertNotIn("workflow-mode", self.events)

    def test_fresh_company_search_clears_stale_process_cache(self):
        # Seed stale process & candidate cache across modes for the company.
        for mode_name in ("financial", "research", "comprehensive"):
            k = scope_key(mode_name, ISSUER)
            self.store.save(
                k,
                panel="结果与复核",
                progress_kind="online",
                progress_run="old-run-123",
                selected_run="old-run-123",
                selected_online_job="old-job-456",
                auto_open_online_job="old-job-456",
                online_candidates=[asdict(FILING)],
                financial_ids=["old-doc-1"],
            )
        self.enter()
        for mode_name in ("financial", "research", "comprehensive"):
            saved = self.store.read(scope_key(mode_name, ISSUER))
            self.assertEqual(saved["panel"], "新建分析")
            self.assertIsNone(saved["progress_kind"])
            self.assertIsNone(saved["progress_run"])
            self.assertIsNone(saved["selected_run"])
            self.assertIsNone(saved["selected_online_job"])
            self.assertEqual(saved["online_candidates"], [])
            self.assertEqual(saved["financial_ids"], [])

    def test_restored_download_view_has_distinct_top_and_subnavigation_keys(self):
        self.store.save("global", view="报告下载与打印")
        self.state["workflow-entered"] = True
        self.render()
        self.assertIn("workflow-go-新建分析", self.events)
        self.assertIn("workflow-go-查询结果", self.events)
        self.assertTrue(self.history.call_args.args[-1])

    def test_prepare_both_catalogs_then_choose_research_and_submit_only_checked_report(self):
        self.enter()
        financial, research = (scope_key(mode, ISSUER) for mode in ("financial", "research"))
        self.render(financial + "-search-materials")
        self.assertLess(self.events.index(financial + "-search-materials"), self.events.index("workflow-mode"))
        self.assertEqual([call.kwargs["kind"] for call in self.lookup.call_args_list], ["disclosure", "report"])
        self.assertTrue(self.disabled[financial + "-start"])
        self.store.save(research, panel="结果与复核")
        self.state[research + "-panel"] = "结果与复核"
        self.state["workflow-mode"] = "research"
        self.mode_callback()
        self.render()
        self.assertTrue(self.disabled[research + "-start"])
        draft = self.store.read(research)
        self.assertEqual(draft["panel"], "新建分析")
        self.assertEqual(draft["material_start"], "2025-01-01")
        self.assertEqual({row["kind"] for row in draft["online_candidates"]}, {"report", "disclosure"})
        self.assertEqual(draft["report_ids"], [])
        self.manager.submit.assert_not_called()
        self.state[research + "-report_ids"] = ["online:" + REPORT.id]
        with self.assertRaises(_Rerun):
            self.render(research + "-start")
        self.manager.submit.assert_called_once()
        submitted = online_analysis._normalize(self.manager.submit.call_args.args[0])
        self.assertEqual(submitted["mode"], "research")
        self.assertEqual(submitted["selected_candidates"], {"report": [asdict(REPORT)], "disclosure": []})
        self.assertEqual(self.lookup.call_count, 2)
        self.owner.submit_analysis.assert_not_called()

    def test_share_keeps_existing_selection_version_date_and_run_scoped_to_company(self):
        research = scope_key("research", ISSUER)
        old = asdict(replace(REPORT, title="已选原版"))
        self.store.save(research, report_ids=["online:" + REPORT.id], online_candidates=[old],
                        material_start="2024-01-01", selected_run="research-history")
        self.state[research + "-candidates"] = [old]
        page._share_catalog(self.store, ISSUER, "financial", {
            "online_candidates": [asdict(REPORT), asdict(FILING)], "financial_ids": ["online:" + FILING.id],
            "material_start": "2025-01-01", "selected_run": "do-not-copy"})
        updated = self.store.read(research)
        self.assertIn(old, updated["online_candidates"])
        self.assertEqual(updated["material_start"], "2024-01-01")
        self.assertEqual(updated["selected_run"], "research-history")
        self.assertFalse(updated.get("financial_ids"))
        self.assertNotIn(research + "-candidates", self.state)
        self.assertEqual(self.store.read(scope_key("research", "600124")), {})

    def test_combined_mode_reuses_private_upload_and_downloads_only_requested_report(self):
        self.enter()
        self.render(scope_key("financial", ISSUER) + "-search-materials")
        document = SimpleNamespace(id="uploaded-filing", meta=DocumentMeta(
            company=COMPANY.name, institution=COMPANY.name, title=FILING.title, kind="disclosure",
            published_at=date(2025, 3, 1)))
        self.owner.document_summaries = lambda: [document]
        key = scope_key("comprehensive", ISSUER)
        self.state["workflow-mode"] = "comprehensive"
        self.state[key + "-financial_ids"] = [document.id]
        self.render()
        self.assertTrue(self.disabled[key + "-start"])
        self.state[key + "-report_ids"] = ["online:" + REPORT.id]
        with patch.object(page, "_evidence_gap_step"), self.assertRaises(_Rerun):
            self.render(key + "-start")
        submitted = online_analysis._normalize(self.manager.submit.call_args.args[0])
        self.assertEqual(submitted["mode"], "comprehensive")
        self.assertEqual(submitted["financial_document_ids"], [document.id])
        self.assertEqual(submitted["selected_candidates"], {"report": [asdict(REPORT)], "disclosure": []})
        self.manager.submit.assert_called_once()
        self.owner.submit_analysis.assert_not_called()

    def test_outside_cutoff_never_starts_remote_job(self):
        key = scope_key("research", ISSUER)
        self.store.save(key, material_start="2025-01-01", material_end="2025-04-30",
                        report_ids=["online:" + REPORT.id], online_candidates=[asdict(REPORT)])
        self.events, self.disabled, self.click = [], {}, key + "-start"
        page._select_documents(self.owner, ISSUER, "research", self.store, key, date(2025, 4, 30))
        self.assertTrue(self.disabled[key + "-start"])
        self.manager.submit.assert_not_called()
        self.owner.submit_analysis.assert_not_called()

    def test_local_project_accepts_uploads_but_cannot_download_without_verified_identity(self):
        self.directory.return_value = CompanySearchResult([], [])
        self.state["landing-query"] = COMPANY.name
        self.render("搜索公司")
        with self.assertRaises(_Rerun):
            self.render("landing-local-entry")
        local = self.store.read("global")["company"]
        self.assertFalse(local["code"])
        key = scope_key("research", local)
        self.state["workflow-mode"] = "research"
        self.store.save(key, material_start="2025-01-01", material_end="2025-12-31",
                        online_candidates=[asdict(REPORT)], report_ids=["online:" + REPORT.id])
        self.render(key + "-start")
        self.assertTrue(self.disabled[key + "-search-materials"])
        self.assertTrue(self.disabled[key + "-start"])
        self.lookup.assert_not_called()
        self.manager.submit.assert_not_called()
        document = SimpleNamespace(id="local-file", meta=DocumentMeta(
            company=COMPANY.name, institution="甲证券", title="课堂研报", kind="report",
            published_at=date(2025, 5, 1)))
        self.owner.document_summaries = lambda: [document]
        self.state[key + "-report_ids"] = [document.id]
        self.owner.submit_analysis.return_value = "local-run"
        with self.assertRaises(_Rerun):
            self.render(key + "-start")
        self.assertEqual(self.owner.submit_analysis.call_args.args[0]["report_document_ids"], [document.id])
        self.manager.submit.assert_not_called()
