from __future__ import annotations

import hashlib
import io
import json
from dataclasses import asdict, replace
from datetime import date, datetime, timezone

import httpx
import pytest
from reportlab.pdfgen.canvas import Canvas

from viewpoint_archive import company_sources as sources
from viewpoint_archive.company_sources import (
    Candidate,
    Company,
    CompanyDirectory,
    MaterialDiscovery,
    SourceLookupError,
    candidate_from_url,
    download_candidate,
    verify_local_material,
)

COMPANY = Company("000333", "美的集团股份有限公司", "美的集团", "深交所", "9900005965")
ROW = {"code": "000333", "zwjc": "美的集团", "category": "A股", "orgId": "9900005965", "pinyin": "mdjt"}


def client(handler):
    return httpx.Client(transport=httpx.MockTransport(handler))


def pdf(text="Example Technology 000333 Broker Securities 2025-08-01", pages=1):
    output = io.BytesIO()
    canvas = Canvas(output)
    for _ in range(pages):
        if text.endswith("2025-08-01"):
            canvas.drawString(40, 780, "2025-08-01")
        canvas.drawString(40, 740, text)
        canvas.showPage()
    canvas.save()
    return output.getvalue()


def candidate(**changes):
    result = Candidate("eastmoney:AP202508010001", COMPANY.id, "Example Technology", COMPANY.code,
                       COMPANY.exchange, "report", "2025 interim report", "2025H1", "2025-08-01",
                       "Broker Securities", "东方财富研报中心（转载平台）",
                       "https://data.eastmoney.com/report/zw_stock.jshtml?infocode=AP202508010001",
                       short_name="Example Technology", date_basis="平台日期")
    return replace(result, **changes)


def test_local_original_uses_cover_date_without_downloading_or_rewriting(tmp_path):
    original = tmp_path / "original.pdf"
    content = pdf()
    original.write_bytes(content)
    material = verify_local_material(candidate(published_at="2025-08-02"), original,
                                     expected_sha256=hashlib.sha256(content).hexdigest())
    assert material.metadata.published_at == date(2025, 8, 1)
    assert not material.metadata.date_conflict
    assert material.provenance["verification"]["platform_date_differs"]
    assert original.read_bytes() == content and len(list(tmp_path.iterdir())) == 1


def test_local_original_rejects_corruption_before_pdf_inspection(tmp_path):
    original = tmp_path / "original.pdf"
    original.write_bytes(pdf())
    with pytest.raises(SourceLookupError, match="指纹不一致"):
        verify_local_material(candidate(), original, expected_sha256="0" * 64)


def test_local_original_rejects_another_security_even_if_company_name_matches(tmp_path):
    original = tmp_path / "original.pdf"
    content = pdf("Example Technology (00300.HK) Broker Securities 2025-08-01")
    original.write_bytes(content)
    with pytest.raises(SourceLookupError, match="其他证券代码"):
        verify_local_material(candidate(), original, expected_sha256=hashlib.sha256(content).hexdigest())


def test_directory_supports_all_exchanges_full_name_and_code(tmp_path):
    rows = [ROW, dict(ROW, code="600519", orgId="gssh0600519", zwjc="贵州茅台"),
            dict(ROW, code="920001", orgId="bse1", zwjc="纬达光电"), dict(ROW, code="00300", category="港股")]

    def handler(request):
        if request.url.path.endswith("szse_stock.json"):
            return httpx.Response(200, json={"stockList": rows})
        if "getCompanyInfo" in request.url.path:
            code = request.url.params["scode"]
            return httpx.Response(200, json={"data": {"records": [{"SECCODE": code, "ORGNAME": code + "股份有限公司"}]}})
        assert request.url.path.endswith("topSearch/query")
        return httpx.Response(200, json=[ROW])

    with client(handler) as live:
        directory = CompanyDirectory(tmp_path, client=live)
        for term, exchange in [("000333", "深交所"), ("贵州", "上交所"), ("纬达", "北交所")]:
            found = directory.search(term).companies
            assert len(found) == 1
            assert found[0].exchange == exchange
            assert found[0].name.endswith("股份有限公司")
            assert found[0].verified
        assert directory.search("美的集团股份有限公司").companies[0].code == "000333"


