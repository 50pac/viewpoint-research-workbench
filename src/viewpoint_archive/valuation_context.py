"""Step 7: Point-in-time two-year historical valuation, return decomposition, peer comps & sensitivity.

Merges Anthropic's ``comps-analysis`` and ``dcf-model`` frameworks (via Step 4
``valuation_context`` outline) onto verified financial disclosures and market history.

Core invariants:
- Strict point-in-time compliance (ZERO lookahead): on any ``trade_date``, only
  financial filings with ``published_at <= trade_date`` are visible.
- Exact institutional TTM formula for interim periods:
  ``TTM(Y_sub) = Cum(Y_sub) + FY(Y-1) - Cum((Y-1)_sub)`` when all three are visible.
  Never annualizes interim profit by naive scaling (e.g. Q1 * 4).
- Never reports nonsensical negative PE when TTM profit <= 0; marks PE N/A and
  automatically falls back to PS-TTM / PB for return decomposition.
- Return decomposition preserves exact multiplicative identity:
  ``(1 + fundamental_chg) * (1 + multiple_chg) - 1 == market_cap_chg``,
  plus exact logarithmic share attribution summing to 100%.
- Peer comparison & premium/discount attribution are 100% data-driven (zero
  hardcoded industry or company templates).
- Scenario cases and 2D sensitivity matrices (PE Multiple & simplified DCF) are
  explicitly labeled as expandable assumptions, never replacing operating facts.
"""
from __future__ import annotations

import csv
import hashlib
import io
import json
import math
import re
import time
from collections.abc import Callable, Sequence
from datetime import date, datetime, timedelta, timezone
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from pathlib import Path
from statistics import median
from typing import Any, Literal

from pydantic import Field

from .domain import Record
from .model_optimization import (
    ModelCallCacheStore,
    ReasoningEffort,
    TieredModelRouter,
)
from .provider import ModelProvider, _strict_schema
from .research_outlines import select_research_outline
from .two_year_financial_review import (
    PeriodFinancialSnapshot,
    _fmt_cny,
    _fmt_pct,
    _period_sort_key,
)

_HUNDRED_MILLION = Decimal("100000000")
_PERIOD_RE = re.compile(r"^(20\d{2})(Q1|H1|Q3|FY)$")
_DATE_PARSE = re.compile(r"(20\d{2})[-/.年](\d{1,2})[-/.月](\d{1,2})")
_DEBT_METRICS = (
    "short_term_borrowings",
    "long_term_borrowings",
    "bonds_payable",
    "lease_liabilities",
    "current_noncurrent_liabilities",
)

MultipleMetric = Literal["pe_ttm", "pb", "ps_ttm", "ev_ebitda"]
MULTIPLE_LABELS: dict[MultipleMetric, str] = {
    "pe_ttm": "PE (TTM)",
    "pb": "PB (MRQ)",
    "ps_ttm": "PS (TTM)",
    "ev_ebitda": "EV/EBITDA",
}


def _dec(value: Any) -> Decimal | None:
    if value is None or value == "":
        return None
    if isinstance(value, Decimal):
        return value if value.is_finite() else None
    text = str(value).strip().replace(",", "").replace("%", "").replace("％", "")
    if not text or text in {"-", "--", "N/A", "nan", "None", "null"}:
        return None
    try:
        val = Decimal(text)
        return val if val.is_finite() else None
    except InvalidOperation:
        return None


def _q2(value: Decimal) -> Decimal:
    return value.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def _normalize_date(value: Any) -> str:
    if isinstance(value, date):
        return value.isoformat()
    text = str(value or "").strip()
    if not text:
        return ""
    m = _DATE_PARSE.search(text)
    if m:
        try:
            return date(int(m.group(1)), int(m.group(2)), int(m.group(3))).isoformat()
        except ValueError:
            return ""
    if re.fullmatch(r"20\d{6}", text):
        try:
            return date(int(text[:4]), int(text[4:6]), int(text[6:8])).isoformat()
        except ValueError:
            return ""
    return ""


def _percentile_linear(sorted_vals: Sequence[Decimal], pct: float) -> Decimal:
    """Compute linear-interpolated percentile (0..100) over non-empty sorted Decimals."""
    n = len(sorted_vals)
    if n == 1:
        return _q2(sorted_vals[0])
    pos = (pct / 100.0) * (n - 1)
    lo = int(math.floor(pos))
    hi = min(n - 1, int(math.ceil(pos)))
    if lo == hi:
        return _q2(sorted_vals[lo])
    frac = Decimal(str(pos - lo))
    return _q2(sorted_vals[lo] + (sorted_vals[hi] - sorted_vals[lo]) * frac)


def _rank_percentile(sorted_vals: Sequence[Decimal], current: Decimal) -> Decimal:
    """Percentage of historical observations <= current value."""
    n = len(sorted_vals)
    if n == 0:
        return Decimal("0.00")
    if n == 1:
        return Decimal("50.00")
    below_or_eq = sum(1 for v in sorted_vals if v <= current)
    return _q2(Decimal(below_or_eq) / Decimal(n) * Decimal("100"))


def _band_label(pct: Decimal | None, sample_days: int) -> str:
    if pct is None or sample_days < 5:
        return "样本不足"
    if pct < Decimal("25"):
        return "低位区（<25%分位）"
    if pct < Decimal("50"):
        return "中低位（25%–50%分位）"
    if pct < Decimal("75"):
        return "中高位（50%–75%分位）"
    return "高位区（≥75%分位）"


def _fmt_period_cn(period: str) -> str:
    m = _PERIOD_RE.fullmatch(period or "")
    if not m:
        return period or "未知期"
    label = {"Q1": "一季报", "H1": "半年报", "Q3": "三季报", "FY": "年报"}[m.group(2)]
    return f"{m.group(1)}{label}"


# --- Core Data Models ---


class DailyMarketPoint(Record):
    """One trading-day market observation bound to unadjusted price & point-in-time shares."""

    trade_date: str = Field(min_length=10, max_length=10)
    close_price: Decimal = Field(gt=0)
    adj_close_price: Decimal | None = None
    total_shares: Decimal | None = None
    market_cap_cny: Decimal | None = None
    net_debt_cny: Decimal | None = None
    source: str = ""
    price_basis: Literal["unadjusted", "adjusted", "unknown"] = "unadjusted"
    shares_basis: Literal["point_in_time", "latest_approx", "unknown"] = "point_in_time"


class PointInTimeFinancialRecord(Record):
    """One official financial filing record with strict disclosure publication boundary."""

    period: str = Field(min_length=4)
    published_at: str = Field(min_length=10, max_length=10)
    # A prior-year comparative column only becomes visible with the document
    # containing it. It is not a new disclosure of the older period.
    comparison_only: bool = False
    document_id: str = ""
    source_sha256: str = ""
    revenue_cny: Decimal | None = None
    parent_profit_cny: Decimal | None = None
    parent_profit_ex_nonrecurring_cny: Decimal | None = None
    operating_cash_flow_cny: Decimal | None = None
    capex_cny: Decimal | None = None
    shareholders_equity_cny: Decimal | None = None
    total_debt_cny: Decimal | None = None
    cash_and_equivalents_cny: Decimal | None = None
    ebitda_cny: Decimal | None = None
    total_shares: Decimal | None = None
    gross_margin_pct: Decimal | None = None
    evidence_label: str = ""
    click_target: str = ""


class ValuationHistoryPoint(Record):
    """One point-in-time valuation snapshot on a trading day (0 lookahead)."""

    trade_date: str
    close_price: Decimal
    total_shares: Decimal | None = None
    market_cap_cny: Decimal | None = None
    ttm_revenue_cny: Decimal | None = None
    ttm_parent_profit_cny: Decimal | None = None
    ttm_ex_profit_cny: Decimal | None = None
    ttm_fcf_cny: Decimal | None = None
    net_debt_cny: Decimal | None = None
    equity_cny: Decimal | None = None
    pe_ttm: Decimal | None = None
    pe_ex_ttm: Decimal | None = None
    pb: Decimal | None = None
    ps_ttm: Decimal | None = None
    ev_ebitda: Decimal | None = None
    fcf_yield_pct: Decimal | None = None
    visible_period: str = ""
    ttm_basis: str = ""
    filing_event_label: str = ""


class FilingDisclosureMarker(Record):
    """Marker tying a financial filing disclosure date onto the historical valuation curve."""

    period: str
    published_at: str
    matched_trade_date: str
    close_price: Decimal | None = None
    pe_ttm: Decimal | None = None
    pb: Decimal | None = None
    ps_ttm: Decimal | None = None
    label: str
    evidence_label: str = ""
    click_target: str = ""


class MultipleDistributionStats(Record):
    """Distribution over the valid observations for this particular multiple."""

    metric: MultipleMetric
    metric_label: str
    sample_days: int = Field(ge=0)
    sample_start: str = ""
    sample_end: str = ""
    latest: Decimal | None = None
    min_val: Decimal | None = None
    p25: Decimal | None = None
    median: Decimal | None = None
    p75: Decimal | None = None
    max_val: Decimal | None = None
    mean: Decimal | None = None
    current_percentile: Decimal | None = None
    band_label: str = ""


class ReturnDecomposition(Record):
    """Exact decomposition of market-cap/price move into fundamental change vs multiple re-rating."""

    start_date: str
    end_date: str
    metric_used: Literal["pe_ttm", "ps_ttm", "pb"]
    metric_label: str
    fundamental_label: str
    start_price: Decimal
    end_price: Decimal
    price_change_pct: Decimal
    start_market_cap_cny: Decimal
    end_market_cap_cny: Decimal
    market_cap_change_pct: Decimal
    share_count_change_pct: Decimal | None = None
    start_fundamental_cny: Decimal
    end_fundamental_cny: Decimal
    fundamental_change_pct: Decimal
    start_multiple: Decimal
    end_multiple: Decimal
    multiple_change_pct: Decimal
    interaction_pct: Decimal
    log_fundamental_share_pct: Decimal | None = None
    log_multiple_share_pct: Decimal | None = None
    dominant_driver: Literal["earnings_driven", "multiple_driven", "balanced", "offsetting"]
    summary: str


class PeerValuationSnapshot(Record):
    """Cross-sectional valuation & operating metrics for target or one comparable peer."""

    company: str = Field(min_length=1)
    stock_code: str = ""
    as_of_date: str = ""
    market_cap_cny: Decimal | None = None
    pe_ttm: Decimal | None = None
    pe_forward: Decimal | None = None
    pb: Decimal | None = None
    ps_ttm: Decimal | None = None
    ev_ebitda: Decimal | None = None
    revenue_growth_pct: Decimal | None = None
    profit_growth_pct: Decimal | None = None
    roe_pct: Decimal | None = None
    gross_margin_pct: Decimal | None = None
    source: str = ""


