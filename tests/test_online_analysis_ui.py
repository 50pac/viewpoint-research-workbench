"""One-click UI acceptance with synthetic archives and no external requests."""
from __future__ import annotations

import copy
import sys
from datetime import date
from types import SimpleNamespace

import pytest
from streamlit.testing.v1 import AppTest
from test_archive import SyntheticProvider, finish

from viewpoint_archive.archive import RunArchive
from viewpoint_archive.company_sources import Company, CompanySearchResult
from viewpoint_archive.domain import DocumentMeta
from viewpoint_archive.workflow_state import DraftStore, scope_key

COMPANY = {"name": "示例股份有限公司", "short_name": "示例", "code": "600123", "exchange": "上交所", "verified": True}
OTHER = {"name": "另一示例股份有限公司", "short_name": "另一示例", "code": "600124", "exchange": "上交所", "verified": True}
SOURCE = (
    "import streamlit as st\n"
    "from viewpoint_archive.workflow_page import workflow_page\n"
    "workflow_page(st.session_state.owner, {'pair_results': lambda *a, **k: None, "
    "'show_quote': lambda *a, **k: None, 'show_chart_observation': lambda *a, **k: None})\n"
)


class FakeOnlineManager:
    def __init__(self):
        self.records = {}
        self.submissions = []
        self.fail_submit_once = False
        self.cancelled = []
        self.retries = []

    def jobs(self, *, company=None, mode=None):
        return [copy.deepcopy(row) for row in reversed(list(self.records.values()))
                if row["spec"]["company"]["code"] == company["code"] and row["spec"]["mode"] == mode]

    def get(self, identifier):
        return copy.deepcopy(self.records[identifier])

    def submit(self, spec):
        self.submissions.append(copy.deepcopy(spec))
        if self.fail_submit_once:
            self.fail_submit_once = False
            raise OSError("测试：登记暂时失败")
        identifier = spec["request_id"]
        self.records.setdefault(identifier, {"id": identifier, "spec": copy.deepcopy(spec), "status": "queued",
            "stage": "等待联网取材", "events": [{"message": "已登记，将查询权威公开来源"}],
            "created_at": "2026-10-19T10:00:00", "materials": [], "warnings": [], "gaps": []})
        return identifier

    def cancel(self, identifier):
        self.cancelled.append(identifier)
        self.records[identifier]["status"] = "cancelled"
        self.records[identifier]["stage"] = "已取消"

    def retry(self, identifier):
        self.retries.append(identifier)
        self.records[identifier]["status"] = "queued"
        self.records[identifier]["stage"] = "等待联网取材"
        return identifier


@pytest.fixture
def online_ui(tmp_path, monkeypatch):
    owner = RunArchive(tmp_path / "synthetic-online-ui", SyntheticProvider())
    manager = FakeOnlineManager()
    # The UI is exercised independently of discovery/download/model networking.
    monkeypatch.setitem(sys.modules, "viewpoint_archive.online_analysis",
        SimpleNamespace(get_online_analysis_manager=lambda archive, library: manager))
    store = DraftStore(owner)
    store.save("global", company=COMPANY, company_candidates=[COMPANY, OTHER], mode="financial")
    yield owner, manager, store, tmp_path
    owner.close()


def app(owner):
    result = AppTest.from_string(SOURCE, default_timeout=30)
    result.session_state["owner"] = owner
    result.run()
    assert_clean(result)
    return result


def assert_clean(ui):
    assert not ui.exception, [item.message for item in ui.exception]
    assert not ui.error, [item.value for item in ui.error]


