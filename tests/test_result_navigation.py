"""Exercise result discovery against small local snapshots, without model calls."""
from copy import deepcopy
from pathlib import Path

import pytest
from streamlit.testing.v1 import AppTest

APP = Path(__file__).resolve().parents[1] / "app.py"
pytest_plugins = ["test_workflow_page"]  # Reuse its isolated four-document fixture.


def _base(identifier, company, mode, document, *, parent=None):
    return {"id": identifier, "mode": mode, "company": {"name": company}, "status": "completed",
        "stage": "本次分析完成", "created_at": "2026-10-18T10:30:00+08:00", "cutoff": "2026-10-18",
        "result_version": 2 if parent else 1, "parent": parent,
        "revision_reason": "更新口径说明" if parent else "", "source_ids": [document.id],
        "findings": [], "errors": [], "limitations": [], "stages": {},
        "analysis_spec": {"financial_document_ids": [document.id] if mode == "financial" else [],
            "report_document_ids": [] if mode == "financial" else [document.id], "supporting_document_ids": []},
        "elapsed_seconds": 3.2, "model_new_attempts": 0, "model_cache_hits": 0}


def _financial(snapshot):
    snapshot["financial_result"] = {"reports": [], "issues": [], "conclusions": [{
        "id": "financial-point", "title": "收入变化", "category": "confirmed_change",
        "conclusion": "同期间收入增加。", "business_meaning": "保留相应原格依据。"}]}
    return snapshot


def _single(snapshot, count=16):
    rows = [{"id": f"point-{number}", "category": "possible_judgment", "old": None,
        "new": {"topic": f"研究观点 {number}", "statement": f"原文判断 {number}，依据仍待补充。"},
        "evidence": [{"status": "insufficient", "explanation": "缺少独立证据。"}]} for number in range(count)]
    snapshot.update(research_submode="single", findings=rows, single_report_result={"findings": rows,
        "groups": {"verified_fact": [], "possible_judgment": [row["id"] for row in rows]}})
    return snapshot


@pytest.fixture
def results(archive, monkeypatch):
    documents = {(d.meta.company, d.meta.kind): d for d in archive.documents()}
    a = _financial(_base("a-financial", "Company", "financial", documents["Company", "disclosure"]))
    revision = _financial(_base("a-revision", "Company", "financial", documents["Company", "disclosure"], parent=a["id"]))
    b = _single(_base("b-research", "Other", "research", documents["Other", "report"]))
    combined = _financial(_base("a-comprehensive", "Company", "comprehensive", documents["Company", "disclosure"]))
    combined.update(status="partial", cross_validation={"rows": [], "counts": {"consistent": 0, "conflict": 0, "insufficient": 0}})
    stored = {row["id"]: row for row in (revision, combined, b, a)}

    def analysis_runs(*, company=None, mode=None):
        name = company.get("name") if isinstance(company, dict) else company
        return [deepcopy(row) for row in stored.values()
                if (not name or row["company"]["name"] == name) and (not mode or row["mode"] == mode)]

    def unexpected_write(*args, **kwargs):
        raise AssertionError("Result navigation must not start analysis or mutate results")

    monkeypatch.setattr(archive, "analysis_runs", analysis_runs)
    monkeypatch.setattr(archive, "read", lambda identifier: deepcopy(stored[identifier]))
    monkeypatch.setattr(archive, "export_snapshot", lambda identifier: deepcopy(stored[identifier]))
    for method in ("submit_analysis", "fork", "revise_analysis", "record_analysis_review", "cancel"):
        monkeypatch.setattr(archive, method, unexpected_write)

    trial_snapshot = _single(_base("trial-single", "Company", "research", documents["Company", "report"]))

    class Trial:
        read_only = True

        def read(self, identifier):
            assert identifier == trial_snapshot["id"]
            return deepcopy(trial_snapshot)

        def documents(self):
            return [documents["Company", "report"]]

        def source_path(self, document):
            return archive.source_path(document)

        def export_snapshot(self, identifier):
            return self.read(identifier)

    trial = Trial()
    monkeypatch.setattr("viewpoint_archive.results_catalog.load_trial_catalog", lambda root: [
        (trial, dict(trial_snapshot, result_source="trial", scenario="研报单篇试运行"))])
    return {"archive": archive, "stored": stored, "trial": trial_snapshot}


def _enter_app():
    at = AppTest.from_file(str(APP), default_timeout=30)
    at.session_state["workflow-entered"] = True
    return at.run()


def _open_query():
    at = _enter_app()
    at.button(key="workflow-go-查询结果").click().run()
    assert not at.exception and not at.error
    return at


