from __future__ import annotations

import json
import zipfile
from datetime import date, datetime, timezone
from pathlib import Path
from types import SimpleNamespace

import httpx

from viewpoint_archive.company_sources import Company, MaterialDiscovery
from viewpoint_archive.material_coverage import expected_filing_periods, summarize_three_checklists
from viewpoint_archive.two_year_catalog import (
    TwoYearCatalogBuilder,
    _normalize_akshare_cninfo_url,
    fetch_akshare_announcements,
    import_local_catalog,
)


def _ts_ms(day: str) -> int:
    return int(datetime.fromisoformat(day + "T09:00:00+08:00").astimezone(timezone.utc).timestamp() * 1000)


def _hgtech() -> Company:
    return Company(
        code="000988",
        name="华工科技产业股份有限公司",
        short_name="华工科技",
        exchange="深交所",
        org_id="gssz0000988",
    )


def _minimal_xlsx(path: Path, headers: list[str], rows: list[list[str]]) -> Path:
    def row_xml(idx: int, values: list[str]) -> str:
        cells = []
        for col_idx, val in enumerate(values):
            col_ref = chr(ord("A") + col_idx) + str(idx)
            cells.append(f'<c r="{col_ref}" t="inlineStr"><is><t>{val}</t></is></c>')
        return f'<row r="{idx}">' + "".join(cells) + "</row>"

    sheet_rows = [row_xml(1, headers)] + [row_xml(i + 2, r) for i, r in enumerate(rows)]
    sheet_xml = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
        "<sheetData>" + "".join(sheet_rows) + "</sheetData></worksheet>"
    )
    with zipfile.ZipFile(path, "w") as zf:
        zf.writestr("xl/worksheets/sheet1.xml", sheet_xml)
    return path


def test_expected_filing_periods_and_three_checklists_keep_initial_and_revised():
    periods = expected_filing_periods(date(2024, 12, 10), date(2026, 12, 9))
    assert periods == ["2024FY", "2025Q1", "2025H1", "2025Q3", "2025FY", "2026Q1", "2026H1", "2026Q3"]

    rows = [
        {
            "kind": "disclosure",
            "value": {"id": "doc-1", "title": "2025年年度报告", "kind": "disclosure", "published_at": "2026-03-26"},
            "candidate": None,
            "published_at": "2026-03-26",
            "institution": "华工科技",
            "online": False,
            "downloaded": True,
        },
        {
            "kind": "disclosure",
            "value": {
                "id": "cninfo:rev1",
                "title": "2025年年度报告（更新后）",
                "kind": "disclosure",
                "published_at": "2026-04-02",
                "first_announced_at": "2026-03-26",
                "corrected_at": "2026-04-02",
                "source_name": "巨潮资讯（官方披露）",
                "source_url": "https://www.cninfo.com.cn/new/disclosure/detail?stockCode=000988&announcementId=rev1",
            },
            "candidate": {
                "id": "cninfo:rev1",
                "first_announced_at": "2026-03-26",
                "corrected_at": "2026-04-02",
                "source_name": "巨潮资讯（官方披露）",
                "source_url": "https://www.cninfo.com.cn/new/disclosure/detail?stockCode=000988&announcementId=rev1",
            },
            "published_at": "2026-04-02",
            "institution": "华工科技",
            "online": True,
            "downloaded": False,
        },
        {
            "kind": "report",
            "value": {"id": "em:1", "title": "2025年报点评：光联接放量", "kind": "report", "published_at": "2026-03-27"},
            "candidate": {
                "id": "eastmoney:AP1",
                "source_name": "东方财富研报中心（转载平台）",
                "source_url": "https://data.eastmoney.com/report/zw_stock.jshtml?infocode=AP1",
            },
            "published_at": "2026-03-27",
            "institution": "国金证券",
            "online": True,
            "downloaded": False,
        },
    ]
    out = summarize_three_checklists(rows, start_date=date(2024, 12, 10), end_date=date(2026, 12, 9))
    by_period = {r["报告期"]: r for r in out["filings"]}
    assert by_period["2025FY"]["初版日期"] == "2026-03-26"
    assert by_period["2025FY"]["更正版日期"] == "2026-04-02"
    assert by_period["2025FY"]["已入库"] == 1
    assert by_period["2025FY"]["目录待取"] == 1
    assert by_period["2024FY"]["状态"] == "清单中缺期"

    assert out["reports"][0]["机构"] == "国金证券"
    assert out["reports"][0]["关联财报事件"] == "2025FY"
    assert len(out["missing_originals"]) == 2
    assert {item["候选编号"] for item in out["missing_originals"]} == {"cninfo:rev1", "eastmoney:AP1"}


