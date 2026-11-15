from __future__ import annotations

import contextlib
import copy
import sqlite3
from datetime import date
from types import SimpleNamespace

import pytest
from test_chart_grounding import value

from viewpoint_archive.chart_financial_sources import prepare_chart_financial_sources
from viewpoint_archive.chart_grounding import ground_chart_review
from viewpoint_archive.provider import ModelFailure


def source(identifier, day, *, kind="disclosure", digest=None):
    return SimpleNamespace(id=identifier, sha256=digest or identifier * 64,
        meta=SimpleNamespace(company="公司", kind=kind, published_at=date.fromisoformat(day), title=identifier))


def test_research_references_are_prepared_without_creating_financial_main_result(monkeypatch, tmp_path):
    import viewpoint_archive.analysis_workflow as workflow
    import viewpoint_archive.chart_financial_sources as preparation
    calls = []
    monkeypatch.setattr(workflow, "_financial_document", lambda archive, doc, spec, checkpoint:
        calls.append(doc.id) or {"filing_id": "600000-2025H1", "analysis": {"comparisons": []},
            "dimensions": {"values": []}, "issues": []})
    monkeypatch.setattr(preparation, "_extended", lambda *args: {"values": []})
    archive = SimpleNamespace(root=tmp_path, _save=lambda snapshot: None)
    docs = {"past": source("past", "2025-08-29"), "future": source("future", "2026-08-29"),
        "old": source("old", "2025-11-03", kind="report"),
        "new": source("new", "2026-04-04", kind="report")}
    snapshot = {"limitations": [], "stages": {}}
    spec = {"report_document_ids": ["old", "new"], "supporting_document_ids": ["past", "future"],
        "financial_document_ids": [], "cutoff": "2026-10-20"}
    prepare_chart_financial_sources(archive, snapshot, spec, docs, lambda: None)
    assert calls == ["past"]
    assert "financial_result" not in snapshot
    assert snapshot["financial_analysis"]["reports"][0]["available_before"] == ["old", "new"]
    # The prepared filing also reports its unbound extended statement, so the order is not fixed.
    assert any("《future》晚于" in gap for gap in snapshot["limitations"])
    assert not any("《past》晚于" in gap for gap in snapshot["limitations"])
    assert snapshot["financial_analysis"]["proof"]["sha256"]


def test_main_result_is_not_rewritten_and_reference_cutoffs_are_separate(monkeypatch, tmp_path):
    import viewpoint_archive.analysis_workflow as workflow
    import viewpoint_archive.chart_financial_sources as preparation
    monkeypatch.setattr(workflow, "_financial_document", lambda *args:
        {"filing_id": "600000-2025H1", "analysis": {"comparisons": []}, "dimensions": {}, "issues": []})
    monkeypatch.setattr(preparation, "_extended", lambda *args: {})
    docs = {"main": source("main", "2026-03-27"), "past": source("past", "2025-08-29"),
        "old": source("old", "2025-11-03", kind="report"),
        "new": source("new", "2026-04-04", kind="report")}
    main = {"document_id": "main", "filing_id": "600000-2026H1", "analysis": {}, "dimensions": {}, "issues": []}
    snapshot = {"financial_result": {"reports": [main], "conclusions": [{"id": "main-only"}]},
        "financial_analysis": {"reports": [{"filing_document_id": "main", "filing_id": "600000-2026H1",
            "pdf_sha256": docs["main"].sha256, "analysis": {}, "extended": {}, "attachments": [],
            "available_before": ["new"], "cutoff": "2026-10-20"}], "quarterly_facts": []},
        "limitations": [], "stages": {}}
    original = copy.deepcopy(snapshot["financial_result"])
    prepare_chart_financial_sources(SimpleNamespace(root=tmp_path, _save=lambda snapshot: None), snapshot,
        {"report_document_ids": ["old", "new"], "financial_document_ids": ["main"],
         "supporting_document_ids": ["past"], "cutoff": "2026-10-20"}, docs, lambda: None)
    assert snapshot["financial_result"] == original
    assert [r["available_before"] for r in snapshot["financial_analysis"]["reports"]] == [["new"], ["old", "new"]]