class PeerComparisonSummary(Record):
    """Data-driven peer valuation table and premium/discount attribution."""

    target: PeerValuationSnapshot
    peers: tuple[PeerValuationSnapshot, ...]
    peer_median_pe_ttm: Decimal | None = None
    peer_median_pb: Decimal | None = None
    peer_median_ps_ttm: Decimal | None = None
    peer_median_ev_ebitda: Decimal | None = None
    peer_median_roe_pct: Decimal | None = None
    peer_median_revenue_growth_pct: Decimal | None = None
    peer_median_gross_margin_pct: Decimal | None = None
    pe_premium_discount_pct: Decimal | None = None
    pb_premium_discount_pct: Decimal | None = None
    ps_premium_discount_pct: Decimal | None = None
    attribution_factors: tuple[str, ...] = ()
    summary: str = ""


class ScenarioCase(Record):
    """One transparent assumption-based valuation scenario (bear / base / bull)."""

    scenario: Literal["bear", "base", "bull"]
    label: str
    base_metric_label: str
    earnings_growth_pct: Decimal
    projected_profit_cny: Decimal
    target_pe: Decimal
    implied_market_cap_cny: Decimal
    implied_price: Decimal | None = None
    upside_downside_pct: Decimal | None = None
    assumption_note: str


class SensitivityMatrix(Record):
    """2D valuation sensitivity grid (PE Multiple or simplified DCF)."""

    kind: Literal["pe_multiple", "dcf_wacc_g"]
    title: str
    row_axis_label: str
    col_axis_label: str
    row_labels: tuple[str, ...]
    col_labels: tuple[str, ...]
    value_unit: str
    values: tuple[tuple[Decimal | None, ...], ...]
    upside_pct: tuple[tuple[Decimal | None, ...], ...] = ()
    base_note: str = ""


class ValuationContextReport(Record):
    """Top-level Step 7 valuation context output (persisted in snapshot & exported)."""

    schema_version: Literal["valuation-context-v1"] = "valuation-context-v1"
    # Leave legacy values distinguishable after deserialisation.
    calculation_version: str = ""
    outline_id: str = "valuation_context"
    outline_prompt_version: str
    company: str
    stock_code: str = ""
    window_start: str = ""
    window_end: str = ""
    data_status: Literal["complete", "partial", "insufficient_market_data"]
    headline: str
    latest_snapshot: ValuationHistoryPoint | None = None
    history_series: tuple[ValuationHistoryPoint, ...] = ()
    filing_markers: tuple[FilingDisclosureMarker, ...] = ()
    multiple_stats: tuple[MultipleDistributionStats, ...] = ()
    return_decomposition: ReturnDecomposition | None = None
    peer_comparison: PeerComparisonSummary | None = None
    scenario_cases: tuple[ScenarioCase, ...] = ()
    pe_sensitivity: SensitivityMatrix | None = None
    dcf_sensitivity: SensitivityMatrix | None = None
    data_sources: tuple[str, ...] = ()
    limitations: tuple[str, ...] = ()
    generation_mode: Literal["deterministic", "ai_synthesized"] = "deterministic"
    model_calls: int = 0
    cached: bool = False
    reasoning_effort: str = ""
    incremental_report: dict[str, Any] | None = None


class _AiValuationSummary(Record):
    headline: str = Field(min_length=1)
    decomposition_note: str = Field(min_length=1)
    peer_note: str
    limitations: list[str] = Field(max_length=6)


# --- Point-in-Time TTM & Multiples Engine ---


def _pit_ttm_flow(
    visible: Sequence[PointInTimeFinancialRecord],
    field: str,
) -> tuple[Decimal | None, str]:
    """Compute strict point-in-time TTM flow metric from filings already disclosed.

    Anchor all fields to the latest visible filing, including fields that
    filing lacks. This prevents mixing TTM CFO with an old annual capex.
    """
    filings = [f for f in visible if not f.comparison_only]
    if not filings:
        return None, ""
    period = max((f.period for f in filings), key=_period_sort_key)
    m = _PERIOD_RE.fullmatch(period)
    if not m:
        return None, ""
    year, sub = int(m.group(1)), m.group(2)
    required = [period] if sub == "FY" else [period, f"{year - 1}FY", f"{year - 1}{sub}"]
    amounts: dict[str, Decimal] = {}
    # Records are ordered by disclosure date. Later filings may correct a
    # value, but a comparative column can only supply a missing prior amount.
    for rec in visible:
        if rec.period not in required:
            continue
        value = getattr(rec, field, None)
        if value is None:
            continue
        if field == "capex_cny":
            value = abs(value)  # Cash spent can be reported with either sign.
        if rec.comparison_only:
            if rec.period != period:
                amounts.setdefault(rec.period, value)
        else:
            amounts[rec.period] = value
    missing = [key for key in required if key not in amounts]
    if missing:
        return None, f"{period} TTM 缺{'、'.join(missing)}同口径数据"
    if sub == "FY":
        return amounts[period], f"{period}年报"
    _, fy, prior = required
    amount = amounts[period] + amounts[fy] - amounts[prior]
    if field == "capex_cny" and amount < 0:
        return None, f"{period} TTM 资本开支勾稽异常"
    return amount, f"TTM({period}+{fy}-{prior})"


def _pit_latest_stock(
    visible: Sequence[PointInTimeFinancialRecord],
    field: str,
    *,
    allow_prior_period: bool = False,
) -> Decimal | None:
    ordered = sorted(
        (r for r in visible if not r.comparison_only),
        key=lambda r: (_period_sort_key(r.period), r.published_at),
        reverse=True,
    )
    if not ordered:
        return None
    for rec in ordered:
        if not allow_prior_period and rec.period != ordered[0].period:
            break
        val = getattr(rec, field, None)
        if val is not None:
            return val
    return None


def compute_pit_valuation_series(
    market_points: Sequence[DailyMarketPoint],
    financials: Sequence[PointInTimeFinancialRecord],
) -> tuple[list[ValuationHistoryPoint], list[FilingDisclosureMarker], list[str]]:
    """Build strict point-in-time historical valuation series and filing disclosure markers."""
    notes: list[str] = []
    if not market_points:
        return [], [], ["尚未提供历史行情数据，无法计算历史估值曲线。"]

    sorted_market = sorted(market_points, key=lambda p: p.trade_date)
    # Deduplicate same trade_date keeping the last supplied record
    dedup_market: dict[str, DailyMarketPoint] = {p.trade_date: p for p in sorted_market}
    ordered_market = [dedup_market[d] for d in sorted(dedup_market)]

    valid_fin = sorted(
        [f for f in financials if _PERIOD_RE.fullmatch(f.period) and _normalize_date(f.published_at) == f.published_at],
        key=lambda f: (f.published_at, _period_sort_key(f.period)),
    )
    if not any(not f.comparison_only and f.published_at <= ordered_market[-1].trade_date for f in valid_fin):
        notes.append("缺少带明确披露日的财报数据，当前仅保留价格序列，无法计算时点估值倍数。")

    # Map each filing disclosed WITHIN the chart window to the first trading day >= published_at
    trade_dates = [p.trade_date for p in ordered_market]
    window_first_td, window_last_td = trade_dates[0], trade_dates[-1]
    event_by_trade_date: dict[str, list[PointInTimeFinancialRecord]] = {}
    marker_targets: list[tuple[PointInTimeFinancialRecord, str]] = []
    for fin in valid_fin:
        if fin.comparison_only or fin.published_at < window_first_td or fin.published_at > window_last_td:
            continue
        matched = next((td for td in trade_dates if td >= fin.published_at), None)
        if matched is not None:
            event_by_trade_date.setdefault(matched, []).append(fin)
            marker_targets.append((fin, matched))

    series: list[ValuationHistoryPoint] = []
    missing_shares_days = 0
    neg_profit_days = 0

    for pt in ordered_market:
        td = pt.trade_date
        # STRICT POINT-IN-TIME FILTER: only filings published on or before trade_date
        visible = [f for f in valid_fin if f.published_at <= td]
        visible_period = max(
            (r.period for r in visible if not r.comparison_only), key=_period_sort_key, default=""
        )

        filing_shares = _pit_latest_stock(visible, "total_shares", allow_prior_period=True)
        if pt.shares_basis == "latest_approx":
            pit_shares = filing_shares
        else:
            pit_shares = pt.total_shares if pt.total_shares is not None else filing_shares
        mc = pt.market_cap_cny
        if mc is None and pt.price_basis == "unadjusted" and pit_shares is not None and pit_shares > 0:
            mc = _q2(pt.close_price * pit_shares)
        if mc is None or mc <= 0:
            mc = None
            missing_shares_days += 1

        ttm_rev, rev_basis = _pit_ttm_flow(visible, "revenue_cny")
        ttm_profit, profit_basis = _pit_ttm_flow(visible, "parent_profit_cny")
        ttm_ex, _ = _pit_ttm_flow(visible, "parent_profit_ex_nonrecurring_cny")
        ttm_ocf, ocf_basis = _pit_ttm_flow(visible, "operating_cash_flow_cny")
        ttm_capex, capex_basis = _pit_ttm_flow(visible, "capex_cny")
        ttm_ebitda, _ = _pit_ttm_flow(visible, "ebitda_cny")
        equity = _pit_latest_stock(visible, "shareholders_equity_cny")
        total_debt = _pit_latest_stock(visible, "total_debt_cny")
        cash = _pit_latest_stock(visible, "cash_and_equivalents_cny")
        net_debt = pt.net_debt_cny
        if net_debt is None and total_debt is not None and cash is not None:
            net_debt = total_debt - cash
        fcf = ttm_ocf - ttm_capex if ttm_ocf is not None and ttm_capex is not None else None
        if td == window_last_td and visible_period:
            if ttm_profit is None:
                notes.append(f"归母净利润的 {profit_basis}，不计算当期 PE、PE 溢折价及盈利情景。")
            if ttm_rev is None:
                notes.append(f"营业收入的 {rev_basis}，不计算当期 PS 及其溢折价。")
            if fcf is None:
                gaps = [
                    f"{name}的 {basis}" for name, amount, basis in (
                        ("经营现金流", ttm_ocf, ocf_basis), ("资本开支", ttm_capex, capex_basis)
                    ) if amount is None
                ]
                notes.append("，".join(gaps) + "，不计算滚动自由现金流及 DCF。")

        pe_ttm: Decimal | None = None
        pe_ex_ttm: Decimal | None = None
        pb: Decimal | None = None
        ps_ttm: Decimal | None = None
        ev_ebitda: Decimal | None = None
        fcf_yield: Decimal | None = None

        if mc is not None and mc > 0:
            if ttm_profit is not None:
                if ttm_profit > 0:
                    pe_ttm = _q2(mc / ttm_profit)
                else:
                    neg_profit_days += 1
            if ttm_ex is not None and ttm_ex > 0:
                pe_ex_ttm = _q2(mc / ttm_ex)
            if equity is not None and equity > 0:
                pb = _q2(mc / equity)
            if ttm_rev is not None and ttm_rev > 0:
                ps_ttm = _q2(mc / ttm_rev)
            if ttm_ebitda is not None and ttm_ebitda > 0:
                if net_debt is not None:
                    ev = mc + net_debt
                    if ev > 0:
                        ev_ebitda = _q2(ev / ttm_ebitda)
            if fcf is not None:
                fcf_yield = _q2(fcf / mc * Decimal("100"))

        events = event_by_trade_date.get(td, [])
        event_label = " / ".join(f"{_fmt_period_cn(f.period)}披露" for f in events) if events else ""
        series.append(ValuationHistoryPoint(
            trade_date=td,
            close_price=_q2(pt.close_price),
            total_shares=pit_shares,
            market_cap_cny=_q2(mc) if mc is not None else None,
            ttm_revenue_cny=ttm_rev,
            ttm_parent_profit_cny=ttm_profit,
            ttm_ex_profit_cny=ttm_ex,
            ttm_fcf_cny=fcf,
            net_debt_cny=net_debt,
            equity_cny=equity,
            pe_ttm=pe_ttm,
            pe_ex_ttm=pe_ex_ttm,
            pb=pb,
            ps_ttm=ps_ttm,
            ev_ebitda=ev_ebitda,
            fcf_yield_pct=fcf_yield,
            visible_period=visible_period,
            ttm_basis=profit_basis,
            filing_event_label=event_label,
        ))

    by_td = {pt.trade_date: pt for pt in series}
    markers: list[FilingDisclosureMarker] = []
    for fin, matched_td in marker_targets:
        pt = by_td.get(matched_td)
        markers.append(FilingDisclosureMarker(
            period=fin.period,
            published_at=fin.published_at,
            matched_trade_date=matched_td,
            close_price=pt.close_price if pt else None,
            pe_ttm=pt.pe_ttm if pt else None,
            pb=pt.pb if pt else None,
            ps_ttm=pt.ps_ttm if pt else None,
            label=f"{_fmt_period_cn(fin.period)}披露",
            evidence_label=fin.evidence_label,
            click_target=fin.click_target,
        ))

    if missing_shares_days:
        notes.append(f"有 {missing_shares_days} 个交易日缺少总市值或可配对的未复权股价和时点股本，对应日期未输出估值倍数。")
    if neg_profit_days:
        notes.append(f"有 {neg_profit_days} 个交易日 TTM 归母净利润为负或为零，PE(TTM) 标记为不适用。")

    return series, markers, notes


