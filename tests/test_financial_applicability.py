import copy
import hashlib

import pytest

from viewpoint_archive.domain import Document, DocumentMeta, Page
from viewpoint_archive.financial_applicability import (
    build_financial_profile,
    combine_financial_profiles,
    is_bank_profile,
    not_applicable,
    resolve_financial_profile,
)


def document(pages, *, company="样本银行股份有限公司", kind="disclosure"):
    text = "\n".join(pages)
    return Document(id="bank-method-fixture", sha256=hashlib.sha256(text.encode()).hexdigest(),
        text_sha256=hashlib.sha256(text.encode()).hexdigest(),
        meta=DocumentMeta(company=company, institution="上市公司", title="年度报告",
                          kind=kind, published_at="2025-03-28"),
        pages=[Page(number=n, text=text, status="text") for n, text in enumerate(pages, 1)],
        acquired_at="2026-10-21", parser="synthetic-method-fixture")


def bank_document():
    return document(["样本银行股份有限公司2024年年度报告",
        "合并资产负债表\n单位：百万元\n发放贷款和垫款 20,000 19,000\n吸收存款 30,000 29,000",
        "合并利润表\n利息净收入 300 290\n手续费及佣金净收入 100 90"])


def raw_for(doc, profile):
    return {"document_id": doc.id, "source_sha256": doc.sha256,
            "analysis_profile": profile}


def test_bank_profile_requires_source_rows_and_preserves_exact_offsets():
    doc = bank_document()
    before = doc.model_dump(mode="json")
    profile = build_financial_profile(doc)
    assert is_bank_profile(profile)
    assert profile["scanned_pages"] == 3
    assert profile["source_sha256"] == doc.sha256
    assert {"bank_statement", "bank_loans", "bank_deposits", "bank_issuer"} <= {
        row["role"] for row in profile["evidence"]}
    for row in profile["evidence"]:
        page = doc.pages[row["physical_page"] - 1]
        assert page.text[row["start_offset"]:row["end_offset"]] == row["exact_text"]
        assert row["page_text_sha256"] == hashlib.sha256(page.text.encode()).hexdigest()
    assert resolve_financial_profile(raw_for(doc, profile)) == profile
    assert doc.model_dump(mode="json") == before


def test_bank_statement_across_pages_and_late_in_file_is_not_cut_off():
    doc = document(["普通说明"] * 40 + ["样本银行股份有限公司\n合并资产负债表\n发放贷款和垫款 20,000 19,000",
        "负债（续表）\n吸收存款 30,000 29,000"])
    profile = build_financial_profile(doc)
    assert is_bank_profile(profile)
    assert profile["scanned_pages"] == 42
    assert profile["bank_balance_pages"] == [41, 42]


def test_bank_balance_can_repeat_heading_on_liability_continuation():
    doc = document(["样本银行股份有限公司\n合并资产负债表\n发放贷款及垫款 20,000 19,000",
        "合并资产负债表（续）\n吸收存款 30,000 29,000"])
    profile = build_financial_profile(doc)
    assert is_bank_profile(profile)
    assert profile["bank_balance_pages"] == [1, 2]
    assert resolve_financial_profile(raw_for(doc, profile)) == profile


@pytest.mark.parametrize("loan_label", ["贷款和垫款", "贷款及垫款"])
def test_native_bank_row_aliases_need_both_balance_rows_and_income_corroboration(loan_label):
    # Native bank formats may omit 发放/客户, and put 净 before 手续费.
    # No bank word in the issuer name: only the two statements corroborate it.
    doc = document(["金融样本股份有限公司2026年半年度报告",
        f"未经审计合并资产负债表\n单位：人民币百万元\n{loan_label} 9 7,194,263 7,004,238",
        "未经审计合并资产负债表（续）\n客户存款 27 10,240,529 9,924,558",
        "未经审计合并利润表\n净利息收入 112,022 106,085\n净手续费及佣金收入 39,855 37,602"],
        company="金融样本股份有限公司")
    frozen = doc.model_dump(mode="json")
    profile = build_financial_profile(doc)
    assert is_bank_profile(profile)
    assert profile["bank_balance_pages"] == [2, 3]
    roles = {row["role"]: row for row in profile["evidence"]}
    assert "bank_issuer" not in roles
    assert roles["bank_loans"]["exact_text"] == loan_label
    assert roles["bank_net_fee"]["exact_text"] == "净手续费及佣金收入"
    for row in roles.values():
        page = doc.pages[row["physical_page"] - 1]
        assert page.text[row["start_offset"]:row["end_offset"]] == row["exact_text"]
        assert row["source_sha256"] == doc.sha256
    assert resolve_financial_profile(raw_for(doc, profile)) == profile
    assert doc.model_dump(mode="json") == frozen