def test_eastmoney_report_paging_failure_can_resume_without_losing_page_one(tmp_path):
    calls: list[int] = []
    fail_page_two = True

    def handler(request: httpx.Request) -> httpx.Response:
        page = int(request.url.params["pageNo"])
        calls.append(page)
        if page == 2 and fail_page_two:
            return httpx.Response(503, text="temporary outage")
        if page == 1:
            return httpx.Response(200, json={
                "hits": 2,
                "pageNo": 1,
                "data": [{
                    "stockCode": "000988", "publishDate": "2026-03-27",
                    "infoCode": "AP2026032701", "orgSName": "国金证券", "title": "2025年报点评",
                }],
            })
        return httpx.Response(200, json={
            "hits": 2,
            "pageNo": 2,
            "data": [{
                "stockCode": "000988", "publishDate": "2026-08-30",
                "infoCode": "AP2026083002", "orgSName": "国金证券", "title": "2026半年报点评",
            }],
        })

    client = httpx.Client(transport=httpx.MockTransport(handler))
    discovery = MaterialDiscovery(tmp_path, client=client)
    # Use limit=2 with page size forced via hits=2; page 1 returns 1 item and triggers page 2 check
    first = discovery.search(
        _hgtech(), kind="report", start_date=date(2025, 1, 1), end_date=date(2026, 12, 9), limit=2
    )
    # size=min(50,2)=2 so page 1 finishes unless total > size; test with limit=60 and hits=51
    assert len(first.candidates) == 1

    calls.clear()

    def handler_multi(request: httpx.Request) -> httpx.Response:
        page = int(request.url.params["pageNo"])
        calls.append(page)
        if page == 2 and fail_page_two:
            return httpx.Response(503, text="temporary outage")
        if page == 1:
            data = [
                {
                    "stockCode": "000988", "publishDate": "2026-03-27",
                    "infoCode": f"AP20260327{i:02d}", "orgSName": "国金证券", "title": f"报告{i}",
                }
                for i in range(50)
            ]
            return httpx.Response(200, json={"hits": 51, "pageNo": 1, "data": data})
        return httpx.Response(200, json={
            "hits": 51,
            "pageNo": 2,
            "data": [{
                "stockCode": "000988", "publishDate": "2026-08-30",
                "infoCode": "AP2026083099", "orgSName": "中邮证券", "title": "续查补回研报",
            }],
        })

    client2 = httpx.Client(transport=httpx.MockTransport(handler_multi))
    discovery2 = MaterialDiscovery(tmp_path, client=client2)
    interrupted = discovery2.search(
        _hgtech(), kind="report", start_date=date(2025, 1, 1), end_date=date(2026, 12, 9), limit=60
    )
    assert len(interrupted.candidates) == 50
    assert interrupted.resume_state is not None
    assert interrupted.resume_state["next_page"] == 2

    fail_page_two = False
    calls.clear()
    resumed = discovery2.search(
        _hgtech(), kind="report", start_date=date(2025, 1, 1), end_date=date(2026, 12, 9),
        limit=60, resume_from=interrupted.resume_state,
    )
    assert calls == [2]  # Did not re-fetch page 1
    assert resumed.resume_state is None
    assert len(resumed.candidates) == 51
    assert any(item.title == "续查补回研报" for item in resumed.candidates)


