"""Presentation guards: fewer repeated cards must never raise evidence status."""
import io
import json
import zipfile
from copy import deepcopy
from xml.etree import ElementTree as ET

import pypdfium2 as pdfium
from test_core_findings import conclusion, snapshot, value

from viewpoint_archive.reading_brief import build_reading_brief, reading_metrics
from viewpoint_archive.report_exports import export_report, report_rows
from viewpoint_archive.report_presentation import build_report_model
from viewpoint_archive.result_editorial import build_result_editorial


def arithmetic_snapshot():
    inputs = [value("parent_profit", "2026", "100"), value("parent_profit_ex_nonrecurring", "2026", "80", page=4)]
    row = {"id": "dimension-observation", "title": "归母非经常损益净贡献", "category": "possible_change",
           "status": "calculated", "conclusion": "本期归母非经常损益净贡献为20.00元。",
           "filing_id": "688981-2026H1", "inputs": inputs,
           "scope": "经营原因和非经常损益明细尚待核实。"}
    sample = snapshot([row])
    sample["financial_result"]["reports"][0]["dimensions"] = {"dimensions": [
        {"key": "nonrecurring_parent_profit", "name": row["title"], "status": "calculated",
         "conclusion": row["conclusion"], "inputs": deepcopy(inputs), "result": "20.00",
         "formula": "归母净利润-扣非归母净利润", "limitations": ["不能自动认定全部不可持续。"]}]}
    return sample


def test_same_arithmetic_gets_one_pending_card_with_both_original_boundaries():
    sample = arithmetic_snapshot()
    before = deepcopy(sample)
    model = build_report_model(sample)
    result = model["editorial"]
    assert len(result["core_findings"]) == 1
    item = result["core_findings"][0]
    assert item["category"] == "可能变化／待核" and item["target_scope"] == "unresolved"
    assert set(item["semantic_states"]) == {"可能变化／待核", "已计算核验"}
    assert len(item["related_refs"]) == 2
    assert "计算成立不提升待核判断" in item["scope"]
    assert "不能自动认定全部不可持续" in item["scope"]
    assert result["finding_counts"]["core_total"] == 0
    assert result["finding_counts"]["duplicate_corroborations"] == 1
    brief = build_reading_brief(model)
    cards = [item for item in brief["findings"] if item["title"] == "归母非经常损益净贡献"]
    assert len(cards) == 1 and len(cards[0]["related_refs"]) == 2
    assert len(result["highlights"]) == 1
    assert len(report_rows(sample)) == 2 and sample == before
    assert json.loads(export_report(sample, "json")) == sample


def test_arithmetic_different_source_amount_or_scope_is_not_collapsed():
    for field, changed in (("pdf_sha256", "other-original"), ("amount_cny", "79"), ("scope", "parent_company")):
        sample = arithmetic_snapshot()
        sample["financial_result"]["reports"][0]["dimensions"]["dimensions"][0]["inputs"][1][field] = changed
        result = build_result_editorial(sample)
        assert len(result["core_findings"]) == 2
        assert result["finding_counts"]["duplicate_corroborations"] == 0


def test_balance_total_counterpart_is_a_reconciliation_not_an_extra_operating_finding():
    sample = snapshot([conclusion("total_assets"), conclusion("liabilities_equity_total")])
    before = deepcopy(sample)
    result = build_result_editorial(sample)
    assert result["finding_counts"]["core_total"] == 1
    assert result["finding_counts"]["reconciliation"] == 1
    assert len(result["core_findings"]) == 2 and len(report_rows(sample)) == 2
    assert sample == before


