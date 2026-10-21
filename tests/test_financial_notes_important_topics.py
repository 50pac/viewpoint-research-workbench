"""Important issuer disclosures retain stage, attribution and exact source offsets."""
import pytest

from viewpoint_archive.domain import Document, DocumentMeta, Page, VerifiedQuote, text_digest, verify_quote
from viewpoint_archive.financial_notes import analyze_notes


def source(*texts):
    pages = [Page(number=index, text=text, status="text") for index, text in enumerate(texts, 1)]
    return Document(id="different-issuer-notes", sha256="c" * 64, text_sha256=text_digest(pages),
        meta=DocumentMeta(company="另一家公司", institution="另一家公司", title="定期报告", kind="disclosure", published_at=None),
        pages=pages, acquired_at="2026-10-21", parser="isolated-source-fixture")


def important(document, topic):
    rows = [row for row in analyze_notes(document)["findings"] if row["topic"] == topic]
    for row in rows:
        quote = VerifiedQuote.model_validate(row["quote"])
        verify_quote(quote, {document.id: document})
        page = document.pages[quote.page - 1]
        assert page.text[quote.start:quote.end] == row["reported_statement"] == quote.text
        assert row["independently_verified"] is False
        assert not any("amount_cny" in amount for amount in row["reported_amounts"])
    return rows


def test_dividend_proposal_retains_per_ten_share_tax_and_total_without_claiming_payment():
    # Real source wording with line wraps, attached to an unrelated fixture issuer.
    text = ("五、董事会决议通过的本报告期利润分配预案或公积金转增股本预案\n"
            "以实施权益分派股权登记日登记的总股本为基数，向全体股东每10股派发现金红利8.10元（\n含税）。"
            "截至2026年6月30日，公司总股本3,130,471,626.00股，以此计算合计拟派发现金红利\n"
            "2,535,682,017.06元（含税），剩余未分配利润结转以后年度分配。")
    rows = important(source(text), "shareholder_return")
    assert len(rows) == 2
    assert all(row["status"] == "reported_fact" and row["modality"] == "proposal" for row in rows)
    assert all(row["implementation_status"] == "not_stated" for row in rows)
    assert rows[0]["approval_disclosed"] and rows[0]["disclosure_kind"] == "dividend"
    assert "每10股" in rows[0]["reported_statement"] and "8.10元" in rows[0]["reported_statement"]
    assert "含税" in rows[0]["reported_statement"] and "拟派发" in rows[1]["reported_statement"]
    assert "2,535,682,017.06元" in rows[1]["reported_statement"]
    assert all("尚不能视为已" in row["conclusion"] for row in rows)


@pytest.mark.parametrize("flattened", (False, True))
def test_repurchase_and_completed_cancellation_survive_a_preceding_numeric_table(flattened):
    table = "股份变动表\n本次变动前 本次变动后\n" + "数量 3,139,746,626 100 -9,275,000 3,130,471,626 100\n" * 30
    statement = ("报告期内公司实施了回购股份方案，回购的股份全部用于注销并减少公司注册\n"
                 "资本，共计回购9,275,000股，已办理完毕注销手续。")
    if flattened:
        table, statement = table.replace("\n", " "), statement.replace("\n", " ")
    doc = source(table + "2、股份变动情况说明\n√适用 □不适用\n" + statement)
    rows = important(doc, "shareholder_return")
    assert len(rows) == 1
    row = rows[0]
    assert row["status"] == "reported_fact" and row["modality"] == "implemented"
    assert row["implementation_status"] == "completed" and not row["truncated"]
    assert row["disclosure_kinds"] == ["share_repurchase", "share_cancellation"]
    assert row["reported_statement"] == statement and row["quote"]["start"] > 1200
    assert any(x["value"] == "9,275,000" and x["unit"] == "股" for x in row["reported_amounts"])


@pytest.mark.parametrize("text,modality,implementation", [
    ("公司拟回购股份1000万元，尚需股东大会审议。", "proposal", "not_stated"),
    ("董事会已审议通过拟回购公司股份1000万元的议案。", "proposal", "not_stated"),
    ("公司累计已回购股份100万股，金额1200万元。", "implemented", "in_progress"),
    ("公司已完成本次股份回购，共计回购100万股。", "implemented", "completed"),
    ("公司已回购股份100万股，同时已完成董事会换届。", "implemented", "in_progress"),
])
def test_plan_approval_progress_and_completion_are_distinct(text, modality, implementation):
    row = important(source(text), "shareholder_return")[0]
    assert row["status"] == "reported_fact" and row["modality"] == modality
    assert row["implementation_status"] == implementation


@pytest.mark.parametrize("text", [
    "根据公司章程，现金分红应当不低于当年可分配利润的30%。",
    "如果公司未来实施回购股份1000万元，则可能减少现金余额。",
    "公司已发布回购股份方案，总金额1000万元。",  # Published a plan, not executed it.
    "回购股份方案已完成董事会审议，回购金额1000万元。",
    "公司制定未来三年股东回报规划，现金分红原则上不少于30%。",
])
def test_policy_hypothesis_or_publication_is_not_implemented_shareholder_return(text):
    rows = important(source(text), "shareholder_return")
    assert rows and all(row["status"] == "needs_context" for row in rows)
    assert all(row["modality"] != "implemented" for row in rows)


