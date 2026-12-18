"""Tests for CNINFO Investor Relations Q&A PDFs and Eastmoney industry reports expansion."""
from __future__ import annotations

from dataclasses import asdict
from datetime import date, datetime, timezone
from pathlib import Path

import httpx

from viewpoint_archive.company_sources import Candidate, Company, MaterialDiscovery
from viewpoint_archive.online_analysis import _normalize as normalize_online_spec


def test_cninfo_ir_records_and_eastmoney_industry_reports_discovery_and_spec(tmp_path: Path):
    company = Company("002407", "多氟多新材料股份有限公司", "多氟多", "SZSE", org_id="9900012449")
    ts_ms = int(datetime(2026, 6, 26, 10, 0, tzinfo=timezone.utc).timestamp() * 1000)

    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if "hisAnnouncement/query" in url:
            body = request.content.decode("utf-8", errors="ignore")
            if "tabName=relation" in body:
                return httpx.Response(200, json={
                    "totalAnnouncement": 1,
                    "announcements": [{
                        "announcementId": "1225390675",
                        "announcementTitle": "2026年6月25日投资者关系活动记录表",
                        "announcementTime": ts_ms,
                        "adjunctUrl": "finalpage/2026-06-26/1225390675.PDF",
                    }],
                })
            return httpx.Response(200, json={"totalAnnouncement": 0, "announcements": [], "hasMore": False})
        if "reportapi.eastmoney.com/report/list" in url:
            qtype = request.url.params.get("qType")
            if qtype == "0":
                return httpx.Response(200, json={
                    "hits": 1,
                    "TotalPage": 1,
                    "pageNo": 1,
                    "data": [{
                        "infoCode": "AP202610280001",
                        "title": "三季度业绩点评：高端特气加速布局",
                        "orgSName": "华安证券",
                        "publishDate": "2026-10-28 00:00:00",
                        "stockCode": "002407",
                        "stockName": "多氟多",
                        "indvInduCode": "538",
                        "indvInduName": "化学制品",
                    }],
                })
            if qtype == "1":
                return httpx.Response(200, json={
                    "hits": 2,
                    "data": [
                        {
                            "infoCode": "AP202612150001",
                            "title": "基础化工周报：原油下跌",
                            "orgSName": "中银证券",
                            "publishDate": "2026-12-15 00:00:00",
                        },
                        {
                            "infoCode": "AP202611200002",
                            "title": "六氟磷酸锂行业深度：多氟多等龙头盈利拐点已至",
                            "orgSName": "中信证券",
                            "publishDate": "2026-11-20 00:00:00",
                        },
                    ],
                })
        return httpx.Response(404)

    client = httpx.Client(transport=httpx.MockTransport(handler))
    discovery = MaterialDiscovery(tmp_path / "cache", client=client)

    disc_res = discovery.search(
        company, kind="disclosure",
        start_date=date(2025, 1, 1), end_date=date(2026, 12, 18),
        include_ir_records=True,
    )
    ir_cands = [c for c in disc_res.candidates if c.id.startswith("cninfo-ir:")]
    assert len(ir_cands) == 1
    assert ir_cands[0].kind == "supporting"
    assert ir_cands[0].period == "机构调研纪要"
    assert ir_cands[0].fulltext_available is True

    rep_res = discovery.search(
        company, kind="report",
        start_date=date(2025, 1, 1), end_date=date(2026, 12, 18),
        include_industry_reports=True,
    )
    ind_cands = [c for c in rep_res.candidates if c.id.startswith("eastmoney-ind:")]
    assert len(ind_cands) == 2
    assert all(c.kind == "supporting" for c in ind_cands)
    assert any("多氟多" in c.title for c in ind_cands)

    # Verify online_analysis._normalize accepts supporting candidates cleanly
    norm = normalize_online_spec({
        "request_id": "req-sup-1",
        "mode": "research",
        "company": {"name": "多氟多新材料股份有限公司", "short_name": "多氟多", "code": "002407", "exchange": "SZSE"},
        "cutoff": "2026-12-18",
        "selected_candidates": {
            "disclosure": [],
            "report": [asdict(c) for c in rep_res.candidates if c.kind == "report"],
            "supporting": [asdict(ir_cands[0]), asdict(ind_cands[0])],
        },
    })
    assert len(norm["selected_candidates"]["supporting"]) == 2


