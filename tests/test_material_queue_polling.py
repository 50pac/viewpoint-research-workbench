"""Upload progress polls locally and publishes completed originals to the picker."""
from copy import deepcopy
from dataclasses import replace
from datetime import date
from functools import wraps
import inspect
from types import SimpleNamespace

import pytest
from streamlit.testing.v1 import AppTest
from streamlit.testing.v1.local_script_runner import LocalScriptRunner

from test_online_analysis_ui import SOURCE, selected_materials, set_materials
from viewpoint_archive import workflow_page
from viewpoint_archive.domain import DocumentMeta
from viewpoint_archive.workflow_state import DraftStore, scope_key

pytest_plugins = ["test_workflow_page"]


class RerunRequested(Exception):
    pass


def test_polling_ticks_only_rerun_app_at_queue_boundaries(monkeypatch):
    state = {"scope-financial_ids": ["user-selection"]}
    reruns = []

    def rerun():
        reruns.append(True)
        raise RerunRequested

    monkeypatch.setattr(workflow_page, "st", SimpleNamespace(session_state=state, rerun=rerun))
    workflow_page._sync_material_polling([], "scope")
    first = {"id": "first", "status": "saving"}
    second = {"id": "second", "status": "queued"}
    with pytest.raises(RerunRequested):
        workflow_page._sync_material_polling([first, second], "scope")
    assert state["scope-material-polling"]
    for status in ("saved", "queued", "running", "parsing"):
        first["status"] = status
        workflow_page._sync_material_polling([first, second], "scope")
    first.update(status="completed", document_id="parsed-original")
    with pytest.raises(RerunRequested):
        workflow_page._sync_material_polling([first, second], "scope")
    assert state["scope-material-polling"], "A second pending file must keep the timer"
    workflow_page._sync_material_polling([first, second], "scope")
    second["status"] = "failed"
    with pytest.raises(RerunRequested):
        workflow_page._sync_material_polling([first, second], "scope")
    assert not state["scope-material-polling"]
    workflow_page._sync_material_polling([first, second], "scope")
    assert len(reruns) == 3 and state["scope-financial_ids"] == ["user-selection"]


@pytest.mark.parametrize("status", ["completed", "failed", "cancelled", "interrupted"])
def test_terminal_transition_and_retry_each_change_timer_once(monkeypatch, status):
    state = {}
    reruns = []
    monkeypatch.setattr(workflow_page, "st", SimpleNamespace(
        session_state=state, rerun=lambda: reruns.append(True)))
    workflow_page._sync_material_polling([{"id": "a", "status": "parsing"}], "one")
    workflow_page._sync_material_polling([{"id": "a", "status": status}], "one")
    workflow_page._sync_material_polling([{"id": "a", "status": status}], "one")
    assert len(reruns) == 2 and not state["one-material-polling"]
    workflow_page._sync_material_polling([{"id": "a", "status": "queued"}], "one")
    workflow_page._sync_material_polling([{"id": "a", "status": "parsing"}], "one")
    assert len(reruns) == 3 and state["one-material-polling"]
    workflow_page._sync_material_polling([], "two")
    assert not state["two-material-polling"] and state["one-material-pending"] == ["a"]
    workflow_page._sync_material_polling([], "one")
    workflow_page._sync_material_polling([], "one")
    assert len(reruns) == 4 and not state["one-material-polling"]


class UploadQueue:
    def __init__(self):
        self.records = []
        self.submissions = []
        self.cancelled = []
        self.retried = []

    def jobs(self):
        return deepcopy(self.records)

    def enqueue_batch(self, entries):
        self.submissions.append([{"name": item["name"], "metadata": workflow_page._dict(item["metadata"])}
                                 for item in entries])
        jobs = [{"id": "upload-" + str(len(self.records) + index), "name": item["name"],
                 "metadata": workflow_page._dict(item["metadata"]), "status": "queued"}
                for index, item in enumerate(entries)]
        self.records.extend(jobs)
        return deepcopy(jobs)

    def cancel(self, identifier):
        self.cancelled.append(identifier)
        next(row for row in self.records if row["id"] == identifier)["status"] = "cancelled"

    def retry(self, identifier):
        self.retried.append(identifier)
        next(row for row in self.records if row["id"] == identifier)["status"] = "queued"


