import copy
import csv
import io
import json

import pdfplumber
import pytest

from viewpoint_archive.exports import (
    can_revise_snapshot,
    claim_summary,
    export_csv,
    export_json,
    export_pdf,
    is_atomic_snapshot,
    number_summary,
    snapshot_format_note,
)


@pytest.fixture
def snapshot():
    quote = {
        "document_id": "report-old", "page": 3, "text": "收入增长<10% & 利润改善>",
        "start": 10, "end": 30, "source_sha256": "a" * 64, "text_sha256": "b" * 64,
    }
    return {
        "id": "run-中文-001", "status": "partial", "stage": "evidence",
        "old_document_id": "report-old", "new_document_id": "report-new",
        "created_at": "2026-10-13T12:00:00+08:00", "model": "test-fixture",
        "coverage": {"old": {"pages": 4, "total": 8, "complete": False}},
        "budget_used": 3, "errors": ["部分页面尚未抽取"], "limitations": ["本地库模式，官网补查未实现"],
        "sources": {"report-old": {
            "title": "2024年报点评：下半年国内外收入加速增长，四季度盈利受业务整合等扰动",
            "company": "海尔智家", "institution": "国信证券", "published_at": "2025-03-31",
            "source_url": "https://pdf.dfcfw.com/pdf/H3_AP202504011649838067_1.pdf?1743520742000.pdf=",
            "sha256": "a" * 64, "text_sha256": "b" * 64, "parser": "test-fixture",
            "acquired_at": "2026-10-13T12:00:00+08:00",
        }},
        "export_provenance": {"snapshot_sha256": "c" * 64},
        "findings": [{
            "id": "finding-1", "kind": "changed", "explanation": "盈利判断转为更乐观，仍需复核。",
            "old": {"topic": "利润", "statement": "利润预计稳定", "rationale": "成本下降"},
            "new": {"topic": "利润", "statement": "利润预计改善", "rationale": "海外增长"},
            "quotes": [quote], "number": {"status": "incomparable", "reason": "口径不明或不同"},
            "questions": ["增长来自哪些地区？"], "verification": "quoted",
            "evidence": [{"side": "new", "status": "insufficient", "explanation": "缺少截至当时的地区数据。",
                          "citations": [], "follow_up": ["补充同期定期报告"]}],
            "correction": "请区分集团与海外口径。",
        }],
    }


@pytest.mark.parametrize("exporter", [export_json, export_csv, export_pdf])
def test_exports_leave_original_snapshot_unchanged(snapshot, exporter):
    original = copy.deepcopy(snapshot)
    assert exporter(snapshot)
    assert snapshot == original


def test_json_retains_the_entire_snapshot(snapshot):
    result = export_json(snapshot)
    assert "盈利判断".encode() in result
    assert json.loads(result) == snapshot


def test_csv_has_excel_readable_chinese_and_exact_citations(snapshot):
    result = export_csv(snapshot)
    assert result.startswith(b"\xef\xbb\xbf")
    rows = list(csv.DictReader(io.StringIO(result.decode("utf-8-sig"))))
    assert len(rows) == 1
    assert rows[0]["状态"] == "部分完成"
    assert rows[0]["新观点"] == "利润预计改善"
    assert json.loads(rows[0]["原文引用"]) == snapshot["findings"][0]["quotes"]
    assert json.loads(rows[0]["错误"]) == snapshot["errors"]


def test_empty_run_csv_retains_failure_metadata(snapshot):
    snapshot["findings"] = []
    rows = list(csv.DictReader(io.StringIO(export_csv(snapshot).decode("utf-8-sig"))))
    assert len(rows) == 1
    assert rows[0]["快照ID"] == snapshot["id"]
    assert json.loads(rows[0]["错误"]) == snapshot["errors"]


def test_pdf_has_readable_chinese_and_escaped_source_text(snapshot):
    result = export_pdf(snapshot)
    assert result.startswith(b"%PDF-")
    with pdfplumber.open(io.BytesIO(result)) as document:
        assert len(document.pages) >= 1
        text = "\n".join(page.extract_text() or "" for page in document.pages)
    assert "观点变迁档案" in text
    assert "证据不足" in text
    assert "第 3 页" in text
    assert "收入增长<10% & 利润改善>" in text
    assert "部分页面尚未抽取" in text


