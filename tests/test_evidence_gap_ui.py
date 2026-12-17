"""The 补齐建议 step only adds filings after an explicit confirmation."""
from datetime import date
from pathlib import Path

import pytest
from streamlit.testing.v1 import AppTest

from viewpoint_archive.archive import RunArchive
from viewpoint_archive.domain import DocumentMeta
from viewpoint_archive.workflow_state import DraftStore, scope_key

APP = str(Path(__file__).resolve().parents[1] / "app.py")
COMPANY = {"name": "铜陵有色", "code": "000630", "exchange": "SZSE"}


@pytest.fixture
def archive(tmp_path, monkeypatch):
    from test_archive import SyntheticProvider
    owner = RunArchive(tmp_path / "store", SyntheticProvider())
    rows = {
        "fy24": ("disclosure", "铜陵有色2024年年度报告", date(2025, 3, 28), "2024年度营业收入。"),
        "q3": ("disclosure", "铜陵有色2025年第三季度报告", date(2025, 10, 28), "2025年前三季度营业收入。"),
        "q3next": ("disclosure", "铜陵有色2026年第一季度报告", date(2026, 4, 28), "2026年第一季度。"),
        "report": ("report", "铜陵有色点评：铜价上行", date(2025, 11, 5), "公司2025年前三季度营收增长，2025Q3毛利率改善。"),
    }
    ids = {}
    for name, (kind, title, published, text) in rows.items():
        path = tmp_path / f"{name}.txt"
        path.write_text(title + "\n" + text, encoding="utf-8")
        ids[name] = owner.ingest(path, DocumentMeta(company=COMPANY["name"], institution="某证券", title=title,
                                                    kind=kind, published_at=published)).id
    monkeypatch.setattr("viewpoint_archive.local_service.get_local_archive", lambda *a: owner)
    owner.test_ids = ids
    yield owner
    owner.close()


def _open_app():
    at = AppTest.from_file(APP, default_timeout=30)
    at.session_state["workflow-entered"] = True
    return at.run()


def test_gap_step_suggests_point_in_time_filing_and_adds_only_on_confirm(archive):
    ids = archive.test_ids
    store = DraftStore(archive)
    key = scope_key("comprehensive", COMPANY)
    store.save("global", company=COMPANY, mode="comprehensive")
    store.save(key, financial_ids=[ids["fy24"]], report_ids=[ids["report"]], material_end="2026-10-21")
    at = _open_app()
    assert not at.exception, at.exception
    assert any("补齐建议" in item.value for item in at.markdown)
    gap = at.checkbox(key=f"{key}-gap-gap-2025Q3")
    assert "2025年第三季度报告" in gap.label
    # The later Q1 2026 filing was announced after the report and is never offered.
    assert not any("2026年第一季度" in box.label for box in at.checkbox if "-gap-" in box.key)
    assert any("首次公告 2025-10-28 ＜ 研报发布 2025-11-05" in item.value for item in at.caption)
    assert list(at.session_state[key + "-financial_ids"]) == [ids["fy24"]]
    at.button(key=key + "-gap-all").click().run()
    assert not at.exception, at.exception
    assert list(at.session_state[key + "-financial_ids"]) == [ids["fy24"], ids["q3"]]
    saved = DraftStore(archive).read(key)
    assert saved["financial_ids"] == [ids["fy24"], ids["q3"]]
    assert saved["evidence_gap_decisions"][0]["source"] == "补齐建议（用户确认）"
    assert any("已按你的确认补入 1 份财报" in item.value for item in at.markdown)
    assert any("可补的财报已全部补入" in item.value for item in at.success)
    at.button(key=key + "-gap-undo").click().run()
    assert not at.exception, at.exception
    assert list(at.session_state[key + "-financial_ids"]) == [ids["fy24"]]
    assert DraftStore(archive).read(key)["evidence_gap_decisions"][-1]["action"] == "undo"
    assert at.checkbox(key=f"{key}-gap-gap-2025Q3")


class _Runs:
    def __init__(self, snapshot, identifier="run-previous-1"):
        self.snapshot, self.identifier = snapshot, identifier

    def analysis_runs(self, company=None, mode=None):
        return [{"id": self.identifier, "status": "completed"}]

    def read(self, identifier):
        return self.snapshot


