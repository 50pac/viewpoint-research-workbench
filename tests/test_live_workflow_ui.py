"""Task progress uses isolated saved records and never calls a model or network."""
from copy import deepcopy

import pytest
from streamlit.testing.v1 import AppTest

from test_online_analysis_ui import SOURCE, selected_materials, set_materials
from viewpoint_archive.workflow_state import DraftStore, scope_key

pytest_plugins = ["test_workflow_page"]


@pytest.fixture
def live_ui(archive, monkeypatch):
    document = next(doc for doc in archive.document_summaries()
                    if doc.meta.company == "Company" and doc.meta.kind == "disclosure")
    company = {"name": "Company", "code": "", "exchange": ""}
    store = DraftStore(archive)
    key = scope_key("financial", company)
    store.save("global", company=company, mode="financial")
    store.save(key, financial_ids=[document.id], material_start="2024-01-01", material_end="2026-01-01")
    records, submitted, reads, polls, cancelled = {}, [], [], [], []

    def submit(spec):
        identifier = "live-task-" + str(len(submitted) + 1)
        submitted.append(deepcopy(spec))
        records[identifier] = {"id": identifier, "company": deepcopy(company), "mode": spec["mode"],
            "status": "queued", "stage": "等待后台开始处理", "created_at": "2026-10-21T08:00:00+08:00",
            "analysis_spec": deepcopy(spec), "stages": {}, "errors": [], "findings": [],
            "source_ids": [document.id], "financial_result": {"reports": [], "conclusions": []}}
        return identifier

    def read(identifier):
        reads.append(identifier)
        assert records[identifier]["status"] in {"completed", "partial", "cancelled", "failed"}, \
            "A running task must not load its full report"
        return deepcopy(records[identifier])

    def progress(identifier):
        from viewpoint_archive.workflow_progress import compact_progress_snapshot
        polls.append(identifier)
        return compact_progress_snapshot(records[identifier])

    def cancel(identifier):
        cancelled.append(identifier)
        records[identifier].update(status="cancelled", stage="已取消，保留已完成部分", elapsed_seconds=2.0)

    monkeypatch.setattr(archive, "submit_analysis", submit)
    monkeypatch.setattr(archive, "read", read)
    monkeypatch.setattr(archive, "analysis_progress", progress)
    monkeypatch.setattr(archive, "cancel", cancel)
    monkeypatch.setattr(archive, "analysis_runs", lambda *, company=None, mode=None: [deepcopy(row)
        for row in reversed(list(records.values())) if (not mode or row["mode"] == mode)
        and (not company or (company.get("name") if isinstance(company, dict) else company) == "Company")])
    monkeypatch.setattr("viewpoint_archive.results_catalog.load_trial_catalog", lambda root: [])
    return archive, store, company, key, document, records, submitted, reads, polls, cancelled


def _app(owner):
    ui = AppTest.from_string(SOURCE, default_timeout=30)
    ui.session_state["owner"] = owner
    ui.run()
    assert not ui.exception and not ui.error
    return ui


def _start(case):
    owner, _, _, key, *_ = case
    ui = _app(owner)
    ui.button(key=key + "-start").click().run()
    assert not ui.exception and not ui.error
    return ui


def test_submit_stays_at_step_three_and_polling_does_not_load_report(live_ui):
    owner, store, _, key, document, records, submitted, reads, polls, _ = live_ui
    ui = _start(live_ui)
    identifier = next(iter(records))
    assert store.read(key)["progress_run"] == identifier
    assert ui.radio(key=key + "-panel").value == "新建分析"
    assert ui.button(key=key + "-progress-result").disabled
    assert any(item.value == "3 · 本次分析进度" for item in ui.subheader)
    assert ui.get("progress") and polls and not reads
    records[identifier].update(status="running", stage="正在读取财报与核对原格")
    ui.run()
    assert any("正在读取财报与核对原格" in item.value for item in ui.markdown)
    set_materials(ui, key, [])
    assert not selected_materials(ui, key)
    assert records[identifier]["analysis_spec"]["financial_document_ids"] == [document.id]
    assert store.read(key)["progress_run"] == identifier
    assert len(submitted) == 1 and not reads
    fresh = _app(owner)
    assert fresh.get("progress") and not fresh.button(key=key + "-progress-cancel").disabled
    assert store.read(key)["progress_run"] == identifier and len(submitted) == 1


