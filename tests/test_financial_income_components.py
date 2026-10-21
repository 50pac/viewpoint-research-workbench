"""Native non-interest totals stay distinct from revenue/fee income and prose."""
from copy import deepcopy
from datetime import date
from decimal import Decimal
import hashlib

import pytest

from viewpoint_archive._financial_words import SourceWord, WordCapture, WordPage, _recipe, _word_id
from viewpoint_archive.domain import Document, DocumentMeta, Page, text_digest
from viewpoint_archive.financial_income_components import prepare_income_components, validate_income_components
from viewpoint_archive.shared_evidence import attach_shared_evidence, verify_shared_evidence


def source(monkeypatch, *, unit="（人民币百万元，百分比除外）", scope="本集团", label="非利息净收入总额",
           prior_period="2027年1-6月", forecast=False, intervening_section=False, company="示例银行股份有限公司", current="98,765", prior="87,654"):
    sha = hashlib.sha256(b"independent-income-native-fixture").hexdigest()
    recipe = _recipe()
    specs = [("3.2.6非利息净收入", 10, 20, 180),
        (f"报告期，{scope}实现非利息净收入987.65亿元，同比增长12.68%。构成如下：", 10, 40, 550),
        (unit, 10, 70, 200), ("2028年1-6月", 300, 70, 360), (prior_period, 400, 70, 460),
        ("同期增减(%)", 490, 70, 550), (label, 10, 120, 180),
        (current, 330, 120, 360), (prior, 430, 120, 460), ("12.68", 520, 120, 550)]
    if forecast:
        specs.insert(6, ("预计", 10, 95, 40))
    if intervening_section:
        specs.insert(2, ("3.2.7其他银行说明", 10, 55, 200))
    words = []
    for ordinal, (text, x0, top, x1) in enumerate(specs):
        data = dict(page=2, ordinal=ordinal, text=text, bbox=tuple(map(float, (x0, top, x1, top + 8))), upright=True, direction="ltr")
        words.append(SourceWord(id=_word_id(sha, recipe, data), **data))
    wordpage = WordPage(physical_page=2, width=600, height=800, rotation=0, words=tuple(words))
    empty = WordPage(physical_page=1, width=600, height=800, rotation=0, words=())
    capture = WordCapture(pdf_sha256=sha, recipe=recipe, pages=(empty, wordpage))
    texts = []
    for top in sorted({item[2] for item in specs}):
        texts.append(" ".join(item[0] for item in sorted(specs, key=lambda row: row[1]) if item[2] == top))
    pages = [Page(number=1, status="text", text=company + " 合并资产负债表 客户贷款和垫款 500 客户存款 900 "
        "合并利润表 净利息收入 15 净手续费及佣金收入 8"), Page(number=2, status="text", text="\n".join(texts))]
    doc = Document(id="filing", sha256=sha, text_sha256=text_digest(pages), pages=pages,
        meta=DocumentMeta(company=company, institution=company, title="2028年半年度报告", kind="disclosure",
                          published_at=date(2028, 8, 30)), acquired_at="2028-08-30", parser="synthetic-native")
    calls = []

    def capture_original(path, *, expected_sha256, pages):
        calls.append(pages)
        assert expected_sha256 == sha
        return capture.model_copy(update={"pages": tuple(page for page in capture.pages if page.physical_page in pages)})

    monkeypatch.setattr("viewpoint_archive.financial_income_components.capture_words", capture_original)
    return doc, capture, calls


def payload(monkeypatch, **changes):
    doc, capture, calls = source(monkeypatch, **changes)
    result = prepare_income_components("not-opened.pdf", doc, "600999-2028H1", doc.sha256)
    return result, doc, capture, calls