@pytest.mark.parametrize("mode", ["financial", "research", "comprehensive"])
def test_empty_company_library_can_search_new_company_and_start_each_mode(online_ui, monkeypatch, mode):
    owner, manager, store, _ = online_ui
    store.save("global", company=None, company_candidates=[], mode=mode)
    searched = []

    def search(directory, query):
        searched.append(query)
        return CompanySearchResult([Company(**{k: v for k, v in COMPANY.items() if k != "verified"})], [])

    monkeypatch.setattr("viewpoint_archive.company_sources.CompanyDirectory.search", search)
    ui = app(owner)
    assert not owner.documents()
    next(item for item in ui.text_input if item.label == "搜索目标公司").set_value("600123")
    next(item for item in ui.button if item.label == "搜索公司").click().run()
    assert_clean(ui)
    assert searched == ["600123"]
    key = scope_key(mode, COMPANY)
    assert not ui.button(key=key + "-online-auto-start").disabled
    assert any("摘要不会冒充全文" in item.value for item in ui.caption)
    ui.button(key=key + "-online-auto-start").click().run()
    assert_clean(ui)
    assert len(manager.submissions) == 1 and manager.submissions[0]["mode"] == mode
    assert manager.submissions[0]["financial_count"] == manager.submissions[0]["report_count"] == 2


def test_one_click_bounded_spec_and_rerenders_do_not_repeat_work(online_ui):
    owner, manager, store, _ = online_ui
    key = scope_key("financial", COMPANY)
    ui = app(owner)
    assert any(item.label == "搜索目标公司" for item in ui.text_input)
    assert ui.selectbox(key="workflow-company")
    assert ui.get("file_uploader")
    ui.date_input(key=key + "-cutoff").set_value(date(2025, 10, 1)).run()
    ui.selectbox(key=key + "-online-financial-count").set_value(1).run()
    ui.button(key=key + "-online-auto-start").click().run()
    assert_clean(ui)
    assert len(manager.submissions) == 1
    spec = manager.submissions[0]
    assert spec["company"] == COMPANY and spec["mode"] == "financial"
    assert spec["financial_count"] == 1 and spec["cutoff"] == "2025-10-01"
    assert store.read(key)["selected_online_job"] == spec["request_id"]
    assert any("后台继续" in item.value for item in ui.info)
    ui.run()
    ui.button(key=key + "-online-refresh").click().run()
    assert_clean(ui)
    assert len(manager.submissions) == 1


def test_running_progress_scoped_to_company_and_mode_and_restored_after_refresh(online_ui):
    owner, manager, _, _ = online_ui
    key = scope_key("financial", COMPANY)
    ui = app(owner)
    ui.button(key=key + "-online-auto-start").click().run()
    identifier = next(iter(manager.records))
    ui.radio(key="workflow-mode").set_value("research").run()
    assert_clean(ui)
    assert not any(item.label == "本公司、本模式的联网取材记录" for item in ui.selectbox)
    ui.selectbox(key="workflow-company").set_value(OTHER["code"]).run()
    assert not any(item.label == "本公司、本模式的联网取材记录" for item in ui.selectbox)
    ui.radio(key="workflow-mode").set_value("financial").run()
    ui.selectbox(key="workflow-company").set_value(COMPANY["code"]).run()
    assert_clean(ui)
    assert ui.selectbox(key=key + "-online-job").value == identifier
    fresh = app(owner)
    assert fresh.selectbox(key=key + "-online-job").value == identifier
    assert manager.records[identifier]["status"] == "queued"
    assert len(manager.submissions) == 1


def test_ambiguous_company_requires_explicit_identity_confirmation(online_ui, monkeypatch):
    owner, manager, _, _ = online_ui
    monkeypatch.setattr("viewpoint_archive.company_sources.CompanyDirectory.search",
        lambda self, query: CompanySearchResult([Company(**{k: v for k, v in company.items() if k != "verified"})
            for company in (COMPANY, OTHER)], []))
    ui = app(owner)
    next(item for item in ui.text_input if item.label == "搜索目标公司").set_value("示例")
    next(item for item in ui.button if item.label == "搜索公司").click().run()
    key = scope_key("financial", COMPANY)
    assert_clean(ui)
    assert ui.button(key=key + "-online-auto-start").disabled
    ui.selectbox(key="workflow-company").set_value(OTHER["code"]).run()
    other_key = scope_key("financial", OTHER)
    assert ui.button(key=other_key + "-online-auto-start").disabled
    ui.button(key="workflow-confirm-company").click().run()
    assert_clean(ui)
    assert not ui.button(key=other_key + "-online-auto-start").disabled
    ui.button(key=other_key + "-online-auto-start").click().run()
    assert_clean(ui)
    assert manager.submissions[0]["company"]["code"] == OTHER["code"]