@pytest.mark.parametrize("status", ["completed", "partial", "cancelled", "failed"])
def test_terminal_task_stays_visible_and_step_four_opens_its_result(live_ui, status):
    _, store, _, key, _, records, submitted, reads, _, _ = live_ui
    ui = _start(live_ui)
    identifier = next(iter(records))
    records[identifier].update(status=status, stage="本次处理已结束", elapsed_seconds=5.0)
    ui.run()
    assert not ui.exception and not ui.error
    assert ui.radio(key=key + "-panel").value == "新建分析"
    assert not ui.button(key=key + "-progress-result").disabled
    assert not ui.session_state[key + "-progress-polling"]
    assert not reads
    ui.button(key=key + "-progress-result").click().run()
    assert not ui.exception and not ui.error
    assert ui.radio(key=key + "-panel").value == "结果与复核"
    assert store.read(key)["selected_run"] == identifier and reads
    assert len(submitted) == 1


def test_progress_survives_company_mode_switch_and_cancel_is_explicit(live_ui):
    owner, store, _, key, _, records, submitted, reads, _, cancelled = live_ui
    ui = _start(live_ui)
    identifier = next(iter(records))
    ui.radio(key="workflow-mode").set_value("research").run()
    assert not any(identifier[:10] in item.value for item in ui.caption)
    ui.selectbox(key="workflow-company").set_value("Other").run()
    ui.radio(key="workflow-mode").set_value("financial").run()
    assert not any(identifier[:10] in item.value for item in ui.caption)
    ui.selectbox(key="workflow-company").set_value("Company").run()
    assert any(identifier[:10] in item.value for item in ui.caption)
    assert store.read(key)["progress_run"] == identifier and not cancelled
    ui.button(key=key + "-progress-cancel").click().run()
    assert cancelled == [identifier] and records[identifier]["status"] == "cancelled"
    assert not ui.button(key=key + "-progress-result").disabled
    fresh = _app(owner)
    assert not fresh.button(key=key + "-progress-result").disabled
    assert len(submitted) == 1 and not reads


def test_global_query_and_history_do_not_render_report_while_running(live_ui):
    _, _, _, key, _, records, submitted, reads, _, _ = live_ui
    ui = _start(live_ui)
    ui.radio(key=key + "-panel").set_value("结果与复核").run()
    assert ui.get("progress") and not reads
    assert not any(item.label == "生成下载文件" for item in ui.button)
    ui.button(key="workflow-go-查询结果").click().run()
    assert ui.get("progress") and not reads
    assert not any(item.label == "生成下载文件" for item in ui.button)
    assert len(records) == len(submitted) == 1


def test_stale_scope_identifier_does_not_show_another_company_progress(live_ui):
    owner, store, _, key, _, records, _, reads, _, _ = live_ui
    _start(live_ui)
    records[next(iter(records))]["company"] = {"name": "Other"}
    ui = _app(owner)
    assert any("任务公司或分析模式" in item.value for item in ui.warning)
    assert not ui.get("progress") and not reads
    assert not ui.session_state[key + "-progress-polling"]


def test_legacy_selected_run_draft_recovers_without_resubmitting(live_ui):
    owner, store, _, key, _, records, submitted, reads, _, _ = live_ui
    _start(live_ui)
    identifier = next(iter(records))
    store.save(key, progress_kind=None, progress_run=None, selected_run=identifier)
    ui = _app(owner)
    assert ui.get("progress") and not reads
    assert len(submitted) == 1
