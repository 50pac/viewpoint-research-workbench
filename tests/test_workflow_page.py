from datetime import date
from pathlib import Path

import pytest
from streamlit.testing.v1 import AppTest
from test_online_analysis_ui import selected_materials, set_materials

from viewpoint_archive.archive import RunArchive
from viewpoint_archive.domain import DocumentMeta
from viewpoint_archive.workflow_state import scope_key


@pytest.fixture
def archive(tmp_path, monkeypatch):
    from test_archive import SyntheticProvider
    owner = RunArchive(tmp_path / "store", SyntheticProvider())
    for company in ("Company", "Other"):
        for kind in ("disclosure", "report"):
            path = tmp_path / f"{company}-{kind}.txt"
            path.write_text(f"{company} 2025年度资料\n收入增长，未据单份报告推定观点变化。", encoding="utf-8")
            owner.ingest(path, DocumentMeta(company=company, institution="Broker", title=path.name,
                         kind=kind, published_at=date(2025, 1, 1)))
    monkeypatch.setattr("viewpoint_archive.local_service.get_local_archive", lambda *a: owner)
    yield owner
    owner.close()


def _enter_app(app_path):
    at = AppTest.from_file(str(app_path), default_timeout=30)
    at.session_state["workflow-entered"] = True
    return at.run()


def test_landing_has_model_effort_history_and_search(archive, monkeypatch):
    from viewpoint_archive.company_sources import Company, CompanySearchResult

    def search(directory, query):
        return CompanySearchResult(
            [Company("600123", "搜索示例股份有限公司", "搜索示例", "SSE")], []
        )

    monkeypatch.setattr("viewpoint_archive.company_sources.CompanyDirectory.search", search)
    app = Path(__file__).resolve().parents[1] / "app.py"
    at = AppTest.from_file(str(app), default_timeout=30).run()
    assert not at.exception and not at.error
    # Model and history are available before a company has been chosen.
    assert [item.label for item in at.text_input] == ["搜索目标公司"]
    assert [item.label for item in at.button] == ["历史记录", "搜索公司"]
    assert len(at.radio) == 0
    assert [item.label for item in at.selectbox] == ["分析模型", "思考程度"]
    assert not at.get("file_uploader")
    # Searching a unique company enters the full workbench directly.
    at.text_input[0].set_value("600123")
    next(b for b in at.button if b.label == "搜索公司").click().run()
    assert not at.exception and not at.error
    assert at.session_state["workflow-entered"] is True
    assert at.radio(key="workflow-mode").options == ["财报分析", "研报分析", "综合分析"]
    assert at.selectbox(key="workflow-company").value == "600123"


def test_three_entries_and_drafts_survive_mode_company_switch_and_fresh_session(archive):
    app = Path(__file__).resolve().parents[1] / "app.py"
    at = _enter_app(app)
    assert not at.exception and not at.error
    assert at.radio(key="workflow-mode").options == ["财报分析", "研报分析", "综合分析"]
    company = at.selectbox(key="workflow-company").value
    key = scope_key("financial", company)
    financial = [d.id for d in archive.documents() if d.meta.company == company and d.meta.kind == "disclosure"]
    set_materials(at, key, financial)
    assert not at.exception and not at.error
    at.radio(key="workflow-mode").set_value("research").run()
    assert not at.exception and not at.error
    assert all(x.label not in {"核验并生成分析", "完整读取并检查", "核对并试算"} for x in at.button)
    at.selectbox(key="workflow-company").set_value("Company" if company == "Other" else "Other").run()
    at.radio(key="workflow-mode").set_value("financial").run()
    at.selectbox(key="workflow-company").set_value(company).run()
    assert selected_materials(at, key) == financial
    fresh = _enter_app(app)
    assert not fresh.exception and not fresh.error
    assert selected_materials(fresh, key) == financial


def test_single_result_labels_and_exports_do_not_pretend_comparison(archive):
    from test_archive import finish
    document = next(d for d in archive.documents() if d.meta.kind == "report")
    company = {"name": document.meta.company, "code": "", "exchange": ""}
    run_id = archive.submit_analysis({"mode": "research", "company": company, "request_id": "ui-single",
        "cutoff": "2026-01-01", "report_document_ids": [document.id], "financial_document_ids": []})
    finish(archive, run_id)
    from viewpoint_archive.workflow_state import DraftStore
    store = DraftStore(archive)
    store.save("global", company=company, mode="research")
    store.save(scope_key("research", company), panel="结果与复核", selected_run=run_id)
    at = _enter_app(Path(__file__).resolve().parents[1] / "app.py")
    assert not at.exception
    assert any(item.value == "本次分析要点" for item in at.subheader)
    at.checkbox(key=run_id + "-full-workpaper").check().run()
    assert not at.exception
    assert at.radio(key=run_id + "-single-category").options == ["已核实事实", "可能判断／待核"]
    next(button for button in at.button if button.label == "生成下载文件").click().run()
    assert not at.exception
    assert at.get("download_button")


def test_company_search_and_upload_remain_without_offline_setup(archive, monkeypatch):
    from viewpoint_archive.company_sources import Company, CompanySearchResult

    queries = []

    def search(directory, query):
        queries.append(query)
        return CompanySearchResult(
            [Company("600123", "搜索示例股份有限公司", "搜索示例", "SSE")], [])

    monkeypatch.setattr("viewpoint_archive.company_sources.CompanyDirectory.search", search)
    at = _enter_app(Path(__file__).resolve().parents[1] / "app.py")
    assert not any("离线准备" in item.label for item in at.expander)
    assert not any(str(item.key or "").startswith("offline-company") for item in at.text_input)
    assert at.get("file_uploader")
    next(item for item in at.text_input if item.label == "搜索目标公司").set_value("600123")
    next(button for button in at.button if button.label == "搜索公司").click().run()
    assert not at.exception and not at.error
    assert queries == ["600123"]
    assert at.selectbox(key="workflow-company").value == "600123"
    assert at.get("file_uploader")
    assert not any("离线准备" in item.label for item in at.expander)


def test_native_financial_partial_result_still_displays_evidence_and_exports(archive):
    from test_archive import finish

    from viewpoint_archive.workflow_state import DraftStore
    document = next(d for d in archive.documents() if d.meta.kind == "disclosure")
    company = {"name": document.meta.company, "code": "", "exchange": ""}
    run_id = archive.submit_analysis({"mode": "financial", "company": company, "request_id": "native-financial",
        "cutoff": "2026-01-01", "report_document_ids": [], "financial_document_ids": [document.id]})
    assert finish(archive, run_id)["status"] == "partial"
    store = DraftStore(archive)
    store.save("global", company=company, mode="financial")
    store.save(scope_key("financial", company), panel="结果与复核", selected_run=run_id)
    at = _enter_app(Path(__file__).resolve().parents[1] / "app.py")
    assert not at.exception
    assert not any("档案服务暂时无法打开" in item.value or "导出前的来源核验未通过" in item.value for item in at.error)
    next(button for button in at.button if button.label == "生成下载文件").click().run()
    assert not at.exception
    assert at.get("download_button")
