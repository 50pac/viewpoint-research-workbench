import copy
import hashlib
import json
from datetime import date

import pytest

from test_financial_bank_statements import SHA, cash_page
from viewpoint_archive._financial_words import _recipe
from viewpoint_archive.analysis_integrity import validate_analysis_interpretations
from viewpoint_archive.domain import Document, DocumentMeta, Page, text_digest
from viewpoint_archive.filing_intake import IntakeAnalysis, _encode
from viewpoint_archive.financial_applicability import build_financial_profile
from viewpoint_archive.financial_bank_statements import _derive_statement
from viewpoint_archive.financial_dimensions import DimensionValue, FinancialDimensions
from viewpoint_archive.financial_interpretation import build_financial_interpretation


def frozen_bank_snapshot(*, full_archive_name=False, define_alias=True, alias_page=2):
    native = {7: cash_page(7), 8: cash_page(8, continuation=True)}
    pages = [Page(number=1, status="text", text="示例银行合并资产负债表 贷款和垫款 10 客户存款 20")]
    if full_archive_name:
        pages.append(Page(number=alias_page, status="text", text="法定中文名称：示例银行股份有限公司（简称：示例银行）" if define_alias
            else "银行名称：示例银行股份有限公司，证券代码600001。"))
    pages += [Page(number=n, status="text", text=" ".join(w.text for w in page.words)) for n, page in native.items()]
    reading = Document(id=SHA[:24], sha256=SHA, text_sha256=text_digest(pages), pages=pages,
        parser="test-frozen-reading", acquired_at="test", meta=DocumentMeta(company="示例银行", institution="公司公告",
            title="2026年半年度报告", kind="disclosure", published_at=date(2026, 8, 28)))
    document = reading.model_copy(update={"id": "archived-bank-source", "meta": reading.meta.model_copy(
        update={"company": "示例银行股份有限公司"})}) if full_archive_name else reading.model_copy(update={"id": "archived-bank-source"})
    values, _ = _derive_statement(native, _recipe(), SHA, "600001-2026H1", build_financial_profile(reading), 7)
    dimensions = FinancialDimensions(filing_id="600001-2026H1", pdf_sha256=SHA, rules_sha256="b" * 64,
        values=tuple(DimensionValue.model_validate(v) for v in values)).model_dump(mode="json")
    identifier = "intake-" + "c" * 64
    preparation = IntakeAnalysis(intake_id=identifier, source_sha256=SHA, reading_packet_sha256="d" * 64,
        reading_pages=len(pages), review_pages=(), state="source_bound_partial", dimension_report=dimensions,
        coverage={}).model_dump(mode="json")
    row = {"document_id": document.id, "source_sha256": SHA, "filing_id": "600001-2026H1",
        "dimensions": dimensions, "intake_id": identifier, "preparation": preparation,
        "analysis_profile": build_financial_profile(document)}
    repin(row)
    snapshot = {"financial_result": {"reports": [row]}}
    snapshot["financial_interpretation"] = build_financial_interpretation(snapshot["financial_result"])
    return snapshot, {document.id: document}


def repin(row):
    row["preparation"]["dimension_report"] = copy.deepcopy(row["dimensions"])
    digest = hashlib.sha256(_encode(row["preparation"])).hexdigest()
    row["preparation_proof"] = {"sha256": digest,
        "path": f"outputs/filing-intake-v1/preparations/{row['intake_id']}-{digest}.json",
        "reading_packet_sha256": row["preparation"]["reading_packet_sha256"],
        "rules_sha256": row["dimensions"]["rules_sha256"]}


def mutate_all_matching_values(snapshot, operation):
    owner = snapshot["financial_result"]["reports"][0]
    for value in owner["dimensions"]["values"]:
        operation(value)
    for conclusion in snapshot["financial_interpretation"]["conclusions"]:
        for value in conclusion.get("inputs", []):
            operation(value)
    repin(owner)