@pytest.mark.parametrize("network_error", [False, True])
def test_unmatched_search_never_silently_starts_previous_company(online_ui, monkeypatch, network_error):
    owner, manager, store, tmp_path = online_ui
    key = scope_key("financial", COMPANY)
    source = tmp_path / "previous-company-material.txt"
    source.write_text("示例股份有限公司2025年度财报\n收入增长。", encoding="utf-8")
    document = owner.ingest(source, DocumentMeta(company=COMPANY["short_name"], institution=COMPANY["name"],
        title="已有公司财报", kind="disclosure", published_at=date(2026, 3, 1)))
    candidate = {"id": "previous-company-online", "title": "已有公司2025年度报告", "published_at": "2026-03-01",
        "institution": COMPANY["name"], "kind": "disclosure", "source_name": "巨潮资讯",
        "source_url": "https://www.cninfo.com.cn/", "period": "2025FY"}
    store.save(key, financial_ids=[document.id], online_candidates=[candidate], download_choices=[candidate["id"]])

    def no_match(self, query):
        if network_error:
            raise ValueError("测试：公司目录暂不可用")
        return CompanySearchResult([], [])

    monkeypatch.setattr("viewpoint_archive.company_sources.CompanyDirectory.search", no_match)
    ui = app(owner)
    assert not ui.button(key=key + "-online-auto-start").disabled
    assert not ui.button(key=key + "-search-online").disabled
    assert not ui.button(key=key + "-download").disabled
    assert not ui.button(key=key + "-start").disabled
    next(item for item in ui.text_input if item.label == "搜索目标公司").set_value("未找到的新公司")
    next(item for item in ui.button if item.label == "搜索公司").click().run()
    assert_clean(ui)
    assert ui.button(key=key + "-online-auto-start").disabled
    assert ui.button(key=key + "-search-online").disabled
    assert ui.button(key=key + "-download").disabled
    assert ui.button(key=key + "-start").disabled
    assert next(button for button in ui.button if button.label == "加入候选资料").disabled
    assert not manager.submissions
    ui.button(key="workflow-confirm-company").click().run()
    assert_clean(ui)
    assert not ui.button(key=key + "-online-auto-start").disabled
    assert not ui.button(key=key + "-search-online").disabled
    assert not ui.button(key=key + "-download").disabled
    assert not ui.button(key=key + "-start").disabled


def test_cancel_failure_retry_and_source_messages_have_natural_labels(online_ui):
    owner, manager, _, _ = online_ui
    key = scope_key("financial", COMPANY)
    ui = app(owner)
    ui.button(key=key + "-online-auto-start").click().run()
    identifier = next(iter(manager.records))
    ui.button(key=key + "-online-cancel").click().run()
    assert_clean(ui)
    assert manager.cancelled == [identifier]
    ui.button(key=key + "-online-retry").click().run()
    assert_clean(ui)
    assert manager.retries == [identifier]
    manager.records[identifier].update(status="failed", error="测试：来源暂时不可用", gaps=["未取得研报全文，不使用摘要替代"],
        materials=[{"candidate": {"title": "示例2025年度报告", "institution": COMPANY["name"],
            "published_at": "2026-03-01", "source_name": "巨潮资讯", "source_url": "https://www.cninfo.com.cn/"},
            "status": "rejected", "message": "公司代码待核验"}])
    ui.run()
    assert_clean(ui)
    assert not ui.button(key=key + "-online-retry").disabled
    assert any("未取得研报全文" in item.value for item in ui.warning)
    table = next(item.value for item in ui.dataframe if "状态" in item.value.columns)
    assert table.iloc[0]["状态"] == "核验未通过"


def test_progress_distinguishes_verified_publication_date_from_platform_date(online_ui):
    owner, manager, _, _ = online_ui
    key = scope_key("financial", COMPANY)
    ui = app(owner)
    ui.button(key=key + "-online-auto-start").click().run()
    identifier = next(iter(manager.records))
    manager.records[identifier]["materials"] = [{"candidate": {"title": "示例报告", "published_at": "2025-12-08"},
        "status": "ready", "metadata": {"published_at": "2025-12-02"}}]
    ui.run()
    assert_clean(ui)
    table = next(item.value for item in ui.dataframe if "目录日期" in item.value.columns)
    assert table.iloc[0]["原文公开日期"] == "2025-12-02"
    assert table.iloc[0]["目录日期"] == "2025-12-08"


