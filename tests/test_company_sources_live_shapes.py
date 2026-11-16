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
                                  "发布时间：2026-08-21", "2026年 08月 21日 （维持）", "2026年8月21日（首次覆盖）"])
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


def _plain_chinese_pdf(path, lines):
    pdfmetrics.registerFont(UnicodeCIDFont("STSong-Light"))
    output = io.BytesIO()
    canvas = Canvas(output)
    canvas.setFont("STSong-Light", 12)
    for index, line in enumerate(lines):
        canvas.drawString(40, 780 - index * 25, line)
    canvas.save()
    path.write_bytes(output.getvalue())


@pytest.mark.parametrize("heading", ["中芯国际 00981.HK", "中芯国际：00981", "中芯国际 600519.SH"])
def test_foreign_listing_without_parentheses_is_not_rescued_by_related_a_code(tmp_path, heading):
    path = tmp_path / "foreign.pdf"
    _plain_chinese_pdf(path, [heading, "华安证券研究所", "报告日期：2025-12-02",
                             "相关研究：中芯国际（688981）2025-09-28"])
    with pytest.raises(SourceLookupError, match="其他证券代码"):
        sources._verify_pdf(path, _layered_candidate())


def test_name_without_target_a_share_code_is_insufficient_for_auto_match(tmp_path):
    path = tmp_path / "name-only.pdf"
    _plain_chinese_pdf(path, ["中芯国际", "华安证券研究所", "报告日期：2025-12-02"])
    with pytest.raises(SourceLookupError, match="目标 A 股股票代码"):
        sources._verify_pdf(path, _layered_candidate())


def test_two_explicit_publication_dates_remain_unresolved_even_when_one_matches_platform(tmp_path):
    path = tmp_path / "conflicting-publication-dates.pdf"
    _plain_chinese_pdf(path, ["中芯国际（688981）", "华安证券研究所", "报告日期：2025-12-02",
                             "发布时间：2026-10-20"])
    result = sources._verify_pdf(path, _layered_candidate(published_at="2025-12-02"))
    assert result["printed_dates"] == ["2025-12-02", "2026-10-20"]
    assert result["date_conflict"]
    assert "多个日期" in result["warnings"][0]


@pytest.mark.parametrize("reference", ["第三方预测来源：国信证券", "资料来源：国信证券研究所"])
def test_other_publisher_is_not_overridden_by_a_quote_or_source_credit(tmp_path, reference):
    path = tmp_path / "broker-citation.pdf"
    _plain_chinese_pdf(path, ["中芯国际（688981）", "华安证券研究所 公司点评", "报告日期：2025-12-02", reference])
    with pytest.raises(SourceLookupError, match="券商"):
        sources._verify_pdf(path, _layered_candidate(institution="国信证券"))
    result = sources._verify_pdf(path, _layered_candidate(institution="华安证券"))
    assert result["institution_matched"]
    assert result["institution_basis"] == "封面发布机构署名或报告归属声明"


def test_research_institute_production_credit_is_valid_without_text_logo(tmp_path):
    path = tmp_path / "image-logo.pdf"
    _plain_chinese_pdf(path, ["中芯国际（688981）", "报告日期：2025-12-02",
                             "资料来源：公司公告，华安证券研究所"])
    result = sources._verify_pdf(path, _layered_candidate())
    assert result["institution_matched"]
    assert "制表来源署名一致" in result["institution_basis"]


@pytest.mark.parametrize("credit", ["资料来源：公司公告、Wind、国信证券经济研究所整理",
                                   "资料来源：Wind，国信证券经济研究所整理"])
def test_economic_institute_production_credit_matches_corporate_broker_name(tmp_path, credit):
    path = tmp_path / "economic-institute.pdf"
    _plain_chinese_pdf(path, ["中芯国际（688981）", "报告日期：2025-12-02", credit])
    result = sources._verify_pdf(path, _layered_candidate(institution="国信证券股份有限公司"))
    assert result["institution_matched"]


def test_economic_institute_credit_never_overrides_another_publisher(tmp_path):
    path = tmp_path / "conflicting-economic-institute.pdf"
    _plain_chinese_pdf(path, ["中芯国际（688981）", "华安证券研究所 公司点评", "报告日期：2025-12-02",
                             "资料来源：公司公告、Wind、国信证券经济研究所整理"])
    with pytest.raises(SourceLookupError, match="券商"):
        sources._verify_pdf(path, _layered_candidate(institution="国信证券股份有限公司"))


def test_explicit_report_owner_wins_over_another_firms_production_credit(tmp_path):
    path = tmp_path / "owner.pdf"
    _plain_chinese_pdf(path, ["中芯国际（688981）", "报告日期：2025-12-02",
                             "本报告由华安证券股份有限公司在中华人民共和国提供。",
                             "资料来源：国信证券研究所"])
    assert sources._verify_pdf(path, _layered_candidate())["institution_matched"]
    with pytest.raises(SourceLookupError, match="券商"):
        sources._verify_pdf(path, _layered_candidate(institution="国信证券"))