def test_duplicate_bytes_are_not_prepared_twice(monkeypatch, tmp_path):
    import viewpoint_archive.analysis_workflow as workflow
    import viewpoint_archive.chart_financial_sources as preparation
    calls = []
    monkeypatch.setattr(workflow, "_financial_document", lambda archive, doc, *args:
        calls.append(doc.id) or {"filing_id": "600000-2025H1", "analysis": {}, "dimensions": {}, "issues": []})
    monkeypatch.setattr(preparation, "_extended", lambda *args: {})
    docs = {"a": source("a", "2025-08-29", digest="a" * 64),
        "b": source("b", "2025-08-29", digest="a" * 64),
        "r": source("r", "2026-04-04", kind="report")}
    snapshot = {"limitations": [], "stages": {}}
    prepare_chart_financial_sources(SimpleNamespace(root=tmp_path, _save=lambda snapshot: None), snapshot,
        {"report_document_ids": ["r"], "financial_document_ids": [], "supporting_document_ids": ["a", "b"],
         "cutoff": "2026-10-20"}, docs, lambda: None)
    assert calls == ["a"]


def test_newer_interim_reference_does_not_hide_annual_chart_proof():
    annual = {"filing_document_id": "annual", "filing_id": "600690-2025FY", "pdf_sha256": "a" * 64,
        "cutoff": "2026-10-20", "available_before": ["r"],
        "analysis": {"comparisons": [{"metric": "revenue", "result": {"status": "calculated"},
            "prior": value("revenue", 10000000000, 2024), "current": value("revenue", 12000000000, 2025)}]}}
    newer = {"filing_document_id": "interim", "filing_id": "600690-2026H1", "pdf_sha256": "c" * 64,
        "cutoff": "2026-10-20", "available_before": ["r"], "analysis": {"comparisons": []}}
    docs = {"annual": source("annual", "2026-03-27", digest="a" * 64),
        "interim": source("interim", "2026-08-28", digest="c" * 64),
        "r": source("r", "2026-09-01", kind="report")}
    bundle = {"reports": [annual, newer], "reference_scope": {"schema_version": "selected-chart-sources-v1"}}
    incoming = {"observations": [{"chart_id": "c1", "source": {"document_id": "r"}, "title": "公司营业收入及增速",
        "metric": "营业收入", "period": "2024—2025", "series": [{"metric": "revenue", "unit": "亿元",
            "period_basis": "annual", "points": [{"period": "2025FY", "value": "120", "read_method": "data_label"}]}]}]}
    actual = ground_chart_review(incoming, bundle, docs)
    assert len(actual["chart_conclusions"]) == 1
    assert actual["chart_conclusions"][0]["document_id"] == "annual"
    assert actual["chart_conclusions"][0]["chart_consistency"]["status"] == "matched"
    docs["annual"].meta.published_at = date(2026, 9, 2)
    rejected = ground_chart_review(incoming, bundle, docs)
    assert not rejected["chart_conclusions"]


def test_extension_capture_keeps_bound_continuation_page(monkeypatch, tmp_path):
    import viewpoint_archive._financial_pdf as capture
    import viewpoint_archive.financial_extended as extended
    import viewpoint_archive.materials as materials
    from viewpoint_archive.chart_financial_sources import _extended
    calls = []
    monkeypatch.setattr(materials, "source_path", lambda *args: tmp_path / "original.pdf")
    monkeypatch.setattr(capture, "capture_pdf", lambda path, **kwargs: calls.append(kwargs) or "capture")
    monkeypatch.setattr(extended, "derive_extended", lambda *args:
        SimpleNamespace(model_dump=lambda **kwargs: {"values": []}))
    row = {"filing_id": "600000-2025FY", "dimensions": {"values": [{"evidence": [
        {"physical_page": 10, "role": "scope", "exact_text": "合并利润表"},
        {"physical_page": 10, "role": "header", "exact_text": "2025年度"},
        {"physical_page": 11, "role": "value", "exact_text": "100"}]}]}}
    _extended(SimpleNamespace(), row, SimpleNamespace(sha256="a" * 64), lambda: None)
    assert calls == [{"expected_sha256": "a" * 64, "pages": (10, 11)}]


