from copy import deepcopy

from test_financial_notes_structured import document
from test_report_exports import report_fixture

from viewpoint_archive.domain import VerifiedQuote, verify_quote
from viewpoint_archive.financial_notes import analyze_notes
from viewpoint_archive.reading_brief import build_reading_brief, reading_metrics
from viewpoint_archive.report_exports import report_rows
from viewpoint_archive.report_presentation import build_report_model


def empty_report(identifier, period):
    return {"document_id": identifier, "filing_id": "002307-" + period,
            "coverage": {"bound_values": 0},
            "dimensions": {"values": [], "dimensions": [{"name": "流动比率", "status": "needs_evidence",
                 "conclusion": "流动比率暂不能计算：缺少流动资产与流动负债。", "inputs": []}]}}


def test_empty_binding_is_not_a_success_or_independent_corroboration():
    sample = report_fixture("financial")
    reports = [empty_report("d1", "2026Q1"), empty_report("d2", "2026H1")]
    sample["financial_result"] = {"reports": reports, "conclusions": [
        {"document_id": report["document_id"], "fact_type": "financial_level", "title": "流动比率",
         "status": "needs_evidence", "category": "possible_change", "values": [],
         "conclusion": report["dimensions"]["dimensions"][0]["conclusion"]} for report in reports]}
    before = deepcopy(sample)
    model = build_report_model(sample)
    brief = build_reading_brief(model)
    assert model["partial"] and model["status_label"] == "原格取证未完成"
    assert any("关键财务原格尚未绑定" in notice for notice in model["notices"])
    assert model["editorial"]["finding_counts"]["core_total"] == 0
    assert model["editorial"]["finding_counts"]["duplicate_corroborations"] == 0
    assert model["editorial"]["record_counts"]["evidence_gaps"] == 2
    assert len([row for row in report_rows(sample) if row["模块"] in {"财务维度", "财报分析"}]) == 2
    assert not brief["findings"]
    assert all("研报预测" not in tile["label"] for tile in reading_metrics(brief))
    assert sample == before


def test_absent_legacy_coverage_is_not_assumed_to_be_binding_failure():
    sample = report_fixture("financial")
    sample["financial_result"]["reports"] = [{"filing_id": "002307-2026H1"}]
    assert build_report_model(sample)["status_label"] != "原格取证未完成"


def test_notes_keep_material_reported_statements_and_full_appendix():
    doc = document("公司本期计提信用减值准备100万元，" + "已披露本次计提的具体情况，" * 28 + "明细见附注。公司期末使用受限货币资金10亿元。公司存在持续经营重大不确定性。")
    notes = analyze_notes(doc)
    sample = report_fixture("financial")
    sample["financial_result"] = {"reports": [{"document_id": "d1", "notes": notes}], "conclusions": []}
    before = deepcopy(sample)
    model = build_report_model(sample)
    brief = build_reading_brief(model)
    risk_text = "\n".join(row["text"] for row in brief["risks"])
    assert all(text in risk_text for text in ("100万元", "10亿元", "持续经营重大不确定性"))
    assert "尚非独立核实" in "\n".join(row["title"] for row in brief["risks"])
    assert len([r for r in report_rows(sample) if r["模块"] == "附注分析"]) == len(notes["findings"])
    assert sample == before


def test_one_failed_report_marks_partial_without_hiding_usable_results():
    sample = report_fixture("financial")
    sample["financial_result"]["reports"] = [empty_report("d1", "2026Q1"),
        {"document_id": "d2", "filing_id": "002307-2026H1", "coverage": {"bound_values": 72}}]
    model = build_report_model(sample)
    assert model["partial"] and model["status_label"] == "部分财报取证未完成"
    assert any("有 1 份尚未绑定" in notice for notice in model["notices"])


def test_table_profit_label_is_not_going_concern_risk():
    rows = analyze_notes(document("持续经营净利润（净亏损以负数列示） -200 100\n终止经营净利润 0 0"))["findings"]
    assert not any(row["topic"] == "audit" for row in rows)


def test_policy_future_and_flattened_note_table_do_not_become_occurred_risks():
    policy = analyze_notes(document("本公司将对于超出部分计提资产减值准备，并确认为资产减值损失。"))
    assert all(row["status"] == "needs_context" for row in policy["findings"])
    table = analyze_notes(document("本期计提信用减值准备情况 单位：元 期初余额 期末余额 账面余额 计提比例 "
        "100 200 300 400 500 600 合计 700 800 本期公司无前期已全额计提坏账准备又全额收回的情况。"))
    assert table["findings"] and all(row["status"] == "needs_context" for row in table["findings"])


def test_long_table_page_keeps_tail_hits_and_exact_offsets_without_certifying_fragment():
    doc = document("项目 金额\n" * 400 + "信用减值损失 -159945269.20\n" + "其他项目\n" * 300 + "公司存在持续经营重大不确定性。")
    rows = analyze_notes(doc)["findings"]
    assert {row["topic"] for row in rows} >= {"impairment", "audit"}
    assert all(row["truncated"] and row["status"] == "needs_context" for row in rows)
    for row in rows:
        verify_quote(VerifiedQuote.model_validate(row["quote"]), {doc.id: doc})


def test_calculated_dimension_keeps_pending_economic_scope_card():
    sample = report_fixture("financial")
    source = {"document_id": "d1", "fact_type": "financial_level", "title": "流动比率", "status": "calculated",
              "category": "possible_change", "conclusion": "列示流动比率为1.03倍；经济影响尚待判断。",
              "values": [{"metric": "current_assets", "amount_cny": "103"}]}
    sample["financial_result"] = {"reports": [{"document_id": "d1", "filing_id": "002307-2026H1",
        "dimensions": {"dimensions": [{"name": "流动比率", "status": "calculated", "conclusion": source["conclusion"]}]}}],
        "conclusions": [source]}
    rows = report_rows(sample)
    assert any(row["模块"] == "财报分析" and row["结论分类"] == "可能变化／待核" for row in rows)
    assert any(row["模块"] == "财务维度" for row in rows)
