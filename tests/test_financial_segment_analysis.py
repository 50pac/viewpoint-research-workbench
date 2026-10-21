"""Frozen native business tables: source geometry, period, scale and boundaries."""
from __future__ import annotations

import copy
from datetime import date
from decimal import Decimal

import pytest
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.cidfonts import UnicodeCIDFont
from reportlab.pdfgen import canvas
from reportlab.platypus import Table, TableStyle

from viewpoint_archive.domain import DocumentMeta
from viewpoint_archive.financial_segment_analysis import analyze_financial_segments, verify_financial_segments
from viewpoint_archive.pdf_reading import read_document
from viewpoint_archive import financial_segment_analysis as segment_module


def make_packet(tmp_path, *, annual=False, unit="单位：万元 币种：人民币", interval=True,
                code="600001", missing_cost=False, margin="20.00", duplicate=False,
                conflicting=False, ambiguous_header=False, unknown_category=False,
                parent=False, forecast=False, older_rmb=False, year_headers=False):
    pdfmetrics.registerFont(UnicodeCIDFont("STSong-Light"))
    source = tmp_path / "classification.pdf"
    pdf = canvas.Canvas(str(source), pagesize=(660, 900), invariant=1)
    pdf.setFont("STSong-Light", 10)
    title = "样本股份有限公司2025年年度报告" if annual else "样本股份有限公司2025年半年度报告"
    pdf.drawString(30, 870, title)
    pdf.drawString(30, 850, "公司代码：" + code)
    if interval:
        pdf.drawString(30, 830, "2025年1—12月" if annual else "2025年1—6月")
    if older_rmb:
        pdf.drawString(30, 810, "单位：万元 币种：人民币")
    if parent:
        pdf.drawString(30, 795, "十九、母公司财务报表主要项目注释")
    if forecast:
        pdf.drawString(30, 792, "公司经营计划预测表")
    pdf.drawString(30, 775, unit)
    if annual:
        rows = [["主营业务分产品情况", "", "", "", "", "", ""],
                ["分产品", "营业收入", "营业成本", "毛利率（%）", "营业收入比上年增减（%）", "营业成本比上年增减（%）", "毛利率比上年增减（%）"],
                ["业务甲", "1,000.00", "" if missing_cost else "800.00", margin, "25.00", "10.00", "增加5.00个百分点"]]
        widths, spans = [100, 75, 75, 70, 85, 85, 110], [("SPAN", (0, 0), (-1, 0))]
    else:
        rows = [["合同分类", "金额" if ambiguous_header else "本期发生额", "", "金额" if ambiguous_header else "上期发生额", ""],
                ["", "营业收入", "营业成本", "营业收入", "营业成本"],
                ["商品类型", "", "", "", ""],
                ["业务甲", "1,000.00", "" if missing_cost else "800.00", "900.00", "810.00"],
                ["产品间抵销", "-100.00", "-110.00", "-90.00", "-100.00"],
                ["合计", "900.00", "690.00", "810.00", "710.00"]]
        if duplicate:
            rows.append(["业务甲", "1001.00" if conflicting else "1,000.00", "800.00", "900.00", "810.00"])
        if unknown_category:
            rows.extend([["按商品转让时间分类", "", "", "", ""], ["在某一时点确认", "900.00", "690.00", "810.00", "710.00"]])
        widths = [150, 110, 110, 110, 110]
        spans = [("SPAN", (1, 0), (2, 0)), ("SPAN", (3, 0), (4, 0)), ("SPAN", (0, 0), (0, 1))]
        if year_headers:
            rows[0][1], rows[0][3] = "本年发生额", "上年发生额"
    table = Table(rows, colWidths=widths, rowHeights=30)
    table.setStyle(TableStyle([("FONTNAME", (0, 0), (-1, -1), "STSong-Light"), ("FONTSIZE", (0, 0), (-1, -1), 7),
                               ("GRID", (0, 0), (-1, -1), 0.5, "black"), *spans]))
    _, height = table.wrap(620, 800)
    table.drawOn(pdf, 20, 755 - height)
    pdf.save()
    directory = tmp_path / "reading"
    meta = DocumentMeta(company="样本股份有限公司", institution="样本股份有限公司", title=title,
                        kind="disclosure", published_at=date(2026, 4, 1))
    document, receipt = read_document(source, meta, directory)
    filing = "600001-2025FY" if annual else "600001-2025H1"
    return document, directory, receipt, filing