def compute_multiple_stats(series: Sequence[ValuationHistoryPoint]) -> list[MultipleDistributionStats]:
    """Compute min/P25/median/P75/max/mean and current percentile for each populated multiple."""
    stats: list[MultipleDistributionStats] = []
    for metric in ("pe_ttm", "pb", "ps_ttm", "ev_ebitda"):
        valid = [pt for pt in series if getattr(pt, metric) is not None and getattr(pt, metric) > 0]
        if not valid:
            continue
        ordered = sorted(getattr(pt, metric) for pt in valid)
        latest_raw = getattr(series[-1], metric)
        latest = latest_raw if (latest_raw is not None and latest_raw > 0) else None
        pct = None
        if latest is None:
            band = "最新交易日无有效倍数"
        elif len(ordered) < 5:
            band = "样本不足"
        elif ordered[0] == ordered[-1]:
            band = "样本无变化"
        else:
            pct = _rank_percentile(ordered, latest)
            band = _band_label(pct, len(ordered))
        mean_val = _q2(sum(ordered, Decimal("0")) / Decimal(len(ordered)))
        stats.append(MultipleDistributionStats(
            metric=metric,  # type: ignore[arg-type]
            metric_label=MULTIPLE_LABELS[metric],  # type: ignore[index]
            sample_days=len(ordered),
            sample_start=valid[0].trade_date,
            sample_end=valid[-1].trade_date,
            latest=_q2(latest) if latest is not None else None,
            min_val=_q2(ordered[0]),
            p25=_percentile_linear(ordered, 25.0),
            median=_percentile_linear(ordered, 50.0),
            p75=_percentile_linear(ordered, 75.0),
            max_val=_q2(ordered[-1]),
            mean=mean_val,
            current_percentile=pct,
            band_label=band,
        ))
    return stats


def decompose_valuation_return(
    series: Sequence[ValuationHistoryPoint],
) -> ReturnDecomposition | None:
    """Decompose total market-cap / price change into fundamental growth vs multiple re-rating.

    Exact identity:
      (1 + fundamental_change) * (1 + multiple_change) - 1 == market_cap_change
    Auto-selects PE(TTM) when positive earnings exist at both ends, else PS(TTM), else PB.
    """
    candidates: list[tuple[Literal["pe_ttm", "ps_ttm", "pb"], str, str, str]] = [
        ("pe_ttm", "PE (TTM)", "ttm_parent_profit_cny", "TTM归母净利润"),
        ("ps_ttm", "PS (TTM)", "ttm_revenue_cny", "TTM营业收入"),
        ("pb", "PB (MRQ)", "equity_cny", "归母净资产"),
    ]
    priced_with_fin = [
        pt for pt in series
        if pt.market_cap_cny is not None and pt.market_cap_cny > 0 and pt.visible_period
    ]
    if len(priced_with_fin) < 2 or priced_with_fin[-1] is not series[-1]:
        return None
    start, end = priced_with_fin[0], priced_with_fin[-1]
    if start.visible_period == end.visible_period:
        # A single filing cannot distinguish a re-rating from unobserved
        # changes in the underlying business.
        return None
    min_pe_coverage = max(2, math.ceil(len(priced_with_fin) * 0.6))

    for metric_field, metric_label, fund_field, fund_label in candidates:
        valid = [
            pt for pt in priced_with_fin
            if getattr(pt, fund_field) is not None
            and getattr(pt, fund_field) > 0
            and getattr(pt, metric_field) is not None
            and getattr(pt, metric_field) > 0
        ]
        if len(valid) < 2 or valid[0] is not start or valid[-1] is not end:
            continue
        if metric_field == "pe_ttm" and len(valid) < min_pe_coverage:
            continue
        mc0, mc1 = start.market_cap_cny, end.market_cap_cny
        f0, f1 = getattr(start, fund_field), getattr(end, fund_field)
        assert mc0 is not None and mc1 is not None and f0 is not None and f1 is not None
        # Use unrounded exact ratio MC/F for identity precision, then quantize display
        m0_exact = mc0 / f0
        m1_exact = mc1 / f1

        price_chg = _q2((end.close_price / start.close_price - Decimal("1")) * Decimal("100"))
        mc_chg = _q2((mc1 / mc0 - Decimal("1")) * Decimal("100"))
        f_chg = _q2((f1 / f0 - Decimal("1")) * Decimal("100"))
        m_chg = _q2((m1_exact / m0_exact - Decimal("1")) * Decimal("100"))
        interaction = _q2(mc_chg - f_chg - m_chg)

        share_chg: Decimal | None = None
        if start.total_shares and end.total_shares and start.total_shares > 0:
            share_chg = _q2((end.total_shares / start.total_shares - Decimal("1")) * Decimal("100"))

        log_f_share: Decimal | None = None
        log_m_share: Decimal | None = None
        ln_mc = math.log(float(mc1 / mc0))
        if abs(ln_mc) > 1e-6:
            ln_f = math.log(float(f1 / f0))
            log_f_share = _q2(Decimal(str(ln_f / ln_mc * 100.0)))
            log_m_share = _q2(Decimal("100.00") - log_f_share)

        # Classify dominant driver
        if (f_chg > 0 and m_chg < 0) or (f_chg < 0 and m_chg > 0):
            if abs(f_chg) > abs(m_chg) * Decimal("1.5"):
                driver: Literal["earnings_driven", "multiple_driven", "balanced", "offsetting"] = "earnings_driven"
            elif abs(m_chg) > abs(f_chg) * Decimal("1.5"):
                driver = "multiple_driven"
            else:
                driver = "offsetting"
        elif abs(f_chg) >= abs(m_chg) * Decimal("1.5"):
            driver = "earnings_driven"
        elif abs(m_chg) >= abs(f_chg) * Decimal("1.5"):
            driver = "multiple_driven"
        else:
            driver = "balanced"

        driver_cn = {
            "earnings_driven": f"以{fund_label}变化为主导",
            "multiple_driven": f"以{metric_label}倍数重估为主导",
            "balanced": f"{fund_label}与{metric_label}倍数共同推动",
            "offsetting": f"{fund_label}与{metric_label}倍数反向对冲",
        }[driver]
        share_note = (
            f"（期间股本变动 {_fmt_pct(share_chg, signed=True)}）"
            if share_chg is not None and abs(share_chg) >= Decimal("0.50")
            else ""
        )
        summary = (
            f"{start.trade_date} 至 {end.trade_date}，总市值变动 {_fmt_pct(mc_chg, signed=True)}"
            f"（收盘价 {_fmt_pct(price_chg, signed=True)}）{share_note}："
            f"其中{fund_label}变动 {_fmt_pct(f_chg, signed=True)}（{_fmt_cny(f0)}→{_fmt_cny(f1)}），"
            f"{metric_label}倍数变动 {_fmt_pct(m_chg, signed=True)}（{_q2(m0_exact)}x→{_q2(m1_exact)}x），"
            f"交叉项 {_fmt_pct(interaction, signed=True)}；整体表现为{driver_cn}。"
        )
        return ReturnDecomposition(
            start_date=start.trade_date,
            end_date=end.trade_date,
            metric_used=metric_field,
            metric_label=metric_label,
            fundamental_label=fund_label,
            start_price=start.close_price,
            end_price=end.close_price,
            price_change_pct=price_chg,
            start_market_cap_cny=mc0,
            end_market_cap_cny=mc1,
            market_cap_change_pct=mc_chg,
            share_count_change_pct=share_chg,
            start_fundamental_cny=f0,
            end_fundamental_cny=f1,
            fundamental_change_pct=f_chg,
            start_multiple=_q2(m0_exact),
            end_multiple=_q2(m1_exact),
            multiple_change_pct=m_chg,
            interaction_pct=interaction,
            log_fundamental_share_pct=log_f_share,
            log_multiple_share_pct=log_m_share,
            dominant_driver=driver,
            summary=summary,
        )
    return None


