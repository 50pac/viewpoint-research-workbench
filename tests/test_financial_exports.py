"""Financial formats preserve proof/refusal records and never perform financial calculation."""

from __future__ import annotations

import copy
import csv
import io
import json
from datetime import date
from decimal import Decimal

import pdfplumber
import pytest

from viewpoint_archive._financial_exports import (
    adjustment_label,
    decision_label,
    metric_label,
    outcome_summary,
    render_financial,
    scope_label,
    value_label,
)


@pytest.fixture
def review():
    source = {
        "filing_id": "600690-2025FY", "company_from_catalog": "海尔智家",
        "snapshot_object": "snapshots/fixture.json", "snapshot_sha256": "b" * 64,
        "manifest_object": "objects/" + "c" * 64 + ".json",
        "receipt_object": "objects/" + "d" * 64 + ".json", "pdf_object": "objects/" + "e" * 64 + ".pdf",
        "pdf_sha256": "e" * 64, "text_object": "objects/" + "f" * 64 + ".json",
        "identity_confirmation": "pending", "historical_eligibility": "needs_date_review",
    }
    choices = [{"filing_id": source["filing_id"], "observation_id": f"value-{index}"} for index in range(2)]
    values = []
    for index, (year, amount) in enumerate(((2024, "286015294936.52"), (2025, "302346783918.30"))):
        values.append({
            **choices[index], "pdf_sha256": source["pdf_sha256"], "metric": "revenue",
            "value_state": "numeric", "raw_value": amount, "original_decimal": amount,
            "state": "mechanically_bound", "amount_cny": amount, "currency": "CNY", "scale": "元",
            "scope": "consolidated", "interval": {"start": f"{year}-01-01", "end": f"{year}-12-31",
                                                   "kind": "annual"},
            "adjustment": "not_stated", "human_confirmation": "pending",
            "row": {"kind": "native_grid", "table_id": "table-" + "2" * 64, "row_id": "row-2",
                    "slot": index + 2, "value_id": "region-" + str(index) * 64,
                    "label_ids": ["label-cell"], "segment_id": None, "seeds": []},
            "evidence": [
                {"id": "value-piece-" + str(index), "role": "value", "kind": "cell",
                 "physical_page": 122, "bbox": [20, 80, 150, 100], "exact_text": amount},
                {"id": "label-piece", "role": "label", "kind": "cell", "physical_page": 122,
                 "bbox": [10, 70, 80, 80], "exact_text": "其中：营业收入<合并> & 原文"},
                {"id": "year-piece", "role": "header", "kind": "cell", "physical_page": 122,
                 "bbox": [90, 60, 160, 80], "exact_text": str(year) + "年度"},
                {"id": "unit-piece", "role": "unit", "kind": "line", "physical_page": 122,
                 "bbox": [10, 20, 120, 30], "exact_text": "单位：元 币种：人民币"},
                {"id": "period-piece", "role": "period", "kind": "line", "physical_page": 136,
                 "bbox": [10, 10, 300, 30], "exact_text": "会计年度自公历1月1日起至12月31日止。"},
            ],
        })
    decisions = [{
        "filing_id": f"{code}-{period}", "code": "selected" if code == "600690" else "byte_link_unproven",
        "day": "2026-03-27", "detail": "本次闭合目录范围内的决定，仍需人工审核。",
        "event_ids": [code + ":123"], "human_confirmation": "pending",
    } for code in ("600690", "000333") for period in (
        "2024Q3", "2024FY", "2025Q1", "2025H1", "2025Q3", "2025FY", "2026Q1", "2026H1",
    )]
    return {
        "schema_version": "financial-review-v1", "id": "a" * 64,
        "selection": {"company": "海尔智家", "cutoff": "2026-10-15", "prior": choices[0], "current": choices[1]},
        "facts_ref": {"path": "outputs/financial/facts-" + "1" * 64 + ".json", "sha256": "1" * 64},
        "ledger_sha256": "3" * 64,
        "history": {"ledger_sha256": "3" * 64, "company": "海尔智家", "cutoff": "2026-10-15",
                    "materials": [{"source": source, "symbol": "600690", "company": "海尔智家",
                                   "period": "2025FY", "original_url": "https://static.cninfo.com.cn/" + "long/" * 35,
                                   "document_id": "doc-1", "document_object_sha256": "4" * 64,
                                   "document_digest": "5" * 64}], "decisions": decisions},
        "values": values,
        "witnesses": [{"filing_id": source["filing_id"], "status": "matches", "digest": "6" * 64,
                       "detail": "整份选中财报的全部有界页重新解析并一致。"}],
        "outcome": {
            "kind": "listed_arithmetic", "difference_cny": "16331488981.78",
            "ratio": {"kind": "positive", "percent": "5.710005468555", "display_percent": "5.71"},
            "formula": "(current - prior) / prior * 100", "precision": 64, "rounding": "ROUND_HALF_UP",
            "limitation": "仅按本披露列示金额计算，调整状态未说明，未确认经济口径可比。",
            "economic_comparability": "not_confirmed",
            "proof": {"filing_id": source["filing_id"], "pdf_sha256": "e" * 64,
                      "prior": values[0]["row"], "current": values[1]["row"]},
        },
        "steps": [{"name": "核验原件", "state": "passed", "detail": "已实际回放整份选中财报。"},
                  {"name": "检查历史资格", "state": "passed", "detail": "保留全部16份材料的决定。"}],
        "human_confirmation": "pending",
    }