def test_cninfo_year_slicing_announcements_and_wind_import_in_two_year_builder(tmp_path):
    seen_dates: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if "hisAnnouncement/query" in str(request.url):
            body = dict(item.split("=", 1) for item in request.content.decode("utf-8").split("&") if "=" in item)
            se_date = body.get("seDate", "").replace("%7E", "~")
            seen_dates.append(se_date)
            if "2026" in se_date:
                anns = [
                    {
                        "secCode": "000988", "orgId": "gssz0000988", "announcementId": "a2025fy",
                        "announcementTitle": "2025年年度报告", "announcementTime": _ts_ms("2026-03-26"),
                        "adjunctUrl": "finalpage/2026-03-26/a2025fy.PDF",
                    },
                    {
                        "secCode": "000988", "orgId": "gssz0000988", "announcementId": "a2026yg",
                        "announcementTitle": "2026年半年度业绩预告", "announcementTime": _ts_ms("2026-07-12"),
                        "adjunctUrl": "finalpage/2026-07-12/a2026yg.PDF",
                    },
                ]
            else:
                anns = []
            return httpx.Response(200, json={"announcements": anns, "hasMore": False, "totalAnnouncement": len(anns)})
        return httpx.Response(200, json={"hits": 0, "pageNo": 1, "data": []})

    wind_csv = tmp_path / "wind_reports.csv"
    wind_csv.write_text(
        "股票代码,报告标题,发布日期,研究机构,类型\n"
        "000988.SZ,2025年报点评：光模块高速增长,2026-03-28,中金公司,研报\n"
        "600690.SH,海尔智家其他公司应跳过,2026-03-28,中金公司,研报\n",
        encoding="utf-8",
    )
    wind_xlsx = _minimal_xlsx(
        tmp_path / "wind_extra.xlsx",
        ["证券代码", "标题", "研报日期", "券商"],
        [["000988", "2026半年报点评：扩产兑现", "2026-08-29", "广发证券"]],
    )

    local_doc = SimpleNamespace(
        id="local-2025fy",
        meta=SimpleNamespace(
            company="华工科技",
            institution="华工科技",
            title="2025年年度报告",
            kind="disclosure",
            published_at=date(2026, 3, 26),
            source_url="",
        ),
    )

    client = httpx.Client(transport=httpx.MockTransport(handler))
    builder = TwoYearCatalogBuilder(tmp_path / "cache", client=client)
    res = builder.build(
        _hgtech(),
        cutoff=date(2026, 12, 9),
        window_days=729,
        local_documents=[local_doc],
        include_announcements=True,
        wind_files=[wind_csv, wind_xlsx],
    )
    # Multi-year slicing queried 2024, 2025, 2026 separately
    assert len(seen_dates) == 3
    assert any(item.title == "2026年半年度业绩预告" and item.kind == "disclosure" for item in res.candidates)
    # Wind CSV + XLSX both imported and wrong stock code skipped
    institutions = {row["机构"] for row in res.broker_reports}
    assert {"中金公司", "广发证券"} <= institutions
    assert any("已跳过 1 条与目标代码 000988 不符" in w for w in res.warnings)
    # Local 2025FY matched, so it is NOT in missing_originals, while Wind reports + notice ARE
    missing_titles = {row["标题"] for row in res.missing_originals}
    assert "2025年年度报告" not in missing_titles
    assert "2025年报点评：光模块高速增长" in missing_titles
    assert "2026半年报点评：扩产兑现" in missing_titles
    assert "2026年半年度业绩预告" in missing_titles