def test_reading_id_is_internal_only_after_frozen_preparation_and_typed_source_checks():
    snapshot, docs = frozen_bank_snapshot()
    before = json.dumps(snapshot, ensure_ascii=False, sort_keys=True)
    receipt = validate_analysis_interpretations(snapshot, docs)
    assert receipt["recomputed_fields"] == ["financial_interpretation"]
    assert receipt["raw_cells_verified"] == 5
    assert json.dumps(snapshot, ensure_ascii=False, sort_keys=True) == before


def test_old_derived_formula_does_not_bypass_bank_typed_original_id_validation():
    snapshot, docs = frozen_bank_snapshot()
    snapshot["financial_interpretation"]["rules_sha256"] = "e" * 64
    assert validate_analysis_interpretations(snapshot, docs)["source_only_fields"] == ["financial_interpretation"]


@pytest.mark.parametrize("alias_page", [2, 11])
def test_short_issuer_name_requires_explicit_frozen_legal_alias_definition(alias_page):
    snapshot, docs = frozen_bank_snapshot(full_archive_name=True, alias_page=alias_page)
    receipt = validate_analysis_interpretations(snapshot, docs)
    assert receipt["recomputed_fields"] == ["financial_interpretation"] and receipt["quotes_verified"] >= 1
    snapshot, docs = frozen_bank_snapshot(full_archive_name=True, define_alias=False)
    with pytest.raises(ValueError, match="简称定义"):
        validate_analysis_interpretations(snapshot, docs)


@pytest.mark.parametrize("change", ["missing_pin", "wrong_path", "wrong_sha", "wrong_packet", "wrong_preparation_source"])
def test_internal_reading_id_requires_fixed_preparation_with_original_path_and_hash(change):
    snapshot, docs = frozen_bank_snapshot()
    row = snapshot["financial_result"]["reports"][0]
    if change == "missing_pin":
        row.pop("preparation_proof")
    elif change == "wrong_path":
        row["preparation_proof"]["path"] = "outputs/other-preparation.json"
    elif change == "wrong_sha":
        row["preparation_proof"]["sha256"] = "f" * 64
    elif change == "wrong_packet":
        row["preparation_proof"]["reading_packet_sha256"] = "f" * 64
    else:
        row["preparation"]["source_sha256"] = "f" * 64
        repin(row)
    with pytest.raises(ValueError, match="固定准备"):
        validate_analysis_interpretations(snapshot, docs)


@pytest.mark.parametrize("change", ["other_document", "other_pdf", "unknown_version", "profile_location", "profile_original_id"])
def test_wrong_source_unknown_bank_version_or_rehashed_profile_cannot_use_internal_id_exception(change):
    snapshot, docs = frozen_bank_snapshot()
    def operation(value):
        proof = value["word_proof"]
        if change == "other_document":
            value["pdf_sha256"] = "b" * 64
        elif change == "other_pdf":
            proof["analysis_profile"]["source_sha256"] = "b" * 64
        elif change == "unknown_version":
            proof["schema_version"] = "bank-primary-word-dimensions-v9"
        else:
            profile = proof["analysis_profile"]
            if change == "profile_location":
                profile["evidence"][0]["physical_page"] = 999
            else:
                profile["document_id"] = "arbitrary-reading-id"
                for item in profile["evidence"]:
                    item["document_id"] = "arbitrary-reading-id"
            payload = {k: v for k, v in profile.items() if k != "profile_sha256"}
            profile["profile_sha256"] = hashlib.sha256(json.dumps(payload, ensure_ascii=False, sort_keys=True,
                separators=(",", ":")).encode()).hexdigest()
    mutate_all_matching_values(snapshot, operation)
    with pytest.raises(ValueError):
        validate_analysis_interpretations(snapshot, docs)


def test_internal_id_is_not_a_global_document_id_alias():
    snapshot, docs = frozen_bank_snapshot()
    snapshot["financial_interpretation"]["untrusted_extra"] = {"document_id": SHA[:24], "text": "普通对象不能冒充内部证明"}
    with pytest.raises(ValueError, match="不存在的资料"):
        validate_analysis_interpretations(snapshot, docs)
