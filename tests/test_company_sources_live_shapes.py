"""Regression shapes verified against public CNInfo/Eastmoney pages on 2026-10-19.

All network responses and PDFs are synthetic. Tests never depend on live services.
"""
from __future__ import annotations

import io
from datetime import date, datetime, timezone

import httpx
import pytest
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.cidfonts import UnicodeCIDFont
from reportlab.pdfgen.canvas import Canvas

from viewpoint_archive import company_sources as sources
from viewpoint_archive.company_sources import Company, CompanyDirectory, MaterialDiscovery, SourceLookupError


def test_unavailable_directory_still_uses_official_company_search(tmp_path):
    requests = []

    def handler(request):
        requests.append(request.url.path)
        if request.url.path.endswith("szse_stock.json"):
            return httpx.Response(503)
        if request.url.path.endswith("topSearch/query"):
            return httpx.Response(200, json=[{"code": "688981", "zwjc": "中芯国际", "category": "A股",
                                             "orgId": "gshk0000981"}])
        return httpx.Response(200, json={"data": {"records": [{"SECCODE": "688981",
                                                              "ORGNAME": "中芯国际集成电路制造有限公司"}]}})

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        result = CompanyDirectory(tmp_path, client=client).search("中芯国际集成电路制造有限公司")
    assert result.companies[0].code == "688981"
    assert result.companies[0].verified
    assert result.warnings and "官方公司搜索" in result.warnings[0]
    assert requests.count("/new/data/szse_stock.json") == 2


def test_transient_non_json_response_is_retried_once(tmp_path):
    attempts = []

    def handler(request):
        attempts.append(str(request.url))
        return httpx.Response(200, text="upstream temporarily unavailable") if len(attempts) == 1 else \
            httpx.Response(200, json={"hits": 0, "data": []})

    company = Company("688981", "中芯国际集成电路制造有限公司", "中芯国际", "上交所", "gshk0000981")
    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        result = MaterialDiscovery(tmp_path, client=client).search(company, kind="report")
    assert not result.candidates
    assert len(attempts) == 2


def test_access_limits_are_not_retried_or_hidden_as_no_reports(tmp_path):
    attempts = []

    def handler(request):
        attempts.append(str(request.url))
        return httpx.Response(429)

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        with pytest.raises(SourceLookupError, match="联网检索失败"):
            MaterialDiscovery(tmp_path, client=client).search(
                Company("688981", "中芯国际", "中芯国际", "上交所"), kind="report")
    assert len(attempts) == 1


def test_bse_renumbered_filings_preserve_official_historical_code(tmp_path):
    company = Company("920001", "佛山纬达光电材料股份有限公司", "纬达光电", "北交所", "9900037542")
    stamp = int(datetime(2025, 8, 27, tzinfo=timezone.utc).timestamp() * 1000)
    row = {"secCode": "873001", "secName": "纬达光电", "orgId": company.org_id,
           "announcementTime": stamp, "announcementId": "1234", "announcementTitle": "2025年半年度报告",
           "adjunctUrl": "finalpage/2025/a.PDF"}
    rows = [row, dict(row, secName="别的公司", announcementId="1235"),
            dict(row, secCode="600519", announcementId="1236"),
            dict(row, orgId="wrong-issuer", announcementId="1237")]
    with httpx.Client(transport=httpx.MockTransport(
        lambda request: httpx.Response(200, json={"announcements": rows, "hasMore": False}))) as client:
        result = MaterialDiscovery(tmp_path, client=client).search(
            company, start_date=date(2025, 1, 1), end_date=date(2025, 12, 31))
    assert len(result.candidates) == 1
    item = result.candidates[0]
    assert item.company_id == company.id and item.code == "920001"
    assert item.source_code == "873001" and "stockCode=873001" in item.source_url
    assert "历史代码" in item.verification and item.period == "2025H1"
    assert result.warnings


@pytest.mark.parametrize("title, expected", [
    ("2026年半年度报告", "2026H1"), ("2025年一季度报告", "2025Q1"),
    ("2025年第三季度报告", "2025Q3"), ("2025年三季度报告", "2025Q3"),
    ("2025年年度报告", "2025年度"), ("2025年年报", "2025年度"),
    ("2025Q2点评", "2025Q2"), ("经营点评", "待原文确认"),
])
def test_periods_are_comparable_across_exchange_title_styles(title, expected):
    assert sources._period(title) == expected


