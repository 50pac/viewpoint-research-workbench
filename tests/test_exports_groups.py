"""Exports share certainty groups while preserving all frozen evidence fields."""
import copy
import csv
import io
import json
from datetime import date

import pdfplumber

from viewpoint_archive.domain import Document, DocumentMeta, Page, text_digest
from viewpoint_archive.exports import export_csv, export_json, export_pdf
from viewpoint_archive.research_review import bind_forecast_finding, compare_report_forecasts


def point(text, document_id):
    quote = {"document_id": document_id, "page": 2, "text": text, "start": 0, "end": len(text),
             "source_sha256": "a" * 64, "text_sha256": "b" * 64}
    return {"statement": text, "rationale": "研报保留的完整理由。", "verified_quote": quote,
            "claim": {"kind": "rating", "subject": "公司整体", "metric": "评级", "period": None,
                      "measure": "qualitative"}}


def finding(identifier, old_text="持有", new_text="买入"):
    old, new = point(old_text, "old"), point(new_text, "new")
    return {"id": identifier, "kind": "changed" if old_text != new_text else "maintained",
            "old": old, "new": new, "quotes": [old["verified_quote"], new["verified_quote"]],
            "explanation": "保留原有变化说明。", "number": {}, "verification": "quoted",
            "evidence": [{"side": "new", "status": "insufficient", "explanation": "历史理由仍待核查。",
                          "citations": [{"document_id": "filing", "page": 5,
                                         "text": "完整历史证据：费用下降，海外收入改善。"}], "follow_up": []}]}


def snapshot():
    possible = finding("possible")
    possible["new"] = None
    return {"id": "export-groups", "status": "completed", "schema_version": 4,
            "viewpoint_contract": "atomic-v2", "findings": [finding("confirmed"), possible,
            finding("unchanged", "买入", "买入")],
            "chart_review": {"observations": [{"chart_id": "chart-1", "readable": True,
                "title": "图2：归母利润变化", "metric": "归母净利润", "unit": "亿元", "period": "2025年",
                "reading": "柱形显示利润有所增长，刻度仍需核对。",
                "points": [{"period": "2025年", "value": "约200", "approximate": True}],
                "source": {"document_id": "new", "page": 7, "title": "新研报标题",
                           "pdf_sha256": "c" * 64, "image_sha256": "d" * 64,
                           "image_path": "frozen-preview.png"},
                "scope": "视觉读数待与原格核对。", "category": "confirmed_change"}]}}


def rows(value):
    return list(csv.DictReader(io.StringIO(export_csv(value).decode("utf-8-sig"))))


def pdf_text(value):
    with pdfplumber.open(io.BytesIO(export_pdf(value))) as document:
        return "\n".join(page.extract_text() or "" for page in document.pages)


def test_csv_adds_certainty_columns_to_each_result_without_dropping_evidence():
    value = snapshot()
    exported = {row["结果ID"]: row for row in rows(value)}
    assert len(exported) == 4
    assert exported["confirmed"]["certainty"] == "confirmed"
    assert exported["confirmed"]["group"] == "confirmed_change"
    assert exported["possible"]["certainty"] == "possible"
    assert exported["unchanged"]["group"] == "unchanged"
    for original in value["findings"]:
        row = exported[original["id"]]
        assert row["reason"]
        assert json.loads(row["证据核查"]) == original["evidence"]
        assert json.loads(row["原文引用"]) == original["quotes"]


def test_chart_export_forces_possible_even_if_saved_candidate_claims_confirmed():
    value = snapshot()
    row = next(row for row in rows(value) if row["结果ID"] == "chart-1")
    assert row["certainty"] == "possible" and row["group"] == "possible_change"
    assert "算术证据" in row["数值说明"]
    assert json.loads(row["数字比较"]) == {}
    assert json.loads(row["图表观察"]) == value["chart_review"]["observations"][0]


def test_pdf_leads_with_two_change_groups_and_keeps_unchanged_in_appendix():
    text = pdf_text(snapshot())
    assert "已确认变化：1项" in text
    assert "可能变化／待核：2项" in text
    assert text.index("已确认变化：1项") < text.index("完整历史证据")
    assert text.index("可能变化／待核详情") < text.index("附录：已确认未变化（对照）")
    assert text.count("确定性原因：") >= 4
    assert "完整历史证据：费用下降，海外收入改善。" in text
    assert "图2：归母利润变化" in text and "PDF第7页" in text
    assert "柱形显示利润有所增长，刻度仍需核对。" in text
    assert "读数仅待核，不作算术证据。" in text


