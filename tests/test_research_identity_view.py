import copy

import pytest
from test_research_source_identity import document

from viewpoint_archive.analysis_workflow import task_documents
from viewpoint_archive.research_identity_view import validate_task_source_identity_review
from viewpoint_archive.research_source_identity import build_source_identity_review


def sample(*, canonical_review=False):
    doc = document(company="招商银行")
    company = {"name": "招商银行股份有限公司", "short_name": "招商银行", "code": "600036", "exchange": "SH"}
    value = {"company": company, "source_ids": [doc.id], "analysis_spec": {
        "company": copy.deepcopy(company), "report_document_ids": [doc.id],
        "source_versions": {doc.id: {"sha256": doc.sha256, "text_sha256": doc.text_sha256, "parser": doc.parser}}}}
    canonical = task_documents(value, {doc.id: doc})
    value["research_source_identity_review"] = build_source_identity_review(canonical if canonical_review else {doc.id: doc})
    return value, doc, canonical


@pytest.mark.parametrize("canonical_review", [False, True])
def test_exact_task_alias_view_replays_old_and_new_without_changing_sources(canonical_review):
    value, doc, canonical = sample(canonical_review=canonical_review)
    before = copy.deepcopy(value)
    assert validate_task_source_identity_review(value, canonical) == value["research_source_identity_review"]
    assert validate_task_source_identity_review(value, {doc.id: doc}) == value["research_source_identity_review"]
    assert value == before and doc.meta.company == "招商银行"
    assert canonical[doc.id].sha256 == doc.sha256 and canonical[doc.id].pages == doc.pages


@pytest.mark.parametrize("mutation", ["company", "spec_company", "source_hash", "text_hash", "parser", "selected", "source_ids", "expected", "anomaly", "rules"])
def test_alias_projection_never_bypasses_original_version_and_identity_guards(mutation):
    value, doc, canonical = sample()
    review = value["research_source_identity_review"]
    if mutation == "company":
        value["company"] = {**value["company"], "name": "另一公司"}
    elif mutation == "spec_company":
        value["analysis_spec"]["company"]["short_name"] = "另一公司"
    elif mutation in {"source_hash", "text_hash", "parser"}:
        key = {"source_hash": "sha256", "text_hash": "text_sha256", "parser": "parser"}[mutation]
        value["analysis_spec"]["source_versions"][doc.id][key] = "changed"
    elif mutation == "selected":
        value["analysis_spec"]["report_document_ids"] = []
    elif mutation == "source_ids":
        value["source_ids"] = []
    elif mutation == "expected":
        review["reports"][0]["expected_company"] = "农业银行"
    elif mutation == "anomaly":
        review["reports"][0]["anomalies"] = []
    else:
        review["rules_sha256"] = "0" * 64
    with pytest.raises(ValueError):
        validate_task_source_identity_review(value, canonical)


def test_old_without_review_keeps_original_optional_policy_behavior():
    assert validate_task_source_identity_review({}, {}) is None


def test_short_cover_name_is_not_replaced_by_an_absent_legal_full_name():
    from viewpoint_archive.domain import text_digest

    doc = document(company="工商银行")
    pages = [doc.pages[0].model_copy(update={"text": "工商银行(601398) 2026年中报点评：经营分析。"}),
             doc.pages[1].model_copy(update={"text": "银行点评 P 建设银行2026年中报点评：经营分析。"})]
    doc = doc.model_copy(update={"pages": pages, "text_sha256": text_digest(pages)})
    company = {"name": "中国工商银行股份有限公司", "short_name": "工商银行", "code": "601398", "exchange": "SH"}
    value = {"company": company, "source_ids": [doc.id], "analysis_spec": {
        "company": copy.deepcopy(company), "report_document_ids": [doc.id],
        "source_versions": {doc.id: {"sha256": doc.sha256, "text_sha256": doc.text_sha256, "parser": doc.parser}}}}
    value["research_source_identity_review"] = build_source_identity_review({doc.id: doc})
    review = validate_task_source_identity_review(value, task_documents(value, {doc.id: doc}))
    assert review["reports"][0]["cover_target_confirmed"]
    assert review["reports"][0]["anomalies"][0]["printed_company"] == "建设银行"