def analyze(data):
    document, directory, receipt, filing = data
    return analyze_financial_segments(document, directory, receipt, filing_id=filing)


def test_merged_period_headers_bind_separate_actuals_scales_and_complete_proof(tmp_path):
    data = make_packet(tmp_path)
    result = analyze(data)
    row = next(r for r in result["rows"] if r["label"] == "业务甲")
    assert row["status"] == "calculated"
    assert row["values"]["revenue"]["amount_cny"] == "10000000.00"
    assert row["values"]["revenue_prior"]["amount_cny"] == "9000000.00"
    assert Decimal(row["calculations"]["gross_margin_pct"]) == 20
    assert Decimal(row["calculations"]["gross_margin_change_pp"]) == 10
    assert row["period"]["end"] == "2025-06-30"
    assert all(p["bbox"] and p["physical_page"] == 1 for p in row["proof"][0]["pieces"])
    assert {p["role"] for p in row["proof"][0]["pieces"]} >= {"unit", "header", "value", "label", "classification"}
    doc, directory, receipt, filing = data
    assert verify_financial_segments(result, doc, directory, receipt, filing_id=filing)


def test_explicit_this_year_and_prior_year_group_headers_are_supported(tmp_path):
    data = make_packet(tmp_path, year_headers=True)
    result = analyze(data)
    row = next(r for r in result["rows"] if r["label"] == "业务甲")
    assert row["values"]["revenue_prior"]["amount_cny"] == "9000000.00"
    assert Decimal(row["calculations"]["gross_margin_change_pp"]) == 10
    doc, directory, receipt, filing = data
    result["proof"]["rules_sha256"] = "0" * 64
    assert verify_financial_segments(result, doc, directory, receipt, filing_id=filing)


def test_no_candidate_classification_needs_no_additional_period_witness(tmp_path):
    data = make_packet(tmp_path, parent=True, interval=False)
    result = analyze(data)
    assert not result["rows"] and not result["gaps"] and result["exclusions"]
    assert result["coverage"]["pages_checked"] == 1
    assert result["coverage"]["bound_rows"] == 0
    assert "未观察到" in result["coverage"]["observation"]
    doc, directory, receipt, filing = data
    result["proof"]["rules_sha256"] = "0" * 64
    assert verify_financial_segments(result, doc, directory, receipt, filing_id=filing)


def test_reported_margin_is_verified_at_original_rounding_precision(tmp_path):
    result = analyze(make_packet(tmp_path, annual=True))
    row = result["rows"][0]
    assert row["rate_checks"]["margin"] == "consistent_with_rounding"
    assert row["values"]["revenue_growth"]["value"] == "25.00"
    assert row["values"]["margin_change"]["value"] == "5.00"
    assert "原文列示收入同比25.00%" in row["conclusion"]
    assert "未由上期金额独立复算" in row["conclusion"]
    assert "prior_gross_margin_pct" not in row["calculations"]  # Never backsolve rounded historic margins.


def test_bad_reported_margin_is_a_conflict_and_never_a_confirmed_conclusion(tmp_path):
    result = analyze(make_packet(tmp_path, annual=True, margin="20.10"))
    assert result["rows"][0]["status"] == "conflict"
    assert result["rows"][0]["rate_checks"]["margin"] == "conflict"
    assert not result["conclusions"]
    assert result["gaps"]


@pytest.mark.parametrize("options", [{"unit": "单位：万元 币种：美元"}, {"unit": "单位：万元"},
                                     {"unit": "单位：万元 币种：美元", "older_rmb": True},
                                     {"interval": False}, {"code": "600009"}, {"forecast": True}])
def test_missing_or_wrong_unit_period_identity_and_forecast_never_become_actuals(tmp_path, options):
    result = analyze(make_packet(tmp_path, **options))
    assert not result["rows"] and not result["conclusions"]
    assert result["gaps"]