def legacy_snapshot():
    sample = snapshot([])
    sample.update(legacy=True, legacy_kind="financial_analysis")
    sample["financial_result"]["reports"][0]["analysis"] = {"angles": [
        {"name": "收入增长", "status": "observed", "conclusion": "营业收入较上年增加3.260063E+9元，列示变化率2.55%。",
         "observation_ids": ["prior", "current"], "next_checks": ["经济可比性仍待核实。"]},
        {"name": "偿债与流动性", "status": "needs_evidence", "conclusion": "缺少债务到期结构，暂不能判断偿债能力。"}],
        "comparisons": [{"prior": {**value("revenue", "2025", "100"), "observation_id": "prior"},
                         "current": {**value("revenue", "2026", "120"), "observation_id": "current"}}]}
    return sample


def test_legacy_angles_return_as_observations_with_explicit_status_overview():
    sample = legacy_snapshot()
    before = deepcopy(sample)
    model = build_report_model(sample)
    assert model["summary"] and "3,260,063,000元" in model["summary"][0]["text"]
    assert {row["label"]: row["count"] for row in model["counts"]} == {
        "原记录列示观察": 1, "原记录已计算维度": 0, "原记录待补条目": 1}
    brief = build_reading_brief(model)
    assert reading_metrics(brief) == model["counts"]
    assert len(brief["findings"]) == 1
    assert brief["findings"][0]["bucket"] == "历史记录列示观察"
    assert "未重新核实经济可比性" in brief["findings"][0]["scope"]
    assert brief["counts"]["core_total"] == 0
    assert sample == before


def test_legacy_reading_exports_show_saved_state_and_amount_without_recertification():
    sample = legacy_snapshot()
    html = export_report(sample, "html", profile="reading").decode()
    with zipfile.ZipFile(io.BytesIO(export_report(sample, "docx", profile="reading"))) as archive:
        word = "".join(ET.fromstring(archive.read("word/document.xml")).itertext())
    with pdfium.PdfDocument(export_report(sample, "pdf", profile="reading")) as pdf:
        texts = []
        for index in range(len(pdf)):
            page = pdf[index]
            textpage = page.get_textpage()
            texts.append(textpage.get_text_bounded())
            textpage.close()
            page.close()
        text = "\n".join(texts)
    for rendered in (html, word, text):
        assert "原记录列示观察" in rendered and "原记录待补条目" in rendered
        assert "3,260,063,000元" in rendered and "偿债" in rendered
        assert "未重新核实经济可比性" in rendered


def test_legacy_without_source_identity_keeps_an_explicit_open_gap():
    sample = legacy_snapshot()
    sample.pop("sources")
    brief = build_reading_brief(build_report_model(sample))
    assert any(item["title"] == "旧资料来源信息待补" and "原格指纹" in item["text"] for item in brief["risks"])


def test_verified_disclosure_is_readable_but_does_not_become_confirmed_change():
    sample = snapshot([])
    sample["critical_topic_review"] = {"topics": [{"label": "股份回购", "status": "identified_unpaired", "disclosures": [
        {"id": "disclosed-plan", "side": "new", "status": "reported_disclosure", "metric": "回购金额",
         "value": "30", "upper": "60", "unit": "亿元", "modality": "proposed",
         "conclusion": "新研报原文披露拟回购30—60亿元，执行情况尚未核实。",
         "quote": {"document_id": "d1", "physical_page": 2, "text": "拟回购30—60亿元"},
         "scope": "仅核实研报原文披露。", "unresolved": ["尚缺旧研报对应条款。"]}]}]}
    before = deepcopy(sample)
    model = build_report_model(sample)
    brief = build_reading_brief(model)
    item = next(item for item in brief["findings"] if "拟回购30—60亿元" in item["text"])
    assert item["category"] == "研报原文披露" and item["bucket"] == "研报原文披露"
    assert "不等于实际发生" in item["scope"]
    assert brief["counts"]["core_total"] == 0 and brief["counts"]["reported_disclosure"] == 1
    assert sample == before


def test_chart_version_difference_survives_reading_brief_in_comparison_and_single_modes():
    from test_chart_pending_review import version_difference_snapshot

    for single in (False, True):
        sample = version_difference_snapshot()
        if single:
            sample["single_report_result"] = {"findings": []}
        before = deepcopy(sample)
        model = build_report_model(sample)
        brief = build_reading_brief(model)
        pending = next(item for item in brief["risks"] if "来源版本差异待核" in item["text"])
        assert "29.00%" in pending["text"] and "29.1%" in pending["text"]
        assert "不能直接归因为模型误读" in pending["text"]
        assert sample == before


