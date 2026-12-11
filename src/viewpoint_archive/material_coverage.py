"""Summarize the current picker window and build the three two-year checklists.

Never retrieves or interprets originals. Keeps initial and revised filing
versions separate while highlighting missing periods and missing originals.
"""
from __future__ import annotations

import re
from collections import Counter, defaultdict
from datetime import date

from .material_selection import financial_candidates
from .temporal_material_plan import REVISION_PATTERN, filing_period

_PERIODS = ("Q1", "H1", "Q3", "FY")
# Statutory A-share regular filing windows:
# - Q1 report of year Y: due by Apr 30 of Y (normally published in Apr of Y)
# - H1 report of year Y: due by Aug 31 of Y (normally published Jul-Aug of Y)
# - Q3 report of year Y: due by Oct 31 of Y (normally published in Oct of Y)
# - FY report of year Y: due by Apr 30 of Y+1 (normally published Jan-Apr of Y+1)
_REPORT_DEADLINES = {
    "Q1": lambda y: date(y, 4, 30),
    "H1": lambda y: date(y, 8, 31),
    "Q3": lambda y: date(y, 10, 31),
    "FY": lambda y: date(y + 1, 4, 30),
}
_REPORT_EARLIEST = {
    "Q1": lambda y: date(y, 4, 1),
    "H1": lambda y: date(y, 7, 1),
    "Q3": lambda y: date(y, 10, 1),
    "FY": lambda y: date(y + 1, 1, 1),
}
_EVENT_PATTERN = re.compile(
    r"(20\d{2})\s*年?\s*(年报|年度报告|半年报|半年度报告|中报|一季报|一季度报告|第一季度报告|三季报|三季度报告|第三季度报告)"
)
_PERIODIC_REPORT_TITLE = re.compile(
    r"(?:年度报告|年报|半年度报告|半年报|第一季度报告|一季度报告|一季报|第三季度报告|三季度报告|三季报)"
)
_NON_PERIODIC_NOTICE = re.compile(
    r"摘要|英文|更正公告|补充公告|提示性公告|预告|快报|说明会|审计报告|审阅报告|权益分派|关联交易|"
    r"决议|意见|核查|鉴证|承诺|专项报告|募集资金|内控|内部控制|社会责任|ESG|可持续发展|估值提升|投资者关系|调研"
)
_ANNOUNCEMENT_ONLY_SOURCES = {"巨潮资讯（相关公告）", "AKShare（投资者关系调研）"}


def _is_periodic_filing(title: str, source_name: str) -> bool:
    """Distinguish full periodic financial filings from related announcements / notices."""
    if source_name in _ANNOUNCEMENT_ONLY_SOURCES:
        return False
    text = str(title or "")
    return bool(_PERIODIC_REPORT_TITLE.search(text)) and not bool(_NON_PERIODIC_NOTICE.search(text))


def expected_filing_periods(start_date: date, end_date: date) -> list[str]:
    """Return statutory A-share periodic filing labels expected to publish in [start_date, end_date]."""
    if start_date > end_date:
        return []
    expected: list[str] = []
    for year in range(start_date.year - 1, end_date.year + 1):
        for code in _PERIODS:
            earliest = _REPORT_EARLIEST[code](year)
            deadline = _REPORT_DEADLINES[code](year)
            # A period belongs to the window when its statutory disclosure window
            # intersects [start_date, end_date] and the deadline has arrived by end_date.
            if deadline >= start_date and earliest <= end_date and deadline <= end_date:
                expected.append(f"{year}{code}")
    return sorted(set(expected), key=lambda label: (int(label[:4]), _PERIODS.index(label[4:])))


def _report_event_tag(title: str) -> str:
    match = _EVENT_PATTERN.search(str(title or ""))
    if not match:
        return ""
    period = filing_period(match.group(0), "")
    if isinstance(period, tuple) and len(period) == 2:
        return f"{period[0]}{period[1]}"
    return str(period or "")


def _row_title(row: dict) -> str:
    value = row.get("value")
    if isinstance(value, dict):
        return str(value.get("title") or "")
    meta = getattr(value, "meta", None)
    return str(getattr(meta, "title", "") or row.get("title") or "")


def _row_source_name(row: dict) -> str:
    candidate = row.get("candidate") or {}
    if isinstance(candidate, dict) and candidate.get("source_name"):
        return str(candidate["source_name"])
    return "本地资料库" if not row.get("online") else "公开目录"


def _row_source_url(row: dict) -> str:
    candidate = row.get("candidate") or {}
    if isinstance(candidate, dict) and candidate.get("source_url"):
        return str(candidate["source_url"])
    return ""


def _row_id(row: dict) -> str:
    candidate = row.get("candidate") or {}
    if isinstance(candidate, dict) and candidate.get("id"):
        return str(candidate["id"])
    value = row.get("value")
    if isinstance(value, dict) and value.get("id"):
        return str(value["id"])
    return str(getattr(value, "id", "") or "")