def snapshot_and_documents(monkeypatch, statement=None):
    component, doc, _, _ = payload(monkeypatch)
    text = statement or "公司2028年上半年非利息净收入987.65亿元，同比+9.99%。"
    page = Page(number=1, text=text, status="text")
    research = Document(id="research", sha256=hashlib.sha256(text.encode()).hexdigest(), text_sha256=text_digest([page]),
        meta=DocumentMeta(company=doc.meta.company, institution="示例证券", title="半年度业绩点评", kind="report",
                          published_at=date(2028, 9, 2)), pages=[page], parser="synthetic", acquired_at="2028-09-02")
    point = {"statement": text, "claim": {"kind": "fact", "subject": "公司整体", "metric": "非利息净收入",
        "raw_metric": "非利息净收入", "period": "2028H1", "measure": "amount"},
        "verified_quote": {"document_id": research.id, "page": 1, "text": text, "start": 0, "end": len(text),
            "source_sha256": research.sha256, "text_sha256": research.text_sha256}}
    snapshot = {"source_ids": [doc.id, research.id], "findings": [{"id": "noninterest-finding", "new": point,
        "evidence": [{"side": "new", "status": "insufficient", "explanation": "等待原格核验", "follow_up": []}]}],
        "financial_analysis": {"reports": [{"document_id": doc.id, "pdf_sha256": doc.sha256,
            "available_before": [research.id], "analysis": {"dimensions": {"pdf_sha256": doc.sha256,
            "filing_id": "600999-2028H1", "values": [], "income_components": component}}}]}}
    return snapshot, {doc.id: doc, research.id: research}


def test_source_row_keeps_exact_metric_scope_period_scale_and_replay(monkeypatch):
    component, doc, _, calls = payload(monkeypatch)
    assert calls == [(1, 2)] and not component["refusals"]
    assert {row["metric"] for row in component["values"]} == {"noninterest_net_income"}
    assert [row["amount_cny"] for row in component["values"]] == ["98765000000", "87654000000"]
    assert {row["scale"] for row in component["values"]} == {"百万元"}
    assert {row["scope"] for row in component["values"]} == {"consolidated"}
    assert validate_income_components(component, doc) == component["values"]
    assert all(quote["source_sha256"] == doc.sha256 and quote["page"] == 2
               for quote in component["source_quotes"].values())


def test_optional_dimensions_field_preserves_legacy_shape_and_validates_new_proof(monkeypatch):
    from viewpoint_archive.financial_dimensions import FinancialDimensions
    component, doc, *_ = payload(monkeypatch)
    plain = FinancialDimensions(filing_id="600999-2028H1", pdf_sha256=doc.sha256, rules_sha256="test")
    assert "income_components" not in plain.model_dump(mode="json")
    current = FinancialDimensions.model_validate({**plain.model_dump(mode="json"), "income_components": component})
    assert not current.values and current.income_components == component
    component["values"][0]["amount_cny"] = "999"
    with pytest.raises(ValueError):
        FinancialDimensions.model_validate({**plain.model_dump(mode="json"), "income_components": component})


@pytest.mark.parametrize("change", [
    {"unit": "（百万元）"}, {"unit": "（美元百万元）"}, {"scope": "本行"},
    {"prior_period": "2027年1-3月"}, {"forecast": True}, {"intervening_section": True},
    {"label": "净手续费及佣金收入"}, {"label": "营业收入"},
    {"company": "示例工业股份有限公司"},
])
def test_no_bank_total_from_parent_forecast_other_period_fee_income_or_missing_currency(monkeypatch, change):
    component, *_ = payload(monkeypatch, **change)
    assert component is None or not component["values"]


@pytest.mark.parametrize("change", ["amount", "period", "scope", "word", "quote", "profile"])
def test_altered_proof_never_passes_replay(monkeypatch, change):
    component, doc, *_ = payload(monkeypatch)
    if change == "amount":
        component["values"][0]["amount_cny"] = "999"
    elif change == "period":
        component["values"][0]["interval"]["end"] = "2028-12-31"
    elif change == "scope":
        component["values"][0]["scope"] = "parent"
    elif change == "word":
        component["capture"]["pages"][1]["words"][-1]["bbox"][2] += 3
    elif change == "quote":
        next(iter(component["source_quotes"].values()))["start"] += 1
    else:
        component["analysis_profile"]["kind"] = "unknown"
    with pytest.raises(ValueError):
        validate_income_components(component, doc)


def test_v3_reports_level_supported_but_growth_conflict_with_original_quotes(monkeypatch):
    snapshot, docs = snapshot_and_documents(monkeypatch)
    attach_shared_evidence(snapshot, docs)
    checks = snapshot["findings"][0]["shared_fact_checks"]
    assert {row["component"]: row["status"] for row in checks} == {"numeric_level": "supported", "year_on_year": "conflict"}
    growth = checks[1]
    assert "12.68%" in growth["conclusion"] and "9.99%" in growth["conclusion"]
    assert len(growth["source_bindings"]) == 2 and growth["source_rounding_bounds_percent"]
    assert all(row["row_quote"]["document_id"] == "filing" for row in growth["source_bindings"])
    before = deepcopy(snapshot)
    verify_shared_evidence(snapshot, docs)
    assert snapshot == before


