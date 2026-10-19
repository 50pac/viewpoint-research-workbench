"""Regression cases for revision source validation and atomic forecast periods."""

from __future__ import annotations

import hashlib
import time
from datetime import date

import pytest

from viewpoint_archive.archive import RunArchive
from viewpoint_archive.domain import (
    ChangeProposal,
    Document,
    DocumentMeta,
    Page,
    Revision,
    text_digest,
)
from viewpoint_archive.pairing import check_alignment


def document(document_id: str, value: str) -> Document:
    text = f"2026年归母净利润预计{value}亿元。"
    pages = [Page(number=1, text=text, status="text")]
    return Document(
        id=document_id, sha256=hashlib.sha256(text.encode()).hexdigest(), text_sha256=text_digest(pages),
        meta=DocumentMeta(company="甲公司", institution="券商", title=document_id, kind="report",
                          published_at=date(2025, 1 if document_id == "old" else 2, 1)),
        pages=pages, acquired_at="2026-10-13T00:00:00+00:00", parser="memory-review-fixture",
    )


def viewpoint(doc: Document, value: str, *, company: str = "甲公司", period: str = "2026") -> dict:
    return {
        "id": "v1", "topic": "归母净利润", "statement": "盈利预测", "stance": "positive",
        "rationale": "经营理由", "quote": {"document_id": doc.id, "page": 1, "text": doc.pages[0].text},
        "quantity": {"company": company, "metric": "归母净利润", "period": period, "period_type": "全年",
                     "scope": "合并", "basis": "归母", "nature": "forecast", "unit": "亿元", "value": value},
        "claim": {"kind": "forecast", "subject": "公司整体", "metric": "归母净利润", "period": period,
                  "raw_metric": "归母净利润", "measure": "amount"},
    }


def revise_in_memory(monkeypatch, *, company: str, old_value: str, new_value: str) -> tuple[dict, dict]:
    old, new = document("old", "10"), document("new", "12")
    revision = Revision.model_validate({
        "old": viewpoint(old, old_value, company=company),
        "new": viewpoint(new, new_value, company=company),
        "kind": "changed", "explanation": "模型候选调整", "questions": [],
    })
    # Use the real acceptance path without constructing a service, database, or model process.
    archive = object.__new__(RunArchive)
    monkeypatch.setattr(archive, "_call", lambda *args, **kwargs: revision)
    finding = {"id": "f1", "previous_version": {}, "correction": "请复核数值来源",
               "old": None, "new": None}
    snapshot = {
        "findings": [finding], "coverage": {old.id: {"complete": True}, new.id: {"complete": True}},
        "pairing_rejections": [], "errors": [],
    }
    archive._revise(finding, old, new, {old.id: old, new.id: new}, snapshot, time.monotonic() + 5)
    return finding, snapshot


@pytest.mark.parametrize("company,old_value,new_value", [
    ("乙公司", "10", "12"),
    ("甲公司", "999", "888"),
], ids=["wrong-company-with-present-values", "right-company-with-absent-values"])
def test_revision_disables_quantity_with_wrong_company_or_absent_source_values(
    monkeypatch, company, old_value, new_value,
):
    finding, snapshot = revise_in_memory(
        monkeypatch, company=company, old_value=old_value, new_value=new_value,
    )
    assert finding["old"]["quantity"] is None
    assert finding["new"]["quantity"] is None
    assert snapshot["errors"], "Rejected revision quantities must leave an explicit diagnostic."
    assert finding["number"]["status"] == "not_available"
    assert len(finding["quotes"]) == 2  # The valid original quotations are still available for review.


def test_revision_keeps_correctly_located_quantities_as_candidates(monkeypatch):
    finding, snapshot = revise_in_memory(monkeypatch, company="甲公司", old_value="10", new_value="12")
    assert finding["old"]["quantity"]["value"] == "10"
    assert finding["new"]["quantity"]["value"] == "12"
    assert snapshot["errors"] == []
    assert finding["number"]["status"] == "needs_source_review"
    assert "difference" not in finding["number"] and "percent" not in finding["number"]


@pytest.mark.parametrize("period", ["2026-2027", "2026/2027", "2026至2027年"])
def test_compound_forecast_period_cannot_be_accepted_as_one_atomic_revision(period):
    old = viewpoint(document("old", "10"), "10", period=period)
    new = viewpoint(document("new", "12"), "12", period=period)
    old["quantity"] = new["quantity"] = None
    proposal = ChangeProposal(old_id="v1", new_id="v1", kind="changed",
                              explanation="多年度组合预测调整", questions=[])
    result = check_alignment([proposal], [old], [new], {})
    assert result.pairs
    assert all(pair.kind not in {"changed", "maintained"} for pair in result.pairs)
    assert any(pair.kind == "uncertain" for pair in result.pairs)
    assert result.rejections, "An invalid atomic forecast period must retain a review diagnostic."


def test_single_forecast_year_still_accepts_the_pair():
    old = viewpoint(document("old", "10"), "10")
    new = viewpoint(document("new", "12"), "12")
    proposal = ChangeProposal(old_id="v1", new_id="v1", kind="changed",
                              explanation="同目标年预测调整", questions=[])
    result = check_alignment([proposal], [old], [new], {})
    assert [pair.kind for pair in result.pairs] == ["changed"]
    assert result.rejections == []
