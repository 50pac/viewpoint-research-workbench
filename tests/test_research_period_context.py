"""Current-period inheritance requires three original same-page anchors."""
from copy import deepcopy
from datetime import date
import hashlib

import pytest

from test_financial_income_components import source
from viewpoint_archive.domain import Document, DocumentMeta, Page, text_digest, VerifiedQuote, verify_quote
from viewpoint_archive.financial_income_components import prepare_income_components
from viewpoint_archive.research_period_context import POLICY
from viewpoint_archive.shared_evidence import attach_shared_evidence, _attach_shared_evidence, verify_shared_evidence

TITLE = "示例银行(600999) 示例银行2028年中报点评：业绩变化。"
EVENT = "事件：示例银行于8月30日披露2028年半年度报告：报告期营业收入100亿元。"
SENTENCE = "报告期净利息收入200亿元，同比增长1%；非利息净收入987.65亿元，同比+9.99%。"


def example(monkeypatch, *, title=TITLE, event=EVENT, body="业务结构。", sentence=SENTENCE,
            claim_period="2028H1", identity=True, second_page=False, quote_fragment=False):
    financial, _, _ = source(monkeypatch)
    first = financial.pages[0]
    identity_text = " 法定中文名称：示例银行股份有限公司（简称：示例银行） 股票代码：600999"
    pages = [first.model_copy(update={"text": first.text + (identity_text if identity else "")}), financial.pages[1]]
    financial = financial.model_copy(update={"pages": pages, "text_sha256": text_digest(pages)})
    component = prepare_income_components("not-opened.pdf", financial, "600999-2028H1", financial.sha256)
    texts = [title + event + body + ("" if second_page else sentence)]
    if second_page:
        texts.append(sentence)
    pages = [Page(number=index + 1, text=value, status="text") for index, value in enumerate(texts)]
    research = Document(id="research", sha256=hashlib.sha256("".join(texts).encode()).hexdigest(),
        text_sha256=text_digest(pages), pages=pages,
        meta=DocumentMeta(company=financial.meta.company, institution="示例证券", title="2028年中报点评",
            kind="report", published_at=date(2028, 9, 2)), acquired_at="2028-09-02", parser="synthetic")
    quoted = sentence[sentence.index("非利息净收入"):] if quote_fragment else sentence
    page = pages[-1]
    start = page.text.index(quoted)
    quote = dict(document_id=research.id, page=page.number, text=quoted, start=start, end=start + len(quoted),
        source_sha256=research.sha256, text_sha256=research.text_sha256)
    snapshot = {"source_ids": [financial.id, research.id], "findings": [{"id": "income",
        "new": {"statement": quoted, "verified_quote": quote,
            "claim": {"kind": "fact", "subject": "公司整体", "metric": "非利息净收入",
                "raw_metric": "非利息净收入", "period": claim_period, "measure": "amount"}},
        "evidence": [{"side": "new", "status": "supports", "explanation": "原评价", "follow_up": []}]}],
        "financial_analysis": {"reports": [{"document_id": financial.id, "pdf_sha256": financial.sha256,
            "available_before": [research.id], "analysis": {"dimensions": {"pdf_sha256": financial.sha256,
                "filing_id": "600999-2028H1", "values": [], "income_components": component}}}]}}
    return snapshot, {financial.id: financial, research.id: research}


@pytest.mark.parametrize("quote_fragment", [False, True])
def test_three_original_anchors_supply_period_but_only_validate_own_numeric_component(monkeypatch, quote_fragment):
    snapshot, docs = example(monkeypatch, quote_fragment=quote_fragment)
    attach_shared_evidence(snapshot, docs)
    finding = snapshot["findings"][0]
    assert snapshot["shared_fact_ledger"]["report_period_context_policy"] == POLICY
    assert {row["component"]: row["status"] for row in finding["shared_fact_checks"]} == {
        "numeric_level": "supported", "year_on_year": "conflict"}
    binding = finding["shared_fact_checks"][0]["period_binding"]
    assert binding["period"] == "2028H1" and binding["quote"]["text"] == SENTENCE
    assert binding["title_quote"]["text"] == "示例银行2028年中报点评："
    assert binding["event_quote"]["text"] == "事件：示例银行于8月30日披露2028年半年度报告："
    for key, value in binding.items():
        if key.endswith("quote") and value:
            verify_quote(VerifiedQuote.model_validate(value), docs)
    before = deepcopy(snapshot)
    verify_shared_evidence(snapshot, docs)
    assert before == snapshot


