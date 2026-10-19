"""Exact quotations, source reasons, numeric boundaries and collection exports."""
from copy import deepcopy

from viewpoint_archive.analysis_planning import SelectedExtraction, selected_extraction, source_candidates
from viewpoint_archive.evidence_display import format_formula, format_issue, format_period
from viewpoint_archive.report_exports import report_rows


def test_headers_removed_without_joining_discontinuous_economic_quotes():
    text = "2025年营业收入增长10%。\n证券分析师：某某 S12345678901\n若需求恢复，预计2026年利润增长。\n邮箱 analyst@example.com\n拟回购30—60亿元。"
    rows = source_candidates([{"page": 8, "text": text}])
    assert len(rows) == 3
    assert all(row["text"] in text for row in rows)
    assert not any("S123" in row["text"] or "@" in row["text"] for row in rows)
    assert any(row["text"].startswith("若需求恢复") for row in rows)
    assert any("30—60亿元" in row["text"] for row in rows)


def test_numeric_window_preserves_whole_amount_and_attached_unit():
    text = "收入说明" + "详" * 468 + "123,456,789.12亿元，以上均为附条件计划。"
    rows = source_candidates([{"page": 1, "text": text}])
    assert rows[0]["text"].endswith("123,456,789.12亿元")
    assert all(row["text"] in text for row in rows)
    assert any("以上均为附条件计划" in row["text"] for row in rows)


def test_reasons_must_be_locatable_and_fallback_retains_complete_qualifier():
    text = "营业收入说明如下，若海外订单恢复且汇率稳定，预计2026年营业收入有望增长，不代表已经实现。"
    candidates = source_candidates([{"page": 2, "text": text}])
    selected = {"source_id": "s1", "statement": "非原文概括", "rationale": "因为市场份额扩大",
        "claim": {"kind": "forecast", "subject": "公司整体", "metric": "营业收入", "raw_metric": "营业收入", "period": "2026FY", "measure": "qualitative"}}
    result = SelectedExtraction(narrative=[selected], financial=[], outlook=[], risks=[])
    point = selected_extraction(result, candidates, "doc")["narrative"][0]
    assert point["statement"] == text
    assert "市场份额" not in point["rationale"]
    assert "未单独摘录" in point["rationale"]
    selected["rationale"] = "海外订单恢复且汇率稳定"
    result = SelectedExtraction(narrative=[selected], financial=[], outlook=[], risks=[])
    assert selected_extraction(result, candidates, "doc")["narrative"][0]["rationale"] == selected["rationale"]
    selected["statement"] = "营业收入有望增长"
    result = SelectedExtraction(narrative=[selected], financial=[], outlook=[], risks=[])
    assert selected_extraction(result, candidates, "doc")["narrative"][0]["statement"] == text


def test_formula_suffixes_and_nine_month_period_are_natural():
    from viewpoint_archive.result_editorial import natural_text

    assert format_formula("operating_cash_flow_prior / revenue_current") == "上期经营活动现金流量净额 / 本期营业收入"
    assert format_formula("cash_revenue_ratio * 100") == "经营现金流收入比 * 100"
    assert format_period("2025M") == "2025M"
    assert format_period("2025_9M") == "2025_9M"
    assert format_period("20259M") == "2025年前三季度"
    assert format_issue("budget_exhausted: 已用满12次模型尝试") == "本任务的模型尝试次数已用完: 已用满12次模型尝试"
    assert "ValueError" not in format_issue("ValueError: 期间校验未通过")
    assert natural_text("两家对2026FY的预测，与20259M实际数不同。") == "两家对2026年全年的预测，与2025年前三季度实际数不同。"
    assert natural_text("原表2026FY", source_quote=True) == "原表2026FY"


