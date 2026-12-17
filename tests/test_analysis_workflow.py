import time
from datetime import date

import pytest
from test_archive import SyntheticProvider, finish, inputs, pdf

from viewpoint_archive.archive import RunArchive
from viewpoint_archive.domain import DocumentMeta


def spec(mode, ids, request_id, *, single=True):
    return {"mode": mode, "company": {"name": "Company", "code": "600001", "exchange": "SSE"},
        "cutoff": "2025-06-10", "request_id": request_id,
        "financial_document_ids": [ids[2]] if mode != "research" else [],
        "report_document_ids": [ids[1]] if mode != "financial" and single else ids[:2] if mode != "financial" else [],
        "supporting_document_ids": [ids[3]] if mode != "financial" else []}


def test_cross_validation_does_not_promote_partial_numeric_support_to_whole_claim():
    from types import SimpleNamespace

    from viewpoint_archive.analysis_workflow import cross_validation
    snapshot = {"findings": [{"id": "one", "new": {"statement": "收入增加且持续改善", "quote": {"document_id": "r"},
        "claim": {"kind": "fact"}}, "evidence": [{"side": "new", "status": "supports", "explanation": "金额已核对",
        "fact_reuse": {"fact_ids": ["amount"], "unproven_components": ["持续改善尚无依据"]}}]}]}
    result = cross_validation(snapshot, {"r": SimpleNamespace(meta=SimpleNamespace(published_at=date(2026, 1, 1)))})
    assert result["rows"][0]["status"] == "insufficient"
    assert result["rows"][0]["component_status"] == "consistent"


@pytest.mark.parametrize("difference, expected", [("0.00", "unchanged"), ("0E-8", "unchanged"),
    ("-0.00", "unchanged"), ("0.01", "confirmed_change"), ("-1", "confirmed_change"),
    (None, "possible_change"), ("NaN", "possible_change"), ("Infinity", "possible_change")])
def test_selected_comparison_zero_is_numeric_not_string(difference, expected):
    from viewpoint_archive.analysis_workflow import comparison_category
    assert comparison_category({"status": "calculated", "difference_cny": difference}) == expected


def test_six_runs_isolated_idempotent_revisions_and_restart(tmp_path):
    archive = RunArchive(tmp_path / "store", SyntheticProvider())
    try:
        ids = inputs(archive, tmp_path)
        snapshots = {}
        for mode in ("financial", "research", "comprehensive"):
            for index in range(2):
                selected = spec(mode, ids, f"{mode}-{index}", single=index == 0)
                identifier = archive.submit_analysis(selected)
                assert archive.submit_analysis(selected) == identifier
                result = finish(archive, identifier)
                assert result["status"] in {"completed", "partial"}, result["errors"]
                assert result["mode"] == mode
                assert "investment_research" not in result
                assert archive.export_snapshot(identifier)["export_provenance"]
                snapshots[identifier] = result
        assert len(snapshots) == len(archive.runs()) == 6
        for mode in ("financial", "research", "comprehensive"):
            assert len(archive.analysis_runs(company="Company", mode=mode)) == 2
        assert not archive.analysis_runs(company="Other")
        original = next(key for key, row in snapshots.items() if row["mode"] == "comprehensive")
        child = archive.revise_analysis(original, "核对原句及依据", "review-1")
        revised = finish(archive, child)
        assert revised["parent"] == original and revised["result_version"] == 2
        assert revised["mode"] == "comprehensive"
        assert {key: archive.read(key) for key in snapshots} == snapshots
    finally:
        archive.close()
    reopened = RunArchive(tmp_path / "store", SyntheticProvider())
    try:
        assert {key: reopened.replay(key) for key in snapshots} == snapshots
        assert len(reopened.analysis_runs(mode="comprehensive")) == 3
    finally:
        reopened.close()


def test_single_report_has_no_fabricated_change_or_alignment(tmp_path):
    provider = SyntheticProvider()
    archive = RunArchive(tmp_path / "store", provider)
    try:
        ids = inputs(archive, tmp_path)
        run = archive.submit_analysis(spec("research", ids, "single"))
        result = finish(archive, run)
        assert result["status"] == "completed", result["errors"]
        assert all(f["old"] is None and f["kind"] == "single" for f in result["findings"])
        assert result["single_report_result"]["groups"]["possible_judgment"]
        assert not result["single_report_result"]["groups"]["verified_fact"]
        assert "forecast_comparisons" not in result
        assert result["critical_topic_review"]["review_mode"] == "single"
        assert all(not item["comparisons"] for item in result["critical_topic_review"]["topics"])
        assert all(task != "align" for task, payload in provider.calls)
    finally:
        archive.close()