@pytest.mark.parametrize("changes", [
    {"title": TITLE.replace("600999", "600998")},
    {"title": TITLE.replace("示例银行2028", "另一银行2028")},
    {"title": TITLE.replace("2028", "2027")},
    {"event": EVENT.replace("示例银行", "另一银行")},
    {"event": EVENT.replace("半年度报告", "年度报告")},
    {"event": EVENT + EVENT},
    {"title": TITLE + TITLE},
    {"event": "公司披露中报："},
    {"title": "示例银行2028年中报点评：业绩变化。"},
    {"identity": False}, {"second_page": True},
    {"body": "2027年历史变化。"}, {"body": "历史回顾。"},
    {"body": "盈利预测。"}, {"body": "同业对比。"},
    {"body": "另一银行(600998)经营情况。"},
    {"sentence": "另一银行" + SENTENCE},
    {"sentence": "示例银行香港分行" + SENTENCE},
    {"sentence": "子公司理财" + SENTENCE},
    {"sentence": "任意子机构" + SENTENCE},
    {"sentence": SENTENCE.replace("报告期", "报告期子公司理财")},
    {"event": EVENT.replace("8月30日", "2029年8月30日")},
    {"event": EVENT.replace("8月30日", "2027年8月30日")},
    {"event": EVENT.replace("8月30日", "9月30日")},
    {"event": EVENT.replace("8月30日", "2月30日")},
    {"body": "上期经营数据。"}, {"body": "预测数据。"}, {"body": "其他银行经营情况。"},
    {"sentence": SENTENCE.replace("；非利息", "；\n\n非利息")},
    {"body": "资料整理" * 401 + "。"},
    {"sentence": SENTENCE.replace("报告期", "预计报告期")},
    {"sentence": SENTENCE.replace("报告期", "去年报告期")},
    {"sentence": SENTENCE.replace("报告期", "同行报告期")},
    {"sentence": SENTENCE.replace("报告期", "2027年报告期")},
    {"sentence": SENTENCE.replace("报告期", "本期")},
    {"sentence": SENTENCE.replace("；非利息", "。非利息")},
    {"sentence": SENTENCE.replace("；非利息", "；报告期非利息")},
])
def test_ambiguous_issuer_period_section_or_modality_stays_pending(monkeypatch, changes):
    snapshot, docs = example(monkeypatch, **changes)
    attach_shared_evidence(snapshot, docs)
    finding = snapshot["findings"][0]
    assert finding["shared_fact_checks"] == []
    assert finding["shared_fact_blocks"]


def test_claim_period_is_compared_to_source_not_used_as_input(monkeypatch):
    snapshot, docs = example(monkeypatch, claim_period="2028FY")
    attach_shared_evidence(snapshot, docs)
    finding = snapshot["findings"][0]
    assert not finding["shared_fact_checks"]
    assert finding["shared_fact_blocks"][0]["reason_code"] == "quoted_period_mismatch"
    assert finding["shared_fact_blocks"][0]["period_binding"]["period"] == "2028H1"


def test_old_v3_without_policy_keeps_original_pending_state(monkeypatch):
    snapshot, docs = example(monkeypatch)
    _attach_shared_evidence(snapshot, docs, statement_scope_guard=True)
    assert "report_period_context_policy" not in snapshot["shared_fact_ledger"]
    assert not snapshot["findings"][0]["shared_fact_checks"]
    assert snapshot["findings"][0]["shared_fact_blocks"][0]["reason_code"] == "quoted_period_missing"
    before = deepcopy(snapshot)
    verify_shared_evidence(snapshot, docs)
    assert snapshot == before