def test_blank_cost_is_a_visible_gap_and_elimination_is_preserved_without_margin(tmp_path):
    result = analyze(make_packet(tmp_path, missing_cost=True))
    missing = next(r for r in result["rows"] if r["label"] == "业务甲")
    assert missing["status"] == "needs_evidence" and "cost" not in missing["values"]
    elimination = next(r for r in result["rows"] if r["label"] == "产品间抵销")
    assert elimination["status"] == "disclosed_elimination" and not elimination["calculations"]
    assert not result["conclusions"]


def test_unwitnessed_duplicate_income_columns_are_rejected_instead_of_guessed(tmp_path):
    result = analyze(make_packet(tmp_path, ambiguous_header=True))
    assert not result["rows"] and result["gaps"]


def test_duplicate_same_original_classifications_merge_but_conflicting_amounts_do_not(tmp_path):
    first = tmp_path / "same"
    first.mkdir()
    result = analyze(make_packet(first, duplicate=True))
    row = next(r for r in result["rows"] if r["label"] == "业务甲")
    assert len(row["proof"]) == 2
    assert len(result["conclusions"]) == 1
    second = tmp_path / "different"
    second.mkdir()
    conflicting = analyze(make_packet(second, duplicate=True, conflicting=True))
    row = next(r for r in conflicting["rows"] if r["label"] == "业务甲")
    assert row["status"] == "conflict" and len(row["conflicting_rows"]) == 1
    assert not conflicting["conclusions"]


def test_new_unknown_classification_does_not_inherit_the_previous_product_category(tmp_path):
    result = analyze(make_packet(tmp_path, unknown_category=True))
    assert not any(r["label"] == "在某一时点确认" for r in result["rows"])


def test_parent_company_notes_are_not_mixed_into_group_business_classification(tmp_path):
    result = analyze(make_packet(tmp_path, parent=True))
    assert not result["rows"] and result["exclusions"]


def test_replay_rejects_changed_values_and_tampered_fixed_packet(tmp_path):
    data = make_packet(tmp_path)
    doc, directory, receipt, filing = data
    result = analyze(data)
    bad = copy.deepcopy(result)
    bad["rows"][0]["calculations"]["gross_margin_pct"] = "99"
    with pytest.raises(ValueError, match="回放不一致"):
        verify_financial_segments(bad, doc, directory, receipt, filing_id=filing)
    (directory / receipt.packet).write_bytes(b"bad saved packet")
    with pytest.raises(ValueError, match="散列不符"):
        analyze(data)


def test_changed_rules_keep_saved_v1_narrative_and_validate_sources_without_new_discovery(tmp_path, monkeypatch):
    data = make_packet(tmp_path)
    doc, directory, receipt, filing = data
    saved = analyze(data)
    saved["proof"]["rules_sha256"] = "0" * 64
    saved["conclusions"][0]["conclusion"] = "此前规则保存的原始叙事，不应被新版本重写。"
    before = copy.deepcopy(saved)

    def unexpected_new_discovery(*args, **kwargs):
        raise AssertionError("历史回放不得重新选择新表或生成新叙事")

    monkeypatch.setattr(segment_module, "analyze_financial_segments", unexpected_new_discovery)
    assert verify_financial_segments(saved, doc, directory, receipt, filing_id=filing)
    assert saved == before


@pytest.mark.parametrize("tamper", ["amount", "calculation", "coordinate", "currency", "period", "scale", "status"])
def test_changed_rules_source_replay_still_rejects_tampering(tmp_path, tamper):
    data = make_packet(tmp_path)
    doc, directory, receipt, filing = data
    saved = analyze(data)
    saved["proof"]["rules_sha256"] = "0" * 64
    row = next(r for r in saved["rows"] if r["label"] == "业务甲")
    if tamper == "amount":
        row["values"]["revenue"]["amount_cny"] = "999999999"
    elif tamper == "calculation":
        row["calculations"]["gross_margin_pct"] = "99"
    elif tamper == "coordinate":
        row["proof"][0]["pieces"][-1]["bbox"][0] += 10
    elif tamper == "currency":
        row["currency"] = "USD"
    elif tamper == "scale":
        row["scale"] = "亿元"
    elif tamper == "period":
        row["period"]["end"] = "2025-12-31"
    elif tamper == "status":
        row["status"] = "conflict"
    with pytest.raises(ValueError):
        verify_financial_segments(saved, doc, directory, receipt, filing_id=filing)
