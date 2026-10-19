import io
from copy import deepcopy

import pdfplumber

import viewpoint_archive.report_pdf_template as template
from viewpoint_archive.report_pdf_template import render_pdf


def presentation_fixture():
    refs = [f"E{index:03d}" for index in range(1, 8)]
    return {
        "title": "研报对比分析", "company": "示例股份", "subtitle": "两期同口径比较",
        "status_label": "部分完成", "partial": True, "run_id": "report-model-test", "version": 2,
        "template_version": "presentation-v1", "metadata": ["历史截止日：2026-09-30"],
        "counts": [{"label": "已确认变化", "count": 1}, {"label": "可能变化／待核", "count": 1}],
        "summary": [{"ref": "C01", "title": "收入增长", "text": "实际收入同比增长10%，拟回购30-60亿元仍为计划。",
                     "category": "已确认变化"}],
        "sections": [{"key": "confirmed", "title": "已确认变化", "intro": "历史实际与预测分别阅读。", "rows": [
            {"ref": "C01", "module": "财务事实", "category": "已确认变化", "topic": "营业收入",
             "period": "2025FY", "conclusion": "年度收入同比增长10%。", "evidence_refs": refs,
             "scope": "年度同口径；不代表因果解释已核实。"}]}],
        "topics": [{"ref": "T01", "module": "重要主题", "topic": "回购", "category": "已识别未配对",
                    "conclusion": "拟回购30-60亿元。", "evidence_refs": ["E001"], "scope": "计划未等于已执行。"}],
        "charts": {"summary": {"catalogued_charts": 3, "charts_read": 2,
                                  "charts_latest_endpoint_supported": 1},
                   "rows": [{"图表标题": "年度收入", "最新期间": "2025FY", "最新端点支撑": "有"}],
                   "scope_note": "仅最新端点得到支持，较早年份未完成核验。"},
        "sources": [{"ref": "S01", "title": "年度财务表 <未修改>", "company": "示例股份",
                     "institution": "公司公告", "published_at": "2026-03-31", "source_url": "https://example.test/a?x=1&y=2",
                     "sha256": "a" * 64, "aliases": ["source-1"], "gaps": ["C3公式无缓存值"]}],
        "evidence": [{"ref": ref, "text": f"S01 · 工作表 利润表 · 单元格 B{index}:C{index}"}
                     for index, ref in enumerate(refs, 1)],
        "scopes": [], "notices": ["图表读取超时，保留已完成范围。"],
    }


def pdf_text(data):
    with pdfplumber.open(io.BytesIO(data)) as document:
        return "\n".join(page.extract_text() or "" for page in document.pages), document.pages.__len__()


def test_pdf_has_bookmarked_sections_full_evidence_and_native_locators():
    model = presentation_fixture()
    before = deepcopy(model)
    data = render_pdf(model)
    text, count = pdf_text(data)
    assert model == before
    assert count >= 6
    assert "部分完成" in text
    assert "拟回购30-60亿元" in text
    assert "工作表 利润表" in text
    assert "单元格 B7:C7" in text
    assert "E007" in text and "另 4 项见附录" in text
    assert "C3公式无缓存值" in text
    assert "年度同口径；不代表因果解释已核实。" in text
    assert "图表读取超时" in text
    assert "阅读导航与分析口径" in text
    assert "图表核验覆盖" in text
    with pdfplumber.open(io.BytesIO(data)) as document:
        outlines = list(document.doc.get_outlines())
        assert len(outlines) >= 6
        # TOC is populated by a second layout pass, not a placeholder.
        assert "Placeholder" not in (document.pages[1].extract_text() or "")


def test_empty_legacy_model_remains_readable_and_does_not_claim_all_passed():
    text, _ = pdf_text(render_pdf({"run_id": "legacy", "version": 1}))
    assert "尚无可展示的结论摘要" in text
    assert "没有可展示的图表核验明细" in text
    assert "未将无记录解释为零差异或全部通过" in text
    assert "未登记独立证据索引" in text