# --- Peer Comparable Analysis & Data-Driven Attribution ---


def _median_dec(vals: Sequence[Decimal | None]) -> Decimal | None:
    clean = [v for v in vals if v is not None]
    if not clean:
        return None
    return _q2(Decimal(str(median(clean))))


def build_peer_comparison(
    target: PeerValuationSnapshot,
    peers: Sequence[PeerValuationSnapshot],
) -> PeerComparisonSummary | None:
    """Compare target against comparable peers and attribute valuation premium/discount from data."""
    aligned: dict[str, PeerValuationSnapshot] = {}
    for peer in peers:
        if peer.company == target.company or target.stock_code and peer.stock_code == target.stock_code:
            continue
        if peer.as_of_date and target.as_of_date and _normalize_date(peer.as_of_date) != target.as_of_date:
            continue
        aligned[peer.stock_code or peer.company] = peer
    peers = tuple(aligned.values())
    if not peers:
        return None

    med_pe = _median_dec([p.pe_ttm for p in peers if p.pe_ttm is not None and p.pe_ttm > 0])
    med_pb = _median_dec([p.pb for p in peers if p.pb is not None and p.pb > 0])
    med_ps = _median_dec([p.ps_ttm for p in peers if p.ps_ttm is not None and p.ps_ttm > 0])
    med_ev = _median_dec([p.ev_ebitda for p in peers if p.ev_ebitda is not None and p.ev_ebitda > 0])
    med_roe = _median_dec([p.roe_pct for p in peers])
    med_rev_g = _median_dec([p.revenue_growth_pct for p in peers])
    med_gm = _median_dec([p.gross_margin_pct for p in peers])

    def _prem(t_val: Decimal | None, m_val: Decimal | None) -> Decimal | None:
        if t_val is None or t_val <= 0 or m_val is None or m_val <= 0:
            return None
        return _q2((t_val / m_val - Decimal("1")) * Decimal("100"))

    pe_prem = _prem(target.pe_ttm, med_pe)
    pb_prem = _prem(target.pb, med_pb)
    ps_prem = _prem(target.ps_ttm, med_ps)

    factors: list[str] = []
    if target.revenue_growth_pct is not None and med_rev_g is not None:
        diff = _q2(target.revenue_growth_pct - med_rev_g)
        rel = "高于" if diff > 0 else "低于" if diff < 0 else "持平于"
        factors.append(
            f"成长性对比：目标公司营收增速 {_fmt_pct(target.revenue_growth_pct, signed=True)}，"
            f"{rel}同行中位数（{_fmt_pct(med_rev_g, signed=True)}）{abs(diff):.2f} 个百分点。"
        )
    if target.roe_pct is not None and med_roe is not None:
        diff = _q2(target.roe_pct - med_roe)
        rel = "高于" if diff > 0 else "低于" if diff < 0 else "持平于"
        factors.append(
            f"资本回报对比：目标公司 ROE（滚动归母净利润 / 期末归母权益）为 {_fmt_pct(target.roe_pct)}，"
            f"{rel}同行中位数（{_fmt_pct(med_roe)}）{abs(diff):.2f} 个百分点。"
        )
    if target.gross_margin_pct is not None and med_gm is not None:
        diff = _q2(target.gross_margin_pct - med_gm)
        rel = "高于" if diff > 0 else "低于" if diff < 0 else "持平于"
        factors.append(
            f"盈利结构对比：目标公司毛利率 {_fmt_pct(target.gross_margin_pct)}，"
            f"{rel}同行中位数（{_fmt_pct(med_gm)}）{abs(diff):.2f} 个百分点。"
        )
    if not factors:
        factors.append("同行财务质量指标（营收增速、ROE、毛利率）尚不完整，当前仅展示倍数水平对比，不做溢折价归因推断。")

    parts: list[str] = [f"与 {len(peers)} 家可比同行相比"]
    if pe_prem is not None and target.pe_ttm is not None and med_pe is not None:
        direction = "溢价" if pe_prem >= 0 else "折价"
        parts.append(f"PE(TTM) {target.pe_ttm}x 较同行中位数 {med_pe}x {direction} {abs(pe_prem):.2f}%")
    if pb_prem is not None and target.pb is not None and med_pb is not None:
        direction = "溢价" if pb_prem >= 0 else "折价"
        parts.append(f"PB {target.pb}x 较同行中位数 {med_pb}x {direction} {abs(pb_prem):.2f}%")
    if ps_prem is not None and target.ps_ttm is not None and med_ps is not None:
        direction = "溢价" if ps_prem >= 0 else "折价"
        parts.append(f"PS(TTM) {target.ps_ttm}x 较同行中位数 {med_ps}x {direction} {abs(ps_prem):.2f}%")
    if len(parts) == 1:
        parts.append("无同口径的有效倍数可计算溢折价")
    summary = "，".join(parts) + "。"

    return PeerComparisonSummary(
        target=target,
        peers=tuple(peers),
        peer_median_pe_ttm=med_pe,
        peer_median_pb=med_pb,
        peer_median_ps_ttm=med_ps,
        peer_median_ev_ebitda=med_ev,
        peer_median_roe_pct=med_roe,
        peer_median_revenue_growth_pct=med_rev_g,
        peer_median_gross_margin_pct=med_gm,
        pe_premium_discount_pct=pe_prem,
        pb_premium_discount_pct=pb_prem,
        ps_premium_discount_pct=ps_prem,
        attribution_factors=tuple(factors),
        summary=summary,
    )


# --- Expandable Scenarios & Sensitivity Matrices (Comps + Simplified DCF) ---


def build_scenarios_and_sensitivity(
    latest: ValuationHistoryPoint | None,
    multiple_stats: Sequence[MultipleDistributionStats],
    peer_comparison: PeerComparisonSummary | None,
    *,
    latest_fcf_cny: Decimal | None = None,
    latest_net_debt_cny: Decimal | None = None,
    consensus_profit_cny: Decimal | None = None,
    consensus_label: str = "",
) -> tuple[list[ScenarioCase], SensitivityMatrix | None, SensitivityMatrix | None]:
    """Build transparent assumption-based scenarios + PE & simplified DCF sensitivity grids."""
    if latest is None or latest.market_cap_cny is None or latest.market_cap_cny <= 0:
        return [], None, None

    # Forward estimates require forward multiples. Historical percentiles
    # (which may all exceed today's price) are not target multiples either.
    base_profit = latest.ttm_parent_profit_cny
    base_label = f"已披露 TTM 归母净利润（{latest.ttm_basis or latest.visible_period}）"
    shares = latest.total_shares if (latest.total_shares and latest.total_shares > 0) else None
    current_mc = latest.market_cap_cny
    current_price = latest.close_price

    scenarios: list[ScenarioCase] = []
    pe_matrix: SensitivityMatrix | None = None

    if (
        base_profit is not None and base_profit > 0
        and latest.pe_ttm is not None and latest.pe_ttm > 0
        and "缺" not in latest.ttm_basis
        and _q2(current_mc / base_profit) == latest.pe_ttm
    ):
        cur_pe = current_mc / base_profit  # Avoid rounding the neutral scenario away from spot.
        for sc_key, sc_label, growth_pct, note in (
            ("bear", "下行压力测试", Decimal("-10"), "盈利和当期 PE 各下调 10%。"),
            ("base", "当前基准", Decimal("0"), "维持已披露盈利和当期 PE，复现当前市值。"),
            ("bull", "上行压力测试", Decimal("10"), "盈利和当期 PE 各上调 10%。"),
        ):
            factor = Decimal("1") + growth_pct / Decimal("100")
            proj_profit = _q2(base_profit * factor)
            target_pe = _q2(cur_pe * factor)
            implied_mc = _q2(current_mc * factor * factor)
            implied_price = _q2(implied_mc / shares) if shares else None
            upside = _q2((implied_mc / current_mc - Decimal("1")) * Decimal("100"))
            scenarios.append(ScenarioCase(
                scenario=sc_key,  # type: ignore[arg-type]
                label=sc_label,
                base_metric_label=base_label,
                earnings_growth_pct=growth_pct,
                projected_profit_cny=proj_profit,
                target_pe=target_pe,
                implied_market_cap_cny=implied_mc,
                implied_price=implied_price,
                upside_downside_pct=upside,
                assumption_note=f"{note}仅作压力测试，不代表盈利预测或目标价。",
            ))

        growth_rows = [Decimal(pct) for pct in (-20, -10, 0, 10, 20)]
        pe_cols = [cur_pe * (1 + pct / 100) for pct in growth_rows]
        val_grid: list[tuple[Decimal | None, ...]] = []
        up_grid: list[tuple[Decimal | None, ...]] = []
        for g in growth_rows:
            row_vals: list[Decimal | None] = []
            row_ups: list[Decimal | None] = []
            proj_p = base_profit * (Decimal("1") + g / Decimal("100"))
            for pe_mult in pe_cols:
                imp_mc = proj_p * pe_mult
                if shares:
                    row_vals.append(_q2(imp_mc / shares))
                else:
                    row_vals.append(_q2(imp_mc / _HUNDRED_MILLION))
                row_ups.append(_q2((imp_mc / current_mc - Decimal("1")) * Decimal("100")))
            val_grid.append(tuple(row_vals))
            up_grid.append(tuple(row_ups))

        pe_matrix = SensitivityMatrix(
            kind="pe_multiple",
            title="盈利变动 × PE 倍数压力测试",
            row_axis_label="相对基准盈利变动",
            col_axis_label="假设 PE 倍数",
            row_labels=tuple(f"{'+' if g > 0 else ''}{g}%" for g in growth_rows),
            col_labels=tuple(f"{_q2(p):.2f}x" for p in pe_cols),
            value_unit="元/股" if shares else "亿元市值",
            values=tuple(val_grid),
            upside_pct=tuple(up_grid),
            base_note=(
                f"基准盈利：{_fmt_cny(base_profit)}（{base_label}）；"
                f"当前收盘价 {current_price} 元，总市值 {_fmt_cny(current_mc)}。以现价对应的 PE 为中心，分别改变盈利和倍数。计算用未四舍五入的 PE，不以历史分位推断未来。"
            ),
        )

    # Simplified 5-Year + Gordon Growth DCF Sensitivity (ONLY when base FCF > 0)
    dcf_matrix: SensitivityMatrix | None = None
    if latest_fcf_cny is not None and latest_fcf_cny > 0 and latest_net_debt_cny is not None:
        waccs = [Decimal("8.0"), Decimal("9.0"), Decimal("10.0"), Decimal("11.0"), Decimal("12.0")]
        t_growths = [Decimal("1.5"), Decimal("2.0"), Decimal("2.5"), Decimal("3.0"), Decimal("3.5")]
        stage1_growth = Decimal("0.06")
        net_debt = latest_net_debt_cny

        dcf_vals: list[tuple[Decimal | None, ...]] = []
        dcf_ups: list[tuple[Decimal | None, ...]] = []
        for w_pct in waccs:
            w = w_pct / Decimal("100")
            r_vals: list[Decimal | None] = []
            r_ups: list[Decimal | None] = []
            for g_pct in t_growths:
                g = g_pct / Decimal("100")
                if w <= g:
                    r_vals.append(None)
                    r_ups.append(None)
                    continue
                pv_fcf = Decimal("0")
                fcf_t = latest_fcf_cny
                for t in range(1, 6):
                    fcf_t = fcf_t * (Decimal("1") + stage1_growth)
                    pv_fcf += fcf_t / ((Decimal("1") + w) ** t)
                tv = fcf_t * (Decimal("1") + g) / (w - g)
                pv_tv = tv / ((Decimal("1") + w) ** 5)
                ev = pv_fcf + pv_tv
                eq_val = ev - net_debt
                if eq_val <= 0:
                    r_vals.append(None)
                    r_ups.append(None)
                    continue
                if shares:
                    r_vals.append(_q2(eq_val / shares))
                else:
                    r_vals.append(_q2(eq_val / _HUNDRED_MILLION))
                r_ups.append(_q2((eq_val / current_mc - Decimal("1")) * Decimal("100")))
            dcf_vals.append(tuple(r_vals))
            dcf_ups.append(tuple(r_ups))

        dcf_matrix = SensitivityMatrix(
            kind="dcf_wacc_g",
            title="简化 DCF 现金流敏感性矩阵（WACC × 永续增长率 g）",
            row_axis_label="折现率 WACC",
            col_axis_label="永续增长率 g",
            row_labels=tuple(f"{w:.1f}%" for w in waccs),
            col_labels=tuple(f"{g:.1f}%" for g in t_growths),
            value_unit="元/股" if shares else "亿元股权价值",
            values=tuple(dcf_vals),
            upside_pct=tuple(dcf_ups),
            base_note=(
                f"以 {latest.visible_period} 滚动经营现金流减资本开支 {_fmt_cny(latest_fcf_cny)} 近似自由现金流，假设前 5 年年化增速 6.0%，"
                f"扣减净债务 {_fmt_cny(net_debt)}（Gordon 永续终值法）。DCF 对折现率与资本开支周期高度敏感，仅供情景参考。"
            ),
        )

    return scenarios, pe_matrix, dcf_matrix