def test_long_pdf_can_split_across_pages(snapshot):
    snapshot["findings"] = [copy.deepcopy(snapshot["findings"][0]) for _ in range(10)]
    for index, finding in enumerate(snapshot["findings"]):
        finding["id"] = f"finding-{index}"
        finding["quotes"][0]["text"] = "这是一段需要保留完整的研报原文。" * 40
    with pdfplumber.open(io.BytesIO(export_pdf(snapshot))) as document:
        assert len(document.pages) > 1
        text = "\n".join(page.extract_text() or "" for page in document.pages)
        assert "人工纠正" in text and "引用来源目录" in text


def test_completed_service_status_is_recognized(snapshot):
    snapshot["status"] = "completed"
    rows = list(csv.DictReader(io.StringIO(export_csv(snapshot).decode("utf-8-sig"))))
    assert rows[0]["状态"] == "处理完成"
    with pdfplumber.open(io.BytesIO(export_pdf(snapshot))) as document:
        text = "\n".join(page.extract_text() or "" for page in document.pages)
    assert "本记录包含未完成的工作" not in text


def pdf_text(snapshot):
    with pdfplumber.open(io.BytesIO(export_pdf(snapshot))) as document:
        return "\n".join(page.extract_text() or "" for page in document.pages)


def test_unverified_value_bindings_never_become_revision_calculations(snapshot):
    snapshot["schema_version"] = 2
    number = {"status": "needs_source_review", "proposed_old": "100", "proposed_new": "125",
              "unit": "亿元", "reason": "指标、年份与数值对应关系尚未经核验。"}
    snapshot["findings"][0]["number"] = number
    original = copy.deepcopy(snapshot)
    text = pdf_text(snapshot)
    assert "数值对应关系待复核，暂不计算修订幅度" in text
    assert "旧报告 100" in text and "新报告 125" in text
    assert "修订比例" not in text and "差额" not in text
    row = next(csv.DictReader(io.StringIO(export_csv(snapshot).decode("utf-8-sig"))))
    assert "数值对应关系待复核，暂不计算修订幅度" in row["数值说明"]
    assert json.loads(row["数字比较"]) == number
    assert snapshot == original


@pytest.mark.parametrize("schema_version", [None, 1])
def test_legacy_computation_is_labeled_and_not_presented_as_formal_result(snapshot, schema_version):
    if schema_version is not None:
        snapshot["schema_version"] = schema_version
    number = {"status": "computed", "old": "100", "new": "125", "unit": "亿元",
              "difference": "25", "percent": "25"}
    snapshot["findings"][0]["number"] = number
    original = copy.deepcopy(snapshot)
    text = pdf_text(snapshot)
    assert "早期试验计算，数值对应关系未经核验" in text
    assert "旧版候选原值" in text
    assert "修订比例" not in text and "差额" not in text
    row = next(csv.DictReader(io.StringIO(export_csv(snapshot).decode("utf-8-sig"))))
    assert "早期试验计算，数值对应关系未经核验" in row["数值说明"]
    assert json.loads(row["数字比较"]) == number  # Frozen history is preserved for audit.
    assert snapshot == original


def test_pending_correction_keeps_previous_details_separate_from_current_values(snapshot):
    previous = copy.deepcopy(snapshot["findings"][0])
    previous["number"] = {"status": "computed", "old": "100", "new": "125", "unit": "亿元",
                          "difference": "25", "percent": "25"}
    finding = snapshot["findings"][0]
    # A saved pending record must not display stale or partly revised fields as accepted replacements.
    finding.update({"review_status": "pending", "previous_version": previous})
    snapshot["schema_version"] = 2
    original = copy.deepcopy(snapshot)
    row = next(csv.DictReader(io.StringIO(export_csv(snapshot).decode("utf-8-sig"))))
    assert row["旧观点"] == "" and row["新观点"] == "" and row["数值说明"] == ""
    assert json.loads(row["追问"]) == [] and json.loads(row["证据核查"]) == []
    assert json.loads(row["旧版记录"]) == previous
    assert "早期试验计算" in row["旧版数值说明"]
    text = pdf_text(snapshot)
    assert "当前没有更新后的观点结果" in text
    assert "纠正前旧版，仅供对照，非当前结果" in text
    assert "旧版旧研报观点" in text and "利润预计稳定" in text
    assert "早期试验计算，数值对应关系未经核验" in text
    assert "修订比例" not in text
    assert snapshot == original


def test_current_schema_computation_is_rendered_without_recalculation():
    number = {"status": "computed", "old": "100", "new": "125", "unit": "亿元",
              "difference": "25", "percent": "25"}
    assert "修订比例 25%" in number_summary(number, schema_version=2)