@pytest.mark.parametrize("mode", ["financial", "comprehensive"])
def test_two_filing_analysis_rejects_different_registrations_of_same_original(tmp_path, mode):
    from viewpoint_archive.materials import source_path

    archive = RunArchive(tmp_path / "store", SyntheticProvider())
    try:
        ids = inputs(archive, tmp_path)
        original = archive.documents(ids=[ids[2]])[0]
        duplicate = archive.ingest(source_path(archive, original),
            original.meta.model_copy(update={"title": original.meta.title + "（重新登记）"}))
        assert original.id != duplicate.id and original.sha256 == duplicate.sha256
        selected = spec(mode, ids, "duplicate-filings")
        selected["financial_document_ids"] = [original.id, duplicate.id]
        with pytest.raises(ValueError, match="重复文件.*财报"):
            archive.submit_analysis(selected)
        assert not archive.runs()
        assert not archive.provider.calls
    finally:
        archive.close()


def test_selected_evidence_only_and_per_report_cutoff(tmp_path):
    provider = SyntheticProvider()
    archive = RunArchive(tmp_path / "store", provider)
    try:
        ids = inputs(archive, tmp_path)
        selected = spec("comprehensive", ids, "integrated", single=False)
        selected["financial_document_ids"] = [ids[4]]  # future filing is independently readable
        selected["supporting_document_ids"] = [ids[2]]
        result = finish(archive, archive.submit_analysis(selected))
        assert set(result["source_ids"]) == {ids[0], ids[1], ids[2], ids[4]}
        pools = [payload["evidence_pool"] for task, payload in provider.calls if task == "assess"]
        assert pools
        assert {hit["quote"]["document_id"] for pool in pools for hit in pool.values()} == {ids[2]}
        assert result["cross_validation"]["counts"]["consistent"]
        assert archive.replay(result["id"]) == result
    finally:
        archive.close()


def test_pair_fork_and_reanalyze_keep_mode_and_parent(tmp_path):
    provider = SyntheticProvider()
    archive = RunArchive(tmp_path / "store", provider)
    try:
        ids = inputs(archive, tmp_path)
        original = finish(archive, archive.submit_analysis(spec("comprehensive", ids, "pair", single=False)))
        forked = finish(archive, archive.fork(original["id"], "f1", "核对依据", "pair-fork"))
        repeated = finish(archive, archive.reanalyze(original["id"], "pair-again"))
        assert forked["mode"] == repeated["mode"] == "comprehensive"
        assert forked["parent"] == repeated["parent"] == original["id"]
        revise_calls = [payload for task, payload in provider.calls if task == "revise"]
        assert len(revise_calls) == 1 and revise_calls[0]["correction"] == "核对依据"
        assert forked["findings"][0]["explanation"] == "Revised after correction"
        assert forked["findings"][0]["kind"] == "uncertain"
        assert archive.read(original["id"]) == original
        with pytest.raises(ValueError, match="新版统一任务"):
            archive.refresh_research_layers(original["id"], "no-offline-route")
        assert len(archive.analysis_runs(mode="research")) == 0
    finally:
        archive.close()


def test_single_finding_correction_revises_only_new_side(tmp_path):
    class SingleRevisionProvider(SyntheticProvider):
        def propose(self, task, payload, *args):
            if task == "revise":
                self.calls.append((task, payload))
                return {"old": None, "new": {key: value for key, value in payload["current"]["new"].items()
                    if key != "verified_quote"}, "kind": "uncertain", "explanation": "单篇复核后的解释", "questions": []}
            return super().propose(task, payload, *args)
    provider = SingleRevisionProvider()
    archive = RunArchive(tmp_path / "store", provider)
    try:
        ids = inputs(archive, tmp_path)
        parent = finish(archive, archive.submit_analysis(spec("research", ids, "single-parent")))
        child = finish(archive, archive.fork(parent["id"], "f1", "请重新核对原句范围", "single-correction"))
        assert child["status"] == "completed", child["errors"]
        assert child["findings"][0]["kind"] == "single" and child["findings"][0]["old"] is None
        assert child["findings"][0]["explanation"] == "单篇复核后的解释"
        assert any(task == "revise" and payload["correction"] == "请重新核对原句范围" for task, payload in provider.calls)
        assert archive.replay(child["id"]) == child
        assert archive.read(parent["id"]) == parent
    finally:
        archive.close()