@pytest.mark.parametrize("header", ["2026年8月21日 公司研究/公司快报", "报告日期：2026年8月21日",
                                  "发布时间：2026-08-21"])
def test_actual_report_header_shape_does_not_confuse_market_data_date(tmp_path, header):
    pdfmetrics.registerFont(UnicodeCIDFont("STSong-Light"))
    output = io.BytesIO()
    canvas = Canvas(output)
    canvas.setFont("STSong-Light", 12)
    canvas.drawString(40, 780, "中芯国际（688981.SH）")
    canvas.drawString(40, 750, header)
    canvas.drawString(40, 720, "市场数据：2026年8月20日")
    canvas.drawString(40, 690, "山西证券")
    canvas.save()
    path = tmp_path / "report.pdf"
    path.write_bytes(output.getvalue())
    item = sources.Candidate("test:1", "上交所:688981", "中芯国际集成电路制造有限公司", "688981", "上交所",
                             "report", "季度点评", "待原文确认", "2026-08-21", "山西证券", "转载平台",
                             "https://data.eastmoney.com/report/zw_stock.jshtml?infocode=AP1", short_name="中芯国际")
    result = sources._verify_pdf(path, item)
    assert result["printed_dates"] == ["2026-08-21"]
    assert result["date_matched"] and not result["date_conflict"]
    assert result["institution_matched"]


def _layered_report(path, *, ticker="688981", original_date="2025-12-02", printed_date=True):
    pdfmetrics.registerFont(UnicodeCIDFont("STSong-Light"))
    output = io.BytesIO()
    canvas = Canvas(output)
    canvas.setFont("STSong-Light", 16)
    canvas.drawString(350, 780, f"中芯国际（{ticker}）")
    canvas.setFont("Helvetica", 12)
    canvas.drawString(351, 780.8, "[Table_StockNameRptType]")
    canvas.setFont("STSong-Light", 12)
    if printed_date:
        canvas.drawString(40, 740, f"发布时间：{original_date}")
    canvas.drawString(40, 710, "市场数据：2025-12-01")
    canvas.drawString(40, 680, "华安证券研究所")
    canvas.drawString(40, 650, "相关研究：中芯国际（688981）2025-09-28")
    canvas.showPage()
    canvas.setFont("STSong-Light", 12)
    canvas.drawString(40, 750, "相关研究：中芯国际（688981）2025-06-02")
    canvas.save()
    path.write_bytes(output.getvalue())


def _layered_candidate(**changes):
    values = {"id": "test:1", "company_id": "上交所:688981", "company_name": "中芯国际集成电路制造有限公司",
              "code": "688981", "exchange": "上交所", "kind": "report", "title": "季度点评",
              "period": "待原文确认", "published_at": "2025-12-08", "institution": "华安证券",
              "source_name": "转载平台", "source_url": "https://data.eastmoney.com/report/a",
              "short_name": "中芯国际"}
    values.update(changes)
    return sources.Candidate(**values)


def test_literal_template_overlay_does_not_corrupt_company_or_ticker(tmp_path):
    path = tmp_path / "layered.pdf"
    _layered_report(path)
    with sources.pdfplumber.open(path) as pdf:
        raw = pdf.pages[0].extract_text()
        clean = sources._cover_without_template_tags(pdf.pages[0])
    assert "[Table_StockNameRptType]" not in clean
    assert "中芯国际（688981）" in clean
    assert raw != clean
    result = sources._verify_pdf(path, _layered_candidate())
    assert result["company_matched"] and result["code_matched"]
    assert result["printed_dates"] == ["2025-12-02"]
    assert result["effective_published_at"] == "2025-12-02"
    assert result["platform_date_differs"] and not result["date_conflict"]


@pytest.mark.parametrize("ticker", ["00981.HK", "00981", "600519.SH"])
def test_same_name_other_listing_cannot_pass_using_related_a_share_mention(tmp_path, ticker):
    path = tmp_path / "other-listing.pdf"
    _layered_report(path, ticker=ticker)
    with pytest.raises(SourceLookupError, match="其他证券代码"):
        sources._verify_pdf(path, _layered_candidate())


def test_related_research_or_market_dates_cannot_replace_missing_publication_date(tmp_path):
    path = tmp_path / "no-publication-date.pdf"
    _layered_report(path, printed_date=False)
    result = sources._verify_pdf(path, _layered_candidate())
    assert result["printed_dates"] == []
    assert result["date_conflict"]
    assert "未能自动定位" in result["warnings"][0]
