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


@pytest.mark.parametrize("header", ["2026年8月21日 公司研究/公司快报", "报告日期：2026年8月21日"])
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