def csv_rows(review):
    result = render_financial(review, "csv")
    assert result.startswith(b"\xef\xbb\xbf")
    return list(csv.DictReader(io.StringIO(result.decode("utf-8-sig"))))


def test_json_preserves_every_nested_field_and_array_order(review):
    assert json.loads(render_financial(review, "json")) == review
    actual = json.loads(render_financial(review, "json"))
    assert actual["human_confirmation"] == "pending"
    assert len(actual["history"]["decisions"]) == 16
    assert actual["values"][0]["adjustment"] == "not_stated"
    assert actual["values"][0]["evidence"][0]["exact_text"] == "286015294936.52"


def test_csv_preserves_values_sources_all_decisions_evidence_and_empty_containers(review):
    rows = {row["字段路径"]: row for row in csv_rows(review)}
    assert json.loads(rows["/values/0/raw_value"]["值(JSON)"]) == "286015294936.52"
    assert json.loads(rows["/history/materials/0/source/pdf_sha256"]["值(JSON)"]) == "e" * 64
    assert json.loads(rows["/history/decisions/15/filing_id"]["值(JSON)"]) == "000333-2026H1"
    assert json.loads(rows["/values/0/evidence/1/exact_text"]["值(JSON)"]) == "其中：营业收入<合并> & 原文"
    assert json.loads(rows["/values/0/row/seeds"]["值(JSON)"]) == []
    assert json.loads(rows["/values/0/row/segment_id"]["值(JSON)"]) is None
    assert json.loads(rows["/human_confirmation"]["值(JSON)"]) == "pending"


@pytest.mark.parametrize("format", ["csv", "json", "pdf"])
def test_formats_never_mutate_the_receipt(review, format):
    original = copy.deepcopy(review)
    assert render_financial(review, format)
    assert review == original


def test_helper_selector_labels_are_readable_and_never_include_amounts(review):
    value = review["values"][0]
    label = value_label(value)
    assert "营业收入" in label and "2024-01-01 至 2024-12-31" in label and "合并报表" in label
    assert "122" in label and "人工待核" in label
    assert value["raw_value"] not in label and value["amount_cny"] not in label
    assert metric_label(None) == "指标待核" and scope_label(None) == "报表主体待核"
    assert adjustment_label("not_stated") == "调整状态未说明"
    assert "经重列" == adjustment_label("restated")
    assert "同日先后未知" in decision_label("same_day_order_unknown")
    assert "字节关系待核" in decision_label("byte_link_unproven")


def test_rendering_uses_saved_result_instead_of_recalculating(review):
    review["outcome"]["difference_cny"] = "777.00"
    review["outcome"]["ratio"]["display_percent"] = "3.14"
    summary = outcome_summary(review["outcome"])
    assert "777.00" in summary and "3.14%" in summary and "5.71%" not in summary
    assert json.loads(render_financial(review, "json"))["outcome"]["difference_cny"] == "777.00"


@pytest.mark.parametrize("reason,word", [("zero_prior", "基期为零"), ("negative_prior", "基期为负")])
def test_zero_or_negative_ratio_summary_retains_reason_without_percent(review, reason, word):
    review["outcome"]["ratio"] = {"kind": "unavailable", "reason": reason}
    summary = outcome_summary(review["outcome"])
    assert word in summary and "%" not in summary
    rows = {row["字段路径"]: row for row in csv_rows(review)}
    assert json.loads(rows["/outcome/ratio/reason"]["值(JSON)"]) == reason