def test_verify_local_material_maps_supporting_kind_to_valid_document_meta(tmp_path: Path):
    """Supporting candidates must map to valid DocumentMeta.kind ('disclosure' or 'report')."""
    from reportlab.pdfgen import canvas

    from viewpoint_archive.company_sources import hash_file, verify_local_material

    ir_pdf = tmp_path / "ir.pdf"
    c = canvas.Canvas(str(ir_pdf))
    c.drawString(72, 750, "002407 Investor Relations Q&A 2026-06-25")
    c.save()

    ir_cand = Candidate(
        id="cninfo-ir:1225390675",
        kind="supporting",
        company_id="深交所:002407",
        company_name="多氟多新材料股份有限公司",
        short_name="多氟多",
        exchange="深交所",
        code="002407",
        title="2026年6月25日投资者关系活动记录表",
        institution="多氟多新材料股份有限公司",
        published_at="2026-06-26",
        period="机构调研纪要",
        source_name="巨潮资讯 · 投资者关系活动记录表",
        source_url="https://static.cninfo.com.cn/finalpage/2026-06-26/1225390675.PDF",
        download_url="https://static.cninfo.com.cn/finalpage/2026-06-26/1225390675.PDF",
        date_basis="巨潮官方披露日期",
        verification="官方巨潮机构调研原件",
        fulltext_available=True,
    )
    ir_mat = verify_local_material(ir_cand, ir_pdf, expected_sha256=hash_file(ir_pdf))
    assert ir_mat.metadata.kind == "disclosure"

    ind_pdf = tmp_path / "ind.pdf"
    c2 = canvas.Canvas(str(ind_pdf))
    c2.drawString(72, 750, "Basic Chemical Industry Weekly Report 2026-09-01")
    c2.save()

    ind_cand = Candidate(
        id="eastmoney-ind:AP20260901001",
        kind="supporting",
        company_id="深交所:002407",
        company_name="多氟多新材料股份有限公司",
        short_name="多氟多",
        exchange="深交所",
        code="002407",
        title="〔行业研报〕基础化工行业周报",
        institution="华泰证券",
        published_at="2026-09-01",
        period="行业研报",
        source_name="东方财富 · 行业研报",
        source_url="https://data.eastmoney.com/report/zw_industry.jshtml?encodeUrl=abc",
        download_url="https://pdf.dfcfw.com/pdf/H3_AP20260901001_1.pdf",
        date_basis="东方财富行业研报发布日期",
        verification="东方财富行业研报 PDF 原件",
        fulltext_available=True,
    )
    ind_mat = verify_local_material(ind_cand, ind_pdf, expected_sha256=hash_file(ind_pdf))
    assert ind_mat.metadata.kind == "report"


def test_online_analysis_collect_supporting_end_to_end(tmp_path: Path):
    """End-to-end _collect('supporting', ...) must accept both CNINFO IR and Eastmoney industry PDFs."""
    import time

    from reportlab.pdfgen import canvas

    from viewpoint_archive.archive import RunArchive
    from viewpoint_archive.company_sources import hash_file, verify_local_material
    from viewpoint_archive.materials import MaterialLibrary
    from viewpoint_archive.online_analysis import OnlineAnalysisManager

    archive = RunArchive(tmp_path / "archive")
    library = MaterialLibrary(archive)
    ir_pdf = tmp_path / "ir.pdf"
    c1 = canvas.Canvas(str(ir_pdf))
    c1.drawString(72, 750, "002407 Investor Relations Q&A 2026-06-25")
    c1.save()

    ind_pdf = tmp_path / "ind.pdf"
    c2 = canvas.Canvas(str(ind_pdf))
    c2.drawString(72, 750, "Basic Chemical Industry Weekly Report 2026-09-01")
    c2.save()

    ir_cand = Candidate(
        id="cninfo-ir:1225390675",
        kind="supporting",
        company_id="深交所:002407",
        company_name="多氟多新材料股份有限公司",
        short_name="多氟多",
        exchange="深交所",
        code="002407",
        title="2026年6月25日投资者关系活动记录表",
        institution="多氟多新材料股份有限公司",
        published_at="2026-06-26",
        period="机构调研纪要",
        source_name="巨潮资讯 · 投资者关系活动记录表",
        source_url="https://static.cninfo.com.cn/finalpage/2026-06-26/1225390675.PDF",
        download_url="https://static.cninfo.com.cn/finalpage/2026-06-26/1225390675.PDF",
        date_basis="巨潮官方披露日期",
        verification="官方巨潮机构调研原件",
        fulltext_available=True,
    )
    ind_cand = Candidate(
        id="eastmoney-ind:AP20260901001",
        kind="supporting",
        company_id="深交所:002407",
        company_name="多氟多新材料股份有限公司",
        short_name="多氟多",
        exchange="深交所",
        code="002407",
        title="〔行业研报〕基础化工行业周报",
        institution="华泰证券",
        published_at="2026-09-01",
        period="行业研报",
        source_name="东方财富 · 行业研报",
        source_url="https://data.eastmoney.com/report/zw_industry.jshtml?encodeUrl=abc",
        download_url="https://pdf.dfcfw.com/pdf/H3_AP20260901001_1.pdf",
        date_basis="东方财富行业研报发布日期",
        verification="东方财富行业研报 PDF 原件",
        fulltext_available=True,
    )
    pdf_map = {ir_cand.id: ir_pdf, ind_cand.id: ind_pdf}

    def fake_downloader(cand, out_dir, **kwargs):
        import shutil

        out_dir = Path(out_dir)
        out_dir.mkdir(parents=True, exist_ok=True)
        dest = out_dir / pdf_map[cand.id].name
        shutil.copy2(pdf_map[cand.id], dest)
        return verify_local_material(cand, dest, expected_sha256=hash_file(dest))

    svc = OnlineAnalysisManager(archive, library, downloader=fake_downloader)
    try:
        job = {
            "id": "test-sup-job",
            "attempt": 1,
            "spec": {
                "company": {
                    "code": "002407",
                    "exchange": "深交所",
                    "name": "多氟多新材料股份有限公司",
                    "short_name": "多氟多",
                },
                "financial_start": "2025-12-12",
                "report_start": "2025-12-12",
                "end_date": "2026-12-17",
                "financial_comparison_type": "range_analysis",
                "selected_candidates": {
                    "disclosure": [],
                    "report": [],
                    "supporting": [asdict(ir_cand), asdict(ind_cand)],
                },
            },
            "candidates": {},
            "materials": [],
            "events": [],
            "gaps": [],
            "warnings": [],
            "selected_bytes": 0,
        }
        svc._save = lambda j: None  # type: ignore[method-assign]
        svc._cancelled = lambda jid: False  # type: ignore[method-assign]
        selected = svc._collect(job, "supporting", 2, time.monotonic() + 30)
        assert len(selected) == 2
        assert len(job["selection_plans"]["supporting"]["document_ids"]) == 2
    finally:
        svc.close()
        library.close()