def test_disclosure_rounding_accepts_compatible_rate_but_not_a_nearby_wrong_rate(monkeypatch):
    snapshot, docs = snapshot_and_documents(monkeypatch,
        "公司2028年上半年非利息净收入987.65亿元，同比增长12.68%。")
    attach_shared_evidence(snapshot, docs)
    assert all(row["status"] == "supported" for row in snapshot["findings"][0]["shared_fact_checks"])
    verify_shared_evidence(snapshot, docs)
    checks = snapshot["findings"][0]["shared_fact_checks"]
    low, high = map(Decimal, checks[1]["source_rounding_bounds_percent"])
    assert low < Decimal(checks[1]["source_value"]) < high


@pytest.mark.parametrize("change", ["parent", "standalone_bank", "forecast", "period", "foreign", "missing_year", "future_source", "wrong_source_ids"])
def test_v3_claim_guards_do_not_promote_unqualified_statement(monkeypatch, change):
    statement = {"parent": "公司2028年上半年境内非利息净收入987.65亿元，同比增长9.99%。",
        "standalone_bank": "公司2028年上半年本行非利息净收入987.65亿元，同比增长9.99%。",
        "forecast": "预计公司2028年上半年非利息净收入987.65亿元，同比增长9.99%。",
        "period": "公司2028年前三季度非利息净收入987.65亿元，同比增长9.99%。",
        "foreign": "公司2028年上半年非利息净收入987.65亿美元，同比增长9.99%。",
        "missing_year": "报告期非利息净收入987.65亿元，同比增长9.99%。"}.get(change)
    snapshot, docs = snapshot_and_documents(monkeypatch, statement)
    if change == "future_source":
        doc = docs["filing"]
        docs["filing"] = doc.model_copy(update={"meta": doc.meta.model_copy(update={"published_at": date(2029, 1, 1)})})
        with pytest.raises(ValueError, match="元数据"):
            attach_shared_evidence(snapshot, docs)
        return
    if change == "wrong_source_ids":
        snapshot["source_ids"] = ["research"]
        with pytest.raises(ValueError, match="原件"):
            attach_shared_evidence(snapshot, docs)
        return
    attach_shared_evidence(snapshot, docs)
    assert not snapshot["findings"][0]["shared_fact_checks"]


def test_explicit_v2_and_unversioned_ledger_ignore_new_proof_and_new_metric(monkeypatch):
    from viewpoint_archive.shared_evidence import _attach_shared_evidence
    snapshot, docs = snapshot_and_documents(monkeypatch)
    _attach_shared_evidence(snapshot, docs, statement_scope_guard=True, rules_version="shared-evidence-rules-v2")
    assert snapshot["shared_fact_ledger"] == {"schema_version": "shared-evidence-v1",
        "rules_version": "shared-evidence-rules-v2", "facts": [],
        "digest": hashlib.sha256(b"[]").hexdigest(),
        "scope": "统一复用财报原格、已验证季度原格和派生公式；本期水平、同比和因果分开核验。"}
    assert snapshot["findings"][0]["shared_fact_checks"] == []
    assert snapshot["findings"][0]["shared_fact_blocks"] == []
    # Malformed new payload is outside the old policy, rather than a reason to
    # reinterpret its frozen figures or to run a new proof validator.
    snapshot["financial_analysis"]["reports"][0]["analysis"]["dimensions"]["income_components"] = {"unknown": True}
    before = deepcopy(snapshot)
    verify_shared_evidence(snapshot, docs)
    assert snapshot == before
    snapshot["shared_fact_ledger"].pop("rules_version")
    before = deepcopy(snapshot)
    verify_shared_evidence(snapshot, docs)
    assert snapshot == before