def test_exports_preserve_source_directory_and_snapshot_provenance(snapshot):
    original = copy.deepcopy(snapshot)
    row = next(csv.DictReader(io.StringIO(export_csv(snapshot).decode("utf-8-sig"))))
    assert json.loads(row["来源目录"]) == snapshot["sources"]
    assert json.loads(row["导出校验"]) == snapshot["export_provenance"]
    assert json.loads(export_json(snapshot))["sources"] == snapshot["sources"]
    text = pdf_text(snapshot)
    assert "引用来源目录" in text and "资料编号：report-old" in text
    assert "海尔智家" in text and "国信证券" in text
    assert "公开日期 2025-03-31" in text  # The citation has its own dated source label.
    assert "https://pdf.dfcfw.com/pdf/H3_AP202504011649838067_1.pdf?1743520742000.pdf=" in text
    assert "a" * 64 in text and "c" * 64 in text
    assert snapshot == original


def test_long_source_url_is_escaped_and_wraps_inside_pdf_page(snapshot):
    long_url = ("https://static.cninfo.com.cn/finalpage/2025-03-31/"
                + "report-source-" * 45 + ".PDF?company=海尔智家&label=<年报>&download=true")
    snapshot["sources"]["report-old"]["source_url"] = long_url
    snapshot["sources"]["report-old"]["title"] = "海尔智家 <2024年报> & 来源记录"
    original = copy.deepcopy(snapshot)
    with pdfplumber.open(io.BytesIO(export_pdf(snapshot))) as document:
        text = "\n".join(page.extract_text() or "" for page in document.pages)
        assert "海尔智家 <2024年报> & 来源记录" in text
        assert "".join(long_url.split()) in "".join(text.split())
        for page in document.pages:
            assert all(char["x0"] >= 0 and char["x1"] <= page.width + 0.5 for char in page.chars)
    row = next(csv.DictReader(io.StringIO(export_csv(snapshot).decode("utf-8-sig"))))
    assert json.loads(row["来源目录"])["report-old"]["source_url"] == long_url
    assert snapshot == original


@pytest.fixture
def atomic_snapshot(snapshot):
    snapshot["schema_version"] = 3
    snapshot["viewpoint_contract"] = "atomic-v1"
    finding = snapshot["findings"][0]
    finding["kind"] = "fact_update"
    finding["old"]["claim"] = {
        "kind": "fact", "subject": "公司整体", "metric": "归母净利率", "period": "2025-Q2",
    }
    finding["new"]["claim"] = {
        "kind": "fact", "subject": "公司整体", "metric": "归母净利率", "period": "2025-Q3",
    }
    snapshot["pairing_rejections"] = [{
        "code": "metric_mismatch", "reason": "归母净利率与毛利率不能配对。", "old_id": "v2", "new_id": "v5",
    }]
    return snapshot


def test_atomic_fact_update_exports_claims_rejections_and_coverage(atomic_snapshot):
    original = copy.deepcopy(atomic_snapshot)
    row = next(csv.DictReader(io.StringIO(export_csv(atomic_snapshot).decode("utf-8-sig"))))
    assert row["变化类型"] == "经营事实更新"
    assert "经营事实" in row["旧判断分类"] and "2025-Q2" in row["旧判断分类"]
    assert "2025-Q3" in row["新判断分类"]
    assert json.loads(row["旧判断要素"]) == atomic_snapshot["findings"][0]["old"]["claim"]
    assert json.loads(row["配对校验说明"]) == atomic_snapshot["pairing_rejections"]
    assert json.loads(row["覆盖记录"]) == atomic_snapshot["coverage"]
    text = pdf_text(atomic_snapshot)
    assert "经营事实更新" in text and "不表示预测修订" in text
    assert "指标：归母净利率" in text and "期间：2025-Q2" in text and "期间：2025-Q3" in text
    assert "配对校验说明" in text and "拒绝配对：归母净利率与毛利率不能配对。" in text
    assert "旧版混合观点记录" not in text
    assert json.loads(export_json(atomic_snapshot)) == original
    assert atomic_snapshot == original