@pytest.mark.parametrize("prefix", ["本报告由", "本研究报告由"])
def test_analyst_preparation_footer_proves_legal_publisher_without_short_brand_alias(tmp_path, prefix):
    path = tmp_path / "legal-publisher-footer.pdf"
    _plain_chinese_pdf(path, ["中芯国际（688981）", "公司研究", "报告日期：2025-12-02",
                             prefix + "浦银国际证券有限公司分析师编制，请阅读免责声明。"])
    assert sources._verify_pdf(path, _layered_candidate(institution="浦银国际证券"))["institution_matched"]
    with pytest.raises(SourceLookupError, match="券商"):
        sources._verify_pdf(path, _layered_candidate(institution="华安证券"))


def test_cited_analyst_declaration_does_not_prove_the_citing_report_publisher(tmp_path):
    path = tmp_path / "quoted-declaration.pdf"
    _plain_chinese_pdf(path, ["中芯国际（688981）", "报告日期：2025-12-02",
                             "引用第三方研报：本研究报告由浦银国际证券有限公司分析师编制。"])
    with pytest.raises(SourceLookupError, match="券商"):
        sources._verify_pdf(path, _layered_candidate(institution="浦银国际证券"))


def test_another_cover_publisher_is_not_overridden_by_analyst_preparation_footer(tmp_path):
    path = tmp_path / "conflicting-declaration.pdf"
    _plain_chinese_pdf(path, ["中芯国际（688981）", "华安证券研究所", "报告日期：2025-12-02",
                             "本研究报告由浦银国际证券有限公司分析师编制。"])
    for institution in ["华安证券", "浦银国际证券"]:
        with pytest.raises(SourceLookupError, match="券商"):
            sources._verify_pdf(path, _layered_candidate(institution=institution))


def _vertical_masthead_pdf(path, text, *, x=17, other_publisher="", page=1,
                           break_after=None):
    pdfmetrics.registerFont(UnicodeCIDFont("STSong-Light"))
    output = io.BytesIO()
    canvas = Canvas(output)
    canvas.setFont("STSong-Light", 12)
    canvas.drawString(70, 795, "中芯国际（688981）")
    canvas.drawString(70, 770, "报告日期：2025-12-02")
    if other_publisher:
        canvas.drawString(70, 745, other_publisher)
    if page != 1:
        canvas.showPage()
    canvas.setFont("STSong-Light", 16)
    for index, glyph in enumerate(text):
        extra = 60 if break_after is not None and index >= break_after else 0
        canvas.drawString(x, 650 - index * 16 - extra, glyph)
    # Body lines at the same heights force ordinary full-width extraction to
    # interleave the vertical masthead with unrelated report content.
    canvas.setFont("STSong-Light", 10)
    for index in range(25):
        canvas.drawString(70, 650 - index * 13, "营业收入与公司经营分析正文。")
    canvas.save()
    path.write_bytes(output.getvalue())


@pytest.mark.parametrize("name, institution", [("太平洋证券股份有限公司", "太平洋"),
                                              ("长江证券股份有限公司", "长江证券"),
                                              ("星河证券有限责任公司", "星河"),
                                              ("某某证券", "某某证券")])
@pytest.mark.parametrize("x", [17, 565])
def test_native_vertical_cover_masthead_proves_publisher_with_exact_broker_core(tmp_path, name, institution, x):
    path = tmp_path / "native-vertical-masthead.pdf"
    _vertical_masthead_pdf(path, name + "证券研究报告", x=x)
    result = sources._verify_pdf(path, _layered_candidate(institution=institution))
    assert result["institution_matched"]
    assert result["institution_witnesses"][0]["text"] == name + "证券研究报告"
    assert result["institution_witnesses"][0]["page"] == 1
    assert result["printed_dates"] == ["2025-12-02"]
    assert result["platform_date_differs"] and not result["date_conflict"]
    for wrong in ["太平", "太平洋国际", "其他证券"]:
        with pytest.raises(SourceLookupError, match="券商"):
            sources._verify_pdf(path, _layered_candidate(institution=wrong))


@pytest.mark.parametrize("text", [
    "资料来源：太平洋证券股份有限公司证券研究报告",
    "引用太平洋证券股份有限公司证券研究报告",
    "曾任职太平洋证券股份有限公司证券研究报告",
    "太平洋证券股份有限公司",
    "太平洋证券股份有限公司公司经营分析",
])
def test_vertical_citation_or_biography_is_not_a_report_masthead(tmp_path, text):
    path = tmp_path / "vertical-citation.pdf"
    _vertical_masthead_pdf(path, text)
    with pytest.raises(SourceLookupError, match="券商"):
        sources._verify_pdf(path, _layered_candidate(institution="太平洋"))