@pytest.mark.parametrize("outcome", [
    {"kind": "refused", "code": "cross_disclosure", "detail": "两数来自不同披露，调整关系尚未证明。"},
    {"kind": "incomplete", "detail": "尚未选齐两侧观测。"},
])
def test_refusal_and_incomplete_exports_keep_their_actual_outcome(review, outcome):
    review["outcome"] = outcome
    review["values"] = []
    assert "5.71" not in outcome_summary(outcome)
    actual = json.loads(render_financial(review, "json"))
    assert actual["outcome"] == outcome and actual["values"] == []
    rows = {row["字段路径"]: row for row in csv_rows(review)}
    assert json.loads(rows["/values"]["值(JSON)"]) == []
    assert json.loads(rows["/outcome/detail"]["值(JSON)"]) == outcome["detail"]


def test_csv_cannot_execute_formula_text_and_preserves_special_json_paths(review):
    review["values"][0]["evidence"][0]["exact_text"] = "\t=HYPERLINK(\"https://example.com\")\n@SUM(1)"
    review["steps"][0]["detail"] = "+1+1"
    review["steps"][0]["state"] = "-42"
    review["outcome"]["proof"]["a/b~c"] = "=original"
    rows = csv_rows(review)
    assert all(not cell.lstrip().startswith(("=", "+", "-", "@")) for row in rows for cell in row.values())
    by_path = {row["字段路径"]: row for row in rows}
    assert json.loads(by_path["/values/0/evidence/0/exact_text"]["值(JSON)"]) == (
        "\t=HYPERLINK(\"https://example.com\")\n@SUM(1)"
    )
    assert json.loads(by_path["/outcome/proof/a~1b~0c"]["值(JSON)"]) == "=original"


def test_formatter_accepts_dto_json_mode_without_importing_workspace_or_source_reading(review):
    class DTO:
        def model_dump(self, *, mode):
            assert mode == "json"
            return review

    assert json.loads(render_financial(DTO(), "json")) == review
    review["selection"]["cutoff"] = date(2026, 10, 15)
    review["values"][0]["amount_cny"] = Decimal("123.4500")
    actual = json.loads(render_financial(review, "json"))
    assert actual["selection"]["cutoff"] == "2026-10-15"
    assert actual["values"][0]["amount_cny"] == "123.4500"


@pytest.mark.parametrize("change", [
    {"schema_version": "financial-facts-v5"}, {"human_confirmation": "confirmed"},
    {"outcome": {"kind": "unknown"}},
])
def test_formatter_does_not_present_foreign_or_confirmed_human_contracts(review, change):
    review.update(change)
    with pytest.raises(ValueError):
        render_financial(review, "json")


def test_unsupported_export_does_not_fall_through_to_pdf(review):
    with pytest.raises(ValueError):
        render_financial(review, "html")


def test_pdf_readable_chinese_exact_fragments_decisions_and_provenance(review):
    content = render_financial(review, "pdf")
    assert content.startswith(b"%PDF-")
    with pdfplumber.open(io.BytesIO(content)) as document:
        text = "\n".join(page.extract_text() or "" for page in document.pages)
        compact = "".join(text.split())
    assert "财务金额核对记录" in text and "16331488981.78" in text and "5.71%" in text
    assert "未确认经济口径可比" in text and "人工确认：待完成" in text
    assert "其中：营业收入<合并> & 原文" in text
    assert "PDF物理第 122 页" in text and "PDF物理第 136 页" in text
    assert "分别定位" in text and "核验原件" in text and "整份选中财报" in text
    assert "600690-2024Q3" in text and "000333-2026H1" in text
    assert "snapshot_sha256" in text and "text_object" in text
    assert "e" * 64 in compact and "f" * 64 in compact and "a" * 64 in compact


def test_pdf_handles_long_urls_and_multiline_evidence_without_outside_page_words(review):
    review["values"][0]["evidence"][0]["exact_text"] = "原文分行。\n第二行保留。" * 100
    with pdfplumber.open(io.BytesIO(render_financial(review, "pdf"))) as document:
        assert len(document.pages) > 1
        for page in document.pages:
            words = page.extract_words()
            assert all(-1 <= word["x0"] < word["x1"] <= page.width + 1 for word in words)
        text = "\n".join(page.extract_text() or "" for page in document.pages)
    assert "第二行保留" in text and "全部材料的历史资格" in text


def test_pdf_refusal_contains_reason_and_no_stale_arithmetic(review):
    review["outcome"] = {"kind": "refused", "code": "byte_link_unproven", "detail": "原件字节关系待核。"}
    review["values"] = []
    with pdfplumber.open(io.BytesIO(render_financial(review, "pdf"))) as document:
        text = "\n".join(page.extract_text() or "" for page in document.pages)
    assert "原件字节关系待核" in text and "没有可作为历史依据展示的已核金额" in text
    assert "16331488981.78" not in text and "5.71%" not in text and "difference_cny" not in text
