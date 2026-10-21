import csv
import io
import json
import zipfile
from copy import deepcopy
from xml.etree import ElementTree as ET

from test_report_exports import report_fixture

from viewpoint_archive.reading_brief import _locators, build_reading_brief
from viewpoint_archive.report_exports import export_report, report_rows
from viewpoint_archive.report_presentation import build_report_model


def note_dense_snapshot():
    sample = report_fixture("comprehensive")
    sample["financial_result"]["reports"] = [{"notes": {"findings": [
        {"topic_label": "普通附注线索", "status": "needs_context", "conclusion": "需结合完整附注核查。",
         "reported_statement": "此处只是一条附注线索，不能证明存在异常。" * 60 + f"唯一附注尾部{index}"}
        for index in range(240)]}}]
    sample["financial_result"]["reports"][0]["notes"]["findings"].append({"topic_label": "重大担保风险", "status": "reported_adverse",
        "conclusion": "原文披露重大担保责任尚未解除，不能据此估计最终损失。", "reported_statement": "担保责任尚未解除，仍存在偿付风险。"})
    sample["errors"] = ["图表步骤超时，最新端点未完成核验。"]
    return sample


def test_reading_is_an_explicit_selection_and_keeps_material_risks_and_source_locators():
    sample = note_dense_snapshot()
    before = deepcopy(sample)
    model = build_report_model(sample)
    brief = build_reading_brief(model)
    assert brief["total_count"] >= 240 and brief["selected_count"] <= 10
    assert "不是完整结论清单" in brief["scope"] and "JSON保留完整原始结果" in brief["scope"]
    assert any("重大担保责任尚未解除" in item["text"] for item in brief["risks"])
    assert any("图表步骤超时" in item["text"] for item in brief["risks"])
    assert any("最新端点" in text for text in brief["coverage"])
    assert any("工作表 利润表" in locator for item in brief["findings"] for locator in item["locators"])
    assert sample == before


def test_complete_exports_keep_every_note_and_raw_quote_while_reading_uses_a_brief():
    sample = note_dense_snapshot()
    rows = report_rows(sample)
    full = export_report(sample, "html").decode()
    reading = export_report(sample, "html", profile="reading").decode()
    assert "唯一附注尾部239" in full and "唯一附注尾部239" not in reading
    assert len(reading) < len(full) / 5
    for part in ("重大担保责任尚未解除", "图表步骤超时", "不是完整结论清单", "完整附录版", "工作表 利润表"):
        assert part in reading
    assert json.loads(export_report(sample, "json", profile="reading")) == sample
    table = list(csv.DictReader(io.StringIO(export_report(sample, "csv", profile="reading").decode("utf-8-sig"))))
    assert len(table) == len(rows) and table[-2]["模块"] in {"重要主题原文", "范围与未完成事项"}
    with zipfile.ZipFile(io.BytesIO(export_report(sample, "docx", profile="reading"))) as archive:
        word = "".join(ET.fromstring(archive.read("word/document.xml")).itertext())
    assert "重大担保责任尚未解除" in word and "唯一附注尾部239" not in word


def test_all_real_conflicts_survive_even_when_there_are_more_than_ten():
    model = build_report_model(report_fixture("comprehensive"))
    model["sections"].append({"rows": [{"ref": f"D{index}", "topic": f"实质分歧{index}", "category": "有冲突",
        "module": "综合交叉验证", "conclusion": f"第{index}项原文数值不一致，原因尚未核实。"} for index in range(15)]})
    brief = build_reading_brief(model)
    assert sum(item["title"].startswith("实质分歧") for item in brief["risks"]) == 15


def test_reading_groups_repeated_scope_and_image_gaps_but_keeps_all_affected_pages():
    source = {"editorial": {}, "sections": [], "notices": [
        "资料范围与自动对照：已读取三份财报。", "年报（按报告期从早到晚）：原文。",
        "财报分析：合并利润表尚未完成。", "合并利润表尚未完成。",
        "S01 原件解析缺口：物理页 3：图片区域尚未OCR。", "S01 原件解析缺口：物理页 7：图片区域尚未OCR。"]}
    before = deepcopy(source)
    risks = build_reading_brief(source)["risks"]
    assert len(risks) == 2
    assert sum(item["text"] == "合并利润表尚未完成。" for item in risks) == 1
    assert any("物理页 3、7" in item["text"] for item in risks)
    assert source == before