def test_global_query_finds_all_companies_modes_and_versions_and_clears_filters(results):
    at = _open_query()
    assert len(at.selectbox(key="result-query-selected").options) == 5
    at.selectbox(key="result-query-company").set_value("Other").run()
    assert at.selectbox(key="result-query-selected").value == "production:b-research"
    assert len(at.selectbox(key="result-query-selected").options) == 1
    at.selectbox(key="result-query-mode").set_value("财报分析").run()
    assert any("当前筛选没有匹配结果" in item.value for item in at.info)
    at.button(key="result-query-reset").click().run()
    assert len(at.selectbox(key="result-query-selected").options) == 5
    at.selectbox(key="result-query-mode").set_value("综合分析").run()
    assert at.selectbox(key="result-query-selected").value == "production:a-comprehensive"
    at.button(key="result-query-reset").click().run()
    at.text_input(key="result-query-text").set_value("更新口径说明").run()
    assert at.selectbox(key="result-query-selected").value == "production:a-revision"
    assert not at.exception and not at.error


def test_selected_history_and_global_view_restore_in_new_session(results):
    at = _open_query()
    at.selectbox(key="result-query-selected").set_value("production:a-financial").run()
    at.button(key="workflow-go-报告下载与打印").click().run()
    fresh = _enter_app()
    assert not fresh.exception and not fresh.error
    assert fresh.session_state["workflow-view"] == "报告下载与打印"
    assert fresh.selectbox(key="result-query-selected").value == "production:a-financial"
    assert any(item.label == "生成下载文件" for item in fresh.button)
    assert any(item.label == "打开打印预览" for item in fresh.button)
    fresh.selectbox(key="result-query-selected").set_value("production:a-revision").run()
    assert any("父任务：a-financial" in item.value for item in fresh.caption)
    assert len(results["stored"]) == 4


def test_trial_results_are_readonly_but_evidence_process_and_download_are_available(results):
    at = _open_query()
    at.selectbox(key="result-query-source").set_value("试运行记录").run()
    assert at.selectbox(key="result-query-selected").value == "trial:trial-single"
    assert any("独立只读记录" in item.value for item in at.info)
    assert not any(any(word in button.label for word in ("修订", "纠正", "开始分析", "取消本次")) for button in at.button)
    at.radio(key="trial-single-result-view").set_value("证据原文").run()
    assert any("Company 2025年度资料" in item.value for item in at.text)
    assert any(item.label == "下载本次原件" for item in at.get("download_button"))
    at.radio(key="trial-single-result-view").set_value("分析流程").run()
    assert any("本次分析流程" in item.value for item in at.markdown)
    assert not any(any(word in button.label for word in ("修订", "纠正", "开始分析", "取消本次")) for button in at.button)
    formats = next(item for item in at.selectbox if item.label == "选择报告格式")
    assert formats.options == ["PDF 报告", "Word 可编辑报告", "Excel 分析台账", "CSV 结论清单", "HTML 网页报告", "JSON 完整证据包"]
    next(item for item in at.selectbox if item.label == "选择报告格式").set_value("JSON 完整证据包").run()
    next(item for item in at.button if item.label == "生成下载文件").click().run()
    assert any(item.label == "下载 JSON 完整证据包" for item in at.get("download_button"))
    next(item for item in at.button if item.label == "打开打印预览").click().run()
    assert at.get("iframe")
    assert not at.exception and not at.error


def test_single_report_with_zero_verified_facts_opens_nonempty_category(results):
    at = _open_query()
    at.selectbox(key="result-query-selected").set_value("production:b-research").run()
    at.checkbox(key="b-research-full-workpaper").check().run()
    assert at.radio(key="b-research-single-category").value == "可能判断／待核"
    assert len([item for item in at.expander if item.label.startswith("研究观点 ")]) == 16
    assert any("已核实事实 0 条" in item.value and "可能判断／待核 16 条" in item.value for item in at.caption)
    assert not any("本次没有该分类下的观点" in item.value for item in at.info)


def test_detail_view_restore_after_refresh_and_result_switch(results):
    at = _open_query()
    at.selectbox(key="result-query-selected").set_value("production:b-research").run()
    at.radio(key="b-research-result-view").set_value("分析流程").run()
    at.selectbox(key="result-query-selected").set_value("production:a-financial").run()
    at.selectbox(key="result-query-selected").set_value("production:b-research").run()
    assert at.radio(key="b-research-result-view").value == "分析流程"
    fresh = _enter_app()
    assert not fresh.exception and not fresh.error
    assert fresh.selectbox(key="result-query-selected").value == "production:b-research"
    assert fresh.radio(key="b-research-result-view").value == "分析流程"