def test_directory_missing_full_name_is_not_falsely_verified(tmp_path):
    def handler(request):
        if request.url.path.endswith(".json"):
            return httpx.Response(200, json={"stockList": [ROW]})
        return httpx.Response(200, json={"data": {"records": []}})
    with client(handler) as live:
        result = CompanyDirectory(tmp_path, client=live).search("美的")
    assert not result.companies[0].verified
    assert "全称待核验" in result.companies[0].name
    assert result.warnings


def test_directory_offline_without_cache_explicit_failure(tmp_path):
    with client(lambda request: (_ for _ in ()).throw(httpx.ConnectError("offline"))) as live:
        with pytest.raises(SourceLookupError, match="无法获取"):
            CompanyDirectory(tmp_path, client=live).search("美的")


def test_directory_schema_change_is_not_zero_results(tmp_path):
    with client(lambda request: httpx.Response(200, json={"newSchema": []})) as live:
        with pytest.raises(SourceLookupError):
            CompanyDirectory(tmp_path, client=live).search("美的")


def report_row(identifier="AP202508010001", **changes):
    row = {"infoCode": identifier, "stockCode": "000333", "publishDate": "2025-08-01 00:00:00",
           "orgSName": "国信证券", "title": "2025年中报点评"}
    row.update(changes)
    return row


def test_report_search_filters_code_dates_duplicates_and_recommends_same_broker(tmp_path):
    rows = [report_row(), report_row(), report_row("AP202507010001", publishDate="2025-07-01"),
            report_row("AP202507020001", publishDate="2025-07-02", orgSName="国金证券"),
            report_row("AP202509010001", publishDate="2025-09-01"),
            report_row("AP202507010002", stockCode="600519")]
    with client(lambda request: httpx.Response(200, json={"data": rows, "hits": len(rows)})) as live:
        result = MaterialDiscovery(tmp_path, client=live).search(asdict(COMPANY), kind="report",
            start_date=date(2025, 1, 1), end_date=date(2025, 12, 31), cutoff=date(2025, 8, 1))
    assert len(result.candidates) == 3
    assert result.candidates[0].recommended_pair_id == "eastmoney:AP202507010001"
    assert "转载" in result.candidates[0].source_name
    assert result.candidates[0].download_url == ""
    assert result.candidates[0].fulltext_available is None
    assert result.warnings


def test_report_search_does_not_download_candidates(tmp_path):
    seen = []
    def handler(request):
        seen.append(str(request.url))
        return httpx.Response(200, json={"data": [report_row()], "hits": 1})
    with client(handler) as live:
        MaterialDiscovery(tmp_path, client=live).search(COMPANY, kind="report", start_date=date(2025, 1, 1))
    assert len(seen) == 1 and seen[0].startswith(sources.REPORTS_URL)
    assert not list(tmp_path.glob("*.pdf"))


@pytest.mark.parametrize("second_page_fails", [False, True])
def test_two_year_report_catalog_paginates_and_keeps_verified_pages(tmp_path, second_page_fails):
    seen = []

    def handler(request):
        page = int(request.url.params["pageNo"])
        seen.append(page)
        if page == 2 and second_page_fails:
            return httpx.Response(503, json={})
        indices = range(50) if page == 1 else range(50, 52)
        return httpx.Response(200, json={"hits": 52, "pageNo": page,
            "data": [report_row(f"AP20250801{i:04}") for i in indices]})

    with client(handler) as live:
        result = MaterialDiscovery(tmp_path, client=live).search(COMPANY, kind="report", limit=200,
            start_date=date(2024, 1, 1), end_date=date(2025, 8, 1))
    assert seen == ([1, 2, 2] if second_page_fails else [1, 2])
    assert len(result.candidates) == (50 if second_page_fails else 52)
    assert bool(result.warnings) == second_page_fails
    if second_page_fails:
        assert "第 2 页" in result.warnings[0]


@pytest.mark.parametrize("response", [{"data": []}, {"hits": 2, "data": None}, {"data": [], "other": 0}])
def test_report_schema_failure_explicit(tmp_path, response):
    with client(lambda request: httpx.Response(200, json=response)) as live:
        with pytest.raises(SourceLookupError, match="格式变化"):
            MaterialDiscovery(tmp_path, client=live).search(COMPANY, kind="report")