def test_task_creation_failure_reuses_pending_request(online_ui):
    owner, manager, store, _ = online_ui
    manager.fail_submit_once = True
    key = scope_key("financial", COMPANY)
    ui = app(owner)
    ui.button(key=key + "-online-auto-start").click().run()
    assert not ui.exception and ui.error
    request = store.read(key)["pending_online_request"]
    ui.button(key=key + "-online-auto-start").click().run()
    assert_clean(ui)
    assert [row["request_id"] for row in manager.submissions] == [request, request]
    assert len(manager.records) == 1


def test_completed_intake_enters_its_analysis_result_without_repeating_downloads(online_ui):
    owner, manager, store, tmp_path = online_ui
    source = tmp_path / "financial.txt"
    source.write_text("示例股份有限公司2025年度财报\n收入增长，测试材料。", encoding="utf-8")
    document = owner.ingest(source, DocumentMeta(company=COMPANY["short_name"], institution=COMPANY["name"],
        title="2025年度财报", kind="disclosure", published_at=date(2026, 3, 1)))
    run = owner.submit_analysis({"mode": "financial", "company": COMPANY, "cutoff": "2026-10-19",
        "financial_document_ids": [document.id], "request_id": "synthetic-online-result"})
    finish(owner, run)
    key = scope_key("financial", COMPANY)
    ui = app(owner)
    ui.button(key=key + "-online-auto-start").click().run()
    identifier = next(iter(manager.records))
    manager.records[identifier].update(status="completed", stage="已转入分析", analysis_run_id=run)
    ui.run()
    assert_clean(ui)
    assert ui.radio(key=key + "-panel").value == "结果与复核"
    assert store.read(key)["selected_run"] == run
    assert store.read(key)["auto_open_online_job"] is None
    assert len(manager.submissions) == 1
    assert any(item.value == "本次分析要点" for item in ui.subheader)


def test_failed_company_search_blocks_old_task_auto_navigation_but_keeps_cancel_and_history(online_ui, monkeypatch):
    owner, manager, store, tmp_path = online_ui
    source = tmp_path / "old-task-financial.txt"
    source.write_text("示例股份有限公司2025年度财报\n收入增长，测试材料。", encoding="utf-8")
    document = owner.ingest(source, DocumentMeta(company=COMPANY["short_name"], institution=COMPANY["name"],
        title="已有公司财报", kind="disclosure", published_at=date(2026, 3, 1)))
    run = owner.submit_analysis({"mode": "financial", "company": COMPANY, "cutoff": "2026-10-19",
        "financial_document_ids": [document.id], "request_id": "synthetic-old-online-result"})
    finish(owner, run)
    key = scope_key("financial", COMPANY)
    ui = app(owner)
    ui.button(key=key + "-online-auto-start").click().run()
    identifier = next(iter(manager.records))
    monkeypatch.setattr("viewpoint_archive.company_sources.CompanyDirectory.search",
        lambda self, query: CompanySearchResult([], []))
    next(item for item in ui.text_input if item.label == "搜索目标公司").set_value("另一家未找到的公司")
    next(item for item in ui.button if item.label == "搜索公司").click().run()
    assert_clean(ui)
    assert store.read("global")["company_search_unresolved"]
    assert manager.records[identifier]["status"] == "queued" and not manager.cancelled
    assert not ui.button(key=key + "-online-cancel").disabled

    manager.records[identifier].update(status="completed", stage="已转入分析", analysis_run_id=run)
    ui.run()
    assert_clean(ui)
    assert ui.radio(key=key + "-panel").value == "新建分析"
    assert store.read(key)["auto_open_online_job"] == identifier
    assert not ui.button(key=key + "-online-result").disabled
    assert len(manager.submissions) == 1
    # Viewing existing results remains an explicit, available operation.
    ui.button(key=key + "-online-result").click().run()
    assert_clean(ui)
    assert ui.radio(key=key + "-panel").value == "结果与复核"
    assert store.read(key)["selected_run"] == run
    assert store.read("global")["company_search_unresolved"]