def test_disclosure_summary_keeps_dividend_plan_and_buyback_despite_many_dividend_rows():
    sample = snapshot([])
    def disclosure(metric, amount, *, period="", modality="reported", upper=None):
        return {"id": metric + str(amount) + period, "side": "new", "status": "reported_disclosure",
                "metric": metric, "value": str(amount), "upper": upper, "period": period, "unit": "%",
                "modality": modality, "conclusion": f"{period or '年度未知'}原文列示{amount}{'—' + str(upper) if upper else ''}；计划尚未完成。",
                "quote": {"document_id": "d1", "physical_page": 2, "text": str(amount)}}
    dividends = [disclosure("dividend_payout_ratio", 55),
                 disclosure("dividend_payout_ratio", 58, period="2026", modality="planned_or_forecast"),
                 disclosure("dividend_payout_ratio", 60, period="2027", modality="planned_or_forecast"),
                 disclosure("dividend_payout_ratio", 60, period="2028", modality="planned_or_forecast"),
                 disclosure("dividend_yield", 5.2), disclosure("dividend_yield", 5),
                 disclosure("dividend_per_share", .8867)]
    sample["critical_topic_review"] = {"topics": [
        {"label": "分红与股东回报", "disclosures": dividends},
        {"label": "股份回购", "disclosures": [disclosure("buyback_budget", 30, modality="proposed", upper=60)]}]}
    before = deepcopy(sample)
    model = build_report_model(sample)
    brief = build_reading_brief(model)
    cards = [row for row in brief["findings"] if row["bucket"] == "研报原文披露"]
    assert len(cards) == 2
    assert any("2026原文列示58" in row["text"] for row in cards)
    assert any("30—60" in row["text"] for row in cards)
    assert any("30—60" in row["text"] for row in model["editorial"]["highlights"])
    assert not any("55" in row["text"] for row in cards)
    rows = report_rows(sample)
    assert any("2027原文列示60" in row["结论与原文"] for row in rows)
    assert any("2028原文列示60" in row["结论与原文"] for row in rows)
    assert sample == before and brief["counts"]["core_total"] == 0


def test_latest_report_disclosure_wins_over_an_older_plan_in_summary_only():
    from viewpoint_archive.result_editorial import select_disclosure_highlights

    old = {"ref": "old", "metric": "dividend_payout_ratio", "title": "分红规划", "modality": "planned_or_forecast",
           "period": "2025", "disclosure_side": "old"}
    new = {**old, "ref": "new", "period": "2026", "disclosure_side": "new"}
    assert select_disclosure_highlights([old, new], limit=1) == [new]


def same_title_collection(*, equal_values=False):
    title = "示例公司2026年研究报告"
    sample = {"id": "same-title-collection", "status": "completed", "mode": "research", "company": {"name": "示例公司"},
              "analysis_spec": {"report_document_ids": ["a", "b"]}, "research_collection_result": {"findings": []},
              "sources": {key: {"title": title, "institution": institution, "sha256": key * 64, "format": "pdf"}
                          for key, institution in (("a", "甲证券"), ("b", "乙证券"))}}
    disclosures = []
    for key, institution, amount in (("a", "甲证券", "30"), ("b", "乙证券", "30" if equal_values else "60")):
        disclosures.append({"id": key, "side": "new", "metric": "buyback_budget", "value": amount, "unit": "亿元",
            "status": "reported_disclosure", "institution": institution,
            "quote": {"document_id": key, "physical_page": 1, "text": "拟回购" + amount + "亿元"},
            "conclusion": "本篇研报披露拟回购" + amount + "亿元。"})
    sample["critical_topic_review"] = {"review_mode": "collection", "topics": [
        {"label": "股份回购", "status": "identified_unpaired", "disclosures": disclosures}]}
    return sample