def test_policy_impairment_language_is_not_displayed_as_an_actual_adverse_event():
    rows = [{"ref": "P1", "module": "附注分析", "category": "原文事项陈述", "topic": "减值政策",
             "conclusion": "具体会计政策和会计估计提示：本期采用的会计处理方法包括计提存货减值。"},
            {"ref": "A1", "module": "附注分析", "category": "原文事项陈述", "topic": "减值变动",
             "conclusion": "信用减值损失变动原因说明：主要为本期应收账款增加导致坏账准备计提增加所致。"}]
    risks = build_reading_brief({"editorial": {}, "sections": [{"rows": rows}]})["risks"]
    assert len(risks) == 1 and "变动原因说明" in risks[0]["text"]


def test_legacy_dimension_warning_survives_when_no_replacement_gap_group_was_built():
    warning = "无法计算：债务到期日存在冲突，尚需复核。"
    model = {"editorial": {"questions": [{"title": "债务到期", "text": warning, "refs": ["D1"]}]},
             "sections": [{"rows": [{"ref": "D1", "module": "财务维度", "category": "待补证据",
                                      "conclusion": warning}]}]}
    risks = build_reading_brief(model)["risks"]
    assert any(item["text"] == warning for item in risks)


def test_financial_reading_prefers_distinct_operating_angles_to_repeated_cumulative_cards():
    core = [{"ref": f"C{i}", "title": title, "text": title, "target_scope": "current_actual"}
            for i, title in enumerate(("收入同比", "归母同比", "扣非同比", "经营现金同比"))]
    repeated = [{"ref": f"D{i}", "title": "扣非归母累计同比", "text": "同一累计变化的另一列示", "target_scope": "derived"}
                for i in range(8)]
    angles = [{"ref": f"M{i}", "title": title, "text": title, "target_scope": "derived"} for i, title in enumerate((
        "应收账款与合同资产的资金占用", "信用减值损益的同期间变化", "毛利率的同期间变化", "经营现金最新单季环比"))]
    sample = {"mode": "financial", "editorial": {"core_findings": core + repeated + angles}, "sections": []}
    before = deepcopy(sample)
    titles = {row["title"] for row in build_reading_brief(sample)["findings"]}
    assert all(row["title"] in titles for row in angles)
    assert sample == before


def test_native_locations_do_not_invent_pdf_pages_for_spreadsheets():
    brief = build_reading_brief(build_report_model(report_fixture("financial")))
    locations = [locator for item in brief["findings"] for locator in item["locators"]]
    assert any("单元格 B2:C2" in value for value in locations)
    assert not any("PDF物理页" in value for value in locations)


def test_locator_preview_represents_each_source_without_losing_evidence_or_reordering_one_source():
    evidence = [{"ref": f"E{index}", "text": f"{source} · 第 {page} 页（PDF物理页） · 原格值 100"}
                for index, (source, page) in enumerate((("S02", 6), ("S02", 3), ("S02", 1),
                                                       ("S01", 6), ("S01", 3), ("S01", 1)), 1)]
    model = {"evidence": evidence}
    before = deepcopy(model)
    refs = [item["ref"] for item in evidence]
    values = _locators(model, refs)
    assert values[:2] == ["S02 · 第 6 页（PDF物理页）", "S01 · 第 6 页（PDF物理页）"]
    assert len(values) == 6 and len(set(values)) == 6
    assert values[2:] == ["S02 · 第 3 页（PDF物理页）", "S02 · 第 1 页（PDF物理页）",
                          "S01 · 第 3 页（PDF物理页）", "S01 · 第 1 页（PDF物理页）"]
    assert _locators(model, refs[:3]) == ["S02 · 第 6 页（PDF物理页）", "S02 · 第 3 页（PDF物理页）",
                                        "S02 · 第 1 页（PDF物理页）"]
    assert model == before
