import pytest

from viewpoint_archive.domain import Document, DocumentMeta, Page, text_digest, verify_quote
from viewpoint_archive.financial_notes import analyze_notes


def document(text, *, scanned=False):
    pages = [Page(number=1, text=text, status="needs_ocr" if scanned else "text")]
    return Document(id="notes-source", sha256="a"*64, text_sha256=text_digest(pages),
        meta=DocumentMeta(company="样本", institution="样本", title="年报", kind="disclosure", published_at=None),
        pages=pages, acquired_at="2026-10-18", parser="test")


def test_heading_is_not_risk_and_negation_does_not_reverse_meaning():
    result = analyze_notes(document("关联交易\n或有事项\n。公司不存在持续经营重大不确定性。公司本期未发生会计政策变更。"))
    assert result["findings"][0]["status"] == "reported_absence"
    by = {r["topic"]:r for r in result["findings"]}
    assert by["audit"]["status"] == by["accounting"]["status"] == "reported_absence"
    assert by["related"]["status"] == "needs_context"
    assert not any(r["status"] == "reported_adverse" for r in result["findings"])


def test_adverse_audit_and_standard_opinion_are_distinguished():
    assert analyze_notes(document("审计意见类型：无法表示意见。"))["findings"][0]["status"] == "reported_adverse"
    assert analyze_notes(document("审计意见类型：标准无保留意见。"))["findings"][0]["status"] == "reported_fact"
    assert analyze_notes(document("会计师事务所为本公司出具了标准无保留意见的审计报告。"))["findings"][0]["status"] == "reported_fact"
    assert analyze_notes(document("如果披露不充分，我们应当发表非无保留意见。"))["findings"][0]["status"] == "needs_context"
    assert analyze_notes(document("公司存在持续经营重大不确定性。"))["findings"][0]["status"] == "reported_adverse"
    assert analyze_notes(document("是否存在持续经营重大不确定性：否。"))["findings"][0]["status"] == "reported_absence"
    assert analyze_notes(document("是否存在持续经营重大不确定性。"))["findings"][0]["status"] == "needs_context"


def test_source_quote_offsets_and_amounts_do_not_become_bound_facts():
    doc = document("  公司本期计提信用减值准备100万元。  本公司关联交易金额为200万元。")
    result = analyze_notes(doc)
    assert len(result["findings"]) == 2
    for row in result["findings"]:
        assert row["status"] == "reported_fact" and row["verification_conditions"]
        from viewpoint_archive.domain import VerifiedQuote
        verify_quote(VerifiedQuote.model_validate(row["quote"]), {doc.id:doc})
        assert row["reported_amounts"] and "amount_cny" not in row["reported_amounts"][0]
        assert "若" in row["conditional_impact"] or "可能" in row["conditional_impact"]


def test_mixed_absence_and_presence_do_not_certify_whole_sentence():
    row = analyze_notes(document("公司不存在关联交易，但公司有对外担保100万元。"))["findings"][0]
    assert row["status"] == "needs_context"


def test_negated_opinion_and_double_negation_cannot_create_adverse_fact():
    samples = {
        "审计师未出具保留意见。": "reported_absence",
        "公司不认为存在持续经营重大不确定性。": "needs_context",
        "公司并非不存在持续经营重大不确定性。": "needs_context",
        "本期计提资产减值100万元，并非发生重大损失。": "reported_fact",
    }
    for text, expected in samples.items():
        row = analyze_notes(document(text))["findings"][0]
        assert row["status"] == expected
        assert all(isinstance(question,str) and question for question in row["verification_conditions"])


def test_coverage_limits_and_scanned_pages_are_disclosed():
    result = analyze_notes(document("公司本期计提信用减值准备100万元。"*5), max_findings=2)
    assert len(result["findings"]) == 2 and result["omitted_segments"] == 3
    result = analyze_notes(document("", scanned=True))
    assert result["unread_pages"] == [1] and not result["findings"]


@pytest.mark.parametrize("text", [
    # Actual 2025 Haier annual-report excerpts, physical pages 13, 41 and 115.
    "报告期末公司前三年主要会计数据和财务指标的说明 √适用 □不适用追溯调整或重述的原因说明：2024 年 12 月，公司通过表决权委托方式实现对优瑾（上海） 企业管理有限公司的控制；",
    "资产处置收益 -31,036,861.90 -11,258,612.64 不适用 信用减值损失 -25,782,774.37 -277,789,750.88 不适用 营业外收入 322,171,826.28 183,940,070.88 75.15 营业外支出 568,920,999.41 362,862,313.23 56.79 变动幅度较大的指标之变动原因：1) 财务费用变动原因说明：财务费用较同期下降 105.24%，主要是本期受外币升值，汇兑收益增加所致；",
    "我们确定下列事项是需要在审计报告中沟通的关键审计事项：关键审计事项 审计中的应对 （一）商誉及使用寿命不确定无形资产的减值准备 参见财务报表附注五.30 其他重要的会计政 我们针对商誉及使用寿命不确定无形资 策和会计估计与附注五.20 长期资产减值 产减值准备主要实施了如下审计程序：截至 2025 年 12 月 31 日，商誉的账面价值为（1）将相关资产组本年度的实际经营成 273.00 亿元，使用寿命不确定无形资产的账面价 果与以前年度相应的预测数据进行了比较，值 27.05 亿元。",
])
def test_real_report_words_and_inapplicable_table_rates_do_not_deny_topic(text):
    rows = analyze_notes(document(text))["findings"]
    assert rows
    assert all(row["status"] != "reported_absence" for row in rows)


@pytest.mark.parametrize("text,absent", [
    ("会计政策变更 □适用 √不适用", True),
    ("会计政策变更 √不适用 □适用", True),
    ("关联交易：☐适用 ☑不适用。", True),
    ("会计政策变更 √适用 □不适用。", False),
    ("会计政策变更 □适用 □不适用。", False),
    ("信用减值损失变动比例：不适用。", False),
    ("公司不存在重大关联交易。", True),
    ("会计政策变更情况：不适用。", True),
    ("公司无重大债务逾期。", True),
    ("公司未计提信用减值准备。", True),
    ("无对应的资产减值准备。", True),
    ("管理层认为商誉无需计提减值准备。", True),
    ("管理层根据该等假设分析各资产组的可收回金额，认为商誉无需计提减值准备。", True),
    ("金融工具信用风险已显著增加但尚未发生信用减值的，处于第二阶段，本公司按照预期信用损失计量损失准备；", False),
    ("如果公司未发生关联交易，则无需提供相关说明。", False),
])
def test_absence_requires_explicit_local_answer_or_selected_checkbox(text, absent):
    row = analyze_notes(document(text))["findings"][0]
    assert (row["status"] == "reported_absence") is absent