# --- Market Data Parsing & Pluggable Fetchers (CSV / Eastmoney / AKShare) ---


_MARKET_HEADER_ALIASES = {
    "trade_date": ("日期", "交易日期", "date", "trade_date", "time"),
    "close_price": ("收盘", "收盘价", "未复权收盘价", "close", "close_price"),
    "adj_close_price": ("复权收盘价", "前复权收盘价", "adj_close", "adj_close_price"),
    "total_shares": ("总股本", "总股本(股)", "total_shares", "shares"),
    "market_cap_cny": ("总市值", "总市值(元)", "market_cap", "market_cap_cny"),
    "net_debt_cny": ("净债务", "net_debt", "net_debt_cny"),
}


def parse_market_history_csv(
    payload: bytes | str,
    *,
    source: str = "本地行情CSV",
    price_basis: Literal["unadjusted", "adjusted", "unknown"] = "unadjusted",
) -> list[DailyMarketPoint]:
    """Parse local daily market CSV (flexible Chinese/English headers) into DailyMarketPoints."""
    text = payload.decode("utf-8-sig", errors="replace") if isinstance(payload, bytes) else payload
    reader = csv.DictReader(io.StringIO(text))
    points: list[DailyMarketPoint] = []
    for raw in reader:
        if not isinstance(raw, dict):
            continue
        lowered = {str(k).strip().casefold(): str(v or "").strip() for k, v in raw.items() if k is not None}
        mapped: dict[str, str] = {}
        for canonical, aliases in _MARKET_HEADER_ALIASES.items():
            for alias in aliases:
                if alias.casefold() in lowered and lowered[alias.casefold()]:
                    mapped[canonical] = lowered[alias.casefold()]
                    break
        td = _normalize_date(mapped.get("trade_date"))
        close = _dec(mapped.get("close_price"))
        if not td or close is None or close <= 0:
            continue
        points.append(DailyMarketPoint(
            trade_date=td,
            close_price=close,
            adj_close_price=_dec(mapped.get("adj_close_price")),
            total_shares=_dec(mapped.get("total_shares")),
            market_cap_cny=_dec(mapped.get("market_cap_cny")),
            net_debt_cny=_dec(mapped.get("net_debt_cny")),
            source=source,
            price_basis=price_basis,
        ))
    return sorted(points, key=lambda p: p.trade_date)


def _eastmoney_secid(stock_code: str) -> str:
    code = re.sub(r"\D", "", str(stock_code or ""))[:6]
    if not code:
        return ""
    if code.startswith(("6", "9")):
        return f"1.{code}"
    return f"0.{code}"


def _eastmoney_get_json(
    url: str,
    params: dict[str, Any],
    *,
    timeout: float = 15.0,
    retries: int = 2,
) -> dict[str, Any]:
    """GET JSON from Eastmoney with short retry backoff."""
    import httpx

    headers = {
        "User-Agent": "Mozilla/5.0",
        "Referer": "https://quote.eastmoney.com/",
    }
    last_exc: Exception | None = None
    for attempt in range(retries + 1):
        try:
            with httpx.Client(timeout=timeout, headers=headers, follow_redirects=True) as client:
                resp = client.get(url, params=params)
                resp.raise_for_status()
                return resp.json()
        except Exception as exc:
            last_exc = exc
            if attempt < retries:
                time.sleep(0.35 * (attempt + 1))
    assert last_exc is not None
    raise last_exc


def _eastmoney_quote_trade_date(row: dict[str, Any]) -> str:
    """从东方财富行情快照中提取真实交易所交易日（优先 f297，其次 f124 时间戳）。"""
    raw_f297 = str(row.get("f297") or "").strip()
    if re.fullmatch(r"\d{8}", raw_f297):
        return f"{raw_f297[:4]}-{raw_f297[4:6]}-{raw_f297[6:8]}"
    norm_f297 = _normalize_date(raw_f297)
    if norm_f297:
        return norm_f297
    raw_ts = row.get("f124")
    if isinstance(raw_ts, (int, float)) and raw_ts > 1_000_000_000:
        try:
            dt = datetime.fromtimestamp(float(raw_ts), timezone(timedelta(hours=8)))
            return dt.date().isoformat()
        except (OverflowError, OSError, ValueError):
            pass
    return ""


def _eastmoney_batch_quotes(
    secids: Sequence[str],
    *,
    timeout: float = 12.0,
) -> dict[str, dict[str, Any]]:
    """Fetch batch cross-sectional snapshots in one call via Eastmoney ulist.np/get (fltt=2)."""
    clean_secids = [s for s in dict.fromkeys(secids) if s]
    if not clean_secids:
        return {}
    payload = _eastmoney_get_json(
        "https://push2.eastmoney.com/api/qt/ulist.np/get",
        {
            "fltt": "2",
            "secids": ",".join(clean_secids),
            # f12=code, f14=name, f20=market_cap, f23=PB, f37=ROE(%), f38=total_shares,
            # f41=RevYoY(%), f46=ProfitYoY(%), f49=GrossMargin(%), f115=PE(TTM),
            # f124=quote unix timestamp, f297=exchange trade date YYYYMMDD
            "fields": "f2,f12,f14,f20,f23,f37,f38,f41,f46,f49,f115,f124,f297",
        },
        timeout=timeout,
    )
    diff = ((payload or {}).get("data") or {}).get("diff") or []
    by_code: dict[str, dict[str, Any]] = {}
    for item in diff:
        if isinstance(item, dict) and item.get("f12"):
            by_code[str(item["f12"]).strip()] = item
    return by_code


def fetch_eastmoney_market_history(
    stock_code: str,
    start_date: date,
    end_date: date,
    *,
    cache_dir: Path | None = None,
    timeout: float = 15.0,
) -> tuple[list[DailyMarketPoint], list[str]]:
    """Fetch 2-year unadjusted daily close & current share count from Eastmoney public API.

    Caches responses on disk when ``cache_dir`` is given. Always degrades gracefully
    with explicit Chinese warnings if offline or blocked.
    """
    secid = _eastmoney_secid(stock_code)
    if not secid:
        return [], ["缺少有效六位 A 股代码，跳过联网行情获取。"]
    code = secid.split(".")[-1]

    warnings: list[str] = []
    cache_key = hashlib.sha256(
        f"em-kline-v2|{secid}|{start_date.isoformat()}|{end_date.isoformat()}".encode("utf-8")
    ).hexdigest()[:20]
    cache_file = (Path(cache_dir) / f"kline_{cache_key}.json") if cache_dir else None

    kline_data: dict[str, Any] | None = None
    quote_row: dict[str, Any] | None = None
    if cache_file is not None and cache_file.is_file():
        try:
            cached = json.loads(cache_file.read_text(encoding="utf-8"))
            if isinstance(cached, dict):
                kline_data = cached.get("kline")
                quote_row = cached.get("quote_row")
        except Exception:
            kline_data = None

    if kline_data is None:
        try:
            kline_data = _eastmoney_get_json(
                "https://push2his.eastmoney.com/api/qt/stock/kline/get",
                {
                    "secid": secid,
                    "klt": "101",  # daily
                    "fqt": "0",    # unadjusted close (未复权)
                    "beg": start_date.strftime("%Y%m%d"),
                    "end": end_date.strftime("%Y%m%d"),
                    "fields1": "f1,f2,f3,f4,f5,f6",
                    "fields2": "f51,f52,f53,f54,f55,f56",
                },
                timeout=timeout,
            )
            try:
                batch = _eastmoney_batch_quotes([secid], timeout=min(timeout, 10.0))
                quote_row = batch.get(code)
            except Exception:
                quote_row = None
            if cache_file is not None and isinstance(kline_data, dict):
                cache_file.parent.mkdir(parents=True, exist_ok=True)
                cache_file.write_text(
                    json.dumps({"kline": kline_data, "quote_row": quote_row}, ensure_ascii=False),
                    encoding="utf-8",
                )
        except Exception as exc:
            return [], [f"东方财富历史行情暂不可达（{type(exc).__name__}），可上传本地行情 CSV 后生成估值曲线。"]

    raw_klines = ((kline_data or {}).get("data") or {}).get("klines") or []
    quote_shares = _dec((quote_row or {}).get("f38"))
    if quote_shares is not None:
        warnings.append(
            "东方财富接口仅提供当前最新总股本（未含历史逐日股本变动）；"
            "历史市值仅使用已披露股本，不按当前股本倒推。"
        )

    points: list[DailyMarketPoint] = []
    for row in raw_klines:
        parts = str(row).split(",")
        if len(parts) < 3:
            continue
        td = _normalize_date(parts[0])
        close = _dec(parts[2])
        if not td or close is None or close <= 0:
            continue
        points.append(DailyMarketPoint(
            trade_date=td,
            close_price=close,
            total_shares=quote_shares,
            source="东方财富公开日行情（未复权收盘价）",
            price_basis="unadjusted",
            shares_basis="latest_approx" if quote_shares is not None else "unknown",
        ))
    if not points:
        warnings.append("东方财富返回的历史日行情为空，请检查证券代码与日期窗口。")
    return points, warnings


