"""Conclusions under missing/conflicting sources and bounded model-stage failures."""
from __future__ import annotations

import json
import time

import pytest
from streamlit.testing.v1 import AppTest
from test_archive import SyntheticProvider, finish, inputs
from test_financial_values import _synthetic_pair
from test_financial_workspace import _build_case

from viewpoint_archive._financial_values import Refusal, compare_values
from viewpoint_archive.analysis_planning import extraction_pages, finding_conclusion
from viewpoint_archive.archive import RunArchive
from viewpoint_archive.domain import Document, DocumentMeta, Page
from viewpoint_archive.financial_analysis import analyze_filing, comparison_conclusion
from viewpoint_archive.financial_workspace import Pick, Selection
from viewpoint_archive.provider import CodexProvider, ModelFailure


def pair(old="100", new="120", metric="revenue"):
    return tuple(v.model_copy(update={"filing_id": "600690-2025FY", "metric": metric})
                 for v in _synthetic_pair(old, new))


@pytest.mark.parametrize("old,new,metric,term", [
    ("100", "120", "revenue", "20.00%"), ("100", "100", "revenue", "未变"),
    ("0", "10", "revenue", "未按普通增长率"), ("-20", "10", "parent_profit", "由亏损转为盈利"),
    ("-20", "-10", "parent_profit", "亏损收窄"), ("10", "-10", "parent_profit", "由盈利转为亏损"),
])
def test_each_valid_comparison_has_bounded_conclusion(old, new, metric, term):
    values = pair(old, new, metric)
    result = comparison_conclusion(values, compare_values(*values))
    assert term in result.conclusion and result.status == "calculated"
    assert result.next_checks and "经济可比性" in result.basis


def test_refused_pair_and_missing_metrics_are_not_replaced_with_zero():
    values = pair()
    refusal = Refusal(code="missing", detail="单位尚未确认")
    assert "单位尚未确认" in comparison_conclusion(values, refusal).conclusion
    report = analyze_filing(values, "600690-2025FY", "verification")
    assert len(report.comparisons) == 5
    assert report.comparisons[0].arithmetic.ratio.display_percent == "20.00"
    assert all(c.arithmetic is None and c.result.status == "needs_evidence" for c in report.comparisons[1:])
    assert all(a.status == "needs_evidence" for a in report.angles if a.name in {"营运效率", "偿债与流动性"})


def test_ambiguous_bound_rows_stop_automatic_selection_and_duplicates_are_not_summed():
    a, b = pair()
    duplicates = (a.model_copy(update={"observation_id": "duplicate-a"}),
                  b.model_copy(update={"observation_id": "duplicate-b"}))
    report = analyze_filing((a, b, *duplicates), "600690-2025FY", "verification")
    assert report.comparisons[0].arithmetic.difference_cny == 20
    conflict = pair("100", "130")
    report = analyze_filing((a, b, *conflict), "600690-2025FY", "verification")
    assert report.comparisons[0].result.status == "not_comparable"
    assert report.comparisons[0].arithmetic is None


def test_caller_cannot_attach_a_valid_result_to_different_numbers():
    values = pair()
    with pytest.raises(ValueError, match="证明不一致"):
        comparison_conclusion(pair("100", "300"), compare_values(*values))


def test_adjustment_mismatch_is_a_specific_incomparability_not_a_missing_data_claim():
    a, b = pair()
    b = b.model_copy(update={"adjustment": "restated"})
    comparison = analyze_filing((a, b), "600690-2025FY", "test").comparisons[0]
    assert comparison.result.status == "not_comparable"
    assert "调整口径" in comparison.result.conclusion
    assert comparison.arithmetic is None


def test_numeric_conflict_cannot_be_based_on_an_unbound_derived_growth_rate(tmp_path):
    from viewpoint_archive.domain import EvidenceAssessment

    archive = RunArchive(tmp_path / "archive", SyntheticProvider())
    try:
        ids = inputs(archive, tmp_path)
        docs = {d.id: d for d in archive.documents()}
        quote = {"document_id": ids[2], "page": 1, "text": docs[ids[2]].pages[0].text}
        evidence_pool = {"e1": {"quote": quote}}
        findings = [{"id": "f1", "old": {"claim": {"kind": "fact", "measure": "amount",
                     "metric": "Cash flow", "raw_metric": "Cash flow"}}, "evidence": []}]
        candidate = EvidenceAssessment(finding_id="f1", side="old", status="conflicts",
            explanation="金额一致，但公告隐含的另一项增幅不同", citations=[{"evidence_id": "e1", "text": quote["text"]}],
            follow_up=[])
        archive._accept_assessments([candidate], {("f1", "old"): {"e1"}}, evidence_pool, docs,
                                   findings, {"id": "test", "errors": []}, set())
        assert findings[0]["evidence"][0]["status"] == "insufficient"
        assert findings[0]["evidence"][0]["model_status"] == "conflicts"
    finally:
        archive.close()