def test_import_local_catalog_json_and_akshare_adapter_url_normalization(monkeypatch):
    payload = json.dumps([
        {"code": "000988", "title": "2025三季报点评", "published_at": "2025-11-01", "institution": "开源证券"}
    ]).encode("utf-8")
    items, warnings = import_local_catalog(
        payload, _hgtech(), filename="wind.json", start_date=date(2025, 1, 1), end_date=date(2026, 12, 9)
    )
    assert len(items) == 1
    assert items[0].institution == "开源证券"
    assert not warnings

    # AKShare CNInfo URL normalization upgrades http:// and encodes spaces safely
    raw_url = (
        "http://www.cninfo.com.cn/new/disclosure/detail"
        "?stockCode=000988&announcementId=1225699584&announcementTime=2026-12-02 00:00:00"
    )
    normalized_url = _normalize_akshare_cninfo_url(raw_url)
    assert normalized_url.startswith("https://www.cninfo.com.cn/new/disclosure/detail")
    assert " " not in normalized_url

    class _FakeFrame:
        def __init__(self, rows):
            self._rows = rows

        def to_dict(self, orient="records"):
            return list(self._rows)

    fake_ak = SimpleNamespace(
        stock_zh_a_disclosure_report_cninfo=lambda **kw: _FakeFrame([
            {
                "代码": "000988",
                "公告标题": "关于继续开展外汇衍生品套期保值交易业务的公告",
                "公告时间": "2026-12-02 00:00:00",
                "公告链接": raw_url,
            }
        ]),
        stock_zh_a_disclosure_relation_cninfo=lambda **kw: _FakeFrame([
            {
                "代码": "000988",
                "公告标题": "2026年10月30日投资者关系活动记录表",
                "公告时间": "2026-10-30 17:02:14",
                "公告链接": raw_url.replace("1225699584", "1225647394"),
            }
        ]),
    )
    monkeypatch.setitem(__import__("sys").modules, "akshare", fake_ak)
    ak_items, ak_warnings = fetch_akshare_announcements(_hgtech(), date(2025, 1, 1), date(2026, 12, 9))
    assert not ak_warnings
    assert len(ak_items) == 2
    assert all(item.source_url.startswith("https://www.cninfo.com.cn/") for item in ak_items)
    assert {item.source_name for item in ak_items} == {"AKShare（巨潮公告）", "AKShare（投资者关系调研）"}


def test_related_announcements_do_not_pollute_expected_filings_checklist():
    rows = [
        {
            "kind": "disclosure",
            "value": {"id": "cninfo:ann1", "title": "关于2024年年度日常关联交易预计的公告", "kind": "disclosure", "published_at": "2024-12-31"},
            "candidate": {"id": "cninfo:ann1", "source_name": "巨潮资讯（相关公告）", "source_url": "https://www.cninfo.com.cn/a"},
            "published_at": "2024-12-31",
            "institution": "华工科技",
            "online": True,
            "downloaded": False,
        },
        {
            "kind": "disclosure",
            "value": {"id": "cninfo:fy24", "title": "2024年年度报告", "kind": "disclosure", "published_at": "2025-03-27"},
            "candidate": {"id": "cninfo:fy24", "source_name": "巨潮资讯（官方披露）", "source_url": "https://www.cninfo.com.cn/b"},
            "published_at": "2025-03-27",
            "institution": "华工科技",
            "online": True,
            "downloaded": False,
        },
    ]
    out = summarize_three_checklists(rows, start_date=date(2024, 12, 10), end_date=date(2025, 4, 30))
    by_period = {r["报告期"]: r for r in out["filings"]}
    assert by_period["2024FY"]["初版日期"] == "2025-03-27"
    assert by_period["2024FY"]["目录待取"] == 1
    by_title = {r["标题"]: r for r in out["missing_originals"]}
    assert by_title["关于2024年年度日常关联交易预计的公告"]["资料类型"] == "相关公告"
    assert by_title["2024年年度报告"]["资料类型"] == "定期报告"