def fetch_eastmoney_peer_snapshots(
    peer_codes: Sequence[str],
    *,
    cache_dir: Path | None = None,
    timeout: float = 12.0,
) -> tuple[list[PeerValuationSnapshot], list[str]]:
    """Fetch cross-sectional peer valuation metrics (PE-TTM, PB, ROE, Growth, GM) in one batch call."""
    results: list[PeerValuationSnapshot] = []
    warnings: list[str] = []
    today_str = date.today().isoformat()
    secid_by_code: dict[str, str] = {}
    for raw_code in peer_codes:
        secid = _eastmoney_secid(raw_code)
        if secid:
            secid_by_code[secid.split(".")[-1]] = secid
    if not secid_by_code:
        return [], []

    rows_by_code: dict[str, dict[str, Any]] = {}
    missing_secids: list[str] = []
    for code, secid in secid_by_code.items():
        cache_file = (Path(cache_dir) / f"peer_v4_{code}_{today_str}.json") if cache_dir else None
        if cache_file is not None and cache_file.is_file():
            try:
                loaded = json.loads(cache_file.read_text(encoding="utf-8"))
                if isinstance(loaded, dict):
                    rows_by_code[code] = loaded
                    continue
            except Exception:
                pass
        missing_secids.append(secid)

    if missing_secids:
        try:
            fetched = _eastmoney_batch_quotes(missing_secids, timeout=timeout)
            for code, row in fetched.items():
                rows_by_code[code] = row
                if cache_dir is not None:
                    cf = Path(cache_dir) / f"peer_v4_{code}_{today_str}.json"
                    cf.parent.mkdir(parents=True, exist_ok=True)
                    cf.write_text(json.dumps(row, ensure_ascii=False), encoding="utf-8")
        except Exception as exc:
            warnings.append(f"东方财富可比公司批量估值快照获取失败（{type(exc).__name__}）。")

    for code in secid_by_code:
        data = rows_by_code.get(code)
        if not data:
            if not warnings:
                warnings.append(f"未获取到可比公司 {code} 的公开估值快照。")
            continue
        name = str(data.get("f14") or code).strip()
        mc = _dec(data.get("f20"))
        raw_pe = _dec(data.get("f115"))
        raw_pb = _dec(data.get("f23"))
        pe = _q2(raw_pe) if (raw_pe is not None and raw_pe > 0) else None
        pb = _q2(raw_pb) if (raw_pb is not None and raw_pb > 0) else None
        rev_g = _dec(data.get("f41"))
        prof_g = _dec(data.get("f46"))
        gm = _dec(data.get("f49"))
        roe = _dec(data.get("f37"))
        quote_date = _eastmoney_quote_trade_date(data) or today_str
        results.append(PeerValuationSnapshot(
            company=name,
            stock_code=code,
            as_of_date=quote_date,
            market_cap_cny=mc,
            pe_ttm=pe,
            pb=pb,
            revenue_growth_pct=_q2(rev_g) if rev_g is not None else None,
            profit_growth_pct=_q2(prof_g) if prof_g is not None else None,
            gross_margin_pct=_q2(gm) if gm is not None else None,
            roe_pct=_q2(roe) if roe is not None else None,
            source="东方财富公开估值快照",
        ))
    return results, warnings


def fetch_eastmoney_auto_peers(
    stock_code: str,
    *,
    limit: int = 5,
    cache_dir: Path | None = None,
    timeout: float = 10.0,
) -> tuple[list[PeerValuationSnapshot], list[str]]:
    """Auto-discover same-industry A-share leaders via Eastmoney F10 IndustryAnalysis and fetch snapshots."""
    code6 = re.sub(r"\D", "", stock_code or "")[-6:]
    if len(code6) != 6:
        return [], []
    prefix = "SH" if code6.startswith(("6", "9")) else ("BJ" if code6.startswith(("4", "8")) else "SZ")
    today_str = date.today().isoformat()
    cache_file = (
        Path(cache_dir) / f"auto_peers_{code6}_{today_str}.json"
        if cache_dir is not None
        else None
    )
    peer_codes: list[str] = []
    if cache_file is not None and cache_file.is_file():
        try:
            cached = json.loads(cache_file.read_text(encoding="utf-8"))
            if isinstance(cached, list):
                peer_codes = [str(c) for c in cached if str(c).strip()]
        except Exception:
            peer_codes = []
    if not peer_codes:
        try:
            import httpx

            resp = httpx.get(
                "https://emweb.securities.eastmoney.com/PC_HSF10/IndustryAnalysis/PageAjax",
                params={"code": f"{prefix}{code6}"},
                headers={"User-Agent": "Mozilla/5.0", "Referer": "https://emweb.securities.eastmoney.com/"},
                timeout=timeout,
            )
            if resp.status_code == 200:
                payload = resp.json()
                seen: set[str] = {code6}
                for key in ("gsgm_zsz", "gzbj"):
                    for row in payload.get(key) or []:
                        if not isinstance(row, dict):
                            continue
                        c = re.sub(r"\D", "", str(row.get("CORRE_SECURITY_CODE") or ""))
                        if len(c) == 6 and c not in seen and c.startswith(("0", "3", "6")):
                            seen.add(c)
                            peer_codes.append(c)
                            if len(peer_codes) >= limit:
                                break
                    if len(peer_codes) >= limit:
                        break
                if cache_file is not None and peer_codes:
                    cache_file.parent.mkdir(parents=True, exist_ok=True)
                    cache_file.write_text(json.dumps(peer_codes, ensure_ascii=False), encoding="utf-8")
        except Exception as exc:
            return [], [f"东方财富同行业可比公司自动发现失败（{type(exc).__name__}）。"]
    if not peer_codes:
        return [], []
    return fetch_eastmoney_peer_snapshots(peer_codes[:limit], cache_dir=cache_dir, timeout=timeout)


# --- Adapters: Snapshot & PeriodFinancialSnapshot -> PointInTimeFinancialRecord ---


def pit_financials_from_periods(
    periods: Sequence[PeriodFinancialSnapshot],
    *,
    snapshot: dict[str, Any] | None = None,
) -> list[PointInTimeFinancialRecord]:
    """Convert Step 5 PeriodFinancialSnapshots + snapshot balance-sheet values into strict PIT records."""
    # Extract extra balance sheet stock metrics (equity, debt, cash) per period from snapshot financial_result
    bs_by_period: dict[tuple[str, str], dict[str, Decimal]] = {}
    sources_meta = (snapshot or {}).get("sources") or {}
    fin_res = (snapshot or {}).get("financial_result") or {}
    for row in [*fin_res.get("reports", []), *fin_res.get("supporting_reports", [])]:
        if not isinstance(row, dict):
            continue
        filing_id = str(row.get("filing_id") or "")
        m = re.search(r"(20\d{2})(FY|H1|Q1|Q3)", filing_id)
        if not m:
            continue
        year_str, kind_str = m.group(1), m.group(2)
        per = f"{year_str}{kind_str}"
        expected_end = {
            "Q1": f"{year_str}-03-31",
            "H1": f"{year_str}-06-30",
            "Q3": f"{year_str}-09-30",
            "FY": f"{year_str}-12-31",
        }[kind_str]
        bucket = bs_by_period.setdefault((per, str(row.get('document_id') or '')), {})
        dims = row.get("dimensions") or {}
        for val in dims.get("values") or []:
            if not isinstance(val, dict) or val.get("scope") != "consolidated":
                continue
            val_end = str(val.get("end") or "").strip()
            if val_end and val_end != expected_end:
                continue
            metric = str(val.get("metric") or "")
            amt = _dec(val.get("amount_cny"))
            if amt is None:
                continue
            if metric in {"parent_equity", "total_equity", "cash", "cash_equivalents", *_DEBT_METRICS}:
                bucket.setdefault(metric, amt)

    records: list[PointInTimeFinancialRecord] = []
    for ps in periods:
        metadata = sources_meta.get(ps.document_id) or {}
        pub = max(_normalize_date(ps.published_at), _normalize_date(metadata.get("published_at")))
        if not pub:
            continue
        bs = bs_by_period.get((ps.period, ps.document_id), {})
        equity = ps.shareholders_equity_cny
        if equity is None:
            equity = bs.get("parent_equity", bs.get("total_equity"))
        cash = bs.get("cash", bs.get("cash_equivalents"))
        # Missing line items must not silently become zero debt.
        total_debt = sum((bs[k] for k in _DEBT_METRICS), Decimal("0")) if all(k in bs for k in _DEBT_METRICS) else None
        ev_label = ""
        ev_target = ""
        if ps.evidence_anchors:
            ev_label = ps.evidence_anchors[0].label
            ev_target = ps.evidence_anchors[0].click_target
        records.append(PointInTimeFinancialRecord(
            period=ps.period,
            published_at=pub,
            document_id=ps.document_id,
            source_sha256=ps.source_sha256,
            revenue_cny=ps.revenue_cny,
            parent_profit_cny=ps.parent_profit_cny,
            parent_profit_ex_nonrecurring_cny=ps.parent_profit_ex_nonrecurring_cny,
            operating_cash_flow_cny=ps.operating_cash_flow_cny,
            capex_cny=ps.capex_cny,
            shareholders_equity_cny=equity,
            total_debt_cny=total_debt,
            cash_and_equivalents_cny=cash,
            total_shares=ps.total_shares,
            gross_margin_pct=ps.gross_margin_pct,
            evidence_label=ev_label,
            click_target=ev_target,
        ))
    from .buy_side_bridge import comparable_period_records

    records.extend(comparable_period_records(snapshot or {}, records))
    return sorted(records, key=lambda r: (r.published_at, _period_sort_key(r.period)))


