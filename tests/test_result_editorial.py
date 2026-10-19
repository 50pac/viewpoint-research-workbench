from copy import deepcopy

from test_report_exports import report_fixture

from viewpoint_archive.result_editorial import build_result_editorial, natural_text, reading_result_rows


def result_row(text, **extra):
    return {"模块": "财报分析", "结论分类": "可能变化／待核", "主题": "营业收入", "期间": "2025FY",
            "结论与原文": text, "证据定位": "年报 · PDF物理页 12 · 原格值 -12.5%", "适用范围与缺口": "人民币亿元", **extra}


def test_brief_selects_substance_keeps_uncertainty_and_groups_empty_working_notes():
    rows = [result_row("需结合完整附注判断。", ref="P01"), result_row("需结合原文核查。", ref="P02"),
            result_row("拟回购30—60亿元，尚未执行；条件满足后方可实施。", ref="P03")]
    before = deepcopy(rows)
    brief = build_result_editorial({}, rows)
    assert brief["highlights"][0]["text"] == rows[2]["结论与原文"]
    assert brief["highlights"][0]["category"] == "可能变化／待核"
    assert brief["working_note_count"] == 2
    assert len(brief["questions"]) == 1 and brief["questions"][0]["count"] == 2
    assert rows == before


def test_deduplication_requires_identical_period_unit_institution_and_qualifiers():
    first = result_row("收入为100亿元，仍需核对。", institution="甲证券")
    rows = [first, deepcopy(first), {**first, "institution": "乙证券"}, {**first, "期间": "2025Q3"},
            {**first, "适用范围与缺口": "人民币百万元"}, {**first, "结论与原文": "预计收入为100亿元，仍需核对。"}]
    brief = build_result_editorial({}, rows)
    assert brief["duplicate_count"] == 1 and brief["conclusion_count"] == 5


def test_no_mid_sentence_clipping_of_key_qualifiers_or_original_quotes():
    complete = "预计收入增长12%，前提是海外需求恢复，且尚未实现。"
    long_line = "尚需满足条件" * 200 + "；如条件不成立则计划取消。"
    brief = build_result_editorial({}, [result_row(complete), result_row(long_line)])
    assert brief["highlights"][0]["text"] == complete
    assert all(item["text"] != long_line[:650] for item in brief["highlights"])
    raw = "revenue -12.5%\x00拟实施\ufffd"
    assert natural_text(raw, source_quote=True) == raw
    assert natural_text("revenue -12.5% 2025FY") == "营业收入 -12.5% 2025年全年"
    assert "〔无法识别字符〕" in natural_text(raw)


def test_structured_claim_is_natural_language_without_hiding_values():
    value = "{'metric': 'revenue', 'period': '2025FY', 'value': '-12.50', 'unit': '亿元', 'modality': 'proposed', 'document_id': 'a123'}"
    text = natural_text(value)
    assert all(part in text for part in ("营业收入", "2025年全年", "-12.50", "亿元", "拟议计划"))
    assert "a123" not in text and "{'" not in text


def test_multi_institution_perspectives_remain_source_bound_and_not_voted_true():
    snapshot = report_fixture()
    snapshot["research_synthesis"] = {"mode": "institutional_synthesis", "disagreements": [{
        "id": "d1", "title": "收入预期存在分歧", "period": "2026FY", "conclusion": "甲预计增长，乙预计承压，尚无实际结果判断哪方正确。",
        "institutions": ["甲证券", "乙证券"], "scope": "同公司同期间", "verification_variables": ["核查下一期订单与销量"],
        "observations": [{"institution": "甲证券", "statement": "预计增长10%，以需求恢复为条件。", "published_at": "2026-10-01",
            "quote": {"document_id": "d1", "page": 1, "text": "预计增长10%，以需求恢复为条件。"}},
            {"institution": "乙证券", "statement": "预计持平或承压。", "quote": {"document_id": "d1", "page": 1}}]}]}
    before = deepcopy(snapshot)
    groups = build_result_editorial(snapshot)["research_groups"]
    assert groups[0]["title"] == "机构分歧"
    assert [row["institution"] for row in groups[0]["items"][0]["perspectives"]] == ["甲证券", "乙证券"]
    assert "尚无实际结果" in groups[0]["items"][0]["text"]
    assert groups[0]["items"][0]["follow_up"] == ["核查下一期订单与销量"]
    assert snapshot == before
    snapshot["research_synthesis"]["mode"] = "temporal_comparison"
    assert not build_result_editorial(snapshot)["research_groups"]


def test_single_period_financial_relationship_never_becomes_confirmed_change():
    snapshot = report_fixture("financial")
    snapshot["financial_interpretation"] = {"conclusions": [{"id": "cash", "title": "利润现金含量", "category": "verified_fact",
        "period": "2025FY", "conclusion": "经营现金流为净利润的1.2倍。", "business_meaning": "本期利润具有现金流支撑，不能据此判断未来可持续性。",
        "evidence": [{"document_id": "d1", "physical_page": 1, "raw_value": "120.00"}]}],
        "gaps": [{"title": "偿债期限", "reason": "缺少债务到期结构。"}]}
    brief = build_result_editorial(snapshot)
    assert brief["financial_meaning"][0]["category"] == "已核实财务关系"
    assert "不能据此判断未来可持续性" in brief["financial_meaning"][0]["text"]
    assert any(row["title"] == "偿债期限" for row in brief["questions"])


def test_reading_export_groups_only_empty_notes_full_result_keeps_all():
    rows = [{"ref": "P01", "conclusion": "需结合原文核查。"}, {"ref": "P02", "conclusion": "预计收入增长10%，尚未实现。"}]
    model = {"editorial": {"working_notes": [rows[0]]}, "include_full_excerpts": False}
    assert reading_result_rows(model, rows) == [rows[1]]
    model["include_full_excerpts"] = True
    assert reading_result_rows(model, rows) == rows


def test_procedural_primary_does_not_hide_quantified_source_observations_in_reading():
    row = result_row("全文检索已完成；缺期间时不确认变化。\n原文：拟回购30—60亿元，尚未执行。", ref="T01",
                     _primary_text="全文检索已完成；缺期间时不确认变化。")
    brief = build_result_editorial({}, [row])
    assert not brief["highlights"]
    assert not brief["working_notes"][0]["hide_in_reading"]
    assert reading_result_rows({"editorial": brief, "include_full_excerpts": False}, [{"ref": "T01"}]) == [{"ref": "T01"}]


def test_comprehensive_fact_judgment_has_its_own_label_and_limits():
    snapshot = {"comprehensive_interpretation": {"conclusions": [{"title": "研报利润口径", "category": "verified_fact",
        "conclusion": "研报净利润与财报归母净利润量度不同，暂不能直接判为冲突。", "business_meaning": "应先核清少数股东损益口径。",
        "scope": "仅对本次已保存资料有效", "evidence": []}]}}
    item = build_result_editorial(snapshot, [])["research_groups"][0]["items"][0]
    assert item["category"] == "已核实综合判断"
    assert "暂不能直接判为冲突" in item["text"]