def test_cancel_during_single_preserves_queued_task_and_retry(tmp_path):
    provider = SyntheticProvider(slow=True)
    archive = RunArchive(tmp_path / "store", provider)
    try:
        ids = inputs(archive, tmp_path)
        identifier = archive.submit_analysis(spec("research", ids, "cancel"))
        deadline = time.monotonic() + 5
        while not provider.calls and time.monotonic() < deadline:
            time.sleep(0.01)
        archive.cancel(identifier)
        result = finish(archive, identifier)
        assert result["status"] == "cancelled"
        provider.slow = False
        retry = finish(archive, archive.revise_analysis(identifier, "重新核对取消任务", "retry"))
        assert retry["status"] == "completed"
        assert archive.read(identifier) == result
    finally:
        archive.close()


def test_company_alias_is_explicit_and_replay_consistent(tmp_path):
    archive = RunArchive(tmp_path / "store", SyntheticProvider())
    try:
        ids = inputs(archive, tmp_path)
        selected = spec("research", ids, "alias", single=False)
        selected["company"]["name"] = "Company Full Name"
        selected["company"]["short_name"] = "Company"
        result = finish(archive, archive.submit_analysis(selected))
        assert result["status"] == "completed", result["errors"]
        assert archive.replay(result["id"]) == result
        assert all(doc.meta.company == "Company" for doc in archive.documents())
        assert len(archive.analysis_runs(company=selected["company"])) == 1
        selected["request_id"] = "wrong-company"
        selected["company"]["short_name"] = "Company Other"
        with pytest.raises(ValueError, match="目标公司"):
            archive.submit_analysis(selected)
    finally:
        archive.close()


def test_invalid_date_type_and_request_collision(tmp_path):
    archive = RunArchive(tmp_path / "store", SyntheticProvider())
    try:
        ids = inputs(archive, tmp_path)
        selected = spec("research", ids, "same")
        finish(archive, archive.submit_analysis(selected))
        selected["supporting_document_ids"] = []
        with pytest.raises(ValueError, match="不同输入"):
            archive.submit_analysis(selected)
        selected["request_id"] = "cutoff"
        selected["cutoff"] = "2025-01-01"
        with pytest.raises(ValueError, match="截止日"):
            archive.submit_analysis(selected)
        selected["cutoff"] = "2025-06-10"
        selected["report_document_ids"] = [ids[2]]
        with pytest.raises(ValueError, match="类型"):
            archive.submit_analysis(selected)
    finally:
        archive.close()


def test_non_pdf_single_uses_native_locations(tmp_path):
    archive = RunArchive(tmp_path / "store", SyntheticProvider())
    try:
        path = tmp_path / "report.txt"
        path.write_text("Revenue outlook 12\nRevenue detail 2", encoding="utf-8")
        document = archive.ingest(path, DocumentMeta(company="Company", institution="Broker", title="Plain report",
            kind="report", published_at=date(2025, 5, 1)))
        selected = {"mode": "research", "company": "Company", "cutoff": "2025-06-01",
            "request_id": "txt", "report_document_ids": [document.id]}
        result = finish(archive, archive.submit_analysis(selected))
        assert result["status"] == "completed", result["errors"]
        assert document.format == "txt" and document.pages[0].location
        assert archive.export_snapshot(result["id"])["sources"][document.id]
    finally:
        archive.close()