def test_single_oversized_row_splits_without_truncation_and_escapes_source_markup():
    model = presentation_fixture()
    model["sections"][0]["rows"][0]["conclusion"] = (
        '<b>原文标签</b>& 未升级计划。\x00' + "超长正文仍须完整保留。" * 600 + "正文最后一句END"
    )
    model["evidence"][0]["text"] = "超长证据定位 " + "原格与限定条件完整保存。" * 400 + "证据最后一句FINAL"
    data = render_pdf(model)
    text, count = pdf_text(data)
    assert count > 10
    assert "<b>原文标签</b>&" in text
    assert "正文最后一句END" in text
    assert "证据最后一句FINAL" in text
    with pdfplumber.open(io.BytesIO(data)) as document:
        assert all((page.extract_text() or "").count("主题与期间") <= 1 for page in document.pages)


def test_long_original_is_rendered_once_in_full_width_appendix_and_body_uses_display_text():
    model = presentation_fixture()
    long_original = "完整引文BEGIN" + "拟定计划并非执行结果，所有限定条件仍保留。" * 250 + "完整引文END"
    model["sections"][0]["rows"][0]["conclusion"] = long_original
    model["sections"][0]["rows"][0]["display_conclusion"] = "年度收入同比增长10%。完整原文见 L001。"
    model["topics_title"] = "重要主题与原文限定词"
    model["excerpts"] = [{"ref": "L001", "refs": ["C01", "T01"], "text": long_original}]
    text, _ = pdf_text(render_pdf(model))
    assert "完整原文见 L001" in text
    assert "重要主题与原文限定词" in text
    assert "附录 C 长原文与完整节选" in text
    assert text.count("完整引文BEGIN") == 1
    assert text.count("完整引文END") == 1


def test_cid_fallback_remains_available_without_any_local_font_files(monkeypatch):
    monkeypatch.setattr(template, "_FONT_NAMES", None)
    monkeypatch.setattr(template.Path, "is_file", lambda path: False)
    text, _ = pdf_text(render_pdf({"company": "跨平台示例", "run_id": "portable", "version": 1}))
    assert template._FONT_NAMES == ("STSong-Light", "STSong-Light")
    assert "跨平台示例" in text


def test_cover_uses_actual_selected_materials_and_single_is_not_a_fake_comparison():
    model = presentation_fixture()
    model["materials"] = [{"ref": "S01", "label": "主财报", "title": "2025年年度报告",
                            "published_at": "2026-03-31", "institution": "示例股份"}]
    with pdfplumber.open(io.BytesIO(render_pdf(model))) as document:
        cover = document.pages[0].extract_text() or ""
        assert "主财报" in cover and "2025年年度报告" in cover
        assert "旧研报" not in cover and "新研报" not in cover
        assert "研究摘要" in cover and "拟回购30-60亿元" in cover
        assert "阅读导航与分析口径" in (document.pages[1].extract_text() or "")


def test_reading_edition_keeps_conclusions_excerpt_index_and_count_without_mutating_originals():
    model = presentation_fixture()
    original = "唯一原文BEGIN：拟回购30-60亿元，附条件且尚未执行。" * 31 + "唯一原文END"
    model["sections"][0]["rows"][0]["conclusion"] = original
    model["sections"][0]["rows"][0]["display_conclusion"] = "年度收入同比增长10%。完整原文见 L001。"
    model["excerpts"] = [{"ref": "L001", "refs": ["C01", "T01"], "text": original}]
    model["include_full_excerpts"] = False
    before = deepcopy(model)
    reading_text, _ = pdf_text(render_pdf(model))
    assert model == before
    assert "年度收入同比增长10%" in reading_text
    assert "L001" in reading_text and "C01、T01" in reading_text
    assert str(len(original)) in reading_text
    assert "唯一原文BEGIN" not in reading_text and "唯一原文END" not in reading_text
    assert "阅读版收起长原文" in reading_text
    assert "JSON/原件核查" in reading_text
    model["include_full_excerpts"] = True
    complete_text, _ = pdf_text(render_pdf(model))
    assert "唯一原文BEGIN" in complete_text and "唯一原文END" in complete_text