def test_pending_export_cannot_reuse_saved_confirmation_or_current_values():
    value = snapshot()
    target = value["findings"][0]
    target.update(review_status="pending", certainty="confirmed", group="confirmed_change",
                  previous_version=copy.deepcopy(target))
    row = next(row for row in rows(value) if row["结果ID"] == "confirmed")
    assert row["certainty"] == "possible" and row["group"] == "possible_change"
    assert "重判" in row["reason"]
    assert row["旧观点"] == row["新观点"] == ""
    assert json.loads(row["证据核查"]) == []
    assert json.loads(row["原文引用"]) == []
    assert json.loads(row["旧版记录"])["old"]["statement"] == "持有"


def report(text, name):
    pages = [Page(number=1, text=text, status="text")]
    return Document(id=name, sha256=name, text_sha256=text_digest(pages), pages=pages,
        parser="fixture", acquired_at="test", meta=DocumentMeta(company="公司", institution="券商",
        title=name, kind="report", published_at=date(2025, 1, 1)))


def test_all_forecast_fields_and_qualified_candidates_survive_grouped_exports():
    old = report("预计公司2025-2026年归母利润100/120亿（均为预测下限）。", "old")
    new = report("预计公司2025-2026年归母利润110/130亿。", "new")
    comparisons = compare_report_forecasts(old, new)
    value = {"id": "forecast-export", "forecast_comparisons": comparisons, "findings": []}
    exported = rows(value)
    assert len(exported) == 2
    for row, original in zip(exported, comparisons, strict=True):
        assert json.loads(row["数字比较"]) == original
        assert row["group"] == "possible_change" and row["certainty"] == "possible"
        assert "下限" in row["reason"]
    text = pdf_text(value)
    assert "附录：正文预测逐年对照与完整绑定记录" in text
    assert "constraint_types" in text and "lower_bound" in text
    assert "均为预测下限" in text


def test_all_grouped_exports_leave_frozen_snapshot_intact():
    value = snapshot()
    original = copy.deepcopy(value)
    assert rows(value) and pdf_text(value)
    assert json.loads(export_json(value)) == original
    assert value == original


def test_forecast_also_bound_to_finding_is_counted_once_and_all_rows_are_retained():
    old = report("预计公司2025-2026年归母利润100/120亿。", "old")
    new = report("预计公司2025-2026年归母利润110/130亿。", "new")
    comparisons = compare_report_forecasts(old, new)
    target = {"id": "bound-forecast", "kind": "uncertain", "number": {}, "evidence": []}
    for side in ("old", "new"):
        target[side] = {"statement": "2025年归母净利润预测", "verified_quote": comparisons[0][side]["quote"],
                        "claim": {"kind": "forecast", "subject": "公司整体", "metric": "归母净利润",
                                  "raw_metric": "归母利润", "period": "2025", "measure": "amount"}}
    bind_forecast_finding(target, comparisons)
    value = {"id": "bound-export", "forecast_comparisons": comparisons, "findings": [target]}
    assert len(rows(value)) == 3  # Both original annual rows plus the finding remain inspectable.
    text = pdf_text(value)
    assert "已确认变化：2项" in text
    assert text.count("完整预测记录：") == 2


def test_chart_only_export_does_not_add_an_empty_finding_row():
    value = snapshot()
    value["findings"] = []
    assert len(rows(value)) == 1
    assert "可能变化／待核：1项" in pdf_text(value)


def test_real_80e12478_coverage_shape_does_not_replace_conclusion_groups():
    # Reduced metadata copied from frozen run 80e12478eadb40cf8f572f3538919db4.
    # Older fixtures lacked pages_sent and never entered the affected PDF branch.
    coverage = {"complete": True, "extraction_complete": False,
        "extraction_mode": "source-selection-v1",
        "group_limits": {"financial": 4, "narrative": 8, "outlook": 3, "risks": 3},
        "groups": {"financial": {"accepted": 4, "limit": 4, "returned": 4},
                   "narrative": {"accepted": 7, "limit": 8, "returned": 7},
                   "outlook": {"accepted": 3, "limit": 3, "returned": 3},
                   "risks": {"accepted": 3, "limit": 3, "returned": 3}},
        "pages_not_sent": [], "pages_sent": [1, 2, 3, 4, 5, 6], "total_pages": 6,
        "truncated_pages": [], "model_coverage_notes": [], "period_context": {}, "note": "旧版覆盖记录"}
    value = snapshot()
    second = copy.deepcopy(coverage)
    second["groups"]["narrative"].update(accepted=8, returned=8)
    value["coverage"] = {"21b19201da16999a444aea71": coverage, "a512c2d6cf5418b4ab905c50": second}
    original = copy.deepcopy(value)
    text = pdf_text(value)
    assert "已确认变化：1项" in text and "可能变化／待核：2项" in text
    assert "经营与区域：核对保留7条，上限8条" in text
    assert "经营与区域：核对保留8条，上限8条" in text
    assert "附录：已确认未变化（对照）" in text
    assert json.loads(rows(value)[0]["覆盖记录"]) == value["coverage"]
    assert value == original