def test_page_planning_includes_late_financial_and_risk_pages_and_reports_coverage():
    pages = [Page(number=n, text=("营业利润与现金流风险" * 500 if n == 10 else "背景资料" * 1000), status="text")
             for n in range(1, 13)]
    doc = Document(id="test", sha256="a", text_sha256="b", pages=pages, acquired_at="test", parser="test",
        meta=DocumentMeta(company="公司", institution="券商", title="长报告", kind="report", published_at=None))
    sent, _ = extraction_pages(doc)
    assert {1, 2, 10} <= {p["page"] for p in sent}
    assert len(sent) <= 8 and sum(len(p["text"]) for p in sent) <= 20000


class StageFailureProvider(SyntheticProvider):
    def __init__(self, failure):
        super().__init__()
        self.failure = failure
        self.deadlines = []

    def propose(self, task, payload, schema, output_dir, deadline, cancelled):
        self.deadlines.append((task, deadline - time.monotonic()))
        if task == self.failure:
            raise ModelFailure("timeout", "Synthetic step timeout")
        return super().propose(task, payload, schema, output_dir, deadline, cancelled)


@pytest.mark.parametrize("failure", ["align", "assess"])
def test_step_timeout_retains_quoted_findings_and_explicit_per_item_conclusions(tmp_path, failure):
    provider = StageFailureProvider(failure)
    archive = RunArchive(tmp_path / "archive", provider, timeout=300)
    try:
        ids = inputs(archive, tmp_path)
        run = finish(archive, archive.submit(ids[0], ids[1], "run"))
        assert run["status"] == "partial" and run["findings"]
        for finding in run["findings"]:
            assert finding["quotes"] and finding["conclusion"]["comparison"]
            assert finding["conclusion"]["historical_basis"]
            expected = {s for s in ("old", "new") if finding.get(s)}
            assert expected <= {e["side"] for e in finding["evidence"]}
        for task, seconds in provider.deadlines:
            assert 0 < seconds <= {"extract": 75, "align": 45, "assess": 50}[task]
    finally:
        archive.close()


def test_model_bound_amount_is_not_mistaken_for_a_verified_financial_result():
    finding = {"old": {"statement": "旧"}, "new": {"statement": "新"}, "kind": "changed",
               "number": {"status": "needs_source_review"}, "evidence": []}
    result = finding_conclusion(finding)
    assert "未给出修订百分比" in result["comparison"]
    assert "尚未核验完整" in result["historical_basis"]


def test_source_selection_binds_original_quote_and_rejects_unknown_fragment_and_metric():
    from viewpoint_archive.analysis_planning import SelectedExtraction, selected_extraction, source_candidates

    candidates = source_candidates([{"page": 7, "text": "2025年营收增长9.5%。另有库存风险。"}])
    claim = {"kind": "fact", "subject": "公司整体", "metric": "营业收入", "raw_metric": "营业收入",
             "period": "2025", "measure": "growth_rate"}
    valid = {"source_id": candidates[0]["id"], "claim": claim, "statement": "营收增长"}
    unknown = {**valid, "source_id": "unknown"}
    selected = SelectedExtraction(narrative=[], financial=[valid, unknown], outlook=[], risks=[])
    output = selected_extraction(selected, candidates, "original-document")
    assert len(output["financial"]) == 1
    point = output["financial"][0]
    assert point["quote"] == {"document_id": "original-document", "page": 7, "text": candidates[0]["text"]}
    assert point["quantity"] is None and point["claim"]["raw_metric"] is None
    assert point["statement"] in point["quote"]["text"]
    assert len(output["limitations"]) >= 3
    assert len(source_candidates([{"page": 1, "text": "测" * 250}])) == 1


def test_analysis_service_download_revalidates_source_and_revokes_changed_source(tmp_path):
    case = _build_case(tmp_path / "case")
    ws = case.open()
    filing = case.selection.prior.filing_id
    view = ws.review(Selection(company=case.selection.company, cutoff=case.selection.cutoff,
        prior=Pick(filing_id=filing), current=Pick(filing_id=filing)))
    report = ws.analyze(view.token, filing)
    assert report.project_model_calls == 0 and report.source_review["id"] == report.verification_receipt_id
    assert json.loads(ws.download_analysis(view.token, filing, "json"))["rules_sha256"] == report.rules_sha256
    assert "财报分析" in ws.download_analysis(view.token, filing, "html").decode()
    source = case.root / "financial" / case.pdf_object
    source.write_bytes(source.read_bytes() + b"changed")
    with pytest.raises(ValueError):
        ws.download_analysis(view.token, filing, "json")
    with pytest.raises(ValueError):
        ws.current(view.token)