def test_many_candidate_pages_are_batched_without_a_silent_sixteen_page_cutoff(monkeypatch):
    doc, capture, _ = source(monkeypatch)
    pages = [doc.pages[0]]
    native = [capture.pages[0]]
    for number in range(2, 20):
        words = []
        for word in capture.pages[1].words:
            data = {**word.model_dump(exclude={"id"}), "page": number}
            words.append(SourceWord(id=_word_id(doc.sha256, capture.recipe, data), **data))
        native.append(capture.pages[1].model_copy(update={"physical_page": number, "words": tuple(words)}))
        pages.append(doc.pages[1].model_copy(update={"number": number}))
    doc = doc.model_copy(update={"pages": pages, "text_sha256": text_digest(pages)})
    calls = []

    def all_selected(path, *, expected_sha256, pages):
        calls.append(pages)
        return capture.model_copy(update={"pages": tuple(page for page in native if page.physical_page in pages)})

    monkeypatch.setattr("viewpoint_archive.financial_income_components.capture_words", all_selected)
    result = prepare_income_components("not-opened.pdf", doc, "600999-2028H1", doc.sha256)
    assert result["attempted_pages"] == list(range(2, 20))
    assert [len(batch) for batch in calls] == [16, 3]
    assert len(result["values"]) == 36
    assert not result["refusals"]


def report_snapshot(monkeypatch):
    snapshot, docs = snapshot_and_documents(monkeypatch)
    snapshot.update(id="native-income-result", mode="comprehensive", status="completed", result_version=1,
        company={"name": docs["filing"].meta.company}, errors=[], limitations=[],
        analysis_spec={"cutoff": "2028-09-10", "financial_document_ids": ["filing"], "report_document_ids": ["research"]},
        financial_result={"reports": [], "conclusions": []}, single_report_result={"findings": []},
        sources={key: {**doc.meta.model_dump(mode="json"), "sha256": doc.sha256, "text_sha256": doc.text_sha256}
                 for key, doc in docs.items()})
    attach_shared_evidence(snapshot, docs)
    return snapshot


@pytest.mark.parametrize("extension", ["html", "pdf", "docx"])
def test_reading_exports_expose_only_numeric_conflict_and_keep_matching_amount(monkeypatch, extension):
    from io import BytesIO
    from zipfile import ZipFile
    from viewpoint_archive.report_exports import export_report, report_rows
    from viewpoint_archive.report_presentation import build_report_model
    from viewpoint_archive.reading_brief import build_reading_brief

    snapshot = report_snapshot(monkeypatch)
    rows = [row for row in report_rows(snapshot) if row["模块"] == "数字交叉核对"]
    assert len(rows) == 1 and rows[0]["主题"] == "非利息净收入同比"
    assert rows[0]["结论分类"] == "有冲突"
    assert "同句金额987.65亿元与原格一致" in rows[0]["结论与原文"]
    assert "公式" in rows[0]["适用范围与缺口"]
    model = build_report_model(snapshot)
    brief = build_reading_brief(model)
    assert any("9.99%" in risk["text"] and "12.68%" in risk["text"] for risk in brief["risks"])
    assert model["editorial"]["finding_counts"].get("current_actual", 0) == 0
    data = export_report(snapshot, extension, profile="reading")
    if extension == "html":
        text = data.decode()
    elif extension == "docx":
        with ZipFile(BytesIO(data)) as archive:
            text = archive.read("word/document.xml").decode()
    else:
        import pdfplumber
        with pdfplumber.open(BytesIO(data)) as pdf:
            text = "\n".join(page.extract_text() or "" for page in pdf.pages)
    for phrase in ("非利息净收入同比", "9.99%", "12.68%", "987.65", "只核验本指标", "公式"):
        assert phrase in text


@pytest.mark.parametrize("change", ["identity", "incomplete_bindings", "tampered_binding", "pending"])
def test_numeric_conflict_card_does_not_escape_identity_or_evidence_gates(monkeypatch, change):
    from viewpoint_archive.result_editorial import shared_numeric_conflict_rows

    snapshot = report_snapshot(monkeypatch)
    finding = snapshot["findings"][0]
    if change == "identity":
        finding["source_identity"] = {"status": "page_identity_unresolved", "sides": {"new": [{"physical_page": 1}]}}
    elif change == "incomplete_bindings":
        finding["shared_fact_checks"][1]["source_bindings"].pop()
    elif change == "tampered_binding":
        finding["shared_fact_checks"][1]["source_bindings"][0] = {**finding["shared_fact_checks"][1]["source_bindings"][0],
            "value_cny": "999"}
    else:
        finding["review_status"] = "pending"
    assert shared_numeric_conflict_rows(snapshot) == []


