"""Offline checks for the one-click report and stale workbench archives."""
from copy import deepcopy
from io import BytesIO

import pdfplumber

from viewpoint_archive.report_exports import export_report, _visual_model


def _sample():
    company = {"name": "示例材料股份有限公司", "short_name": "示例材料", "code": "600001", "exchange": "上交所"}
    return {
        "id": "brief-test", "mode": "comprehensive", "status": "completed", "company": company,
        "cutoff": "2026-12-17", "result_version": 1, "findings": [], "errors": [],
        "analysis_spec": {"mode": "comprehensive", "company": company, "cutoff": "2026-12-17",
                          "financial_document_ids": ["s"], "report_document_ids": []},
        "sources": {"s": {"title": "三季度报告", "source_url": "https://example.org/a.pdf",
                          "published_at": "2026-10-22", "institution": "示例材料"}},
        "two_year_financial_review": {
            "headline": "摘要", "period_metrics": [
                {"period": "2026Q3", "document_id": "s", "parent_profit_cny": "592216671.35"}],
            "quarterly_metrics": [
                {"period": "2026Q2", "parent_profit_cny": "136332686.63", "revenue_cny": "3820339567.05",
                 "gross_margin_pct": "16.49"},
                {"period": "2026Q3", "parent_profit_cny": "80355049.44", "revenue_cny": "3890940150.32",
                 "gross_margin_pct": "13.16", "operating_cash_flow_cny": "1241700000", "capex_cny": "301940000"}]},
        "valuation_context": {"calculation_version": "pit-v2", "stock_code": "600001", "latest_snapshot": {
            "trade_date": "2026-12-17", "visible_period": "2026Q3", "ttm_parent_profit_cny": "726946880.94",
            "market_cap_cny": "23891981659.83", "pe_ttm": "32.87", "ttm_basis": "2025FY + 2026Q3 - 2025Q3"}},
    }


def test_deep_pdf_and_preview_share_periods_and_originals():
    snap = _sample()
    saved = deepcopy(snap)
    preview = export_report(snap, "html", profile="deep").decode("utf-8")
    with pdfplumber.open(BytesIO(export_report(snap, "pdf", profile="deep"))) as doc:
        pdf = "".join((p.extract_text() or "") for p in doc.pages).replace(" ", "").replace("\n", "")
    for term in ("41.06%", "1.85%", "9.40", "1.3473", "32.87", "三季度报告", "S01"):
        assert term in pdf and term in preview
    assert snap == saved


def test_old_valuation_incorrect_issuer_and_future_date_do_not_leak():
    for field, value in (("calculation_version", "old"), ("stock_code", "600002"), ("future", True)):
        snap = _sample()
        val = snap["valuation_context"]
        if field == "future":
            val["latest_snapshot"]["trade_date"] = "2027-01-01"
        else:
            val[field] = value
        assert _visual_model(snap, "deep")["valuation_context"] is None
        html = export_report(snap, "html", profile="deep").decode()
        assert "32.87" not in html and "重新计算" in html


def test_missing_quarter_and_untrusted_titles():
    snap = _sample()
    snap["two_year_financial_review"]["quarterly_metrics"][0]["period"] = "2026Q1"
    snap["sources"]["s"].update(title="<script>bad()</script>", source_url="javascript:bad()")
    html = export_report(snap, "html", profile="deep").decode()
    assert "利润环比" not in html and "毛利变动来自哪里" not in html
    assert "<script>" not in html and "javascript:" not in html


def test_broker_threshold_uses_latest_post_disclosure_forecast_only():
    from viewpoint_archive.buy_side_brief import _broker
    page = {"blocks": []}
    rows = []
    for day, amt in [("2026-10-28", "732000000"), ("2026-08-20", "1336000000")]:
        rows.append({"left_claim": {"institution": "甲证券", "target_period": "2026FY",
                     "metric": "归母净利润", "nature": "forecast", "measure": "amount_cny",
                     "predicted_value": amt, "published_at": day, "quote_text": "预测"}})
    _broker(page, {"verification_pairs": rows}, [{"period": "2026Q3", "published_at": "2026-10-22",
                                                 "parent_profit_cny": "592216671.35"}], {})
    assert next(b for b in page["blocks"] if b["kind"] == "table")["rows"] == [
        ["甲证券", "2026-10-28", "7.32", "5.92", "1.3978"]]