def test_same_title_different_institutions_bind_source_numbers_by_document_not_title():
    sample = same_title_collection()
    before = deepcopy(sample)
    model = build_report_model(sample)
    rows = [row for row in model["topics"] if row["module"] == "重要主题披露"]
    evidence = {row["ref"]: row["text"] for row in model["evidence"]}
    assert evidence[rows[0]["evidence_refs"][0]].startswith("S01 · ")
    assert evidence[rows[1]["evidence_refs"][0]].startswith("S02 · ")
    assert rows[0]["evidence_refs"] != rows[1]["evidence_refs"]
    assert "示例公司2026年研究报告" in evidence[rows[1]["evidence_refs"][0]]
    assert model["editorial"]["finding_counts"]["core_total"] == 0 and sample == before


def test_same_title_same_amount_from_two_institutions_does_not_merge_their_evidence():
    sample = same_title_collection(equal_values=True)
    result = build_result_editorial(sample)
    cards = [row for row in result["core_findings"] if row["fact_kind"] == "disclosure"]
    assert len(cards) == 2
    assert result["finding_counts"]["duplicate_corroborations"] == 0


def test_source_sha_overrides_inherited_document_and_unknown_sha_stays_unbound_in_reports():
    sample = same_title_collection()
    disclosure = sample["critical_topic_review"]["topics"][0]["disclosures"][0]
    disclosure["quote"]["pdf_sha256"] = "b" * 64
    bound = report_rows(sample, presentation=True)[0]["证据定位"]
    assert bound.startswith("S02 · ") and "S01" not in bound
    disclosure["quote"]["pdf_sha256"] = "f" * 64
    unbound = report_rows(sample, presentation=True)[0]["证据定位"]
    assert "指纹未匹配" in unbound and "S01" not in unbound and "S02" not in unbound


def test_unregistered_identity_with_an_identical_title_is_never_guessed():
    sample = same_title_collection()
    disclosure = sample["critical_topic_review"]["topics"][0]["disclosures"][0]
    disclosure["quote"].update(document_id="missing", title=sample["sources"]["a"]["title"])
    model = build_report_model(sample)
    text = model["evidence"][0]["text"]
    assert "身份未绑定" in text and not text.startswith(("S01", "S02"))


def test_single_and_collection_disclosures_do_not_imply_a_before_after_pair():
    for mode in ("single", "collection"):
        sample = same_title_collection()
        review = sample["critical_topic_review"]
        review["review_mode"] = mode
        topic = review["topics"][0]
        topic["observations"] = {"old": [], "new": [{"quote": {"document_id": "a", "physical_page": 1, "text": "拟回购30亿元"}}]}
        rows = report_rows(sample)
        scopes = [row["适用范围与缺口"] for row in rows if row["模块"] == "重要主题披露"]
        assert scopes and all("该研报原文披露" in scope and "新研报" not in scope for scope in scopes)
        text = next(row["结论与原文"] for row in rows if row["模块"] == "重要主题")
        assert "该研报已识别原文" in text and "新研报" not in text
        assert build_result_editorial(sample)["finding_counts"]["core_total"] == 0


def test_forecast_of_a_balance_total_keeps_forecast_scope_instead_of_reconciliation():
    from viewpoint_archive.core_findings import build_core_findings

    sample = snapshot([])
    items = [{"ref": "forecast", "module": "研报对比", "category": "已确认变化", "title": "负债权益预测修订",
              "text": "2026年上半年负债权益预测由100变为120。",
              "meta": {"fact_kind": "forecast", "metric": "liabilities_equity_total", "period": "2026H1", "endpoint": "2026-06-30"}}]
    before = deepcopy(items)
    result = build_core_findings(sample, items)
    assert result["counts"]["current_forecast"] == result["counts"]["core_total"] == 1
    assert result["counts"]["reconciliation"] == 0
    assert items == before