def prepared_snapshot(monkeypatch):
    from viewpoint_archive.filing_intake import _encode
    snapshot, docs = snapshot_and_documents(monkeypatch)
    doc = docs["filing"]
    reading_doc = doc.model_copy(update={"id": doc.sha256[:24]})
    component = prepare_income_components("not-opened.pdf", reading_doc, "600999-2028H1", doc.sha256)
    dimensions = {"pdf_sha256": doc.sha256, "filing_id": "600999-2028H1", "rules_sha256": "test-rules",
        "values": [], "income_components": component}
    identity = {"sha256": doc.sha256, "metadata": component["metadata"], "filing_id": "600999-2028H1",
                "document_id": doc.id, "pages": len(doc.pages)}
    intake = "intake-" + hashlib.sha256(_encode(identity)).hexdigest()
    preparation = {"intake_id": intake, "source_sha256": doc.sha256, "dimension_report": dimensions,
        "reading_packet_sha256": "1" * 64}
    digest = hashlib.sha256(_encode(preparation)).hexdigest()
    snapshot["financial_result"] = {"reports": [{"document_id": doc.id, "source_sha256": doc.sha256,
        "intake_id": intake, "preparation": preparation, "dimensions": dimensions,
        "preparation_proof": {"sha256": digest, "path": f"outputs/filing-intake-v1/preparations/{intake}-{digest}.json",
            "reading_packet_sha256": "1" * 64, "rules_sha256": "test-rules"}}]}
    snapshot["financial_analysis"]["reports"][0]["analysis"]["dimensions"] = dimensions
    return snapshot, docs


def test_fixed_preparation_identity_rebinds_in_memory_without_changing_preparation(monkeypatch):
    snapshot, docs = prepared_snapshot(monkeypatch)
    original = deepcopy(snapshot["financial_result"])
    attach_shared_evidence(snapshot, docs)
    assert snapshot["financial_result"] == original
    assert len(snapshot["shared_fact_ledger"]["facts"]) == 2
    for fact in snapshot["shared_fact_ledger"]["facts"]:
        proof = fact["income_component_proof"]
        assert proof["row_quote"]["document_id"] == docs["filing"].id
        assert proof["source_identity_rebinding"]["from_document_id"] == docs["filing"].sha256[:24]
        assert proof["source_identity_rebinding"]["preparation"]["intake_id"] == original["reports"][0]["intake_id"]
    verify_shared_evidence(snapshot, docs)


@pytest.mark.parametrize("change", ["pin", "preparation", "intake", "quote", "full_text", "metadata"])
def test_identity_rebind_requires_exact_preparation_full_text_and_offsets(monkeypatch, change):
    snapshot, docs = prepared_snapshot(monkeypatch)
    row = snapshot["financial_result"]["reports"][0]
    if change == "pin":
        row["preparation_proof"]["sha256"] = "0" * 64
    elif change == "preparation":
        row["preparation"] = {**row["preparation"], "reading_packet_sha256": "0" * 64}
    elif change == "intake":
        row["intake_id"] = "intake-" + "0" * 64
    elif change == "quote":
        quote = next(iter(row["dimensions"]["income_components"]["source_quotes"].values()))
        quote["start"] += 1
        from viewpoint_archive.filing_intake import _encode
        # A new self-consistent pin is still insufficient: source offsets must
        # replay against the archive's complete immutable text.
        digest = hashlib.sha256(_encode(row["preparation"])).hexdigest()
        row["preparation_proof"].update(sha256=digest,
            path=f"outputs/filing-intake-v1/preparations/{row['intake_id']}-{digest}.json")
    elif change == "full_text":
        doc = docs["filing"]
        pages = [doc.pages[0].model_copy(update={"text": doc.pages[0].text + " new source text"}), doc.pages[1]]
        docs["filing"] = doc.model_copy(update={"pages": pages, "text_sha256": text_digest(pages)})
    else:
        doc = docs["filing"]
        docs["filing"] = doc.model_copy(update={"meta": doc.meta.model_copy(update={"company": "其他银行股份有限公司"})})
    with pytest.raises(ValueError):
        attach_shared_evidence(snapshot, docs)
