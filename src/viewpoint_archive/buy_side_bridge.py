"""Pass verified comparative flows to the PIT engine without inventing old filings."""
from __future__ import annotations

import re
from collections import defaultdict
from datetime import date
from decimal import Decimal, InvalidOperation
from typing import TYPE_CHECKING, Sequence

if TYPE_CHECKING:
    from .valuation_context import PointInTimeFinancialRecord


_FLOW_FIELDS = {
    "parent_profit": "parent_profit_cny",
    "parent_profit_ex_nonrecurring": "parent_profit_ex_nonrecurring_cny",
    "revenue": "revenue_cny",
    "total_revenue": "revenue_cny",
    "operating_cash_flow": "operating_cash_flow_cny",
    "cash_capex": "capex_cny",
}
_END = {"Q1": "03-31", "H1": "06-30", "Q3": "09-30"}


def dated_for_valuation(periods, archive, docs):
    """A printed date may precede the proven public listing of a document."""
    from .material_availability import source_available_dates

    selected = {p.document_id for p in periods if p.document_id}
    original_docs = [doc for k, doc in (docs or {}).items() if k in selected and hasattr(doc, "meta")]
    available = source_available_dates(archive, original_docs) if original_docs else {}
    return [
        p.model_copy(update={"published_at": str(available[p.document_id])})
        if available.get(p.document_id) and str(available[p.document_id]) > p.published_at else p
        for p in periods
    ]


def _paired_flows(row: dict, current: PointInTimeFinancialRecord, year: int, sub: str):
    """Require the same consolidated YTD metric on both sides of a disclosure."""
    dims = row.get("dimensions") or (row.get("analysis") or {}).get("dimensions") or {}
    intervals = {(f"{y}-01-01", f"{y}-{_END[sub]}"): y for y in (year, year - 1)}
    amounts = defaultdict(set)
    excluded = set()
    pages = {}
    sha = current.source_sha256 or row.get("source_sha256")
    for cell in dims.get("values") or ():
        if not isinstance(cell, dict) or cell.get("scope") != "consolidated":
            continue
        metric = cell.get("metric")
        y = intervals.get((str(cell.get("start")), str(cell.get("end"))))
        if metric not in _FLOW_FIELDS or not y or cell.get("temporal", "duration") != "duration":
            continue
        # A restated comparative may no longer reconcile with the original FY.
        if (cell.get("adjustment") not in (None, "", "not_stated")
                or cell.get("currency", "CNY") != "CNY"
                or cell.get("filing_id", row["filing_id"]) != row["filing_id"]
                or (sha and cell.get("pdf_sha256", sha) != sha)):
            excluded.add(metric)
            continue
        try:
            amount = Decimal(str(cell.get("amount_cny")))
        except InvalidOperation:
            continue
        if not amount.is_finite():
            continue
        amounts[metric, y].add(amount)
        if y == year - 1:
            for piece in cell.get("evidence") or ():
                if isinstance(piece, dict) and piece.get("role") == "value":
                    page = piece.get("physical_page")
                    if isinstance(page, int) and page > 0:
                        pages[metric] = page
    flows = {}
    page = None
    for metric, field in _FLOW_FIELDS.items():
        if metric in excluded or field in flows:
            continue
        if metric == "total_revenue" and amounts["revenue", year]:
            continue
        prior = amounts[metric, year - 1]
        if len(prior) == 1 and amounts[metric, year] == {getattr(current, field)}:
            flows[field] = next(iter(prior))
            page = page or pages.get(metric)
    return flows, page


def comparable_period_records(
    snapshot: dict, records: Sequence[PointInTimeFinancialRecord]
) -> list[PointInTimeFinancialRecord]:
    """Return additional YTD bases available only from the containing report's date."""
    from .clickable_evidence import build_click_target
    from .valuation_context import PointInTimeFinancialRecord

    spec = snapshot.get("analysis_spec") or {}
    company = spec.get("company") or snapshot.get("company") or {}
    code = company.get("code") if isinstance(company, dict) else None
    cutoff = str(spec.get("cutoff") or snapshot.get("cutoff") or "")
    financial = snapshot.get("financial_result") or {}
    by_doc = {(r.document_id, r.period): r for r in records if not r.comparison_only and r.document_id}
    extras = []
    for row in [*(financial.get("reports") or ()), *(financial.get("supporting_reports") or ())]:
        if not isinstance(row, dict):
            continue
        match = re.fullmatch(r"(\d{6})-(20\d{2})(Q1|H1|Q3)", str(row.get("filing_id") or ""))
        if not match or (code and match[1] != str(code)):
            continue
        year, sub = int(match[2]), match[3]
        current = by_doc.get((row.get("document_id"), f"{year}{sub}"))
        if not current or row.get("date_conflict"):
            continue
        if current.source_sha256 and row.get("source_sha256") and current.source_sha256 != row["source_sha256"]:
            continue
        try:
            published = date.fromisoformat(current.published_at)
        except ValueError:
            continue
        if (published.isoformat() < f"{year}-{_END[sub]}" or (cutoff and current.published_at > cutoff)
                or (row.get("published_at") and current.published_at < str(row["published_at"])[:10])):
            continue
        flows, page = _paired_flows(row, current, year, sub)
        if not flows:
            continue
        prior = f"{year - 1}{sub}"
        extras.append(PointInTimeFinancialRecord(
            period=prior, published_at=current.published_at, comparison_only=True,
            document_id=current.document_id, source_sha256=current.source_sha256 or row.get("source_sha256") or "",
            evidence_label=f"{current.period} 合并报表中的 {prior} 同期累计数",
            click_target=build_click_target(current.document_id, page) if page else "",
            **flows,
        ))
    return extras