def _extract_consensus_profit_from_snapshot(snapshot: dict[str, Any] | None) -> tuple[Decimal | None, str]:
    """Read eligible forward annual estimates separately from actual earnings."""
    snapshot = snapshot or {}
    spec = snapshot.get("analysis_spec") or {}
    cutoff = _normalize_date(spec.get("cutoff") or snapshot.get("cutoff"))
    if not snapshot.get("broker_thesis_lookback"):
        return None, ""
    if spec or snapshot.get("company") or snapshot.get("sources") or cutoff:
        from .broker_thesis_tracker import screen_archived_lookback

        lookback = screen_archived_lookback(snapshot)
    else:
        # Support callers passing an already-screened set of estimates alone.
        lookback = snapshot.get("broker_thesis_lookback") or {}
    candidates: list[tuple[str, int, Decimal]] = []
    for item in (lookback or {}).get("consensus_estimates") or []:
        if not isinstance(item, dict) or item.get("measure") != "amount_cny":
            continue
        if item.get("metric") not in {"归母净利润", "归属于母公司股东的净利润", "归属于上市公司股东的净利润"}:
            continue
        per = str(item.get("target_period") or "")
        if (per or cutoff) and not re.fullmatch(r"20[0-9]{2}FY", per):
            continue
        if cutoff and not (int(cutoff[:4]) <= int(per[:4]) <= int(cutoff[:4]) + 1):
            continue
        cnt = _dec(item.get("institution_count"))
        med = _dec(item.get("median_value"))
        if cnt is None or cnt < 2 or cnt != int(cnt) or med is None or med <= 0:
            continue
        names = item.get("institutions")
        if names and len({str(name).strip() for name in names if str(name).strip()}) < int(cnt):
            continue
        candidates.append((per, int(cnt), med))
    if not candidates:
        return None, ""
    per, count, median_value = min(candidates, key=lambda row: (row[0], -row[1]))
    return median_value, f"{per or '未注明期间'}机构一致预期（{count}家）"


# --- Main Orchestrator (Deterministic Core + Optional Grounded AI Polish via Step 4 Router) ---


def build_deterministic_valuation_context(
    company: str,
    financials: Sequence[PointInTimeFinancialRecord],
    market_points: Sequence[DailyMarketPoint],
    *,
    stock_code: str = "",
    peers: Sequence[PeerValuationSnapshot] = (),
    consensus_profit_cny: Decimal | None = None,
    consensus_label: str = "",
    window_start: str = "",
    window_end: str = "",
    extra_limitations: Sequence[str] = (),
) -> ValuationContextReport:
    """Build complete, zero-lookahead Step 7 valuation context deterministically."""
    outline = select_research_outline("valuation_context")
    start, end = _normalize_date(window_start), _normalize_date(window_end)
    usable = [
        p for p in market_points if _normalize_date(p.trade_date) == p.trade_date
        and (not start or p.trade_date >= start) and (not end or p.trade_date <= end)
    ]
    series, markers, calc_notes = compute_pit_valuation_series(usable, financials)
    stats = compute_multiple_stats(series)
    decomp = decompose_valuation_return(series)
    latest = series[-1] if series else None
    eff_start = series[0].trade_date if series else start
    eff_end = latest.trade_date if latest else end
    if len(usable) < len(market_points):
        calc_notes.append(f"剔除 {len(market_points) - len(usable)} 条窗口外或日期无效的行情。")
    if latest and (start and start < eff_start or end and end > eff_end):
        calc_notes.append(f"行情实际覆盖 {eff_start} 至 {eff_end}，共 {len(series)} 个交易日。")

    # Never use a future FY, a non-adjacent year or a prior quarter's margin
    # to describe the company's operations at the last observed close.
    target_rev_g = target_roe = target_gm = None
    if latest and latest.visible_period:
        visible = sorted(
            (r for r in financials if _normalize_date(r.published_at) == r.published_at and r.published_at <= eff_end),
            key=lambda r: (r.comparison_only, r.published_at),
        )
        period = latest.visible_period
        prior = f"{int(period[:4]) - 1}{period[4:]}"
        now = [r for r in visible if not r.comparison_only and r.period == period]
        rev = _pit_latest_stock(now, "revenue_cny")
        last = next((r.revenue_cny for r in reversed(visible)
                     if r.period == prior and r.revenue_cny is not None and not r.comparison_only), None)
        if last is None:
            last = next((r.revenue_cny for r in visible if r.period == prior and r.revenue_cny is not None), None)
        if rev is not None and last is not None and last > 0:
            target_rev_g = _q2((rev / last - 1) * 100)
        if latest.ttm_parent_profit_cny is not None and latest.equity_cny and latest.equity_cny > 0:
            target_roe = _q2(latest.ttm_parent_profit_cny / latest.equity_cny * 100)
        target_gm = _pit_latest_stock(now, "gross_margin_pct")

    target_peer_snap = PeerValuationSnapshot(
        company=company,
        stock_code=stock_code,
        as_of_date=latest.trade_date if latest else eff_end,
        market_cap_cny=latest.market_cap_cny if latest else None,
        pe_ttm=latest.pe_ttm if latest else None,
        pb=latest.pb if latest else None,
        ps_ttm=latest.ps_ttm if latest else None,
        ev_ebitda=latest.ev_ebitda if latest else None,
        revenue_growth_pct=target_rev_g,
        roe_pct=target_roe,
        gross_margin_pct=target_gm,
        source="时点财报与历史行情绑定",
    )
    peer_comp = build_peer_comparison(target_peer_snap, peers) if latest else None
    peer_rows = peer_comp.peers if peer_comp else ()
    if len(peer_rows) < len(peers):
        calc_notes.append("同行样本已剔除目标公司自身、重复记录或估值日期不匹配的报价。")
    if any(not p.as_of_date for p in peer_rows):
        calc_notes.append("部分手工同行数据缺少快照日期，按本次估值日输入展示，需核对同日口径。")
    latest_fcf = latest.ttm_fcf_cny if latest else None
    latest_net_debt = latest.net_debt_cny if latest else None

    scenarios, pe_matrix, dcf_matrix = build_scenarios_and_sensitivity(
        latest,
        stats,
        peer_comp,
        latest_fcf_cny=latest_fcf,
        latest_net_debt_cny=latest_net_debt,
        consensus_profit_cny=consensus_profit_cny,
        consensus_label=consensus_label,
    )

    limitations = list(dict.fromkeys([
        *calc_notes,
        *extra_limitations,
        "各交易日仅使用当日及以前已披露的数据。中报和季报的滚动值等于本期累计加上年全年减上年同期累计。",
    ]))
    if not peer_rows:
        limitations.append("缺少可用的同日同行数据，暂不比较溢折价。")
    if latest_fcf is not None and latest_fcf <= 0:
        sign = "负" if latest_fcf < 0 else "零"
        limitations.append(
            f"{latest.visible_period} 滚动自由现金流为{sign}（{_fmt_cny(latest_fcf)}），不作简化 DCF 测算。"
        )
    elif latest_fcf is not None and latest_net_debt is None:
        limitations.append("缺少同期净债务，不假设为零，暂不计算 DCF。")
    if latest and not decomp:
        limitations.append("首尾缺少跨报告期且口径一致的正值指标，暂不拆分市值变动的来源。")
    if consensus_profit_cny is not None:
        limitations.append("机构预期为预测期数据，不能填补历史利润缺口，也不与滚动 PE 相乘。")
    if stats:
        limitations.append("分位按各指标有效交易日中不高于当前值的比例计算。少于 5 日或全部相同时不标注分位。")

    sources = list(dict.fromkeys(
        filter(None, [*(p.source for p in usable), *(p.source for p in peer_rows)])
    ))
    if latest is None or not any(p.market_cap_cny for p in series):
        data_status: Literal["complete", "partial", "insufficient_market_data"] = "insufficient_market_data"
        headline = f"{company}缺少可核算的行情与时点市值，暂不计算估值倍数和收益拆解。"
    else:
        complete = (
            decomp is not None and peer_comp is not None
            and latest.ttm_parent_profit_cny is not None and latest.ttm_revenue_cny is not None
        )
        data_status = "complete" if complete else "partial"
        metric = next((s for s in stats if s.latest is not None), None)
        headline_parts = [f"截至 {latest.trade_date}，{company}收盘价 {latest.close_price} 元"]
        if metric is not None:
            pct = f"分位 {metric.current_percentile}%" if metric.current_percentile is not None else metric.band_label
            headline_parts.append(
                f"{metric.metric_label} 为 {metric.latest}x（{metric.sample_start} 至 {metric.sample_end}，"
                f"{metric.sample_days} 个有效交易日，{pct}）"
            )
        if latest.ttm_parent_profit_cny is None:
            headline_parts.append(f"{latest.ttm_basis or '缺少已披露归母净利润'}，暂不计算 PE")
        elif latest.ttm_parent_profit_cny <= 0:
            headline_parts.append("滚动归母净利润不为正，PE 不适用")
        if decomp is not None:
            headline_parts.append(
                f"{decomp.start_date} 至 {decomp.end_date} 总市值变动 "
                f"{_fmt_pct(decomp.market_cap_change_pct, signed=True)}"
                f"（{decomp.fundamental_label} {_fmt_pct(decomp.fundamental_change_pct, signed=True)}，"
                f"{decomp.metric_label} {_fmt_pct(decomp.multiple_change_pct, signed=True)}）"
            )
        if peer_comp is not None and peer_comp.pe_premium_discount_pct is not None:
            rel = "溢价" if peer_comp.pe_premium_discount_pct >= 0 else "折价"
            n = sum(p.pe_ttm is not None and p.pe_ttm > 0 for p in peer_rows)
            headline_parts.append(f"PE 较 {n} 家可比同行中位数{rel} {abs(peer_comp.pe_premium_discount_pct):.1f}%")
        headline = "，".join(headline_parts) + "。"

    return ValuationContextReport(
        calculation_version="pit-v2",
        outline_prompt_version=outline.prompt_version,
        company=company,
        stock_code=stock_code,
        window_start=eff_start,
        window_end=eff_end,
        data_status=data_status,
        headline=headline,
        latest_snapshot=latest,
        history_series=tuple(series),
        filing_markers=tuple(markers),
        multiple_stats=tuple(stats),
        return_decomposition=decomp,
        peer_comparison=peer_comp,
        scenario_cases=tuple(scenarios),
        pe_sensitivity=pe_matrix,
        dcf_sensitivity=dcf_matrix,
        data_sources=tuple(sources),
        limitations=tuple(limitations),
    )