def test_disclosure_dates_identity_and_abstract_handling(tmp_path):
    stamp = int(datetime(2025, 3, 31, tzinfo=timezone.utc).timestamp() * 1000)
    row = {"secCode": "000333", "orgId": COMPANY.org_id, "announcementTime": stamp,
           "announcementTitle": "2024年年度报告", "announcementId": "1222", "adjunctUrl": "finalpage/2025/a.PDF"}
    rows = [row, dict(row, announcementId="1223", announcementTitle="2024年年度报告摘要"),
            dict(row, announcementId="1224", orgId="other-company")]
    with client(lambda request: httpx.Response(200, json={"announcements": rows, "hasMore": False})) as live:
        result = MaterialDiscovery(tmp_path, client=live).search(COMPANY, start_date=date(2025, 1, 1))
    assert len(result.candidates) == 2
    abstract = next(item for item in result.candidates if "摘要" in item.title)
    assert abstract.fulltext_available is False
    assert abstract.published_at == "2025-03-31"
    assert result.warnings


def test_download_validates_pdf_meta_preserves_provenance_and_reuses_hash(tmp_path):
    seen = []
    def handler(request):
        seen.append(str(request.url))
        if request.url.host == "data.eastmoney.com":
            return httpx.Response(200, text='<a href="https://pdf.dfcfw.com/a.pdf?x=1">PDF</a>')
        return httpx.Response(200, content=pdf())
    with client(handler) as live:
        first = download_candidate(candidate(), tmp_path, client=live, cache_dir=tmp_path / "index")
        second = download_candidate(candidate(), tmp_path, client=live)
    assert len(seen) == 2
    assert first.path == second.path
    assert first.provenance["sha256"] == hashlib.sha256(first.path.read_bytes()).hexdigest()
    assert first.provenance["verification"]["institution_matched"]
    assert first.metadata.source_url == candidate().source_url
    assert not first.metadata.date_conflict
    assert second.provenance["status"] == "cached"
    assert json.loads(first.path.with_suffix(".json").read_text(encoding="utf-8"))["acquired_at"]


def test_platform_and_original_date_disagreement_is_flagged(tmp_path):
    with client(lambda request: httpx.Response(200, content=pdf())) as live:
        result = download_candidate(candidate(download_url="https://pdf.dfcfw.com/a.pdf",
                                              published_at="2025-08-02"), tmp_path, client=live)
    assert not result.metadata.date_conflict
    assert result.metadata.published_at == date(2025, 8, 1)
    assert result.provenance["verification"]["platform_date_differs"]
    assert result.provenance["verification"]["printed_dates"] == ["2025-08-01"]
    assert "不一致" in result.metadata.date_note


@pytest.mark.parametrize("content,pattern", [(pdf("Other Corp 600519 Broker Securities 2025-08-01"), "首页"),
                                           (pdf("Example Technology 000333 Different Broker 2025-08-01"), "券商")])
def test_download_rejects_wrong_company_or_broker_and_keeps_original(tmp_path, content, pattern):
    with client(lambda request: httpx.Response(200, content=content)) as live:
        with pytest.raises(SourceLookupError, match=pattern):
            download_candidate(candidate(download_url="https://pdf.dfcfw.com/a.pdf"), tmp_path, client=live)
    assert len(list(tmp_path.glob("*.pdf"))) == 1
    assert "verification_error" in json.loads(next(tmp_path.glob("*.json")).read_text(encoding="utf-8"))


def test_abstract_is_never_downloaded_as_full_text(tmp_path):
    with client(lambda request: pytest.fail("must not connect")) as live:
        with pytest.raises(SourceLookupError, match="摘要"):
            download_candidate(candidate(fulltext_available=False), tmp_path, client=live)


def test_abstract_page_without_pdf_explicitly_requires_upload(tmp_path):
    with client(lambda request: httpx.Response(200, text="<p>report abstract only</p>")) as live:
        with pytest.raises(SourceLookupError, match="未找到.*全文"):
            download_candidate(candidate(), tmp_path, client=live)


def test_unknown_redirect_domain_never_contacted(tmp_path):
    seen = []
    def handler(request):
        seen.append(str(request.url))
        return httpx.Response(302, headers={"location": "https://localhost/private.pdf"})
    with client(handler) as live:
        with pytest.raises(SourceLookupError, match="已登记"):
            download_candidate(candidate(download_url="https://pdf.dfcfw.com/a.pdf"), tmp_path, client=live)
    assert len(seen) == 1
    assert not list(tmp_path.glob("*.pdf"))