def test_cancellation_preserves_completed_reference_proof(monkeypatch, tmp_path):
    import viewpoint_archive.analysis_workflow as workflow
    import viewpoint_archive.chart_financial_sources as preparation
    def prepare(archive, document, *args):
        if document.id == "b":
            raise ModelFailure("cancelled", "用户取消")
        return {"filing_id": "600000-2025H1", "analysis": {}, "dimensions": {}, "issues": []}
    monkeypatch.setattr(workflow, "_financial_document", prepare)
    monkeypatch.setattr(preparation, "_extended", lambda *args: {})
    docs = {"a": source("a", "2025-08-29", digest="a" * 64),
        "b": source("b", "2025-08-29", digest="b" * 64),
        "r": source("r", "2026-04-04", kind="report")}
    snapshot = {"limitations": [], "stages": {}}
    with pytest.raises(ModelFailure, match="用户取消"):
        prepare_chart_financial_sources(SimpleNamespace(root=tmp_path, _save=lambda snapshot: None), snapshot,
            {"report_document_ids": ["r"], "financial_document_ids": [], "supporting_document_ids": ["a", "b"],
             "cutoff": "2026-10-20"}, docs, lambda: None)
    bundle = snapshot["financial_analysis"]
    assert bundle["reports"][0]["filing_document_id"] == "a"
    assert bundle["proof"]["sha256"] and bundle["reference_scope"]["sources"][0]["document_id"] == "a"


def test_selected_company_full_name_and_short_name_share_references(monkeypatch, tmp_path):
    import viewpoint_archive.analysis_workflow as workflow
    import viewpoint_archive.chart_financial_sources as preparation
    calls = []
    monkeypatch.setattr(workflow, "_financial_document", lambda archive, document, *args:
        calls.append(document.id) or {"filing_id": "600000-2025H1", "analysis": {}, "dimensions": {}, "issues": []})
    monkeypatch.setattr(preparation, "_extended", lambda *args: {})
    docs = {"a": source("a", "2025-08-29", digest="a" * 64),
        "b": source("b", "2025-08-29", digest="b" * 64),
        "r": source("r", "2026-04-04", kind="report")}
    docs["a"].meta.company = "目标股份有限公司"
    docs["r"].meta.company = "目标公司"
    docs["b"].meta.company = "其他股份有限公司"
    snapshot = {"limitations": [], "stages": {}}
    prepare_chart_financial_sources(SimpleNamespace(root=tmp_path, _save=lambda snapshot: None), snapshot,
        {"report_document_ids": ["r"], "financial_document_ids": [], "supporting_document_ids": ["a", "b"],
         "company": {"name": "目标股份有限公司", "short_name": "目标公司"}, "cutoff": "2026-10-20"},
        docs, lambda: None)
    assert calls == ["a"]
    assert snapshot["financial_analysis"]["reports"][0]["available_before"] == ["r"]
    assert any("主体" in gap for gap in snapshot["limitations"])


