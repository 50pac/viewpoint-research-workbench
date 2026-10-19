import hashlib
import importlib.util
import json
from pathlib import Path

import pytest

from viewpoint_archive.domain import Document, DocumentMeta, Page, text_digest
from viewpoint_archive.filing_catalog import PERIOD_LABELS, filing_observations


def document(texts=None, **changes):
    pages = [Page(number=i, text=t, status="text" if t else "needs_ocr")
             for i, t in enumerate(texts or ["海尔智家 600690 2025年年度报告", "合并利润表 营业收入 单位：元"], 1)]
    fields = {"id": "test", "sha256": hashlib.sha256(b"pdf").hexdigest(),
              "text_sha256": text_digest(pages), "pages": pages, "parser": "fixture",
              "acquired_at": "2026-10-15T10:00:00+00:00", "meta": DocumentMeta(
                  company="海尔智家", institution="海尔智家股份有限公司", title="2025年年度报告",
                  kind="disclosure", published_at=None)}
    return Document(**{**fields, **changes})


def inspect(source):
    return filing_observations(source, code="600690", company="海尔智家", period="2025FY")


def test_filing_locations_do_not_become_extracted_or_verified_financial_values():
    result = inspect(document())
    assert result["identity_status"] == "markers_observed"
    assert result["section_candidates"]["利润表"] == [{"physical_page": 2, "matched_terms": ["合并利润表"]}]
    assert result["financial_values"] == "not_extracted_or_reviewed"
    assert result["human_confirmation"] == "pending"
    assert result["content_quality"] == "not_assessed"
    assert result["section_candidates"]["现金流量表"] == []


@pytest.mark.parametrize("text,marker", [
    ("美的集团 600690 2025年年度报告", "company"),
    ("海尔智家 600691 2025年年度报告", "security_code"),
    ("海尔智家 600690 2024年年度报告", "report_period_and_type"),
    ("海尔智家 600690 2025年年度报告摘要", "not_summary"),
])
def test_wrong_identity_period_or_summary_is_retained_for_review(text, marker):
    result = inspect(document([text]))
    assert result["identity_status"] == "needs_review"
    assert result["front_markers"][marker] is False


def test_damaged_frozen_text_is_rejected():
    with pytest.raises(ValueError, match="散列"):
        inspect(document(text_sha256="0" * 64))


def test_missing_or_reordered_pages_are_rejected():
    with pytest.raises(ValueError, match="物理页"):
        inspect(document(pages=[], text_sha256=text_digest([])))
    pages = [Page(number=2, text="海尔智家 2025年年度报告", status="text")]
    with pytest.raises(ValueError, match="物理页"):
        inspect(document(pages=pages, text_sha256=text_digest(pages)))


def test_blank_page_does_not_disappear_from_readability_record():
    result = inspect(document(["海尔智家 600690 2025年年度报告", ""]))
    assert result["empty_text_pages"] == [2]
    assert result["page_count"] == 2


def test_joint_group_and_company_statement_title_is_a_location_candidate_without_merging_accounts():
    result = inspect(document(["海尔智家 600690 2025年年度报告", "合并及公司现金流量表 单位：千元"]))
    assert result["section_candidates"]["现金流量表"] == [
        {"physical_page": 2, "matched_terms": ["合并及公司现金流量表"]}]
    assert result["financial_values"] == "not_extracted_or_reviewed"


@pytest.mark.parametrize("defect", ["missing_period", "duplicate_period", "unsafe_id", "wrong_company"])
def test_financial_auditor_rejects_bad_slot_identity_before_opening_any_pdf(tmp_path, defect):
    spec = importlib.util.spec_from_file_location(
        "filing_auditor_for_tests", Path(__file__).resolve().parents[1] / "scripts/audit_financial_filings.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    items = [{"id": f"{code}-{period}", "symbol": code, "period": period,
              "company": company, "report_label": label}
             for code, company in (("600690", "海尔智家"), ("000333", "美的集团"))
             for period, label in PERIOD_LABELS.items()]
    if defect == "missing_period":
        items.pop()
    elif defect == "duplicate_period":
        items[-1] = items[0].copy()
    elif defect == "unsafe_id":
        items[0]["id"] = "../../outside"
    else:
        items[0]["company"] = "美的集团"
    (tmp_path / "manifest.json").write_text(json.dumps({"items": items}), encoding="utf-8")
    (tmp_path / "download-status.json").write_text('{"items": {}}', encoding="utf-8")
    with pytest.raises(ValueError, match="清单"):
        module.audit(tmp_path)
    assert not (tmp_path / "objects").exists()