def test_dead_link_is_explicit_download_failure(tmp_path):
    with client(lambda request: httpx.Response(404)) as live:
        with pytest.raises(SourceLookupError, match="下载失败"):
            download_candidate(candidate(download_url="https://pdf.dfcfw.com/a.pdf"), tmp_path, client=live)


def test_page_limit_does_not_silently_extract_prefix(tmp_path, monkeypatch):
    monkeypatch.setattr(sources, "MAX_PDF_PAGES", 1)
    with client(lambda request: httpx.Response(200, content=pdf(pages=2))) as live:
        with pytest.raises(SourceLookupError, match="没有截取"):
            download_candidate(candidate(download_url="https://pdf.dfcfw.com/a.pdf"), tmp_path, client=live)


def test_broker_official_url_supported_without_fake_verification():
    item = candidate_from_url(COMPANY, "https://www.guosen.com.cn/research/a.pdf", kind="report",
                             title="研究报告", published_at=date(2025, 8, 1))
    assert item.institution == "国信证券"
    assert "原文待核验" in item.verification
    with pytest.raises(ValueError):
        candidate_from_url(COMPANY, "https://www.guosen.com.cn.evil.test/a.pdf", kind="report",
                           title="研究报告", published_at=date(2025, 8, 1))


def test_future_date_window_is_rejected_before_network(tmp_path):
    with client(lambda request: pytest.fail("must not connect")) as live:
        with pytest.raises(ValueError, match="历史截止日"):
            MaterialDiscovery(tmp_path, client=live).search(COMPANY, start_date=date(2026, 1, 1),
                                                            cutoff=date(2025, 1, 1))


def test_market_data_date_does_not_replace_report_header_date(tmp_path):
    output = io.BytesIO()
    canvas = Canvas(output)
    canvas.drawString(40, 750, "2025-08-01")
    canvas.drawString(40, 700, "Example Technology 000333 Broker Securities")
    canvas.drawString(40, 670, "Market data as of 2025-07-31")
    canvas.save()
    with client(lambda request: httpx.Response(200, content=output.getvalue())) as live:
        result = download_candidate(candidate(download_url="https://pdf.dfcfw.com/a.pdf"), tmp_path, client=live)
    assert not result.metadata.date_conflict
    assert result.metadata.published_at == date(2025, 8, 1)
    assert result.provenance["verification"]["printed_dates"] == ["2025-08-01"]


def test_overlapping_different_printed_dates_remain_a_conflict(tmp_path):
    output = io.BytesIO()
    canvas = Canvas(output)
    canvas.setFont("Helvetica", 12)
    canvas.drawString(40, 780, "2025-08-01")
    canvas.setFont("Times-Roman", 12)
    canvas.drawString(40.2, 780.1, "2025-08-02")
    canvas.setFont("Helvetica", 12)
    canvas.drawString(40, 720, "Example Technology 000333 Broker Securities")
    canvas.save()
    with client(lambda request: httpx.Response(200, content=output.getvalue())) as live:
        result = download_candidate(candidate(download_url="https://pdf.dfcfw.com/a.pdf"), tmp_path, client=live)
    assert result.metadata.date_conflict
    assert set(result.provenance["verification"]["printed_dates"]) == {"2025-08-01", "2025-08-02"}


def test_report_without_header_date_remains_pending(tmp_path):
    with client(lambda request: httpx.Response(200, content=pdf("Example Technology 000333 Broker Securities"))) as live:
        result = download_candidate(candidate(download_url="https://pdf.dfcfw.com/a.pdf"), tmp_path, client=live)
    assert result.metadata.date_conflict
    assert "未能自动定位" in result.metadata.date_note


def test_related_company_in_later_pages_does_not_validate_wrong_cover(tmp_path):
    output = io.BytesIO()
    canvas = Canvas(output)
    canvas.drawString(40, 750, "Other Corp 600519 Broker Securities")
    canvas.showPage()
    canvas.drawString(40, 750, "Peers: Example Technology 000333")
    canvas.save()
    with client(lambda request: httpx.Response(200, content=output.getvalue())) as live:
        with pytest.raises(SourceLookupError, match="首页"):
            download_candidate(candidate(download_url="https://pdf.dfcfw.com/a.pdf"), tmp_path, client=live)