def _timer_tick(ui, monkeypatch):
    """Deliver the same fragment rerun data as the browser's auto-rerun timer.

    AppTest.run() normally reruns the whole app, which cannot detect this bug.
    Keep its real runner/state handling and change only the initial request.
    """
    # A real session keeps uploaded-file storage across timer ticks. AppTest
    # creates a fresh manager per run, so keep records from the last full tree.
    from streamlit.runtime.uploaded_file_manager import UploadedFileRec
    if ui.file_uploader:
        ui._material_timer_widgets = ui._tree.get_widget_states()
        ui._material_timer_files = [UploadedFileRec(file_id, name, mime_type, content)
            for widget in ui.file_uploader
            for file_id, name, content, mime_type in widget._get_files_to_register()]
    files = getattr(ui, "_material_timer_files", [])
    fragments = ui._fragment_storage._fragments
    identifiers = [identifier for identifier, fragment in fragments.items()
        if getattr(inspect.getclosurevars(fragment).nonlocals.get("non_optional_func"), "__name__", "") == "_queue"]
    assert len(identifiers) == 1
    original = LocalScriptRunner.request_rerun
    first = True

    def request(runner, data):
        nonlocal first
        if first:
            first = False
            # LocalScriptRunner boots with an empty full-app request. Consume
            # it before enqueueing the browser timer, or coalescing would turn
            # this probe back into an ordinary full-app AppTest.run().
            runner._requests.on_scriptrunner_ready()
            for file in files:
                runner.register_file(file)
            data = replace(data, widget_states=ui._material_timer_widgets,
                           fragment_id_queue=identifiers, is_auto_rerun=True)
        return original(runner, data)

    with monkeypatch.context() as context:
        context.setattr(LocalScriptRunner, "request_rerun", request)
        ui.run()
    assert not ui.exception, [item.message for item in ui.exception]


@pytest.fixture
def upload_ui(archive, monkeypatch):
    company = {"name": "Company", "code": "", "exchange": ""}
    key = scope_key("financial", company)
    store = DraftStore(archive)
    store.save("global", company=company, mode="financial")
    store.save(key, material_start="2024-01-01", material_end="2026-12-31")
    queue = UploadQueue()
    checklist_reads, fragment_intervals = [], []
    selection = workflow_page._select_documents
    fragment = workflow_page.st.fragment

    @wraps(selection)
    def select(*args, **kwargs):
        checklist_reads.append(True)
        return selection(*args, **kwargs)

    def observed_fragment(*args, **kwargs):
        decorate = fragment(*args, **kwargs)

        def wrapped(function):
            if function.__name__ == "_queue":
                fragment_intervals.append(kwargs.get("run_every"))
            return decorate(function)
        return wrapped

    monkeypatch.setattr(workflow_page, "_library", lambda archive: queue)
    monkeypatch.setattr(workflow_page, "_select_documents", select)
    monkeypatch.setattr(workflow_page.st, "fragment", observed_fragment)
    ui = AppTest.from_string(SOURCE, default_timeout=30)
    ui.session_state["owner"] = archive
    ui.run()
    assert not ui.exception and not ui.error
    return ui, archive, store, company, key, queue, checklist_reads, fragment_intervals