def test_real_financial_pipeline_and_legacy_index_never_include_internal_receipts(tmp_path):
    from test_financial_workspace import _build_case
    case = _build_case(tmp_path / "financial")
    workspace = case.open()
    view = workspace.review(case.selection)
    workspace.analyze(view.token, "600690-2024FY")
    archive = RunArchive(tmp_path / "store", SyntheticProvider(), financial_config=case.root / "workspace.json")
    try:
        baseline = archive.analysis_runs(mode="financial")
        assert len(baseline) == 2 and all(row["legacy"] for row in baseline)
        for row in baseline:
            assert archive.export_snapshot(row["id"])["legacy_reference"]
        disclosure = archive.ingest(case.root / "financial" / case.pdf_object,
            DocumentMeta(company="海尔智家", institution="海尔智家股份有限公司", title="海尔智家2024年年度报告",
                kind="disclosure", published_at=date(2025, 3, 28), date_note="测试公告日期"))
        reports = [archive.ingest(pdf(tmp_path / f"broker-{index}.pdf", f"Revenue outlook {10+index}"),
            DocumentMeta(company="海尔智家", institution="Broker", title=f"Report {index}", kind="report",
                published_at=day)) for index, day in enumerate((date(2025, 4, 2), date(2025, 5, 1)))]
        saved = {}
        for mode in ("financial", "research", "comprehensive"):
            for index in range(2):
                selected = {"mode": mode, "company": {"name": "海尔智家股份有限公司", "short_name": "海尔智家", "code": "600690", "exchange": "SSE"},
                    "cutoff": "2025-05-10", "request_id": f"actual-{mode}-{index}",
                    "financial_document_ids": [disclosure.id] if mode != "research" else [],
                    "report_document_ids": [row.id for row in reports[index:]] if mode != "financial" else []}
                result = finish(archive, archive.submit_analysis(selected))
                if mode == "research":
                    assert result["status"] == "completed", result["errors"]
                else:
                    # This legacy one-page fixture contains only an income
                    # statement. Its valid comparisons survive, but it cannot
                    # claim complete balance-sheet and cash-flow analysis.
                    assert result["status"] == "partial"
                    assert "合并资产负债表" in " ".join(result["errors"])
                    assert "合并现金流量表" in " ".join(result["errors"])
                saved[result["id"]] = result
                if mode != "research":
                    financial = result["financial_result"]["reports"][0]
                    revenue = next(row for row in financial["analysis"]["comparisons"] if row["metric"] == "revenue")
                    assert revenue["result"]["status"] == "calculated"
                    assert revenue["arithmetic"]["difference_cny"] == "250.00"
                    assert financial["reading"]["pages"] == 1
        assert len(archive.analysis_runs(mode="financial")) == len(baseline) + 2
        assert len(archive.analysis_runs(mode="research")) == 2
        assert len(archive.analysis_runs(mode="comprehensive")) == 2
        assert {key: archive.replay(key) for key in saved} == saved
        from streamlit.testing.v1 import AppTest
        paired = next(row for row in saved.values() if row["mode"] == "comprehensive" and row["research_submode"] == "comparison")
        test = AppTest.from_string("import app\nimport streamlit as st\n"
            f"app.results_page(st.session_state.owner, selected_run={paired['id']!r}, scoped_rows=[st.session_state.owner.read({paired['id']!r})])",
            default_timeout=60)
        test.session_state["owner"] = archive
        test.run()
        assert not test.exception
        assert all("财务原格取证部分完成" in item.value for item in test.error)
        from viewpoint_archive.workflow_state import DraftStore, scope_key
        store = DraftStore(archive)
        store.save("global", company=paired["company"], mode="comprehensive")
        store.save(scope_key("comprehensive", paired["company"]), panel="结果与复核", selected_run=paired["id"])
        full = AppTest.from_string("import app\nimport streamlit as st\n"
            "from viewpoint_archive.workflow_page import workflow_page\n"
            "workflow_page(st.session_state.owner, {'pair_results':app.results_page,'show_quote':app.show_quote,'show_chart_observation':app.show_chart_observation})",
            default_timeout=60)
        full.session_state["owner"] = archive
        full.session_state["workflow-entered"] = True
        full.run()
        assert not full.exception
        assert all("财务原格取证部分完成" in item.value for item in full.error)
        assert any(item.value == "本次分析要点" for item in full.subheader)
        full.checkbox(key=paired["id"] + "-full-workpaper").check().run()
        assert not full.exception
        assert all("财务原格取证部分完成" in item.value for item in full.error)
        assert any(item.value == "综合结论与交叉验证" for item in full.subheader)
    finally:
        archive.close()


def test_new_company_prepared_amounts_reuse_existing_comparison_rules(tmp_path):
    from test_financial_dimensions import statement_pdf
    from test_financial_workspace import _build_case
    case = _build_case(tmp_path / "configured")
    source = tmp_path / "new.pdf"
    statement_pdf(source)
    archive = RunArchive(tmp_path / "store", SyntheticProvider(), financial_config=case.root / "workspace.json")
    try:
        document = archive.ingest(source, DocumentMeta(company="样本股份有限公司", institution="样本股份有限公司",
            title="样本股份有限公司2025年年度报告", kind="disclosure", published_at=date(2026, 3, 1)))
        result = finish(archive, archive.submit_analysis({"mode": "financial", "company": {"name": "样本股份有限公司", "code": "600001"},
            "cutoff": "2026-04-01", "financial_document_ids": [document.id], "request_id": "new-company"}))
        assert result["status"] == "completed", result["errors"]
        report = result["financial_result"]["reports"][0]["analysis"]
        comparisons = {row["metric"]: row for row in report["comparisons"]}
        assert comparisons["revenue"]["result"]["status"] == "calculated"
        assert comparisons["revenue"]["arithmetic"]["difference_cny"] == "100"
        assert comparisons["parent_profit"]["arithmetic"]["difference_cny"] == "15"
        assert comparisons["operating_cash_flow"]["arithmetic"]["difference_cny"] == "20"
        assert report["source_review"]["historical_eligibility"] == "not_verified"
        assert not result["model_new_attempts"]
    finally:
        archive.close()