def test_dual_date_cover_separates_report_date_and_market_data_date(tmp_path):
    """Report date + market data date on the same line or adjacent lines must not cause false date_conflict."""
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.cidfonts import UnicodeCIDFont

    if "STSong-Light" not in pdfmetrics.getRegisteredFontNames():
        pdfmetrics.registerFont(UnicodeCIDFont("STSong-Light"))
    output = io.BytesIO()
    canvas = Canvas(output)
    canvas.setFont("STSong-Light", 11)
    canvas.drawString(40, 770, "开源证券 证券研究报告")
    canvas.drawString(40, 750, "报告日期：2026年03月30日   市场数据：2026年03月27日")
    canvas.drawString(40, 725, "示例科技（000333.SZ）2025年报点评")
    canvas.drawString(40, 700, "数据日期：2026-03-27")
    canvas.save()
    cand = replace(candidate(download_url="https://pdf.dfcfw.com/dual.pdf"),
                   institution="开源证券", published_at="2026-03-30")
    with client(lambda request: httpx.Response(200, content=output.getvalue())) as live:
        result = download_candidate(cand, tmp_path, client=live)
    ver = result.provenance["verification"]
    assert not result.metadata.date_conflict
    assert result.metadata.published_at == date(2026, 3, 30)
    assert ver["printed_dates"] == ["2026-03-30"]
    assert ver.get("market_data_dates") == ["2026-03-27"]


def test_image_cover_ocr_fallback_and_hk_ticker_guard(tmp_path, monkeypatch):
    """When cover ticker/date live in a raster banner image, bounded OCR resolves identity while keeping A/H guard."""
    from PIL import Image
    from reportlab.lib.utils import ImageReader
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.cidfonts import UnicodeCIDFont

    if "STSong-Light" not in pdfmetrics.getRegisteredFontNames():
        pdfmetrics.registerFont(UnicodeCIDFont("STSong-Light"))

    def _pdf_with_cover_image(body_text: str, back_text: str) -> bytes:
        img_buf = io.BytesIO()
        Image.new("RGB", (200, 60), color=(240, 240, 240)).save(img_buf, format="PNG")
        img_buf.seek(0)
        out = io.BytesIO()
        cv = Canvas(out)
        cv.drawImage(ImageReader(img_buf), 40, 740, width=200, height=60)
        cv.setFont("STSong-Light", 10)
        cv.drawString(40, 680, body_text)
        for _ in range(3):
            cv.showPage()
        cv.setFont("STSong-Light", 10)
        cv.drawString(40, 740, back_text)
        cv.save()
        return out.getvalue()

    payload = _pdf_with_cover_image(
        "业绩简评：2026年4月27日公司发布一季报，营收快速增长。来源：公司年报、国金证券研究所",
        "本报告版权归“国金证券股份有限公司”所有",
    )
    cand = replace(candidate(download_url="https://pdf.dfcfw.com/imgcover.pdf"),
                   institution="国金证券", published_at="2026-05-05")

    # 1. Valid A-share OCR cover passes & resolves printed report date
    monkeypatch.setattr(
        sources,
        "_ocr_cover_banner",
        lambda _p: "国金证券\nExample Technology（000333.SZ）\n2026年04月30日\n公司点评\n证券研究报告",
    )
    with client(lambda request: httpx.Response(200, content=payload)) as live:
        result = download_candidate(cand, tmp_path / "ok", client=live)
    ver = result.provenance["verification"]
    assert ver["cover_ocr_used"] is True
    assert not result.metadata.date_conflict
    assert result.metadata.published_at == date(2026, 4, 30)
    assert ver["printed_dates"] == ["2026-04-30"]

    # 2. Hong Kong ticker in OCR cover must still be rejected strictly
    monkeypatch.setattr(
        sources,
        "_ocr_cover_banner",
        lambda _p: "国金证券\nExample Technology（06690.HK）\n2026年04月30日\n证券研究报告",
    )
    with client(lambda request: httpx.Response(200, content=payload)) as live:
        with pytest.raises(SourceLookupError, match="其他证券代码"):
            download_candidate(cand, tmp_path / "hk", client=live)