def summarize_three_checklists(
    rows,
    *,
    start_date: date | None = None,
    end_date: date | None = None,
) -> dict[str, list[dict]]:
    """Build the three standard Step-2 checklists over scoped company rows.

    Returns ``{"filings": ..., "reports": ..., "missing_originals": ...}``:
    1. ``filings``: expected periodic filings, missing periods, initial & revised dates.
    2. ``reports``: broker reports grouped by publication quarter & institution + events.
    3. ``missing_originals``: catalog entries lacking a verified archived original.
    """
    filings: dict[str, Counter] = defaultdict(Counter)
    filing_versions: dict[str, dict[str, list[str]]] = defaultdict(lambda: {"initial": [], "revised": []})
    reports: dict[tuple[str, str], Counter] = defaultdict(Counter)
    report_events: dict[tuple[str, str], set[str]] = defaultdict(set)
    missing_originals: list[dict] = []

    for row in rows:
        candidate = row.get("candidate") or {}
        if isinstance(candidate, dict) and candidate.get("fulltext_available") is False:
            continue
        is_online = bool(row.get("online"))
        is_downloaded = bool(row.get("downloaded"))
        status = "已入库" if not is_online else "已下载待核" if is_downloaded else "目录待取"
        title = _row_title(row)
        published_at = str(row.get("published_at") or "")
        kind = str(row.get("kind") or "")

        if kind == "disclosure":
            source_name = _row_source_name(row)
            is_periodic = _is_periodic_filing(title, source_name)
            eligible = financial_candidates([row["value"]]) if is_periodic else []
            if eligible:
                period = eligible[0]["report_period"]
                filings[period][status] += 1
                is_revision = bool(REVISION_PATTERN.search(title))
                bucket = "revised" if is_revision else "initial"
                if published_at:
                    filing_versions[period][bucket].append(published_at)
                if isinstance(candidate, dict):
                    if candidate.get("first_announced_at"):
                        filing_versions[period]["initial"].append(str(candidate["first_announced_at"]))
                    if candidate.get("corrected_at"):
                        filing_versions[period]["revised"].append(str(candidate["corrected_at"]))
        elif kind == "report":
            try:
                published = date.fromisoformat(published_at[:10])
                quarter = f"{published.year} Q{1 + (published.month - 1) // 3}"
            except ValueError:
                quarter = "日期待核"
            institution = str(row.get("institution") or "机构待核")
            reports[(quarter, institution)][status] += 1
            event_tag = _report_event_tag(title)
            if event_tag:
                report_events[(quarter, institution)].add(event_tag)

        if is_online:
            doc_type = (
                "研报" if kind == "report"
                else "定期报告" if _is_periodic_filing(title, _row_source_name(row))
                else "相关公告"
            )
            missing_originals.append({
                "资料类型": doc_type,
                "标题": title or "未命名资料",
                "机构": str(row.get("institution") or "公司披露"),
                "目录日期": published_at or "日期待核",
                "来源": _row_source_name(row),
                "当前状态": status,
                "来源链接": _row_source_url(row),
                "候选编号": _row_id(row),
            })

    if start_date and end_date:
        for period in expected_filing_periods(start_date, end_date):
            filings.setdefault(period, Counter())
    else:
        periods = sorted((int(label[:4]), _PERIODS.index(label[4:])) for label in filings)
        if periods:
            first, last = periods[0], periods[-1]
            for year in range(first[0], last[0] + 1):
                for index, period in enumerate(_PERIODS):
                    if first <= (year, index) <= last:
                        filings.setdefault(f"{year}{period}", Counter())

    columns = ("已入库", "已下载待核", "目录待取")
    filing_rows = []
    for period in sorted(filings, key=lambda label: (int(label[:4]), _PERIODS.index(label[4:]))):
        counts = filings[period]
        versions = filing_versions[period]
        initial_date = min(versions["initial"]) if versions["initial"] else ""
        revised_date = max(versions["revised"]) if versions["revised"] else ""
        state = "已有入库记录" if counts["已入库"] else "待取证" if counts else "清单中缺期"
        filing_rows.append({
            "报告期": period,
            "初版日期": initial_date or "—",
            "更正版日期": revised_date or "—",
            **{key: counts[key] for key in columns},
            "状态": state,
        })

    report_rows = []
    for (quarter, institution), counts in sorted(reports.items()):
        events = sorted(report_events[(quarter, institution)])
        report_rows.append({
            "公开日期所在季度": quarter,
            "机构": institution,
            "关联财报事件": "、".join(events) if events else "—",
            **{key: counts[key] for key in columns},
        })

    missing_originals.sort(key=lambda item: (item["目录日期"], item["资料类型"], item["标题"]), reverse=True)
    return {"filings": filing_rows, "reports": report_rows, "missing_originals": missing_originals}


def material_coverage(rows):
    """Backward-compatible two-table summary over already-scoped rows."""
    result = summarize_three_checklists(rows)
    columns = ("已入库", "已下载待核", "目录待取")
    filings = [
        {"报告期": row["报告期"], **{key: row[key] for key in columns}, "状态": row["状态"]}
        for row in result["filings"]
    ]
    reports = [
        {"公开日期所在季度": row["公开日期所在季度"], "机构": row["机构"],
         **{key: row[key] for key in columns}}
        for row in result["reports"]
    ]
    return filings, reports