def test_new_interpretations_export_separately_and_keep_source_qualifiers():
    quote = {"document_id": "a", "page": 1, "text": "若需求改善，预计归母净利润为206亿元。"}
    snapshot = {"research_collection_result": {"findings": [{"id": "r1-f1", "category": "possible_judgment",
        "new": {"topic": "归母净利润", "statement": quote["text"], "quote": quote}}]},
        "financial_interpretation": {"conclusions": [{"title": "现金支撑", "category": "verified_fact", "conclusion": "经营现金流超过合并净利润。",
            "calculations": [{"formula": "cash_profit_ratio", "display_value": "130.00%"}], "evidence": [quote]}]},
        "research_synthesis": {"mode": "cross_institution", "disagreements": [{"title": "盈利预测", "conclusion": "两家机构预测存在分歧。",
            "sources": [{"institution": "甲机构", "published_at": "2026-01-01", "quote": quote}], "verification_variables": ["实际订单"]}]},
        "comprehensive_interpretation": {"conclusions": [{"title": "证据裁决", "category": "verified_fact", "conclusion": "一方取得历史依据，未证明未来实现。", "evidence": [quote]}]}}
    before = deepcopy(snapshot)
    rows = report_rows(snapshot, presentation=True)
    assert {r["模块"] for r in rows} == {"多篇研报单篇核验", "财务关系研判", "机构观点综合", "综合证据研判"}
    assert not any(row["模块"] == "研报对比" for row in rows)
    institution = next(row for row in rows if row["_kind"] == "institution_synthesis")
    assert quote["text"] in institution["结论与原文"] and "甲机构" in institution["结论与原文"]
    assert institution["结论分类"] == "机构分歧"
    assert "实际订单" in institution["适用范围与缺口"]
    assert "130.00%" in next(r for r in rows if r["模块"] == "财务关系研判")["适用范围与缺口"]
    assert snapshot == before


def test_multi_report_chart_budget_covers_sources_before_second_page(tmp_path):
    import hashlib

    import pdfplumber
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.cidfonts import UnicodeCIDFont
    from reportlab.pdfgen import canvas

    from viewpoint_archive.chart_analysis import prepare_charts, verify_chart_sources
    from viewpoint_archive.domain import Document, DocumentMeta, Page, text_digest

    pdfmetrics.registerFont(UnicodeCIDFont("STSong-Light"))
    (tmp_path / "sources").mkdir()
    docs = []
    for index in range(3):
        path = tmp_path / f"broker-{index}.pdf"
        drawing = canvas.Canvas(str(path), pagesize=(400, 500))
        for page in range(3):
            drawing.setFont("STSong-Light", 11)
            drawing.drawString(35, 420, f"图{page+1}：机构{index}收入趋势")
            drawing.drawString(35, 380, "10%")
            drawing.drawString(35, 300, "资料来源：公司公告")
            drawing.showPage()
        drawing.save()
        digest = hashlib.sha256(path.read_bytes()).hexdigest()
        (tmp_path / "sources" / f"{digest}.pdf").write_bytes(path.read_bytes())
        with pdfplumber.open(path) as pdf:
            pages = [Page(number=i+1, text=page.extract_text(), status="text") for i, page in enumerate(pdf.pages)]
        docs.append(Document(id=f"doc{index}", sha256=digest, text_sha256=text_digest(pages), pages=pages,
            meta=DocumentMeta(company="合成测试公司", title=f"机构{index}测试", institution=f"合成机构{index}",
                kind="report", published_at=None), acquired_at="2026-10-19", parser="synthetic-test"))
    review = prepare_charts(tmp_path, docs)
    assert len(review["images"]) == 4
    assert {row["document_id"] for row in review["images"]} == {d.id for d in docs}
    assert {(row["document_id"], row["page"]) for row in review["images"]} >= {(d.id, 1) for d in docs}
    assert len(review["omitted"]) == 5
    verify_chart_sources(tmp_path, review, {d.id: d for d in docs})


def test_highlights_share_only_explicit_source_fact_identity_without_removing_results():
    from viewpoint_archive.result_editorial import build_result_editorial

    rows = [{"模块": "机构观点综合", "结论分类": "机构分歧", "主题": "归母净利润", "期间": "2026FY",
             "结论与原文": "两机构预测差1.747亿元。", "证据定位": "同两份原文", "适用范围与缺口": "预测",
             "_highlight_identity": "institution-source:synthesis-1"}]
    rows.append({**rows[0], "模块": "综合证据研判", "结论分类": "已核实事实",
        "结论与原文": "两机构预测差1.747亿元。只确认原文分歧。"})
    rows.append({**rows[0], "期间": "2027FY", "_highlight_identity": "institution-source:synthesis-2"})
    brief = build_result_editorial({}, rows)
    assert len(brief["highlights"]) == 2
    assert len(brief["conclusions"]) == 3 and brief["original_count"] == 3
