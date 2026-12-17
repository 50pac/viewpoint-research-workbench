"""Explicit catalog selection, durable acquisition and no external requests."""
from __future__ import annotations

import copy
import sys
from dataclasses import asdict, replace
from datetime import date
from types import SimpleNamespace

import pytest
from streamlit.testing.v1 import AppTest
from streamlit.testing.v1.errors import AppTestError
from test_archive import SyntheticProvider, finish

from viewpoint_archive.archive import RunArchive
from viewpoint_archive.company_sources import Candidate, Company, CompanySearchResult, DiscoveryResult
from viewpoint_archive.domain import DocumentMeta
from viewpoint_archive.workflow_state import DraftStore, scope_key

COMPANY = {"name": "示例股份有限公司", "short_name": "示例", "code": "600123", "exchange": "上交所", "verified": True}
OTHER = {"name": "另一示例股份有限公司", "short_name": "另一示例", "code": "600124", "exchange": "上交所", "verified": True}
SOURCE = (
    "import streamlit as st\n"
    "st.session_state.setdefault('workflow-entered', True)\n"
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
    def discovery_search(self, company, *, kind="disclosure", start_date=None, end_date=None, limit=50):
        rows = [replace(online_candidate(company, kind, index), published_at=f"{end_date.year}-0{3-index}-20") for index in range(2)]
        return DiscoveryResult([row for row in rows if (not start_date or row.published_at >= str(start_date))
            and (not end_date or row.published_at <= str(end_date))], [])

    monkeypatch.setattr("viewpoint_archive.company_sources.MaterialDiscovery.search", discovery_search)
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


def online_candidate(company=COMPANY, kind="disclosure", index=0):
    return Candidate(id=f"source-{kind}-{company['code']}-{index}", company_id=f"{company['exchange']}:{company['code']}",
        company_name=company["name"], code=company["code"], exchange=company["exchange"], kind=kind,
        title=(f"{2024-index}年年度报告" if kind == "disclosure" else f"公司研究{index}"), period=f"{2024-index}FY" if kind == "disclosure" else "",
        published_at=f"2025-0{3-index}-20", institution=company["name"] if kind == "disclosure" else "示例证券",
        source_name="巨潮资讯" if kind == "disclosure" else "东方财富公开研报",
        source_url=f"https://www.cninfo.com.cn/{company['code']}/{kind}/{index}",
        download_url=f"https://static.cninfo.com.cn/{company['code']}/{kind}/{index}.pdf")


def selected_materials(ui, key, field="financial_ids"):
    return list(ui.session_state[key + "-" + field])


def test_material_coverage_is_on_demand_and_respects_the_current_window(online_ui):
    owner, manager, store, _ = online_ui
    key = scope_key("financial", COMPANY)
    candidate = online_candidate()
    store.save(key, material_start="2025-01-01", material_end="2025-12-31",
               online_candidates=[asdict(candidate)])
    ui = app(owner)
    assert not any("报告期" in frame.value.columns for frame in ui.dataframe)
    ui.session_state[key + "-coverage"] = True
    ui.run()
    rows = next(frame.value for frame in ui.dataframe if "报告期" in frame.value.columns)
    assert rows.to_dict("records") == [{
        "报告期": "2024FY", "已入库": 0, "已下载待核": 0, "目录待取": 1, "状态": "待取证",
    }]
    ui.date_input(key=key + "-material-start").set_value(date(2025, 4, 1)).run()
    assert not any("报告期" in frame.value.columns for frame in ui.dataframe)
    assert not manager.submissions


def set_materials(ui, key, identifiers, field="financial_ids"):
    for identifier in selected_materials(ui, key, field):
        if identifier not in identifiers:
            ui.checkbox(key=key + "-" + field + "-check-" + identifier).uncheck().run()
    for identifier in identifiers:
        if identifier not in selected_materials(ui, key, field):
            ui.checkbox(key=key + "-" + field + "-check-" + identifier).check().run()
    assert_clean(ui)
    return ui


def select_online(ui, store, key, mode="financial", *, search=True):
    if search:
        ui.button(key=key + "-search-materials").click().run()
        assert_clean(ui)
    candidates = store.read(key)["online_candidates"]
    if mode != "research":
        set_materials(ui, key, ["online:" + next(row["id"] for row in candidates if row["kind"] == "disclosure")])
    if mode != "financial":
        set_materials(ui, key, ["online:" + next(row["id"] for row in candidates if row["kind"] == "report")], "report_ids")
    assert_clean(ui)
    return ui


def start_online(ui, store, key, mode="financial"):
    select_online(ui, store, key, mode)
    ui.button(key=key + "-start").click().run()
    assert_clean(ui)
    return ui


@pytest.mark.parametrize("mode", ["financial", "research", "comprehensive"])
def test_empty_company_library_searches_catalog_then_waits_for_selection(online_ui, monkeypatch, mode):
    owner, manager, store, _ = online_ui
    store.save("global", company=None, company_candidates=[], mode=mode)
    searched = []

    def search(directory, query):
        searched.append(query)
        return CompanySearchResult([Company(**{key: value for key, value in COMPANY.items() if key != "verified"})], [])

    monkeypatch.setattr("viewpoint_archive.company_sources.CompanyDirectory.search", search)
    ui = app(owner)
    assert not owner.documents()
    next(item for item in ui.text_input if item.label == "搜索目标公司").set_value("600123")
    next(item for item in ui.button if item.label == "搜索公司").click().run()
    assert_clean(ui)
    assert searched == ["600123"]
    key = scope_key(mode, COMPANY)
    ui.button(key=key + "-search-materials").click().run()
    assert_clean(ui)
    assert not manager.submissions and not owner.documents()
    assert ui.button(key=key + "-start").disabled
    for field in (["financial_ids"] if mode == "financial" else ["report_ids"] if mode == "research" else ["financial_ids", "report_ids"]):
        assert not selected_materials(ui, key, field)
    choices = [item for item in ui.checkbox if "-check-" in str(item.key)]
    assert choices and not any(item.value for item in choices)
    captions = "\n".join(item.value for item in ui.caption)
    assert all(label in captions for label in ("期间：", "发布日期：", "来源：", "核验状态：", "建议查看"))
    assert all("来源：" in item.help and "日期依据：" in item.help for item in choices)
    select_online(ui, store, key, mode, search=False)
    assert not manager.submissions
    ui.button(key=key + "-start").click().run()
    assert_clean(ui)
    assert len(manager.submissions) == 1
    spec = manager.submissions[0]
    assert spec["mode"] == mode and spec["financial_comparison_type"] == "range_analysis"
    assert len(spec["selected_candidates"]["disclosure"]) == (mode != "research")
    assert len(spec["selected_candidates"]["report"]) == (mode != "financial")


def test_explicit_selection_spec_and_rerenders_do_not_repeat_work(online_ui):
    owner, manager, store, _ = online_ui
    key = scope_key("financial", COMPANY)
    ui = app(owner)
    assert ui.selectbox(key="workflow-company") and ui.get("file_uploader")
    ui.date_input(key=key + "-material-end").set_value(date(2025, 10, 1)).run()
    start_online(ui, store, key)
    assert len(manager.submissions) == 1
    spec = manager.submissions[0]
    assert spec["company"] == COMPANY and spec["mode"] == "financial"
    assert spec["cutoff"] == "2025-10-01" and len(spec["selected_candidates"]["disclosure"]) == 1
    assert store.read(key)["selected_online_job"] == spec["request_id"]
    assert any("后台继续" in item.value for item in ui.info)
    ui.run()
    ui.button(key=key + "-online-refresh").click().run()
    assert_clean(ui)
    assert len(manager.submissions) == 1


def test_local_and_online_choices_share_one_explicit_submission(online_ui):
    owner, manager, store, tmp_path = online_ui
    source = tmp_path / "selected-local-financial.txt"
    source.write_text("示例股份有限公司2023年年度报告\n营业收入100万元。", encoding="utf-8")
    document = owner.ingest(source, DocumentMeta(company=COMPANY["short_name"], institution=COMPANY["name"],
        title="2023年年度报告", kind="disclosure", published_at=date(2024, 3, 20)))
    key = scope_key("financial", COMPANY)
    store.save(key, financial_ids=[document.id], material_start="2024-01-01")
    ui = app(owner)
    ui.button(key=key + "-search-materials").click().run()
    assert_clean(ui)
    assert selected_materials(ui, key) == [document.id]
    assert not manager.submissions
    candidates = store.read(key)["online_candidates"]
    remote = next(row for row in candidates if row["kind"] == "disclosure")
    set_materials(ui, key, [document.id, "online:" + remote["id"]])
    assert not manager.submissions
    ui.button(key=key + "-start").click().run()
    assert_clean(ui)
    spec = manager.submissions[0]
    assert spec["financial_document_ids"] == [document.id]
    assert spec["selected_candidates"]["disclosure"] == [remote]
    assert spec["selected_candidates"]["report"] == []
    assert len(owner.documents()) == 1


def test_search_failure_and_date_changes_keep_online_selection_until_user_resolves(online_ui, monkeypatch):
    owner, manager, store, _ = online_ui
    key = scope_key("financial", COMPANY)
    ui = app(owner)
    select_online(ui, store, key)
    selected = selected_materials(ui, key)
    candidates = store.read(key)["online_candidates"]

    def unavailable(*args, **kwargs):
        raise OSError("测试：搜索服务暂时离线")

    monkeypatch.setattr("viewpoint_archive.company_sources.MaterialDiscovery.search", unavailable)
    ui.button(key=key + "-search-materials").click().run()
    assert_clean(ui)
    assert selected_materials(ui, key) == selected
    assert ui.checkbox(key=key + "-financial_ids-check-" + selected[0]).value
    assert store.read(key)["online_candidates"] == candidates
    assert not manager.submissions
    ui.date_input(key=key + "-material-start").set_value(date(2026, 9, 1)).run()
    assert_clean(ui)
    assert selected_materials(ui, key) == selected
    assert ui.button(key=key + "-start").disabled
    assert any("原选择已保留" in item.value for item in ui.warning)
    assert not manager.submissions


@pytest.mark.parametrize("problem,explanation", [("summary", "无可下载全文"), ("period", "报告期待核")])
def test_unusable_candidate_remains_visible_and_never_starts_analysis(online_ui, problem, explanation):
    owner, manager, store, _ = online_ui
    candidate = asdict(replace(online_candidate(), published_at="2026-03-20"))
    if problem == "summary":
        candidate["fulltext_available"] = False
    else:
        candidate.update(title="经营资料目录", period="")
    key = scope_key("financial", COMPANY)
    identifier = "online:" + candidate["id"]
    store.save(key, online_candidates=[candidate])
    ui = app(owner)
    choice = ui.checkbox(key=key + "-financial_ids-check-" + identifier)
    assert candidate["title"] in choice.label and choice.disabled
    assert any(explanation in item.value for item in ui.caption)
    assert not selected_materials(ui, key)
    assert ui.button(key=key + "-start").disabled
    assert not manager.submissions

    # An earlier explicit selection is kept visible, but cannot bypass the new gap.
    store.save(key, financial_ids=[identifier])
    restored = app(owner)
    assert selected_materials(restored, key) == [identifier]
    assert not restored.checkbox(key=key + "-financial_ids-check-" + identifier).disabled
    assert restored.button(key=key + "-start").disabled
    assert any(explanation in item.value and "原选择已保留" in item.value for item in restored.warning)
    assert not manager.submissions and not owner.documents()
    restored.checkbox(key=key + "-financial_ids-check-" + identifier).uncheck().run()
    assert_clean(restored)
    assert not selected_materials(restored, key)
    assert restored.checkbox(key=key + "-financial_ids-check-" + identifier).disabled
    assert not manager.submissions


def test_running_progress_scoped_to_company_and_mode_and_restored_after_refresh(online_ui):
    owner, manager, store, _ = online_ui
    key = scope_key("financial", COMPANY)
    ui = app(owner)
    start_online(ui, store, key)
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
    owner, manager, store, _ = online_ui
    monkeypatch.setattr("viewpoint_archive.company_sources.CompanyDirectory.search",
        lambda self, query: CompanySearchResult([Company(**{k: v for k, v in company.items() if k != "verified"})
            for company in (COMPANY, OTHER)], []))
    ui = app(owner)
    next(item for item in ui.text_input if item.label == "搜索目标公司").set_value("示例")
    next(item for item in ui.button if item.label == "搜索公司").click().run()
    key = scope_key("financial", COMPANY)
    assert_clean(ui)
    assert ui.button(key=key + "-search-materials").disabled
    ui.selectbox(key="workflow-company").set_value(OTHER["code"]).run()
    other_key = scope_key("financial", OTHER)
    assert ui.button(key=other_key + "-search-materials").disabled
    ui.button(key="workflow-confirm-company").click().run()
    assert_clean(ui)
    assert not ui.button(key=other_key + "-search-materials").disabled
    start_online(ui, store, other_key)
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
    assert not ui.button(key=key + "-search-materials").disabled
    assert not ui.button(key=key + "-start").disabled
    next(item for item in ui.text_input if item.label == "搜索目标公司").set_value("未找到的新公司")
    next(item for item in ui.button if item.label == "搜索公司").click().run()
    assert_clean(ui)
    assert ui.button(key=key + "-search-materials").disabled
    assert ui.button(key=key + "-start").disabled
    assert next(button for button in ui.button if button.label == "加入候选资料").disabled
    assert not manager.submissions
    ui.button(key="workflow-confirm-company").click().run()
    assert_clean(ui)
    assert not ui.button(key=key + "-search-materials").disabled
    assert not ui.button(key=key + "-start").disabled


def test_cancel_failure_retry_and_source_messages_have_natural_labels(online_ui):
    owner, manager, store, _ = online_ui
    key = scope_key("financial", COMPANY)
    ui = app(owner)
    start_online(ui, store, key)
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


def test_legacy_automatic_job_cannot_retry_around_explicit_material_selection(online_ui):
    owner, manager, store, _ = online_ui
    key = scope_key("financial", COMPANY)
    identifier = manager.submit({"request_id": "legacy-auto-job", "mode": "financial", "company": COMPANY,
        "financial_count": 2, "report_count": 2})
    manager.records[identifier].update(status="failed", error="历史自动取材未完成")
    store.save(key, selected_online_job=identifier)
    ui = app(owner)
    assert ui.selectbox(key=key + "-online-job").value == identifier
    assert ui.button(key=key + "-online-retry").disabled
    assert any("旧版自动选材" in item.value and "勾选资料" in item.value for item in ui.caption)
    with pytest.raises(AppTestError, match="disabled"):
        ui.button(key=key + "-online-retry").click()
    ui.run()
    assert_clean(ui)
    assert not manager.retries and manager.records[identifier]["status"] == "failed"


def test_drop_unready_returns_to_editing_keeps_ready_choices_and_never_retries(online_ui):
    owner, manager, store, tmp_path = online_ui
    source = tmp_path / "local.txt"
    source.write_text("示例股份有限公司2023年年度报告", encoding="utf-8")
    doc = owner.ingest(source, DocumentMeta(company=COMPANY["short_name"], institution=COMPANY["name"],
        title="2023年年度报告", kind="disclosure", published_at=date(2024, 3, 20)))
    key = scope_key("comprehensive", COMPANY)
    store.save("global", mode="comprehensive")
    store.save(key, financial_ids=[doc.id], material_start="2024-01-01")
    ui = app(owner)
    select_online(ui, store, key, "comprehensive")
    financial = selected_materials(ui, key)
    set_materials(ui, key, [doc.id, *financial])
    financial_before = selected_materials(ui, key)
    ui.button(key=key + "-start").click().run()
    identifier = next(iter(manager.records))
    record = manager.records[identifier]
    record.update(status="failed", error="研报原件身份未通过", materials=[
        {"candidate": record["spec"]["selected_candidates"]["disclosure"][0], "status": "ready"},
        {"candidate": record["spec"]["selected_candidates"]["report"][0], "status": "failed", "message": "A股代码待核"}])
    original = copy.deepcopy(record)
    ui.run()
    assert any("并非仍在加载" in item.value for item in ui.warning)
    ui.button(key=key + "-online-drop-unready").click().run()
    assert_clean(ui)
    assert selected_materials(ui, key) == financial_before
    assert selected_materials(ui, key, "report_ids") == []
    assert store.read(key)["progress_kind"] == "selection"
    assert not ui.session_state[key + "-progress-polling"]
    assert manager.records[identifier] == original and not manager.retries
    assert len(manager.submissions) == 1 and not owner.runs()
    target = scope_key("financial", COMPANY)
    ui.session_state[target + "-candidates"] = []
    ui.session_state[target + "-material-start"] = date(2020, 1, 1)
    ui.session_state[target + "-material-end"] = date(2020, 12, 31)
    ui.button(key=key + "-use-financial-only").click().run()
    assert_clean(ui)
    assert ui.radio(key="workflow-mode").value == "financial"
    assert selected_materials(ui, target) == financial_before
    assert store.read(target)["material_start"] == store.read(key)["material_start"]
    assert len(manager.submissions) == 1 and not owner.runs()
    fresh = app(owner)
    assert selected_materials(fresh, target) == financial_before


def test_drop_unready_does_not_offer_cancellation_during_active_acquisition(online_ui):
    owner, manager, store, _ = online_ui
    key = scope_key("financial", COMPANY)
    ui = app(owner)
    start_online(ui, store, key)
    assert not any(button.key == key + "-online-drop-unready" for button in ui.button)
    assert len(manager.submissions) == 1


def test_progress_distinguishes_verified_publication_date_from_platform_date(online_ui):
    owner, manager, store, _ = online_ui
    key = scope_key("financial", COMPANY)
    ui = app(owner)
    start_online(ui, store, key)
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
    select_online(ui, store, key)
    ui.button(key=key + "-start").click().run()
    assert not ui.exception and ui.error
    request = store.read(key)["pending_online_request"]
    ui.button(key=key + "-start").click().run()
    assert_clean(ui)
    assert [row["request_id"] for row in manager.submissions] == [request, request]
    assert len(manager.records) == 1


def test_acquisition_progress_uses_ready_items_and_start_focus_is_not_replayed(online_ui):
    owner, manager, store, _ = online_ui
    key = scope_key("financial", COMPANY)
    ui = app(owner)
    select_online(ui, store, key)
    candidates = store.read(key)["online_candidates"]
    identifiers = ["online:" + row["id"] for row in candidates if row["kind"] == "disclosure"]
    set_materials(ui, key, identifiers)
    ui.button(key=key + "-start").click().run()
    assert_clean(ui)
    scripts = [item.proto.body for item in ui.get("html") if item.proto.unsafe_allow_javascript]
    assert len(scripts) == 1 and "scrollIntoView" in scripts[0]
    identifier = next(iter(manager.records))
    record = manager.records[identifier]
    selected = record["spec"]["selected_candidates"]["disclosure"]
    record["materials"] = [
        {"candidate": selected[0], "status": "ready", "document_id": "verified-first"},
        {"candidate": selected[1], "status": "parsing"}]
    ui.run()
    assert_clean(ui)
    bars = [item.proto for item in ui.get("progress") if "所选材料就绪" in item.proto.text]
    assert len(bars) == 1 and bars[0].value == 50 and "1/2 项" in bars[0].text
    assert not [item for item in ui.get("html") if item.proto.unsafe_allow_javascript]
    assert len(manager.submissions) == 1


@pytest.mark.parametrize("status", ["queued", "running", "completed", "partial"])
def test_pending_revision_focuses_active_progress_once_but_history_does_not(online_ui, monkeypatch, status):
    owner, manager, store, _ = online_ui
    key = scope_key("financial", COMPANY)
    ui = app(owner)
    snapshot = {"id": "review-revision", "status": status, "company": COMPANY, "mode": "financial",
        "stage": "本次复核正在读取财报", "created_at": "2026-10-21T10:00:00+08:00",
        "analysis_spec": {"mode": "financial", "financial_document_ids": [], "report_document_ids": []},
        "source_ids": [], "parent": "original-task", "result_version": 2}
    monkeypatch.setattr("viewpoint_archive.workflow_page._progress_snapshot", lambda *args: snapshot)
    result_views = []
    monkeypatch.setattr("viewpoint_archive.workflow_page._result_panel",
        lambda *args: result_views.append(args[4]))
    ui.session_state["workflow-next-run"] = snapshot["id"]
    ui.run()
    assert_clean(ui)
    active = status in {"queued", "running"}
    assert ui.radio(key=key + "-panel").value == ("新建分析" if active else "结果与复核")
    draft = store.read(key)
    assert draft["selected_run"] == snapshot["id"]
    scripts = [item.proto.body for item in ui.get("html") if item.proto.unsafe_allow_javascript]
    assert len(scripts) == int(active)
    if active:
        assert draft["progress_run"] == snapshot["id"]
        assert "scrollIntoView" in scripts[0]
        anchors = [item.proto.body for item in ui.get("html")
                   if 'id="wb-current-analysis-progress"' in item.proto.body]
        assert len(anchors) == 1 and "scroll-margin-top:64px" in anchors[0]
        assert any(item.value == "3 · 本次分析进度" for item in ui.subheader)
        assert not result_views
    else:
        assert result_views == [key]
    ui.run()
    assert_clean(ui)
    assert not [item for item in ui.get("html") if item.proto.unsafe_allow_javascript]
    assert not manager.submissions
    assert store.read(key)["selected_run"] == snapshot["id"]


def test_legacy_acquisition_with_unknown_denominator_has_stage_without_zero_bar(online_ui):
    owner, manager, store, _ = online_ui
    key = scope_key("financial", COMPANY)
    ui = app(owner)
    start_online(ui, store, key)
    identifier = next(iter(manager.records))
    manager.records[identifier]["spec"].pop("selected_candidates")
    manager.records[identifier].update(status="running", stage="解析入库")
    ui.run()
    assert_clean(ui)
    assert any("解析入库" in item.value for item in ui.info)
    assert any("暂无可靠的材料完成百分比" in item.value for item in ui.caption)
    assert not ui.get("progress")


def test_completed_intake_tracks_analysis_then_opens_result_without_repeating_downloads(online_ui):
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
    start_online(ui, store, key)
    identifier = next(iter(manager.records))
    manager.records[identifier].update(status="completed", stage="已转入分析", analysis_run_id=run)
    manager.records[identifier]["gaps"] = [f"原文物理页{index}图片尚未识别" for index in range(1, 5)]
    ui.run()
    assert_clean(ui)
    assert ui.radio(key=key + "-panel").value == "新建分析"
    assert store.read(key)["selected_run"] == run
    assert store.read(key)["auto_open_online_job"] is None
    assert len(manager.submissions) == 1
    nodes = list(ui.main)
    progress_index = next(index for index, node in enumerate(nodes) if node.type == "progress")
    warning_index = next(index for index, node in enumerate(nodes)
                         if node.type == "warning" and "原文物理页1" in node.value)
    assert progress_index < warning_index
    assert len([node for node in nodes if node.type == "warning" and "图片尚未识别" in node.value]) == 4
    ui.button(key=key + "-online-result").click().run()
    assert_clean(ui)
    assert ui.radio(key=key + "-panel").value == "结果与复核"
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
    start_online(ui, store, key)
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
