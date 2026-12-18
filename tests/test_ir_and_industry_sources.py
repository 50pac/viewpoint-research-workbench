"""Tests for CNINFO Investor Relations Q&A PDFs and Eastmoney industry reports expansion."""
from __future__ import annotations

from dataclasses import asdict
from datetime import date, datetime, timezone
from pathlib import Path

import httpx

from viewpoint_archive.company_sources import Company, MaterialDiscovery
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
