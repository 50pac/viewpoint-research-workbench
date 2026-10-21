import json
from copy import deepcopy

from viewpoint_archive.evidence_display import (
    display_term,
    format_calculation,
    format_claim,
    format_document,
    format_evidence,
    format_formula,
    format_source_value,
)
from viewpoint_archive.report_exports import export_report, report_rows
from viewpoint_archive.report_presentation import build_report_model


def test_pdf_evidence_keeps_exact_value_and_source_binding_without_object_ids():
    snapshot = {"sources": {"s": {"title": "示例公司2025年年度报告", "sha256": "fingerprint", "format": "pdf"}}}
    value = {"pdf_sha256": "fingerprint", "evidence": [
        {"id": "region-internal-object", "role": "value", "physical_page": 122,
         "exact_text": "286,015,294,936.52", "bbox": [1.25, 2.5, 3.75, 4]},
    ], "row": {"kind": "native_grid", "row_id": "internal", "value_id": "internal"}}
    before = deepcopy(value)
    text = format_evidence(snapshot, value)
    assert "示例公司2025年年度报告" in text and "122" in text
    assert "286,015,294,936.52" in text and "1.25,2.50,3.75,4.00" in text
    assert "region-internal-object" not in text and "pdf_sha256" not in text and "{" not in text
    assert "定位结构待核" not in text
    assert value == before


def test_nested_comparison_hash_overrides_inherited_new_document_and_unknown_hash_is_unbound():
    snapshot = {"sources": {
        "old": {"title": "2025年第一季度报告", "sha256": "old-hash", "format": "pdf"},
        "new": {"title": "2026年第一季度报告", "sha256": "new-hash", "format": "pdf"}}}
    value = {"document_id": "new", "pdf_sha256": "new-hash", "comparison": {
        "old": {"pdf_sha256": "old-hash", "evidence": [{"physical_page": 6, "role": "value", "exact_text": "9,588,018,023.85"}]},
        "new": {"pdf_sha256": "new-hash", "evidence": [{"physical_page": 6, "role": "value", "exact_text": "8,346,855,665.28"}]}}}
    before = deepcopy(value)
    lines = format_evidence(snapshot, value).splitlines()
    assert any("2025年第一季度报告" in line and "9,588,018,023.85" in line for line in lines)
    assert any("2026年第一季度报告" in line and "8,346,855,665.28" in line for line in lines)
    assert not any("2026年第一季度报告" in line and "9,588,018,023.85" in line for line in lines)
    value["comparison"]["old"]["pdf_sha256"] = "unregistered-hash"
    unknown = next(line for line in format_evidence(snapshot, value).splitlines() if "9,588,018,023.85" in line)
    assert "指纹未匹配" in unknown and "2026年" not in unknown and "2025年" not in unknown
    value["comparison"]["old"]["pdf_sha256"] = "old-hash"
    assert value == before


def test_pdf_native_table_descriptors_use_physical_pages_without_word_or_zero_based_indexes():
    snapshot = {"sources": {"s": {"title": "半年度报告", "sha256": "pdf-hash", "format": "pdf"}}}
    value = {"document_id": "s", "pdf_sha256": "pdf-hash", "table": {"row_id": "internal"},
             "proof": {"table": {"bbox": [1, 2, 3, 4]}, "evidence": [
                 {"physical_page": 127, "row": 3, "column": 0, "role": "value",
                  "exact_text": "477.38", "bbox": [10, 20, 30, 40]}]}}
    original = deepcopy(value)
    text = format_evidence(snapshot, value)
    assert "第 127 页（PDF物理页）" in text and "原格值 477.38" in text
    assert "10.00,20.00,30.00,40.00" in text
    assert "Word" not in text and "第 0 列" not in text and "定位结构待核" not in text
    assert value == original


def test_native_locations_stay_native_and_nested_coordinates_never_print_as_dictionaries():
    snapshot = {"sources": {"x": {"title": "经营明细", "format": "xlsx"}, "w": {"title": "管理层说明", "format": "docx"},
                            "t": {"title": "访谈纪要", "format": "txt"}}}
    fixtures = [
        ({"document_id": "x", "locator": {"sheet": "利润表", "cell": {"address": "B2:C2"}}}, "工作表 利润表 · 单元格 B2:C2"),
        ({"document_id": "w", "location": {"paragraph": {"index": 9}}}, "Word 段落 9"),
        ({"document_id": "w", "location": {"table": 2, "row": 3, "column": 4}}, "Word 表格 2 · 第 3 行 · 第 4 列"),
        ({"document_id": "t", "location": {"line_start": 4, "line_end": 8}}, "文本第 4—8 行"),
        ({"document_id": "w", "location": {"label": "Word word/header1.xml 段落 9"}}, "Word 页眉（第1部分） 段落 9"),
    ]
    for value, expected in fixtures:
        text = format_evidence(snapshot, value)
        assert expected in text
        assert "物理页" not in text and "document_id" not in text and "{" not in text