@pytest.mark.parametrize("kwargs", [{"x": 170}, {"page": 2}, {"break_after": 11}])
def test_vertical_signature_requires_cover_margin_and_contiguous_report_context(tmp_path, kwargs):
    path = tmp_path / "non-masthead-position.pdf"
    _vertical_masthead_pdf(path, "太平洋证券股份有限公司证券研究报告", **kwargs)
    with pytest.raises(SourceLookupError, match="券商"):
        sources._verify_pdf(path, _layered_candidate(institution="太平洋"))


def test_vertical_publisher_does_not_override_a_conflicting_cover_publisher(tmp_path):
    path = tmp_path / "conflicting-vertical-masthead.pdf"
    _vertical_masthead_pdf(path, "太平洋证券股份有限公司证券研究报告", other_publisher="华安证券研究所")
    for institution in ["太平洋", "华安证券"]:
        with pytest.raises(SourceLookupError, match="券商"):
            sources._verify_pdf(path, _layered_candidate(institution=institution))


@pytest.mark.parametrize("reference", ["普通引用：太平洋证券", "分析师曾就职太平洋证券", "太平洋的盈利预测"])
def test_short_directory_brand_does_not_turn_prose_into_publisher(tmp_path, reference):
    path = tmp_path / "short-brand-reference.pdf"
    _plain_chinese_pdf(path, ["中芯国际（688981）", "报告日期：2025-12-02", reference])
    with pytest.raises(SourceLookupError, match="券商"):
        sources._verify_pdf(path, _layered_candidate(institution="太平洋"))


@pytest.mark.parametrize("context", [None, "市场数据", "数据截至", "相关研究", "期末余额",
                                    "临床试验数据公布日期", "产品上市日期", "缺少分析师", "缺少联系信息"])
def test_isolated_multifont_sidebar_date_is_not_lost_or_confused_with_market_period(tmp_path, context):
    path = tmp_path / "sidebar-publication-date.pdf"
    pdfmetrics.registerFont(UnicodeCIDFont("STSong-Light"))
    output = io.BytesIO()
    canvas = Canvas(output)
    canvas.setFont("STSong-Light", 12)
    canvas.drawString(40, 795, "中芯国际（688981）")
    canvas.drawString(40, 770, "华安证券研究所")
    for index in range(21):
        canvas.drawString(40, 745 - index * 13, "公司经营分析正文与业务说明。")
    if context != "缺少分析师":
        canvas.drawString(410, 670, "医药分析师")
    if context != "缺少联系信息":
        canvas.drawString(410, 620, "(852) 2808 6434")
    if context and not context.startswith("缺少"):
        canvas.drawString(410, 598, context)
    x = 410
    for text, font in [("2025", "Helvetica"), ("年", "STSong-Light"), ("12", "Helvetica"),
                       ("月", "STSong-Light"), ("02", "Helvetica"), ("日", "STSong-Light")]:
        canvas.setFont(font, 10)
        canvas.drawString(x, 580, text)
        x += pdfmetrics.stringWidth(text, font, 10)
    canvas.save()
    path.write_bytes(output.getvalue())
    result = sources._verify_pdf(path, _layered_candidate(published_at="2025-12-02"))
    assert result["printed_dates"] == (["2025-12-02"] if context is None else [])
    assert result["date_conflict"] is (context is not None)


def test_a_share_discovery_excludes_foreign_listing_and_english_filing_scope(tmp_path):
    company = Company("688981", "中芯国际集成电路制造有限公司", "中芯国际", "上交所", "gshk0000981")
    stamp = int(datetime(2026, 4, 9, tzinfo=timezone.utc).timestamp() * 1000)
    titles = ["中芯国际2025年年度报告", "港股公告：2025年年报", "2025年年报（英文版）",
              "2025年年度报告（全球存托凭证GDR）", "2025年年度报告（境内存托凭证）"]
    rows = [{"secCode": company.code, "secName": company.short_name, "orgId": company.org_id,
             "announcementTime": stamp, "announcementId": str(1000 + index), "announcementTitle": title,
             "adjunctUrl": f"finalpage/2026/{index}.PDF"} for index, title in enumerate(titles)]
    with httpx.Client(transport=httpx.MockTransport(lambda request: httpx.Response(
            200, json={"announcements": rows, "hasMore": False}))) as client:
        result = MaterialDiscovery(tmp_path, client=client).search(company, start_date=date(2026, 1, 1))
    assert {item.title for item in result.candidates} == {titles[0], titles[4]}
    assert any("港股、境外存托或英文" in warning for warning in result.warnings)