class ValuationContextGenerator:
    """Orchestrate Step 7 valuation context generation with Step 4 exact SQLite cache."""

    def __init__(
        self,
        *,
        cache: ModelCallCacheStore | None = None,
        provider: ModelProvider | None = None,
    ):
        self.cache = cache
        self.provider = provider
        self.router = TieredModelRouter(cache) if cache is not None else None

    def generate(
        self,
        company: str,
        financials: Sequence[PointInTimeFinancialRecord],
        market_points: Sequence[DailyMarketPoint],
        *,
        stock_code: str = "",
        peers: Sequence[PeerValuationSnapshot] = (),
        consensus_profit_cny: Decimal | None = None,
        consensus_label: str = "",
        window_start: str = "",
        window_end: str = "",
        extra_limitations: Sequence[str] = (),
        use_ai: bool = False,
        operational_review_summary: dict[str, Any] | None = None,
        output_dir: Path | None = None,
        reasoning_effort: ReasoningEffort | None = None,
        high_intensity: bool = False,
        cancelled: Callable[[], bool] | None = None,
    ) -> ValuationContextReport:
        base = build_deterministic_valuation_context(
            company,
            financials,
            market_points,
            stock_code=stock_code,
            peers=peers,
            consensus_profit_cny=consensus_profit_cny,
            consensus_label=consensus_label,
            window_start=window_start,
            window_end=window_end,
            extra_limitations=extra_limitations,
        )
        if (
            not use_ai
            or self.provider is None
            or self.router is None
            or base.data_status == "insufficient_market_data"
        ):
            return base

        substrate = {
            "company": company,
            "stock_code": stock_code,
            "window": [base.window_start, base.window_end],
            "calculation_version": base.calculation_version,
            "facts": base.headline,
            "limitations": list(base.limitations),
            "stress_cases": [case.model_dump(mode="json") for case in base.scenario_cases],
            "multiple_stats": [s.model_dump(mode="json") for s in base.multiple_stats],
            "return_decomposition": (
                base.return_decomposition.model_dump(mode="json")
                if base.return_decomposition is not None else None
            ),
            "peer_comparison": base.peer_comparison.model_dump(mode="json") if base.peer_comparison else None,
            "operational_review": operational_review_summary,
            "rules": (
                "保留 Python 给出的 headline、拆解和局限，不得更改数字、期间或数据可用性。"
                "在 peer_note 中选一个待验证的经营因素，按经营复盘原文写出业务或产品名，"
                "再附增长、放量、改善或下滑等变化方向。没有直接证据时留空。"
                "不要把压力测试写成股价预测，不给目标价、评级或买卖建议。"
            ),
        }
        target_dir = output_dir or (self.cache.db_path.parent / "valuation-context-calls")
        target_dir.mkdir(parents=True, exist_ok=True)
        routed = self.router.execute(
            "valuation_context",
            substrate,
            _strict_schema(_AiValuationSummary.model_json_schema()),
            provider=self.provider,
            output_dir=target_dir / f"val-{len(base.history_series)}",
            reasoning_effort=reasoning_effort,
            high_intensity=high_intensity,
            cancelled=cancelled,
        )
        ai_out = _AiValuationSummary.model_validate(routed.result)
        # Generated prose can never replace numerical findings, denominator
        # limitations or decomposition. Allow one anchored business hypothesis.
        updated_peer = base.peer_comparison
        review = json.dumps(operational_review_summary or {}, ensure_ascii=False)
        if updated_peer and operational_review_summary:
            for match in re.finditer(
                r"([一-鿿]{1,10}(?:业务|产品|订单|销量|产能|毛利率))(高增|增长|改善|放量|下降|下滑)",
                ai_out.peer_note,
            ):
                topic, direction = match.groups()
                if topic not in review:
                    continue
                question = (
                    f"待验证假设：若{topic}{direction}，下一期经营现金流和毛利率能否同步印证？"
                    "需与同行按同一报告期复核。"
                )
                updated_peer = updated_peer.model_copy(update={"summary": updated_peer.summary + question})
                break
        return base.model_copy(update={
            "peer_comparison": updated_peer,
            "generation_mode": "ai_synthesized",
            "model_calls": routed.model_calls,
            "cached": routed.cached,
            "reasoning_effort": routed.reasoning_effort,
        })


def build_valuation_context_from_snapshot(
    snapshot: dict[str, Any],
    *,
    market_points: Sequence[DailyMarketPoint] = (),
    peers: Sequence[PeerValuationSnapshot] = (),
    periods: Sequence[PeriodFinancialSnapshot] | None = None,
    archive: Any = None,
    documents: dict[str, Any] | None = None,
    fetch_online_market: bool = False,
    cache_dir: Path | None = None,
) -> ValuationContextReport | None:
    """Convenience builder from an archived RunArchive snapshot (0 network calls unless opted in)."""
    from .two_year_financial_review import (
        period_snapshot_from_evidence_bundle,
        period_snapshots_from_financial_result,
    )

    spec = snapshot.get("analysis_spec") or {}
    company_info = spec.get("company") or snapshot.get("company") or {}
    company_name = (
        company_info.get("name") or company_info.get("short_name")
        if isinstance(company_info, dict) else str(company_info or "目标公司")
    ) or "目标公司"
    stock_code = str(company_info.get("code") or "") if isinstance(company_info, dict) else ""
    cutoff_str = _normalize_date(spec.get("cutoff") or snapshot.get("cutoff")) or date.today().isoformat()
    end_d = date.fromisoformat(cutoff_str)
    start_str = _normalize_date(spec.get("material_start"))
    start_d = (
        date.fromisoformat(start_str)
        if start_str
        else end_d.replace(year=end_d.year - 2, day=28 if (end_d.month, end_d.day) == (2, 29) else end_d.day) + timedelta(days=1)
    )

    docs_map = dict(documents or {})
    if periods is not None:
        used_periods = list(periods)
    else:
        merged_by_period: dict[str, PeriodFinancialSnapshot] = {
            ps.period: ps for ps in period_snapshots_from_financial_result(snapshot)
        }
        # Also enrich from frozen Step-3 reading packets when archive is supplied (supports legacy snapshots)
        reading_dir = Path(archive.root) / "readings" if archive is not None and hasattr(archive, "root") else None
        if reading_dir is not None and reading_dir.is_dir():
            from .pdf_evidence_pipeline import build_evidence_bundle_from_reading

            doc_ids = list(dict.fromkeys([
                *(spec.get("financial_document_ids") or []),
                *(spec.get("supporting_document_ids") or []),
            ]))
            if doc_ids and not all(did in docs_map for did in doc_ids) and hasattr(archive, "documents"):
                try:
                    for d in archive.documents(ids=doc_ids):
                        docs_map[d.id] = d
                except Exception:
                    pass
            for did in doc_ids:
                doc = docs_map.get(did)
                if doc is None or getattr(doc, "format", "pdf") != "pdf" or doc.meta.kind != "disclosure":
                    continue
                receipt = None
                if hasattr(archive, "reading_record"):
                    try:
                        receipt = archive.reading_record(did)
                    except Exception:
                        receipt = None
                elif hasattr(archive, "_db"):
                    try:
                        from .pdf_reading import ReadingReceipt

                        with archive._db() as db:
                            row = db.execute("SELECT value FROM reading_records WHERE document_id=?", (did,)).fetchone()
                        if row:
                            receipt = ReadingReceipt.model_validate_json(row[0])
                    except Exception:
                        receipt = None
                if receipt is None:
                    continue
                try:
                    bundle = build_evidence_bundle_from_reading(
                        doc,
                        receipt,
                        reading_dir,
                        stock_code=stock_code,
                        use_docling=False,
                        auto_review=False,
                        use_review_subagent=False,
                    )
                    bs = period_snapshot_from_evidence_bundle(bundle)
                except Exception:
                    continue
                if not bs.period or bs.period == "未知期":
                    continue
                prev = merged_by_period.get(bs.period)
                if prev is None:
                    merged_by_period[bs.period] = bs
                elif (
                    (prev.document_id and bs.document_id and prev.document_id != bs.document_id)
                    or (prev.source_sha256 and bs.source_sha256 and prev.source_sha256 != bs.source_sha256)
                ):
                    # A separate filing or restatement has its own publication boundary.
                    continue
                else:
                    merged_by_period[bs.period] = prev.model_copy(update={
                        "published_at": max(_normalize_date(prev.published_at), _normalize_date(bs.published_at)),
                        "cost_of_sales_cny": (
                            prev.cost_of_sales_cny if prev.cost_of_sales_cny is not None else bs.cost_of_sales_cny
                        ),
                        "revenue_cny": prev.revenue_cny if prev.revenue_cny is not None else bs.revenue_cny,
                        "parent_profit_cny": prev.parent_profit_cny if prev.parent_profit_cny is not None else bs.parent_profit_cny,
                        "parent_profit_ex_nonrecurring_cny": (
                            prev.parent_profit_ex_nonrecurring_cny
                            if prev.parent_profit_ex_nonrecurring_cny is not None
                            else bs.parent_profit_ex_nonrecurring_cny
                        ),
                        "operating_cash_flow_cny": (
                            prev.operating_cash_flow_cny
                            if prev.operating_cash_flow_cny is not None
                            else bs.operating_cash_flow_cny
                        ),
                        "capex_cny": prev.capex_cny if prev.capex_cny is not None else bs.capex_cny,
                        "shareholders_equity_cny": (
                            prev.shareholders_equity_cny
                            if prev.shareholders_equity_cny is not None
                            else bs.shareholders_equity_cny
                        ),
                        "total_shares": prev.total_shares if prev.total_shares is not None else bs.total_shares,
                        "gross_margin_pct": prev.gross_margin_pct if prev.gross_margin_pct is not None else bs.gross_margin_pct,
                    })
        used_periods = list(merged_by_period.values())
    from .buy_side_bridge import dated_for_valuation

    pit_fin = pit_financials_from_periods(dated_for_valuation(used_periods, archive, docs_map), snapshot=snapshot)
    if not pit_fin and not market_points:
        return None

    extra_warnings: list[str] = []
    pts = list(market_points)
    if not pts and fetch_online_market and stock_code:
        pts, w = fetch_eastmoney_market_history(stock_code, start_d, end_d, cache_dir=cache_dir)
        extra_warnings.extend(w)

    peer_list = list(peers)
    peer_codes = spec.get("valuation_peer_codes") or []
    if not peer_list and fetch_online_market and peer_codes:
        peer_list, pw = fetch_eastmoney_peer_snapshots(peer_codes, cache_dir=cache_dir)
        extra_warnings.extend(pw)

    cons_profit, cons_label = _extract_consensus_profit_from_snapshot(snapshot)
    return build_deterministic_valuation_context(
        company_name,
        pit_fin,
        pts,
        stock_code=stock_code,
        peers=peer_list,
        consensus_profit_cny=cons_profit,
        consensus_label=cons_label,
        window_start=start_d.isoformat(),
        window_end=end_d.isoformat(),
        extra_limitations=extra_warnings,
    )