def test_missing_binding_never_borrows_an_unrelated_document_or_invents_a_page():
    snapshot = {"sources": {"x": {"title": "其他公司财报", "format": "pdf"}}}
    text = format_evidence(snapshot, {"document_id": "unregistered", "locator": {"cell": "D4"}})
    assert "标题未记录" in text and "单元格 D4" in text
    assert "其他公司" not in text and "页" not in text and "unregistered" not in text
    assert format_evidence(snapshot, {"table_id": "opaque", "value_id": "opaque"}) == ""
    assert "定位结构待核" in format_evidence(snapshot, {"locator": {"cell": {"unexpected": "data"}}})


def test_claim_and_calculation_keep_zero_negative_numbers_and_forecast_qualifiers():
    claim = {"metric": "buyback_amount", "value": 0, "unit": "亿元", "relation": "range", "modality": "proposed", "period": "2025FY"}
    text = format_claim(claim)
    assert "回购金额" in text and "0" in text and "区间" in text and "拟议计划" in text
    calc = {"formula": "difference_cny = current - prior; percent = (current - prior) / prior * 100 (prior > 0)",
            "difference_cny": "-1.25", "ratio": {"display_percent": "-2.00"}, "economic_comparability": "not_confirmed",
            "proof": {"row_id": "table-private"}, "limitation": "仅同表列示金额，经济可比性未确认。"}
    shown = format_calculation(calc)
    assert "差额（人民币元）" in shown and "本期 - 上期" in shown
    assert "-1.25" in shown and "-2.00" in shown and "经济可比性未确认" in shown
    assert "difference_cny" not in shown and "row_id" not in shown and "{" not in shown
    assert "尚未确认" in shown
    formula = format_formula({"expression": "operating_cash_flow / net_profit", "inputs": {"operating_cash_flow": "120", "net_profit": "100"}})
    assert "经营活动现金流量净额 / 净利润" in formula and "120" in formula and "100" in formula


def test_value_period_and_unknown_source_are_explicit_without_treating_q3_as_annual():
    text = format_source_value({"metric": "revenue", "amount_cny": "123.00", "period": "2025Q3", "period_basis": "cumulative", "adjustment": "not_stated"})
    assert "营业收入：123.00 人民币元" in text and "2025年第三季度" in text and "累计" in text
    assert "全年" not in text and "未说明是否调整" in text and "定位" in text
    assert "2025年全年" in format_document("financial_base_2025FY")
    assert "原件标题未登记" in format_document("financial_base_2025FY")
    assert display_term("lower_bound") == "下限"


def test_report_uses_natural_evidence_and_chinese_formula_while_json_is_original():
    from test_report_exports import report_fixture

    snapshot = report_fixture("financial")
    row = snapshot["financial_result"]["conclusions"][0]
    row["source_pieces"] = [{"document_id": "d1", "locator": {"sheet": "利润表", "cell": "B2:C2"}}]
    row["calculations"] = [{"formula": "difference_cny = current - prior", "difference_cny": "10"}]
    before = deepcopy(snapshot)
    output = report_rows(snapshot)[0]
    assert "年度经营分析 · 工作表 利润表 · 单元格 B2:C2" in output["证据定位"]
    assert "document_id" not in output["证据定位"] and "{" not in output["证据定位"]
    assert "本期 - 上期" in output["适用范围与缺口"]
    model = build_report_model(snapshot)
    assert "单元格 B2:C2" in model["evidence"][0]["text"]
    assert json.loads(export_report(snapshot, "json")) == before == snapshot


def test_cross_validation_report_names_the_bound_viewpoint_instead_of_internal_finding_id():
    from test_report_exports import report_fixture

    snapshot = report_fixture("comprehensive")
    row = next(row for row in report_rows(snapshot) if row["模块"] == "综合交叉验证")
    assert row["主题"] == "收入与回购"
    snapshot["cross_validation"]["rows"][0]["finding_id"] = "opaque-unknown"
    row = next(row for row in report_rows(snapshot) if row["模块"] == "综合交叉验证")
    assert row["主题"] == "研报观点核验"