def test_real_timer_completion_refreshes_local_picker_without_reset_or_double_enqueue(upload_ui, monkeypatch, tmp_path):
    ui, archive, store, company, key, queue, reads, intervals = upload_ui
    old = next(doc.id for doc in archive.documents() if doc.meta.company == "Company" and doc.meta.kind == "disclosure")
    set_materials(ui, key, [old])
    upload_key = scope_key("uploads", company)
    ui.file_uploader(key=upload_key + "-upload").set_value(("新年报.txt", "2025年年度资料：收入100元。".encode(), "text/plain")).run()
    ui.text_input(key=upload_key + "-basis-0-新年报.txt").set_value("用户核对封面日期")
    next(button for button in ui.button if button.label == "保存原件并排队解析").click().run()
    assert not ui.exception and not ui.error
    assert len(queue.submissions) == 1 and intervals[-1] == "3s"
    assert queue.submissions[0][0]["metadata"]["date_note"] == "用户核对封面日期"
    count = len(reads)
    queue.records[0]["status"] = "parsing"
    _timer_tick(ui, monkeypatch)
    assert len(reads) == count, "A progress tick must not rerender the material picker"
    assert ui.session_state[key + "-financial_ids"] == [old]
    path = tmp_path / "new-upload.txt"
    path.write_text("新年度资料：收入100元。", encoding="utf-8")
    doc = archive.ingest(path, DocumentMeta.model_validate(queue.records[0]["metadata"]))
    queue.records[0].update(status="completed", document_id=doc.id)
    _timer_tick(ui, monkeypatch)
    assert not ui.error and len(reads) == count + 1
    assert ui.checkbox(key=key + "-financial_ids-check-" + doc.id)
    assert selected_materials(ui, key) == [old] and store.read(key)["financial_ids"] == [old]
    assert not ui.checkbox(key=key + "-financial_ids-check-" + doc.id).value
    assert ui.text_input(key=upload_key + "-basis-0-新年报.txt").value == "用户核对封面日期"
    assert len(queue.submissions) == 1 and intervals[-1] is None
    ui.run()
    assert not ui.exception and len(queue.submissions) == 1


def test_one_file_finishing_refreshes_picker_while_another_file_keeps_polling(upload_ui, monkeypatch, tmp_path):
    ui, archive, _, company, key, queue, reads, intervals = upload_ui
    queue.records = [{"id": identifier, "name": identifier + ".txt", "status": "parsing",
        "metadata": {"company": "Company"}} for identifier in ("first", "second")]
    ui.run()
    count = len(reads)
    path = tmp_path / "first-ready.txt"
    path.write_text("第一份资料已读。", encoding="utf-8")
    document = archive.ingest(path, DocumentMeta(company="Company", institution="Company", title="新入库年报",
        kind="disclosure", published_at=date(2025, 12, 1)))
    queue.records[0].update(status="completed", document_id=document.id)
    _timer_tick(ui, monkeypatch)
    assert len(reads) == count + 1
    assert ui.checkbox(key=key + "-financial_ids-check-" + document.id)
    assert ui.session_state[key + "-material-polling"] and intervals[-1] == "3s"
    count = len(reads)
    _timer_tick(ui, monkeypatch)
    assert len(reads) == count
    queue.records[1]["status"] = "failed"
    _timer_tick(ui, monkeypatch)
    assert len(reads) == count + 1 and intervals[-1] is None
    ui.button(key=key + "-queue-retry").click().run()
    assert queue.retried == ["second"] and intervals[-1] == "3s"
    ui.button(key=key + "-queue-cancel").click().run()
    assert queue.cancelled == ["second"] and intervals[-1] is None
    assert not ui.exception and not ui.error


def test_queue_polling_and_status_stay_with_current_company(upload_ui):
    ui, _, _, _, key, queue, _, intervals = upload_ui
    queue.records = [{"id": "pending", "name": "待解析.txt", "status": "parsing", "metadata": {"company": "Company"}}]
    ui.run()
    assert intervals[-1] == "3s"
    ui.selectbox(key="workflow-company").set_value("Other").run()
    other_key = scope_key("financial", "Other")
    assert intervals[-1] is None
    assert not ui.session_state[other_key + "-material-polling"]
    assert not ui.dataframe
    ui.selectbox(key="workflow-company").set_value("Company").run()
    assert ui.session_state[key + "-material-polling"] and intervals[-1] == "3s"
    queue.records[0]["status"] = "completed"
    ui.run()
    assert not ui.session_state[key + "-material-polling"] and intervals[-1] is None
    assert not queue.cancelled and not queue.retried