def test_financial_analysis_interface_gives_results_and_revokes_on_selection_change(tmp_path):
    case = _build_case(tmp_path / "case")
    config = case.root / "workspace.json"
    test = AppTest.from_string("from pathlib import Path\n"
        "from viewpoint_archive.financial_analysis_page import analysis_page\n"
        f"analysis_page(Path({str(config)!r}))", default_timeout=60).run()
    assert not test.exception and not test.error
    test.button(key="analysis-start").click().run()
    assert not test.exception and not test.error
    assert [m.value for m in test.metric] == ["3", "2", "0"]
    assert any("25.00%" in message.value for message in test.success)
    test.date_input(key="analysis-cutoff").set_value(case.selection.cutoff.replace(year=2023)).run()
    assert not test.metric and not test.exception


def test_provider_rejects_expired_work_before_launching_and_caps_each_call(tmp_path, monkeypatch):
    provider = CodexProvider(executable="unused", call_timeout=0.15)
    with pytest.raises(ModelFailure):
        provider.propose("align", {}, {}, tmp_path / "expired", time.monotonic() - 1, lambda: False)
    assert not (tmp_path / "expired").exists()
    import subprocess
    import sys

    original = subprocess.Popen
    def slow(command, **kwargs):
        assert 'model_reasoning_effort="low"' in command
        return original([sys.executable, "-c", "import time; time.sleep(20)"], **kwargs)
    monkeypatch.setattr(subprocess, "Popen", slow)
    monkeypatch.setattr("viewpoint_archive.provider._stop_process", lambda p: (p.kill(), p.wait(timeout=3)))
    started = time.monotonic()
    with pytest.raises(ModelFailure) as error:
        provider.propose("align", {}, {}, tmp_path / "bounded", time.monotonic() + 60, lambda: False)
    assert error.value.status == "timeout" and time.monotonic() - started < 3


def test_assessment_batch_cannot_claim_an_item_from_another_batch(tmp_path):
    from viewpoint_archive.domain import EvidenceAssessment

    archive = RunArchive(tmp_path / "archive", SyntheticProvider())
    try:
        snapshot = {"id": "test", "errors": []}
        findings = [{"id": "f1", "old": {}, "evidence": []}, {"id": "f2", "old": {}, "evidence": []}]
        candidate = EvidenceAssessment(finding_id="f2", side="old", status="insufficient",
                               explanation="not this batch", citations=[], follow_up=[])
        archive._accept_assessments([candidate], {("f1", "old"): set()}, {}, {}, findings, snapshot, set())
        assert snapshot["errors"] and not findings[1]["evidence"]
    finally:
        archive.close()


def test_later_assessment_timeout_keeps_earlier_validated_batch(tmp_path):
    class BatchProvider(SyntheticProvider):
        count = 0

        def propose(self, task, payload, schema, output_dir, deadline, cancelled):
            if task == "assess":
                self.count += 1
                if self.count == 2:
                    raise ModelFailure("timeout", "later batch timeout")
            return super().propose(task, payload, schema, output_dir, deadline, cancelled)

    archive = RunArchive(tmp_path / "archive", BatchProvider())
    try:
        ids = inputs(archive, tmp_path)
        docs = {d.id: d for d in archive.documents()}
        old, new = docs[ids[0]], docs[ids[1]]
        point = SyntheticProvider().propose("extract", {"document_id": old.id,
            "pages": [{"text": old.pages[0].text}]}, {}, None, 0, None)["narrative"][0]
        findings = [{"id": f"f{i}", "old": point, "new": None, "questions": [], "evidence": []}
                    for i in range(9)]
        snapshot = {"id": "batch", "status": "running", "budget_used": 0,
                    "errors": [], "findings": findings}
        with archive._db() as db:
            db.execute("INSERT INTO runs VALUES(?,?,?,?,?,?)", ("batch", "batch", "{}", "batch", "running", 0))
        archive._assess(findings, old, new, docs, snapshot, time.monotonic() + 60)
        assert all(f["evidence"][0]["status"] == "supports" for f in findings[:8])
        assert findings[8]["evidence"][0]["status"] == "insufficient"
        saved = archive.read("batch")
        assert all(f["evidence"][0]["citations"] for f in saved["findings"][:8])
    finally:
        archive.close()