def test_first_pass_uses_previous_cross_validation_for_the_same_reports():
    from viewpoint_archive.evidence_gap_page import first_pass_claims
    snapshot = {"analysis_spec": {"report_document_ids": ["r1"], "financial_document_ids": ["fy"],
                                  "supporting_document_ids": ["hist"]}, "cross_validation": {"rows": [
        {"finding_id": "f1", "side": "new", "status": "insufficient", "claim_metric": "营业收入",
         "claim_period": "2025Q3", "claim_measure": "amount", "report_cutoff": "2025-11-05"}]}}
    claims, origin, verified = first_pass_claims(_Runs(snapshot), COMPANY, ["r1", "r2"], {})
    assert [c.required for c in claims] == [((2025, "Q3"),)] and "上次综合分析" in origin
    assert verified == ["fy", "hist"]
    claims, origin, verified = first_pass_claims(_Runs({**snapshot, "analysis_spec": {"report_document_ids": ["r9"]}}, "run-other"),
                                       COMPANY, ["r1"], {"r1": {"title": "2025年报点评", "published_at": "2026-04-01"}})
    assert origin.startswith("预检") and [c.period for c in claims] == ["2025FY"] and verified == []
    assert claims[0].status == "unverified"


def test_per_item_confirmation_and_untouched_selection_when_skipped(archive):
    ids = archive.test_ids
    store = DraftStore(archive)
    key = scope_key("comprehensive", COMPANY)
    store.save("global", company=COMPANY, mode="comprehensive")
    store.save(key, financial_ids=[ids["fy24"]], report_ids=[ids["report"]], material_end="2026-10-21")
    at = _open_app()
    assert at.button(key=key + "-gap-some").disabled
    at.run()
    assert list(at.session_state[key + "-financial_ids"]) == [ids["fy24"]]
    assert "evidence_gap_decisions" not in DraftStore(archive).read(key)
    at.checkbox(key=f"{key}-gap-gap-2025Q3").check().run()
    at.button(key=key + "-gap-some").click().run()
    assert not at.exception, at.exception
    assert list(at.session_state[key + "-financial_ids"]) == [ids["fy24"], ids["q3"]]


def test_result_rows_show_reason_tags():
    from streamlit.testing.v1 import AppTest as Test
    script = """
import streamlit as st
from viewpoint_archive.workflow_page import _cross_results
result = {"rows": [{"finding_id": "f1", "side": "new", "status": "insufficient", "conclusion": "营收核验"}]}
reasons = {"tags": [{"claim_id": "f1:new", "insufficient_reason": "missing_filing", "detail": "缺三季报"}]}
_cross_results(result, {}, reasons=reasons)
"""
    at = Test.from_string(script).run()
    assert not at.exception
    assert any("依据不足原因：缺材料（可补） · 缺三季报" in item.value for item in at.caption)


def test_confirmation_record_reaches_the_new_task_specification(archive):
    ids = archive.test_ids
    store = DraftStore(archive)
    key = scope_key("comprehensive", COMPANY)
    store.save("global", company=COMPANY, mode="comprehensive", company_confirmed=True)
    store.save(key, financial_ids=[ids["fy24"]], report_ids=[ids["report"]], material_end="2026-10-21")
    at = _open_app()
    at.button(key=key + "-gap-all").click().run()
    start = at.button(key=key + "-start")
    assert not start.disabled
    start.click().run()
    assert not at.exception, at.exception
    run = DraftStore(archive).read(key)["selected_run"]
    (record,) = archive.read(run)["analysis_spec"]["evidence_gap_confirmations"]
    assert record["title"] == "铜陵有色2025年第三季度报告" and record["available_at"] < record["report_published_at"]


def test_submit_keeps_confirmations_and_rejects_forged_ones(archive):
    ids = archive.test_ids
    record = {"title": "铜陵有色2025年第三季度报告", "period": "2025Q3", "first_announced_at": "2025-10-28",
              "available_at": "2025-10-28", "report_published_at": "2025-11-05", "unlock_count": 1,
              "decided_at": "t", "source": "补齐建议（用户确认）"}
    spec = {"mode": "comprehensive", "company": COMPANY, "request_id": "gap-spec", "cutoff": "2026-10-21",
            "financial_document_ids": [ids["fy24"], ids["q3"]], "report_document_ids": [ids["report"]],
            "supporting_document_ids": [], "financial_comparison_type": "range_analysis",
            "evidence_gap_confirmations": [record]}
    run = archive.submit_analysis(spec)
    assert archive.read(run)["analysis_spec"]["evidence_gap_confirmations"] == [record]
    with pytest.raises(ValueError):
        archive.submit_analysis({**spec, "request_id": "gap-forged",
                                 "evidence_gap_confirmations": [{**record, "available_at": "2025-12-01"}]})