def test_company_volume_price_and_expense_explanations_keep_attribution_and_full_quote():
    price = ("公司主要产品销量同比持续增长，产品收入和成本相应增加，"
             "但同时受市场需求等因素的影响，公司部分产品销售价格同比有所下降。")
    expense = "财务费用变动原因说明：主要系本期汇兑收益减少所致。"
    doc = source(price, expense)
    rows = important(doc, "operating_explanation")
    assert [row["reported_statement"] for row in rows] == [price, expense]
    assert {row["disclosure_kind"] for row in rows} == {"operating_driver", "expense_driver"}
    assert all(row["status"] == "reported_fact" and row["modality"] == "management_explanation" for row in rows)
    assert all("尚未独立验证因果" in row["conclusion"] for row in rows)
    assert [row["quote"]["page"] for row in rows] == [1, 2]


@pytest.mark.parametrize("flattened", (False, True))
def test_cost_explanation_after_long_table_is_not_replaced_by_table_head_or_clipped(flattened):
    prefix = "成本分析表\n期初余额 期末余额\n" + "材料 21,000 22,000 23,000 24,000 25,000 26,000\n" * 30
    explanation = "报告期内主要原料及能源价格下降，但产品销量同比增加，导致2025年成本较上年同期增加。"
    if flattened:
        prefix = prefix.replace("\n", " ")
    rows = important(source(prefix + "成本分析其他情况说明\n" + explanation), "operating_explanation")
    assert any(row["reported_statement"] == explanation and row["status"] == "reported_fact"
               and row["quote"]["start"] > 1200 and not row["truncated"] for row in rows)


@pytest.mark.parametrize("text", [
    "如果产品销量增长，预计营业收入将会增加。",
    "本公司会计政策规定，研发费用在发生时应计入当期损益。",
    "公司预计明年销售费用下降，未来利润有望增加。",
    "营业收入\n期初余额 期末余额\n100 200 300\n400 500 600。",
    "现金分红金额\n期初余额 期末余额\n100 200 300\n400 500 600。",
])
def test_policies_forecasts_and_tables_do_not_become_reported_operating_causes(text):
    rows = analyze_notes(source(text))["findings"]
    rows = [row for row in rows if row["topic"] in {"shareholder_return", "operating_explanation"}]
    assert rows and all(row["status"] == "needs_context" for row in rows)


def test_full_scan_prioritizes_real_adverse_and_important_disclosures_over_earlier_keyword_noise():
    doc = source("信用减值准备。" * 20,
                 "公司拟向全体股东每10股派发现金红利2元。",
                 "财务费用变动原因说明：主要系本期利息支出增加所致。",
                 "公司存在持续经营重大不确定性。")
    result = analyze_notes(doc, max_findings=3)
    assert len(result["findings"]) == 3
    assert {row["topic"] for row in result["findings"]} == {"audit", "shareholder_return", "operating_explanation"}
    assert result["omitted_segments"] == 20 and result["checked_pages"] == [1, 2, 3, 4]
    assert result["topics"]["impairment"]["observed_segments"] == 20
    assert result["topics"]["impairment"]["retained_findings"] == 0
    assert result["topics"]["impairment"]["omitted_findings"] == 20
    assert analyze_notes(doc, max_findings=0)["omitted_segments"] == 23


@pytest.mark.parametrize("text", [
    "甲公司2026年半年度报告 一、报告期内公司所属行业及主营业务情况说明，受国际因素影响，全球产品价格上升，行业供需格局改变。",
    "实现营业收入15.7万亿元，同比下降3.0%。",
    "项目名称 变动比例 主要原因 归属于上市公司股东的净利润20.62 扣非净利润18.20 前期金额100 主要系产品价格上涨、毛利增加所致。",
])
def test_industry_context_and_reason_table_do_not_become_company_narrative_facts(text):
    rows = important(source(text), "operating_explanation")
    assert rows and all(row["status"] == "needs_context" for row in rows)


@pytest.mark.parametrize("text", [
    "重要会计政策及会计估计提示：本集团根据生产经营特点确定具体会计政策，包括存货跌价准备的计提、收入确认和计量。",
    "本公司根据存货可变现净值确定存货跌价准备的计提方法。",
    "信用减值准备的确定依据为本公司按照预期信用损失率计量损失准备。",
])
def test_generic_accounting_policy_is_a_lead_rather_than_an_actual_impairment_event(text):
    rows = analyze_notes(source(text))["findings"]
    assert rows and all(row["status"] == "needs_context" for row in rows)


@pytest.mark.parametrize("text,topic", [
    ("公司本期实际计提存货跌价准备100万元，计提依据为可变现净值低于成本。", "impairment"),
    ("重要会计政策及会计估计提示：公司本期计提存货跌价准备100万元，原因为原材料价格下降。", "impairment"),
    ("本公司本期会计政策变更，开始采用新的收入确认准则。", "accounting"),
])
def test_policy_guard_keeps_explicit_current_period_events(text, topic):
    rows = [row for row in analyze_notes(source(text))["findings"] if row["topic"] == topic]
    assert rows and all(row["status"] == "reported_fact" for row in rows)