def _assessment_fixture(archive, tmp_path, count):
    ids = inputs(archive, tmp_path)
    docs = {d.id: d for d in archive.documents()}
    old, new = docs[ids[0]], docs[ids[1]]
    point = SyntheticProvider().propose("extract", {"document_id": old.id,
        "pages": [{"text": old.pages[0].text}]}, {}, None, 0, None)["narrative"][0]
    findings = [{"id": f"f{i}", "old": point, "new": None, "questions": [], "evidence": []} for i in range(count)]
    snapshot = {"id": "batch", "status": "running", "budget_used": 0, "errors": [], "findings": findings}
    with archive._db() as db:
        db.execute("INSERT INTO runs VALUES(?,?,?,?,?,?)", ("batch", "batch", "{}", "batch", "running", 0))
    return findings, old, new, docs, snapshot


def test_a_timed_out_assessment_batch_is_split_and_retried(tmp_path):
    class SlowBigBatch(SyntheticProvider):
        sizes = []

        def propose(self, task, payload, schema, output_dir, deadline, cancelled):
            if task == "assess":
                self.sizes.append(len(payload["items"]))
                if len(payload["items"]) > 4:
                    raise ModelFailure("timeout", "batch too large for one call")
            return super().propose(task, payload, schema, output_dir, deadline, cancelled)

    provider = SlowBigBatch()
    archive = RunArchive(tmp_path / "archive", provider)
    try:
        findings, old, new, docs, snapshot = _assessment_fixture(archive, tmp_path, 8)
        archive._assess(findings, old, new, docs, snapshot, time.monotonic() + 60)
        assert provider.sizes == [8, 4, 4]
        assert all(f["evidence"][0]["status"] == "supports" for f in findings)
        assert not any("未完成" in error for error in snapshot["errors"])
        assert any("拆成两批重试" in note for note in snapshot["limitations"])
    finally:
        archive.close()


def test_splitting_stops_at_single_items_and_keeps_them_insufficient(tmp_path):
    class AlwaysTimeout(SyntheticProvider):
        attempts = 0

        def propose(self, task, payload, schema, output_dir, deadline, cancelled):
            if task == "assess":
                self.attempts += 1
                raise ModelFailure("timeout", "never finishes")
            return super().propose(task, payload, schema, output_dir, deadline, cancelled)

    provider = AlwaysTimeout()
    archive = RunArchive(tmp_path / "archive", provider)
    try:
        findings, old, new, docs, snapshot = _assessment_fixture(archive, tmp_path, 8)
        archive._assess(findings, old, new, docs, snapshot, time.monotonic() + 60)
        # Splitting never exceeds the task's model-attempt budget (here 8); without a
        # budget it would stop at single items after 1 + 2 + 4 + 8 calls.
        assert provider.attempts == snapshot["budget_limit"] <= 1 + 2 + 4 + 8
        assert any("budget_exhausted" in error for error in snapshot["errors"])
        assert all(f["evidence"][0]["status"] == "insufficient" for f in findings)
    finally:
        archive.close()


def test_rule_alignment_keeps_period_metric_and_measure_boundaries():
    from viewpoint_archive.analysis_planning import exact_alignment

    def point(identifier, *, kind="fact", period="2025Q3", raw="营业收入", measure="amount"):
        return {"id": identifier, "statement": identifier, "claim": {"kind": kind, "period": period,
            "subject": "公司整体", "metric": raw, "raw_metric": raw, "measure": measure}}
    a = point("old")
    pair = exact_alignment([a], [point("new", period="2025")])
    assert len(pair) == 1 and pair[0].kind == "fact_update"
    assert not exact_alignment([point("old", kind="forecast", period="2026")],
                               [point("new", kind="forecast", period="2027")])
    assert not exact_alignment([a], [point("new", raw="营业总收入")])
    assert not exact_alignment([a], [point("new", measure="growth_rate")])
    assert not exact_alignment([a, point("duplicate")], [point("new")])


@pytest.mark.parametrize("period,text,kind,context,expected", [
    ("2026", "预计2025-2027年归母利润增长", "forecast", False, True),
    ("2028", "预计2025-2027年归母利润增长", "forecast", False, False),
    ("2026Q3", "预计2025-2027年归母利润增长", "forecast", False, False),
    ("2025Q3", "Q3收入增长10%", "fact", True, True),
    ("2025Q3", "Q3收入增长10%", "fact", False, False),
    ("20259M", "Q3收入增长10%", "fact", True, False),
])
def test_period_context_uses_original_title_and_range_without_mixing_quarter_and_cumulative(
    period, text, kind, context, expected,
):
    from viewpoint_archive.analysis_planning import _period_supported, report_period_context

    proof = report_period_context([{"page": 1, "text": "2025 年三季报点评：经营增长"}]) if context else []
    assert _period_supported(period, text, kind, proof) is expected
