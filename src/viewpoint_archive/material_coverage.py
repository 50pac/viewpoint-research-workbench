"""Summarize the current picker window without retrieving or interpreting originals."""
from __future__ import annotations

from collections import Counter, defaultdict
from datetime import date

from .material_selection import financial_candidates

_PERIODS = ("Q1", "H1", "Q3", "FY")


def material_coverage(rows):
    """Rows have already been scoped by company and provable availability date."""
    filings = defaultdict(Counter)
    reports = defaultdict(Counter)
    for row in rows:
        candidate = row.get("candidate") or {}
        status = "已入库" if not row["online"] else "已下载待核" if row["downloaded"] else "目录待取"
        if candidate.get("fulltext_available") is False:
            continue
        if row["kind"] == "disclosure":
            value = row["value"]
            eligible = financial_candidates([value])
            if eligible:
                filings[eligible[0]["report_period"]][status] += 1
        elif row["kind"] == "report":
            published = date.fromisoformat(row["published_at"])
            quarter = f"{published.year} Q{1 + (published.month - 1) // 3}"
            reports[(quarter, row["institution"] or "机构待核")][status] += 1

    periods = sorted((int(label[:4]), _PERIODS.index(label[4:])) for label in filings)
    if periods:
        first, last = periods[0], periods[-1]
        for year in range(first[0], last[0] + 1):
            for index, period in enumerate(_PERIODS):
                if first <= (year, index) <= last:
                    filings.setdefault(f"{year}{period}", Counter())

    columns = ("已入库", "已下载待核", "目录待取")
    filing_rows = []
    for period in sorted(filings, key=lambda label: (label[:4], _PERIODS.index(label[4:]))):
        counts = filings[period]
        status = "已有入库记录" if counts["已入库"] else "待取证" if counts else "清单中缺期"
        filing_rows.append({"报告期": period, **{key: counts[key] for key in columns}, "状态": status})
    return (
        filing_rows,
        [{"公开日期所在季度": quarter, "机构": institution, **{key: counts[key] for key in columns}}
         for (quarter, institution), counts in sorted(reports.items())],
    )