def test_enumeration_comma_growth_is_enabled_only_by_new_noninterest_policy(monkeypatch):
    sentence = SENTENCE.replace("亿元，同比+9.99", "亿元、同比+9.99")
    snapshot, docs = example(monkeypatch, sentence=sentence)
    _attach_shared_evidence(snapshot, docs, statement_scope_guard=True)
    assert not snapshot["findings"][0]["shared_fact_checks"]
    verify_shared_evidence(snapshot, docs)
    attach_shared_evidence(snapshot, docs)
    checks = snapshot["findings"][0]["shared_fact_checks"]
    assert {row["component"]: row["status"] for row in checks} == {
        "numeric_level": "supported", "year_on_year": "conflict"}
    assert checks[1]["reported_display"] == "+9.99"


def test_compound_statement_keeps_other_metric_and_causal_components_unproven(monkeypatch):
    snapshot, docs = example(monkeypatch, sentence=SENTENCE.replace("。", "，受财富管理带动。"))
    attach_shared_evidence(snapshot, docs)
    finding = snapshot["findings"][0]
    assert len(finding["shared_fact_checks"]) == 2
    assert all("经营原因尚未由数字关系证明" in row["unproven_components"]
               for row in finding["shared_fact_checks"])
    assert finding["evidence"][0]["status"] == "insufficient"
    assert finding["evidence"][0]["statement_scope_guard"]["unproven_components"]


@pytest.mark.parametrize("marker,rules", [(None, "shared-evidence-rules-v3"), ("", "shared-evidence-rules-v3"),
    ("unknown", "shared-evidence-rules-v3"), (POLICY, "shared-evidence-rules-v2"), (POLICY, None)])
def test_explicit_invalid_policy_or_old_rules_with_new_policy_reject(monkeypatch, marker, rules):
    snapshot, docs = example(monkeypatch)
    _attach_shared_evidence(snapshot, docs, statement_scope_guard=True)
    ledger = snapshot["shared_fact_ledger"]
    ledger["report_period_context_policy"] = marker
    if rules is None:
        ledger.pop("rules_version")
    else:
        ledger["rules_version"] = rules
    with pytest.raises(ValueError, match="上下文规则"):
        verify_shared_evidence(snapshot, docs)


@pytest.mark.parametrize("change", ["period", "source_sha", "offset", "event", "amount"])
def test_context_proof_is_rebuilt_from_source_during_replay(monkeypatch, change):
    snapshot, docs = example(monkeypatch)
    attach_shared_evidence(snapshot, docs)
    check = snapshot["findings"][0]["shared_fact_checks"][0]
    binding = check["period_binding"]
    if change == "period":
        binding["period"] = "2027H1"
    elif change == "source_sha":
        binding["event_quote"]["source_sha256"] = "f" * 64
    elif change == "offset":
        binding["event_quote"]["start"] += 1
    elif change == "event":
        binding["event_quote"]["text"] = "替换事件"
    else:
        check["source_value"] = "999"
    with pytest.raises(ValueError, match="统一证据"):
        verify_shared_evidence(snapshot, docs)


@pytest.mark.parametrize("extension", ["html", "pdf", "docx"])
def test_exports_keep_complete_sentence_and_literal_period_anchors(monkeypatch, extension):
    from io import BytesIO
    from zipfile import ZipFile
    from viewpoint_archive.report_exports import export_report
    snapshot, docs = example(monkeypatch)
    snapshot.update(id="current-period-income", mode="comprehensive", status="completed", result_version=1,
        company={"name": docs["filing"].meta.company}, errors=[], limitations=[],
        analysis_spec={"cutoff": "2028-09-10", "financial_document_ids": ["filing"], "report_document_ids": ["research"]},
        financial_result={"reports": [], "conclusions": []}, single_report_result={"findings": []},
        sources={key: {**doc.meta.model_dump(mode="json"), "sha256": doc.sha256, "text_sha256": doc.text_sha256}
                 for key, doc in docs.items()})
    attach_shared_evidence(snapshot, docs)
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
    for phrase in ("非利息净收入同比", "9.99%", "12.68%", "987.65", "只核验本指标",
                   "期间依据", "示例银行2028年中报点评", "示例银行于8月30日披露2028年半年度报告",
                   "报告期净利息收入200亿元", "同句金额987.65亿元与原格一致"):
        assert phrase in text