@pytest.mark.parametrize("loan_label", ["贷款和垫款", "贷款及垫款"])
def test_short_loan_aliases_do_not_promote_policy_or_lone_balance_labels(loan_label):
    policy = document(["样本银行股份有限公司\n合并资产负债表\n"
        f"{loan_label}按照摊余成本计量，客户存款以实际利率法计量。"])
    assert build_financial_profile(policy)["kind"] == "unknown"
    industrial = document([f"合并资产负债表\n{loan_label} 200\n客户存款 300"],
        company="制造样本股份有限公司")
    assert build_financial_profile(industrial)["kind"] == "unknown"


def test_existing_unknown_profile_is_not_reclassified_or_mutated_by_new_aliases():
    historical = {"document_id": "old-reading", "source_sha256": "a" * 64,
        "analysis_profile": {"schema_version": "financial-applicability-v1", "kind": "unknown",
            "status": "unclassified", "reason": "此前未识别", "evidence": []}}
    frozen = copy.deepcopy(historical)
    assert resolve_financial_profile(historical)["kind"] == "unknown"
    assert historical == frozen


def test_short_bank_name_alone_does_not_disable_industrial_analysis():
    doc = document(["样本银行股份有限公司年度报告\n营业收入 100\n存货 50"])
    assert build_financial_profile(doc)["kind"] == "unknown"
    assert resolve_financial_profile({"industry": "bank", "company": "样本银行"})["kind"] == "unknown"


def test_bank_mentioned_as_customer_or_in_accounting_policy_is_not_issuer_industry():
    doc = document(["制造样本股份有限公司年度报告",
        "合并资产负债表\n货币资金 100\n存货 50\n应收账款 20",
        "本集团在银行吸收存款；有关发放贷款和垫款按金融工具准则计量。\n信用风险客户：样本银行。"],
        company="制造样本股份有限公司")
    assert build_financial_profile(doc)["kind"] == "unknown"


def test_deposit_and_loan_policy_definitions_without_numeric_rows_do_not_classify():
    doc = document(["样本银行股份有限公司\n合并资产负债表\n发放贷款和垫款按照摊余成本计量，吸收存款采用实际利率法。"])
    assert build_financial_profile(doc)["kind"] == "unknown"


def test_non_bank_issuer_name_needs_second_bank_statement_corroboration():
    base = ["合并资产负债表\n发放贷款和垫款 200\n吸收存款 300"]
    assert build_financial_profile(document(base, company="金融样本股份有限公司"))["kind"] == "unknown"
    doc = document(base + ["合并利润表\n净利息收入 100\n手续费及佣金净收入 20"], company="金融样本股份有限公司")
    assert is_bank_profile(build_financial_profile(doc))


def test_report_cannot_assign_issuer_industry_even_with_sample_bank_tables():
    doc = bank_document().model_copy(update={"meta": bank_document().meta.model_copy(update={"kind": "report"})})
    assert build_financial_profile(doc)["kind"] == "unknown"


@pytest.mark.parametrize("mutation", [
    lambda raw: raw.update(source_sha256="b" * 64),
    lambda raw: raw.update(document_id="another-original"),
    lambda raw: raw["analysis_profile"].update(kind="bank", reason="edited"),
    lambda raw: raw["analysis_profile"].update(evidence=[]),
    lambda raw: raw["analysis_profile"]["evidence"][0].update(source_sha256="c" * 64),
])
def test_copied_or_changed_profile_is_not_accepted(mutation):
    doc = bank_document()
    raw = raw_for(doc, build_financial_profile(doc))
    mutation(raw)
    assert resolve_financial_profile(raw)["kind"] == "unknown"


def test_classification_whitespace_offsets_and_immutability():
    doc = document(["样本银行股份有限公司\n合 并 资 产 负 债 表\n发 放 贷 款 和 垫 款 2,000\n吸 收 存 款 3,000"])
    profile = build_financial_profile(doc)
    assert is_bank_profile(profile)
    assert any(" " in row["exact_text"] for row in profile["evidence"] if row["role"] == "bank_loans")
    raw = raw_for(doc, profile)
    frozen = copy.deepcopy(raw)
    assert resolve_financial_profile(raw) == profile
    assert raw == frozen


def test_same_issuer_partial_history_can_reuse_verified_industry_without_reclassifying_missing_as_risk():
    doc = bank_document()
    profile = resolve_financial_profile(raw_for(doc, build_financial_profile(doc)))
    combined = combine_financial_profiles([{"kind": "unknown"}, profile])
    assert is_bank_profile(combined)
    assert combined["source_profiles"][0]["document_id"] == doc.id
    item = not_applicable(combined, "cash_quality", "利润的现金支持", "银行经营现金流包括存贷款变化。")
    assert item["status"] == "not_applicable" and item["missing_evidence"] == []
    assert "不是数据漏读" in item["scope"]


def test_combined_provenance_is_stable_when_materials_are_reordered_or_duplicated():
    first = bank_document()
    second = first.model_copy(update={"id": "bank-method-fixture-two", "sha256": "d" * 64})
    profiles = [build_financial_profile(first), build_financial_profile(second)]
    assert combine_financial_profiles(profiles) == combine_financial_profiles([*reversed(profiles), profiles[0]])