def test_current_claim_keeps_source_term_and_measure_visible(atomic_snapshot):
    atomic_snapshot["schema_version"] = 4
    atomic_snapshot["viewpoint_contract"] = "atomic-v2"
    old = atomic_snapshot["findings"][0]["old"]
    old["claim"].update({"raw_metric": "营收", "measure": "amount"})
    new = atomic_snapshot["findings"][0]["new"]
    new["claim"].update({"raw_metric": None, "measure": "unknown"})
    atomic_snapshot["source_checks"] = [{
        "document_id": "report-old", "viewpoint_id": "v1",
        "notes": ["原词营收口径待核，量度降为待核"],
        "proposed_claim": {"raw_metric": "营业收入", "measure": "amount"},
        "accepted_claim": {"raw_metric": "营收", "measure": "unknown"},
    }]
    original = copy.deepcopy(atomic_snapshot)
    assert is_atomic_snapshot(atomic_snapshot) and can_revise_snapshot(atomic_snapshot)
    assert "原词：营收" in claim_summary(old) and "量度：金额" in claim_summary(old)
    assert "原词：待核" in claim_summary(new) and "量度：待核" in claim_summary(new)
    row = next(csv.DictReader(io.StringIO(export_csv(atomic_snapshot).decode("utf-8-sig"))))
    assert "原词：营收" in row["旧判断分类"] and "量度：金额" in row["旧判断分类"]
    assert json.loads(row["来源口径校验"]) == atomic_snapshot["source_checks"]
    text = pdf_text(atomic_snapshot)
    assert "原词：营收" in text and "量度：待核" in text
    assert "原词营收口径待核" in text
    assert json.loads(export_json(atomic_snapshot)) == original
    assert atomic_snapshot == original


def test_old_atomic_snapshot_remains_exportable_but_requires_new_run_to_revise(atomic_snapshot):
    original = copy.deepcopy(atomic_snapshot)
    assert is_atomic_snapshot(atomic_snapshot) and not can_revise_snapshot(atomic_snapshot)
    assert "旧版逐项观点" in snapshot_format_note(atomic_snapshot)
    row = next(csv.DictReader(io.StringIO(export_csv(atomic_snapshot).decode("utf-8-sig"))))
    assert "旧版逐项观点" in row["记录说明"]
    assert "旧版逐项观点" in pdf_text(atomic_snapshot)
    assert json.loads(export_json(atomic_snapshot)) == original
    assert atomic_snapshot == original


def test_legacy_snapshot_exports_remain_readable_without_synthetic_claims(snapshot):
    original = copy.deepcopy(snapshot)
    row = next(csv.DictReader(io.StringIO(export_csv(snapshot).decode("utf-8-sig"))))
    assert "旧版混合观点记录" in row["记录说明"] and "新版完整分析" in row["记录说明"]
    assert row["旧判断分类"] == "" and json.loads(row["旧判断要素"]) == {}
    assert "旧版混合观点记录" in pdf_text(snapshot)
    assert json.loads(export_json(snapshot)) == original
    assert snapshot == original


def test_pending_atomic_correction_shows_claims_only_in_previous_version(atomic_snapshot):
    finding = atomic_snapshot["findings"][0]
    finding["previous_version"] = copy.deepcopy(finding)
    finding["review_status"] = "pending"
    atomic_snapshot["pairing_rejections"] = []
    original = copy.deepcopy(atomic_snapshot)
    row = next(csv.DictReader(io.StringIO(export_csv(atomic_snapshot).decode("utf-8-sig"))))
    assert row["旧判断分类"] == "" and row["新判断分类"] == ""
    assert json.loads(row["旧判断要素"]) == {} and json.loads(row["新判断要素"]) == {}
    assert json.loads(row["旧版记录"])["old"]["claim"]["metric"] == "归母净利率"
    text = pdf_text(atomic_snapshot)
    current, previous = text.split("纠正前旧版，仅供对照，非当前结果", 1)
    assert "指标：归母净利率" not in current
    assert "指标：归母净利率" in previous
    assert atomic_snapshot == original


def test_pairing_diagnostics_distinguish_rejection_uncertainty_and_classification(atomic_snapshot):
    atomic_snapshot["pairing_rejections"].extend([
        {"disposition": "downgraded", "code": "unknown_period", "reason": "预测目标期间待核实。",
         "old_id": "v3", "new_id": "v6"},
        {"disposition": "normalized", "code": "fact_update", "reason": "跨期观察归入经营事实更新。",
         "old_id": "v4", "new_id": "v7"},
    ])
    text = pdf_text(atomic_snapshot)
    assert "拒绝配对：归母净利率与毛利率不能配对。" in text
    assert "保留待核：预测目标期间待核实。" in text
    assert "分类调整：跨期观察归入经营事实更新。" in text
    row = next(csv.DictReader(io.StringIO(export_csv(atomic_snapshot).decode("utf-8-sig"))))
    assert json.loads(row["配对校验说明"]) == atomic_snapshot["pairing_rejections"]