@pytest.mark.parametrize("published,expected", [("2026-04-03", ["a"]), ("2026-04-04", []), ("2026-04-05", [])])
def test_reference_requires_strictly_prior_publication_day(monkeypatch, tmp_path, published, expected):
    import viewpoint_archive.analysis_workflow as workflow
    import viewpoint_archive.chart_financial_sources as preparation
    calls = []
    monkeypatch.setattr(workflow, "_financial_document", lambda archive, document, *args:
        calls.append(document.id) or {"filing_id": "600000-2025H1", "analysis": {}, "dimensions": {}, "issues": []})
    monkeypatch.setattr(preparation, "_extended", lambda *args: {})
    docs = {"a": source("a", published, digest="a" * 64), "r": source("r", "2026-04-04", kind="report")}
    prepare_chart_financial_sources(SimpleNamespace(root=tmp_path, _save=lambda snapshot: None),
        {"limitations": [], "stages": {}}, {"report_document_ids": ["r"], "financial_document_ids": [],
         "supporting_document_ids": ["a"], "cutoff": "2026-10-20"}, docs, lambda: None)
    assert calls == expected


def test_normalized_workflow_alias_reaches_strict_grounding_without_widening_identity():
    from viewpoint_archive.analysis_workflow import normalize_spec, task_documents
    from viewpoint_archive.domain import Document, DocumentMeta, Page

    def original(identifier, company, kind, day, digest):
        return Document(id=identifier, sha256=digest, text_sha256="d" * 64, acquired_at="2026-10-20",
            parser="fixture", pages=[Page(number=1, text="公司营业收入", status="text")],
            meta=DocumentMeta(company=company, institution="原始发布方", title="年度报告" if kind == "disclosure" else "研报",
                kind=kind, published_at=date.fromisoformat(day)))
    docs = {"annual": original("annual", "目标股份有限公司", "disclosure", "2026-03-27", "a" * 64),
        "r": original("r", "目标公司", "report", "2026-04-04", "b" * 64)}
    @contextlib.contextmanager
    def no_frozen_request():
        # normalize_spec looks up an earlier run of the same request to keep its frozen policy.
        connection = sqlite3.connect(":memory:")
        connection.execute("CREATE TABLE runs(id TEXT, request_id TEXT, spec TEXT)")
        try:
            yield connection
        finally:
            connection.close()
    selected = normalize_spec(SimpleNamespace(documents=lambda **kwargs: list(docs.values()), _db=no_frozen_request),
        {"mode": "research", "request_id": "alias-chart", "company": {
            "name": "目标股份有限公司", "short_name": "目标公司", "code": "600690"},
         "report_document_ids": ["r"], "supporting_document_ids": ["annual"], "cutoff": "2026-10-20"})
    snapshot = {"analysis_spec": selected, "company": selected["company"]}
    bundle = {"reports": [{"filing_document_id": "annual", "filing_id": "600690-2025FY",
        "pdf_sha256": "a" * 64, "cutoff": "2026-10-20", "available_before": ["r"],
        "analysis": {"comparisons": [{"metric": "revenue", "result": {"status": "calculated"},
            "prior": value("revenue", 10000000000, 2024), "current": value("revenue", 12000000000, 2025)}]}}],
        "reference_scope": {"schema_version": "selected-chart-sources-v1"}}
    review = {"observations": [{"chart_id": "chart", "source": {"document_id": "r"},
        "title": "公司营业收入及增速", "period": "2024—2025", "metric": "营业收入"}]}
    canonical = task_documents(snapshot, docs)
    assert docs["r"].meta.company == "目标公司"
    assert canonical["r"].meta.company == canonical["annual"].meta.company == "目标股份有限公司"
    assert ground_chart_review(review, bundle, canonical)["chart_conclusions"]
    # An unrelated legal entity is outside the exact selected alias set.
    other = {**docs, "annual": docs["annual"].model_copy(update={
        "meta": docs["annual"].meta.model_copy(update={"company": "其他股份有限公司"})})}
    assert not ground_chart_review(review, bundle, task_documents(snapshot, other))["chart_conclusions"]
    same_day = {**docs, "annual": docs["annual"].model_copy(update={
        "meta": docs["annual"].meta.model_copy(update={"published_at": date(2026, 4, 4)})})}
    assert not ground_chart_review(review, bundle, task_documents(snapshot, same_day))["chart_conclusions"]
