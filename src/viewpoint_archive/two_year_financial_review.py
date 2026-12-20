"""Step 5: Two-year operating review for the financial analysis page.

Merges Anthropic's initiating-coverage, earnings-analysis, 3-statement-model,
and model-update frameworks (via Step 4 ``financial_two_year_review`` outline)
onto verified multi-period financial metrics and Step 3 clickable evidence.

Core invariants:
- Dynamically identifies how ANY company makes money from its actual segment mix
  (zero hardcoded industry or company templates).
- Strictly compares like-for-like period types (FY vs FY, H1 vs H1, Q3 vs Q3).
- Separates every narrative output into three explicit layers:
  1. 披露事实 (disclosed_facts)
  2. 管理层解释 (management_explanations)
  3. AI 推论 (ai_inferences)
- Enforces an evidence-depth ceiling: never fabricates Layer 2 management
  explanations when no verified MD&A quotes exist, and never invents numbers.
"""
from __future__ import annotations

import re
from collections import defaultdict
from collections.abc import Callable, Sequence
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from pathlib import Path
from typing import Any, Literal

from pydantic import Field

from .clickable_evidence import (
    ClickableEvidenceAnchor,
    DocumentEvidenceBundle,
    format_clickable_anchor,
)
from .domain import Record
from .model_optimization import (
    IncrementalUpdateEngine,
    ModelCallCacheStore,
    PriorJudgmentRecord,
    ReasoningEffort,
    SourceDocDescriptor,
    TieredModelRouter,
    plan_incremental_update,
)
from .provider import ModelProvider, _strict_schema
from .research_outlines import select_research_outline

_HUNDRED_MILLION = Decimal("100000000")
_TEN_THOUSAND = Decimal("10000")
_PERIOD_RE = re.compile(r"^(20\d{2})(Q1|H1|Q3|FY)$")
_PERIOD_ORDER = {"Q1": 1, "H1": 2, "Q3": 3, "FY": 4}
_NUMBER_RE = re.compile(r"[-+]?(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?")
_UNIT_SCALE_MULTIPLIER: dict[str, Decimal] = {
    "元": Decimal("1"),
    "千元": Decimal("1000"),
    "万元": Decimal("10000"),
    "百万元": Decimal("1000000"),
    "亿元": Decimal("100000000"),
}


def _scale_to_cny(raw_val: Decimal | None, basis: Any | None) -> Decimal | None:
    """Convert a parsed table amount into CNY 元 according to AccountingBasisCheck."""
    if raw_val is None:
        return None
    if basis is None:
        return raw_val
    currency = getattr(basis, "currency", "CNY")
    unit_scale = getattr(basis, "unit_scale", "元")
    if currency not in ("CNY", "unknown"):
        return None
    mult = _UNIT_SCALE_MULTIPLIER.get(unit_scale)
    if mult is None:
        return None
    return raw_val * mult


_METRIC_TITLES = {
    "revenue_cny": "营业收入",
    "cost_of_sales_cny": "营业成本",
    "parent_profit_cny": "归属于上市公司股东的净利润",
    "parent_profit_ex_nonrecurring_cny": "扣非归母净利润",
    "operating_cash_flow_cny": "经营活动产生的现金流量净额",
    "capex_cny": "购建长期资产资本开支",
}
_QUARTER_FIELDS = ("revenue_cny", "parent_profit_cny", "operating_cash_flow_cny", "cost_of_sales_cny", "capex_cny")


def _current_column(anchor: ClickableEvidenceAnchor, period: str, *, stock: bool = False) -> bool:
    """Inspect the selected cell. A Q3 page can contain both July–Sep and YTD."""
    if anchor.original.report_period and anchor.original.report_period != period:
        return False
    if anchor.basis and anchor.basis.entity_scope in ("parent_company", "segment"):
        return False
    header = re.sub(r"\s+", "", anchor.table_coord.column_header if anchor.table_coord else "")
    if re.search(r"上年|上期|去年|期初|同比|增减|变动", header):
        return False
    if (year := re.search(r"20\d{2}", header)) and year[0] != period[:4]:
        return False
    if stock or period.endswith("Q1"):
        return True
    if re.search(r"单季|4月?[-—–至]6月|7月?[-—–至]9月|10月?[-—–至]12月", header):
        return False
    if period.endswith("Q3"):
        if re.search(r"年初至|累计|前三季度|1月?[-—–至]9月", header):
            return True
        if "本报告期" in header or "第三季度" in header:
            return False
        if anchor.basis and anchor.basis.period_basis == "single_quarter":
            return False
    return True


def _anchor_amount(anchor: ClickableEvidenceAnchor) -> Decimal | None:
    match = re.search(r"[：:]\s*([-+]?[\d,]+(?:\.\d+)?)", anchor.exact_text)
    return _scale_to_cny(_dec(match[1]), anchor.basis) if match else None


def _metric_anchors_for(
    snapshots: Sequence[PeriodFinancialSnapshot],
    metric_names: Sequence[str],
    *,
    limit: int = 64,
) -> tuple[list[str], list[str]]:
    """Collect clickable labels & targets for headline metric anchors across snapshots."""
    labels: list[str] = []
    targets: list[str] = []
    seen: set[str] = set()
    # Preserve metric order. PDF excerpts may only have room for the first links.
    for name in metric_names:
        field = next((key for key, title in _METRIC_TITLES.items() if title == name), None)
        for snap in snapshots:
            value = getattr(snap, field, None) if field else None
            if value is None:
                continue
            for anchor in snap.evidence_anchors:
                if anchor.label != f"看核心财务指标 · {name}" or anchor.anchor_kind != "table_cell":
                    continue
                if anchor.click_target in seen or not _current_column(anchor, snap.period):
                    continue
                if _anchor_amount(anchor) != value:
                    continue
                seen.add(anchor.click_target)
                labels.append(format_clickable_anchor(anchor))
                targets.append(anchor.click_target)
                if len(targets) >= limit:
                    return labels, targets
                break
    return labels, targets


def _preferred_segments(segments: Sequence[SegmentMetricPoint]) -> list[SegmentMetricPoint]:
    """Select one coherent, deduplicated segment taxonomy (分产品 > 分行业/分部 > all) excluding subtotals, channels & regions."""
    subtotals = {"合计", "总计", "小计", "主营业务合计", "主营业务小计"}
    channels = {"经销", "直营", "直销", "代销", "线上", "线下", "其他模式"}
    regions = {"华北", "华南", "华东", "华中", "西南", "西北", "东北", "国内", "国外", "境外", "境内", "海外", "中国大陆", "其他地区"}
    cleaned = [seg for seg in segments if seg.segment_name.strip() not in subtotals]
    preferred = [
        seg for seg in cleaned
        if "产品" in seg.category and seg.segment_name.strip() not in channels and seg.segment_name.strip() not in regions
    ]
    if not preferred:
        preferred = [
            seg for seg in cleaned
            if ("行业" in seg.category or "分部" in seg.category)
            and seg.segment_name.strip() not in channels
            and seg.segment_name.strip() not in regions
        ]
    if not preferred:
        preferred = [seg for seg in cleaned if seg.segment_name.strip() not in channels] or cleaned
    deduped: dict[str, SegmentMetricPoint] = {}
    for seg in preferred:
        key = seg.segment_name.strip()
        prev = deduped.get(key)
        if prev is None or (seg.revenue_cny or Decimal(-1)) > (prev.revenue_cny or Decimal(-1)):
            deduped[key] = seg
    return list(deduped.values())


def _dec(value: Any) -> Decimal | None:
    if value is None or value == "":
        return None
    if isinstance(value, Decimal):
        return value if value.is_finite() else None
    text = str(value).strip().replace(",", "").replace("%", "").replace("％", "")
    if not text:
        return None
    try:
        d = Decimal(text)
        return d if d.is_finite() else None
    except InvalidOperation:
        return None


def _fmt_cny(amount: Decimal) -> str:
    if abs(amount) >= _HUNDRED_MILLION:
        val = (amount / _HUNDRED_MILLION).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
        return f"{val:,.2f}亿元"
    if abs(amount) >= _TEN_THOUSAND:
        val = (amount / _TEN_THOUSAND).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
        return f"{val:,.2f}万元"
    return f"{amount.quantize(Decimal('0.01'), rounding=ROUND_HALF_UP):,.2f}元"


def _fmt_pct(value: Decimal, *, signed: bool = False) -> str:
    q = value.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    prefix = "+" if signed and q > 0 else ""
    return f"{prefix}{q}%"


def _period_sort_key(period: str) -> tuple[int, int]:
    m = _PERIOD_RE.fullmatch(period)
    if not m:
        return (0, 0)
    return (int(m.group(1)), _PERIOD_ORDER[m.group(2)])


class SegmentMetricPoint(Record):
    """One verified segment/product revenue & gross-margin data point."""

    period: str = Field(min_length=1)
    segment_name: str = Field(min_length=1)
    category: str = "分产品"
    revenue_cny: Decimal | None = None
    cost_cny: Decimal | None = None
    gross_margin_pct: Decimal | None = None
    revenue_share_pct: Decimal | None = None
    anchor_id: str = ""
    evidence_label: str = ""
    click_target: str = ""


class PeriodFinancialSnapshot(Record):
    """Normalized verified financial metrics & clickable anchors for one reporting period."""

    period: str = Field(min_length=1)
    published_at: str = ""
    document_id: str = ""
    source_sha256: str = ""
    revenue_cny: Decimal | None = None
    cost_of_sales_cny: Decimal | None = None
    parent_profit_cny: Decimal | None = None
    parent_profit_ex_nonrecurring_cny: Decimal | None = None
    operating_cash_flow_cny: Decimal | None = None
    capex_cny: Decimal | None = None
    shareholders_equity_cny: Decimal | None = None
    total_shares: Decimal | None = None
    gross_margin_pct: Decimal | None = None
    segments: tuple[SegmentMetricPoint, ...] = ()
    management_quotes: tuple[ClickableEvidenceAnchor, ...] = ()
    evidence_anchors: tuple[ClickableEvidenceAnchor, ...] = ()


class QuarterlyMetrics(Record):
    """Standalone amounts from consecutive YTD statements in the same year."""

    period: str
    source_periods: tuple[str, ...]
    revenue_cny: Decimal | None = None
    parent_profit_cny: Decimal | None = None
    operating_cash_flow_cny: Decimal | None = None
    cost_of_sales_cny: Decimal | None = None
    capex_cny: Decimal | None = None
    parent_margin_pct: Decimal | None = None
    gross_margin_pct: Decimal | None = None
    evidence_labels: tuple[str, ...] = ()
    evidence_targets: tuple[str, ...] = ()


def build_quarterly_metrics(snapshots: Sequence[PeriodFinancialSnapshot]) -> tuple[QuarterlyMetrics, ...]:
    """Q1 is already standalone. Subtract amounts, never cumulative percentages."""
    by_period = {_period_sort_key(s.period): s for s in snapshots if _PERIOD_RE.fullmatch(s.period)}
    rows: list[QuarterlyMetrics] = []
    for (year, number), current in sorted(by_period.items()):
        prior = by_period.get((year, number - 1))
        if number > 1 and prior is None:
            continue
        sources = (prior, current) if prior else (current,)
        amounts: dict[str, Decimal] = {}
        for field in _QUARTER_FIELDS:
            end = getattr(current, field)
            start = getattr(prior, field) if prior else Decimal(0)
            if end is None or start is None:
                continue
            if field == "capex_cny" and abs(end) < abs(start):
                continue
            amounts[field] = abs(end) - abs(start) if field == "capex_cny" else end - start
        if not amounts:
            continue
        revenue = amounts.get("revenue_cny")
        gross_margin = current.gross_margin_pct if number == 1 else None
        parent_margin = None
        if revenue is not None and revenue > 0:
            if "cost_of_sales_cny" in amounts:
                gross_margin = (revenue - amounts["cost_of_sales_cny"]) * 100 / revenue
            if "parent_profit_cny" in amounts:
                parent_margin = amounts["parent_profit_cny"] * 100 / revenue
        labels, targets = _metric_anchors_for(sources, [_METRIC_TITLES[k] for k in amounts])
        rows.append(QuarterlyMetrics(
            period=f"{year}Q{number}",
            source_periods=tuple(s.period for s in sources),
            parent_margin_pct=parent_margin,
            gross_margin_pct=gross_margin,
            evidence_labels=tuple(labels),
            evidence_targets=tuple(targets),
            **amounts,
        ))
    return tuple(rows)


class RevenueDriverProfile(Record):
    """Dynamic identification of how a specific company makes money."""

    company: str = Field(min_length=1)
    stock_code: str = ""
    primary_engines: tuple[str, ...] = ()
    summary: str = Field(min_length=1)
    evidence_labels: tuple[str, ...] = ()
    evidence_targets: tuple[str, ...] = ()


class OperatingInflection(Record):
    """One two-year operating inflection along business, profit, cashflow, or capex."""

    dimension: Literal["business_mix", "profitability", "cash_flow", "capital_allocation"]
    title: str = Field(min_length=1)
    period_span: str = Field(min_length=1)
    direction: Literal["accelerating", "improving", "diverging", "pressured", "stable", "insufficient_data"]
    disclosed_fact: str = Field(min_length=1)
    management_explanation: str = ""
    ai_inference: str = ""
    evidence_labels: tuple[str, ...] = ()
    evidence_targets: tuple[str, ...] = ()


class LayeredStatement(Record):
    """Single evidence-linked bullet strictly assigned to one epistemic layer."""

    layer: Literal["disclosed_fact", "management_explanation", "ai_inference"]
    topic: str = Field(min_length=1)
    statement: str = Field(min_length=1)
    evidence_labels: tuple[str, ...] = ()
    evidence_targets: tuple[str, ...] = ()


class TwoYearFinancialReview(Record):
    """Complete Step-5 two-year operating review for the financial analysis page."""

    schema_version: Literal["two-year-financial-review-v1"] = "two-year-financial-review-v1"
    company: str = Field(min_length=1)
    stock_code: str = ""
    window_start: str = ""
    window_end: str = ""
    periods_covered: tuple[str, ...] = ()
    quarterly_metrics: tuple[QuarterlyMetrics, ...] = ()
    period_metrics: tuple[PeriodFinancialSnapshot, ...] = ()
    evidence_depth_reached: Literal["facts_only", "facts_and_management", "facts_and_inference", "full_three_layers"]
    headline: str = Field(min_length=1)
    how_it_makes_money: RevenueDriverProfile
    what_changed: tuple[OperatingInflection, ...] = ()
    disclosed_facts: tuple[LayeredStatement, ...] = ()
    management_explanations: tuple[LayeredStatement, ...] = ()
    ai_inferences: tuple[LayeredStatement, ...] = ()
    uncertainties: tuple[str, ...] = ()
    generation_mode: Literal["ai_synthesized", "deterministic_grounded"] = "deterministic_grounded"
    outline_id: str = "financial_two_year_review"
    outline_prompt_version: str = ""
    model_calls: int = Field(default=0, ge=0)
    cached: bool = False
    reasoning_effort: str = ""
    incremental_report: dict[str, Any] | None = None


# --- Strict Pydantic schema for grounded AI synthesis (Stage 2 via TieredModelRouter) ---


class _AiLayeredBullet(Record):
    topic: str = Field(min_length=1)
    statement: str = Field(min_length=1)
    cited_targets: list[str]


class _AiInflectionDraft(Record):
    dimension: Literal["business_mix", "profitability", "cash_flow", "capital_allocation"]
    title: str = Field(min_length=1)
    period_span: str = Field(min_length=1)
    direction: Literal["accelerating", "improving", "diverging", "pressured", "stable", "insufficient_data"]
    disclosed_fact: str = Field(min_length=1)
    management_explanation: str
    ai_inference: str
    cited_targets: list[str]


class _AiTwoYearNarrative(Record):
    headline: str = Field(min_length=1)
    revenue_driver_summary: str = Field(min_length=1)
    inflections: list[_AiInflectionDraft] = Field(max_length=6)
    disclosed_facts: list[_AiLayeredBullet] = Field(max_length=8)
    management_explanations: list[_AiLayeredBullet] = Field(max_length=6)
    ai_inferences: list[_AiLayeredBullet] = Field(max_length=6)
    uncertainties: list[str] = Field(max_length=8)


def _has_comparable_metrics(old: PeriodFinancialSnapshot, new: PeriodFinancialSnapshot) -> bool:
    return any(
        getattr(old, field) is not None and getattr(new, field) is not None
        for field in ("revenue_cny", "parent_profit_cny", "operating_cash_flow_cny", "capex_cny")
    ) or bool(old.segments and new.segments)


def _select_like_for_like_pair(
    snapshots: Sequence[PeriodFinancialSnapshot],
) -> tuple[PeriodFinancialSnapshot, PeriodFinancialSnapshot] | None:
    """Pick the most informative like-for-like comparison pair with populated metrics."""
    by_kind: dict[str, list[PeriodFinancialSnapshot]] = defaultdict(list)
    for snap in snapshots:
        m = _PERIOD_RE.fullmatch(snap.period)
        if m:
            by_kind[m.group(2)].append(snap)
    # Comparisons labelled 同比 require consecutive years of the same duration.
    for new in sorted(snapshots, key=lambda s: _period_sort_key(s.period), reverse=True):
        match = _PERIOD_RE.fullmatch(new.period)
        if match:
            for old in by_kind[match[2]]:
                if int(old.period[:4]) + 1 == int(new.period[:4]) and _has_comparable_metrics(old, new):
                    return old, new
    return None


def _identify_revenue_drivers(
    company: str,
    stock_code: str,
    snapshots: Sequence[PeriodFinancialSnapshot],
) -> tuple[RevenueDriverProfile, list[str]]:
    """Dynamically identify what businesses drive revenue & gross margin for ANY company."""
    ordered = sorted(snapshots, key=lambda s: _period_sort_key(s.period), reverse=True)
    chosen_snap = next((s for s in ordered if s.segments), None)
    if chosen_snap is None:
        return (
            RevenueDriverProfile(
                company=company,
                stock_code=stock_code,
                primary_engines=(),
                summary=f"当前已归档材料中尚未提取到{company}的分业务收入与毛利明细，暂按公司合并报表整体口径复盘。",
            ),
            ["当前缺少分业务收入与毛利原表，尚未识别细分盈利主线。"],
        )

    # Prefer 分产品; fallback to 分行业 / 分部 / all segments
    preferred = _preferred_segments(chosen_snap.segments)

    total_rev = chosen_snap.revenue_cny
    # Partial segment tables cannot stand in for consolidated revenue.

    def _rank_key(seg: SegmentMetricPoint) -> Decimal:
        if seg.revenue_cny is not None:
            return seg.revenue_cny
        if seg.revenue_share_pct is not None:
            return seg.revenue_share_pct
        if seg.gross_margin_pct is not None:
            return seg.gross_margin_pct
        return Decimal(-1)

    ranked = sorted(preferred, key=_rank_key, reverse=True)
    top = ranked[:3]
    engines = tuple(seg.segment_name for seg in top)
    parts: list[str] = []
    labels: list[str] = []
    targets: list[str] = []
    for seg in top:
        desc = seg.segment_name
        details: list[str] = []
        if seg.revenue_cny is not None:
            details.append(f"收入{_fmt_cny(seg.revenue_cny)}")
            if total_rev is not None and total_rev > 0:
                share = seg.revenue_cny / total_rev * Decimal(100)
                details.append(f"占比{_fmt_pct(share)}")
        elif seg.revenue_share_pct is not None:
            details.append(f"收入占比{_fmt_pct(seg.revenue_share_pct)}")
        if seg.gross_margin_pct is not None:
            details.append(f"毛利率{_fmt_pct(seg.gross_margin_pct)}")
        if details:
            desc += f"（{'，'.join(details)}）"
        parts.append(desc)
        if seg.evidence_label:
            labels.append(seg.evidence_label)
        if seg.click_target:
            targets.append(seg.click_target)

    summary = f"{chosen_snap.period} 分业务披露中，" + "，".join(parts) + "。"
    estimates = [
        (seg.revenue_cny - seg.cost_cny if seg.cost_cny is not None else seg.revenue_cny * seg.gross_margin_pct / 100, seg)
        for seg in top if seg.revenue_cny is not None and (seg.cost_cny is not None or seg.gross_margin_pct is not None)
    ]
    if len(estimates) >= 2:
        amount, lead = max(estimates, key=lambda item: item[0])
        summary += f"按分部数据估算，所列业务中{lead.segment_name}毛利额最高，约 {_fmt_cny(amount)}。"

    return (
        RevenueDriverProfile(
            company=company,
            stock_code=stock_code,
            primary_engines=engines,
            summary=summary,
            evidence_labels=tuple(dict.fromkeys(labels)),
            evidence_targets=tuple(dict.fromkeys(targets)),
        ),
        [],
    )


def _company_quotes(snapshot: PeriodFinancialSnapshot) -> tuple[ClickableEvidenceAnchor, ...]:
    """Only retain explanations tied to the issuer's operating performance."""
    selected: list[ClickableEvidenceAnchor] = []
    for q in snapshot.management_quotes:
        if q.anchor_kind != "management_explanation" or q.original.kind != "disclosure":
            continue
        if q.original.report_period and q.original.report_period != snapshot.period:
            continue
        text = re.sub(r"\s+", "", q.exact_text)
        if re.search(r"预计|预测|有望|市场规模|行业整体|据.{0,15}(?:测算|统计)|头部企业|全球市场|其他公司|同行公司", text):
            continue
        if not re.search(r"本公司|公司|本集团|报告期内|本期|主要系|主要原因|主要由于", text):
            continue
        if not re.search(r"收入|营收|利润|盈利|毛利|回款|现金流|成本|费用|应收|存货|产能|产量|销量|售价|订单|在建工程", text):
            continue
        if re.search(r"由于|主要系|原因|受益|影响|得益|带动|推动|导致|增加|增长|升|降|改善|减少|放量|收窄|扩大|变化", text):
            selected.append(q)
    return tuple(selected)


def _match_quote_for_keywords(
    quotes: Sequence[ClickableEvidenceAnchor],
    keywords: Sequence[str],
) -> ClickableEvidenceAnchor | None:
    best: tuple[int, ClickableEvidenceAnchor] | None = None
    for q in quotes:
        score = sum(1 for kw in keywords if kw in q.exact_text)
        if score > 0 and (best is None or score > best[0]):
            best = (score, q)
    return best[1] if best is not None else None


def _quarterly_inflections(
    snapshots: Sequence[PeriodFinancialSnapshot],
    rows: Sequence[QuarterlyMetrics],
    uncertainties: list[str],
) -> list[OperatingInflection]:
    """Focus on comparable quarters. No interpolation across gaps."""
    latest = snapshots[-1]
    year, number = _period_sort_key(latest.period)
    current = [row for row in rows if row.period.startswith(str(year))]
    if not current or current[-1].period != f"{year}Q{number}":
        if number > 1:
            needed = ("Q1", "H1", "Q3")[number - 2]
            uncertainties.append(f"拆出 {year}Q{number} 单季需补齐 {year}{needed} 与 {latest.period} 的同口径累计数。")
        return []

    items: list[OperatingInflection] = []
    recent = current[-1]
    previous = current[-2] if len(current) > 1 and int(current[-2].period[-1]) == number - 1 else None

    def series(field: str, label: str) -> str:
        fmt = _fmt_pct if field.endswith("_pct") else _fmt_cny
        return label + " " + " → ".join(
            f"Q{row.period[-1]} {fmt(value)}" for row in current if (value := getattr(row, field)) is not None
        )

    def add(dimension: Any, title: str, change: Decimal, fact: str, inference: str,
            fields: Sequence[str], *, divergent: bool = False) -> None:
        periods = {p for row in current for p in row.source_periods}
        sources = [s for s in reversed(snapshots) if s.period in periods]
        labels, targets = _metric_anchors_for(sources, [_METRIC_TITLES[k] for k in fields])
        items.append(OperatingInflection(
            dimension=dimension, title=title, period_span=f"{current[0].period} → {recent.period}",
            direction="diverging" if divergent else "improving" if change > 0 else "pressured" if change < 0 else "stable",
            disclosed_fact=fact, ai_inference=inference, evidence_labels=tuple(labels), evidence_targets=tuple(targets),
        ))

    if previous and previous.parent_margin_pct is not None and recent.parent_margin_pct is not None:
        change = recent.parent_margin_pct - previous.parent_margin_pct
        move = "上升" if change > 0 else "下降" if change < 0 else "持平"
        move += f" {abs(change):.2f} 个百分点" if change else ""
        sales = recent.revenue_cny - previous.revenue_cny
        profit = recent.parent_profit_cny - previous.parent_profit_cny
        sales_move = _fmt_pct(sales / previous.revenue_cny * 100, signed=True)
        profit_move = (
            _fmt_pct(profit / previous.parent_profit_cny * 100, signed=True)
            if previous.parent_profit_cny > 0
            else ("增加 " if profit >= 0 else "减少 ") + _fmt_cny(abs(profit))
        )
        inference = (
            f"{recent.period} 单季收入环比 {sales_move}，归母净利润环比 {profit_move}，"
            f"归母净利率由 {_fmt_pct(previous.parent_margin_pct)} 变为 {_fmt_pct(recent.parent_margin_pct)}，{move}。"
        )
        facts = [series("revenue_cny", "收入"), series("parent_profit_cny", "归母净利润"),
                 series("parent_margin_pct", "归母净利率")]
        add("profitability", f"{year} 年单季收入与归母净利润", change, "，".join(facts) + "。", inference,
            ("parent_profit_cny", "revenue_cny"), divergent=profit * sales < 0)
        if change:
            uncertainties.append(
                f"{recent.period} 归母净利率{move}，分产品售价、单位成本、期间费用率和非经常性损益各解释多少？"
            )

    if previous and recent.operating_cash_flow_cny is not None and previous.operating_cash_flow_cny is not None:
        change = recent.operating_cash_flow_cny - previous.operating_cash_flow_cny
        fact = series("operating_cash_flow_cny", "单季经营现金流净额") + "。"
        move = "增加" if change > 0 else "减少" if change < 0 else "持平"
        move += f" {_fmt_cny(abs(change))}" if change else ""
        inference = f"{recent.period} 单季经营现金流净额 {_fmt_cny(recent.operating_cash_flow_cny)}，环比{move}。"
        fields = ["operating_cash_flow_cny"]
        if recent.parent_profit_cny is not None:
            gap = recent.operating_cash_flow_cny - recent.parent_profit_cny
            inference += f"与同期归母净利润的差额为 {_fmt_cny(gap)}。"
            fields.append("parent_profit_cny")
        if recent.capex_cny is not None:
            inference += f"扣除购建长期资产现金支出后剩余 {_fmt_cny(recent.operating_cash_flow_cny - recent.capex_cny)}。"
            fields.append("capex_cny")
        else:
            uncertainties.append(f"{recent.period} 单季资本开支待核，需补齐购建长期资产支付的现金。")
        add("cash_flow", f"{year} 年单季经营现金流", change, fact, inference, fields)
        if change:
            uncertainties.append(f"{recent.period} 单季经营现金流净额环比{move}，销售收现、存货占用和应付账款变动各贡献多少？")
    elif previous:
        uncertainties.append(f"{recent.period} 与前一季度的单季经营现金流不可比，需补齐各期经营活动现金流量净额。")

    if previous and previous.gross_margin_pct is not None and recent.gross_margin_pct is not None:
        gross_delta = recent.gross_margin_pct - previous.gross_margin_pct
        fact = series("gross_margin_pct", "单季毛利率") + "。"
        inference = f"{recent.period} 单季毛利率 {_fmt_pct(recent.gross_margin_pct)}，环比变化 {gross_delta:+.2f} 个百分点。"
        add("profitability", f"{year} 年单季毛利率", gross_delta, fact, inference, ("cost_of_sales_cny", "revenue_cny"))
    elif number > 1:
        missing = [s.period for s in snapshots if s.period.startswith(str(year)) and s.cost_of_sales_cny is None]
        reason = f"{'、'.join(missing)} 缺少营业成本" if missing else "相邻季度的收入或成本口径不完整"
        uncertainties.append(f"{reason}，无法判断单季毛利率走势。累计毛利率只反映年初至报告期末。")
    return items


def _build_deterministic_review(
    company: str,
    stock_code: str,
    snapshots: Sequence[PeriodFinancialSnapshot],
    *,
    window_start: str = "",
    window_end: str = "",
) -> TwoYearFinancialReview:
    """Build a 100% evidence-grounded deterministic two-year review (0 model calls)."""
    ordered = sorted(snapshots, key=lambda s: _period_sort_key(s.period))
    outline = select_research_outline("financial_two_year_review")
    periods = tuple(s.period for s in ordered)
    driver_profile, driver_uncertainties = _identify_revenue_drivers(company, stock_code, ordered)
    pair = _select_like_for_like_pair(ordered)
    populated = [
        s for s in ordered if s.segments or any(getattr(s, field) is not None for field in _METRIC_TITLES)
    ]
    # Store the source rows once, without unrelated quotes or secondary PDF annotations.
    periods_to_export: list[PeriodFinancialSnapshot] = []
    for snap in populated:
        _, metric_targets = _metric_anchors_for((snap,), list(_METRIC_TITLES.values()))
        periods_to_export.append(snap.model_copy(update={
            "management_quotes": (),
            "evidence_anchors": tuple(a for a in snap.evidence_anchors if a.click_target in metric_targets),
        }))
    quarter_rows = build_quarterly_metrics(populated)
    uncertainties: list[str] = []
    inflections = _quarterly_inflections(populated, quarter_rows, uncertainties) if len(populated) > 1 else []
    quarter_headline = inflections[0].ai_inference if inflections else ""
    uncertainties.extend(driver_uncertainties)
    facts: list[LayeredStatement] = []
    mgmt_items: list[LayeredStatement] = []
    inferences = [
        LayeredStatement(
            layer="ai_inference", topic=item.title, statement=item.ai_inference,
            evidence_labels=item.evidence_labels, evidence_targets=item.evidence_targets,
        ) for item in inflections
    ]
    all_quotes = [
        q for s in reversed(ordered) if pair is None or s.period == pair[1].period for q in _company_quotes(s)
    ]
    if pair is None:
        latest = populated[-1] if populated else None
        for snap in populated:
            parts: list[str] = []
            if snap.revenue_cny is not None:
                parts.append(f"营业收入 {_fmt_cny(snap.revenue_cny)}")
            if snap.parent_profit_cny is not None:
                parts.append(f"归母净利润 {_fmt_cny(snap.parent_profit_cny)}")
            if snap.gross_margin_pct is not None:
                parts.append(f"毛利率 {_fmt_pct(snap.gross_margin_pct)}")
            if snap.operating_cash_flow_cny is not None:
                parts.append(f"经营现金流净额 {_fmt_cny(snap.operating_cash_flow_cny)}")
            if snap.capex_cny is not None:
                parts.append(f"资本开支 {_fmt_cny(abs(snap.capex_cny))}")
            if parts:
                labels, targets = _metric_anchors_for((snap,), [
                    _METRIC_TITLES[field] for field in _QUARTER_FIELDS
                ])
                basis = "全年" if snap.period.endswith("FY") else "年初至期末累计"
                facts.append(LayeredStatement(
                    layer="disclosed_fact", topic=f"{snap.period} {basis}",
                    statement=f"{snap.period} {basis}，" + "，".join(parts) + "。",
                    evidence_labels=tuple(labels), evidence_targets=tuple(targets),
                ))

        if latest and _PERIOD_RE.fullmatch(latest.period):
            prev_year = int(latest.period[:4]) - 1
            prior = next((s for s in populated if s.period == f"{prev_year}FY"), None)
            if prior and not latest.period.endswith("FY"):
                parts = []
                fields = []
                for field, title in (("revenue_cny", "收入"), ("parent_profit_cny", "归母净利润")):
                    amount = getattr(latest, field)
                    base = getattr(prior, field)
                    if amount is not None and base is not None and base > 0:
                        parts.append(f"{title}为上年全年的 {_fmt_pct(amount * 100 / base)}")
                        fields.append(field)
                if parts:
                    labels, targets = _metric_anchors_for((latest, prior), [_METRIC_TITLES[k] for k in fields])
                    fact = f"{latest.period} 累计" + "，".join(parts) + "。"
                    text = fact + f"同比增速需另取 {prev_year}{latest.period[4:]} 同期数据。"
                    title = f"{latest.period} 与 {prior.period} 全年对照"
                    inflections.append(OperatingInflection(
                        dimension="business_mix", title=title, period_span=f"{prior.period} → {latest.period}",
                        direction="insufficient_data", disclosed_fact=fact, ai_inference=text,
                        evidence_labels=tuple(labels), evidence_targets=tuple(targets),
                    ))
                    inferences.append(LayeredStatement(
                        layer="ai_inference", topic=title, statement=text,
                        evidence_labels=tuple(labels), evidence_targets=tuple(targets),
                    ))
            uncertainties.append(
                f"缺少至少两个同类型报告期的可比数据，需核对 {prev_year}{latest.period[4:]} 与 {latest.period} 的合并口径。"
            )
        elif not latest:
            uncertainties.append("缺少至少两个同类型报告期的合并报表数据。")

        headline = quarter_headline or (inferences[0].statement if inferences else "")
        if not headline:
            headline = facts[-1].statement if facts else f"{company} 暂无可比的收入和归母净利润数据。"

        for q in all_quotes[:3]:
            mgmt_items.append(LayeredStatement(
                layer="management_explanation", topic=f"{q.original.report_period} 公司说明",
                statement=q.exact_text, evidence_labels=(format_clickable_anchor(q),),
                evidence_targets=(q.click_target,),
            ))
        if not mgmt_items:
            uncertainties.append("未绑定管理层对本公司经营变动的直接解释，需查阅报告期的管理层讨论与分析。")
        return TwoYearFinancialReview(
            company=company, stock_code=stock_code, window_start=window_start, window_end=window_end,
            periods_covered=periods, quarterly_metrics=quarter_rows, period_metrics=tuple(periods_to_export),
            evidence_depth_reached=(
                "full_three_layers" if inferences and mgmt_items else "facts_and_management" if mgmt_items
                else "facts_and_inference" if inferences else "facts_only"
            ),
            headline=headline, how_it_makes_money=driver_profile, what_changed=tuple(inflections),
            disclosed_facts=tuple(facts), management_explanations=tuple(mgmt_items),
            ai_inferences=tuple(inferences), uncertainties=tuple(dict.fromkeys(uncertainties)),
            generation_mode="deterministic_grounded", outline_prompt_version=outline.prompt_version,
        )

    old, new = pair
    span = f"{old.period} → {new.period}"
    no_mgmt_note = "当前已抽取材料未包含对应管理层归因原句，暂不补写管理层解释。"

    # 1. Business Mix & Revenue Inflection
    rev_growth: Decimal | None = None
    new_pref_segs = sorted(
        _preferred_segments(new.segments),
        key=lambda s: s.revenue_cny if s.revenue_cny is not None else Decimal(-1),
        reverse=True,
    )
    old_pref_segs = _preferred_segments(old.segments)
    old_seg_map = {(s.category, s.segment_name): s for s in old_pref_segs}
    seg_delta_notes: list[str] = []
    for seg in new_pref_segs:
        prev_seg = old_seg_map.get((seg.category, seg.segment_name)) or next(
            (s for s in old_pref_segs if s.segment_name == seg.segment_name), None
        )
        if prev_seg and prev_seg.revenue_cny and prev_seg.revenue_cny > 0 and seg.revenue_cny is not None:
            sg = (seg.revenue_cny - prev_seg.revenue_cny) / prev_seg.revenue_cny * Decimal(100)
            note = f"{seg.segment_name}收入{_fmt_pct(sg, signed=True)}"
            if (
                prev_seg.gross_margin_pct is not None
                and seg.gross_margin_pct is not None
                and abs(seg.gross_margin_pct - prev_seg.gross_margin_pct) >= Decimal("1.0")
            ):
                mg_d = seg.gross_margin_pct - prev_seg.gross_margin_pct
                note += f"（毛利率{'+' if mg_d > 0 else ''}{mg_d.quantize(Decimal('0.01'))}pct）"
            seg_delta_notes.append(note)

    rev_metric_labels, rev_metric_targets = _metric_anchors_for((new, old), ("营业收入",), limit=2)
    if old.revenue_cny is not None and new.revenue_cny is not None and old.revenue_cny > 0:
        rev_growth = (new.revenue_cny - old.revenue_cny) / old.revenue_cny * Decimal(100)
        fact_text = (
            f"{span}，合并营业收入由 {_fmt_cny(old.revenue_cny)} 变更为 {_fmt_cny(new.revenue_cny)}"
            f"（{_fmt_pct(rev_growth, signed=True)}）"
            + (f"；其中{'、'.join(seg_delta_notes[:3])}。" if seg_delta_notes else "。")
        )
        q_rev = _match_quote_for_keywords(all_quotes, ("营业收入", "收入", "放量", "需求", *driver_profile.primary_engines[:2]))
        direction: Any = "accelerating" if rev_growth >= 15 else "improving" if rev_growth > 3 else "pressured" if rev_growth < -3 else "stable"
        infer_text = f"{span} 合并收入变化 {_fmt_cny(new.revenue_cny - old.revenue_cny)}。"
        if seg_delta_notes:
            infer_text += f"可比业务中，{seg_delta_notes[0]}。需进一步核对产品销量和平均售价。"
        else:
            infer_text += "缺少同口径分业务收入，暂不能拆分销量与售价的影响。"
        ev_labels = [*rev_metric_labels, *driver_profile.evidence_labels[:2]]
        ev_targets = [*rev_metric_targets, *driver_profile.evidence_targets[:2]]
        # Management quotes have their own evidence layer.
        inflections.append(OperatingInflection(
            dimension="business_mix",
            title="业务主线与收入变化",
            period_span=span,
            direction=direction,
            disclosed_fact=fact_text,
            management_explanation=q_rev.exact_text if q_rev else no_mgmt_note,
            ai_inference=infer_text,
            evidence_labels=tuple(dict.fromkeys(ev_labels)),
            evidence_targets=tuple(dict.fromkeys(ev_targets)),
        ))
        facts.append(LayeredStatement(
            layer="disclosed_fact",
            topic="收入与业务结构",
            statement=fact_text,
            evidence_labels=tuple(dict.fromkeys([*rev_metric_labels, *driver_profile.evidence_labels[:2]])),
            evidence_targets=tuple(dict.fromkeys([*rev_metric_targets, *driver_profile.evidence_targets[:2]])),
        ))
        if q_rev:
            mgmt_items.append(LayeredStatement(
                layer="management_explanation",
                topic="收入变动原因",
                statement=q_rev.exact_text,
                evidence_labels=(format_clickable_anchor(q_rev),),
                evidence_targets=(q_rev.click_target,),
            ))
        inferences.append(LayeredStatement(
            layer="ai_inference",
            topic="业务结构含义",
            statement=infer_text,
            evidence_labels=tuple(dict.fromkeys(ev_labels)),
            evidence_targets=tuple(dict.fromkeys(ev_targets)),
        ))
    elif seg_delta_notes:
        fact_text = f"{span}，核心分业务收入同比变动：{'、'.join(seg_delta_notes[:3])}（合并营业收入原格暂缺，按分部口径列示）。"
        q_rev = _match_quote_for_keywords(all_quotes, ("营业收入", "收入", "放量", "需求", *driver_profile.primary_engines[:2]))
        ev_labels = list(driver_profile.evidence_labels[:2])
        ev_targets = list(driver_profile.evidence_targets[:2])
        if q_rev:
            ev_labels.append(format_clickable_anchor(q_rev))
            ev_targets.append(q_rev.click_target)
        infer_text = f"主营结构变化聚焦于{'、'.join(driver_profile.primary_engines[:2]) or '核心产品线'}，待补齐合并利润表原格后完整核对整体增速。"
        inflections.append(OperatingInflection(
            dimension="business_mix",
            title="业务主线与分部变化",
            period_span=span,
            direction="stable",
            disclosed_fact=fact_text,
            management_explanation=q_rev.exact_text if q_rev else no_mgmt_note,
            ai_inference=infer_text,
            evidence_labels=tuple(dict.fromkeys(ev_labels)),
            evidence_targets=tuple(dict.fromkeys(ev_targets)),
        ))
        facts.append(LayeredStatement(
            layer="disclosed_fact",
            topic="分业务收入结构",
            statement=fact_text,
            evidence_labels=tuple(dict.fromkeys(driver_profile.evidence_labels[:2])),
            evidence_targets=tuple(dict.fromkeys(driver_profile.evidence_targets[:2])),
        ))
        if q_rev:
            mgmt_items.append(LayeredStatement(
                layer="management_explanation",
                topic="收入变动原因",
                statement=q_rev.exact_text,
                evidence_labels=(format_clickable_anchor(q_rev),),
                evidence_targets=(q_rev.click_target,),
            ))
        inferences.append(LayeredStatement(
            layer="ai_inference",
            topic="业务结构含义",
            statement=infer_text,
            evidence_labels=tuple(dict.fromkeys(ev_labels)),
            evidence_targets=tuple(dict.fromkeys(ev_targets)),
        ))

    # 2. Profitability & Margin Inflection (handles positive, negative, and turnaround bases!)
    profit_growth: Decimal | None = None
    profit_turnaround_label = ""
    if old.parent_profit_cny is not None and new.parent_profit_cny is not None:
        gm_note = ""
        if old.gross_margin_pct is not None and new.gross_margin_pct is not None:
            gm_diff = new.gross_margin_pct - old.gross_margin_pct
            gm_note = f"；综合毛利率由 {_fmt_pct(old.gross_margin_pct)} 变为 {_fmt_pct(new.gross_margin_pct)}（{'+' if gm_diff > 0 else ''}{gm_diff.quantize(Decimal('0.01'))}个百分点）"
        ex_note = ""
        ex_growth: Decimal | None = None
        if (
            old.parent_profit_ex_nonrecurring_cny is not None
            and new.parent_profit_ex_nonrecurring_cny is not None
            and old.parent_profit_ex_nonrecurring_cny > 0
            and new.parent_profit_ex_nonrecurring_cny >= 0
        ):
            ex_growth = (
                (new.parent_profit_ex_nonrecurring_cny - old.parent_profit_ex_nonrecurring_cny)
                / old.parent_profit_ex_nonrecurring_cny
                * Decimal(100)
            )
            ex_note = (
                f"；扣非归母净利润由 {_fmt_cny(old.parent_profit_ex_nonrecurring_cny)} "
                f"变更为 {_fmt_cny(new.parent_profit_ex_nonrecurring_cny)}（{_fmt_pct(ex_growth, signed=True)}）"
            )
        delta_cny = new.parent_profit_cny - old.parent_profit_cny
        if old.parent_profit_cny > 0 and new.parent_profit_cny >= 0:
            profit_growth = delta_cny / old.parent_profit_cny * Decimal(100)
            change_desc = _fmt_pct(profit_growth, signed=True)
        elif old.parent_profit_cny <= 0 < new.parent_profit_cny:
            profit_turnaround_label = "扭亏为盈"
            change_desc = f"扭亏为盈，同比增加 {_fmt_cny(delta_cny)}"
        elif old.parent_profit_cny > 0 > new.parent_profit_cny:
            profit_turnaround_label = "由盈转亏"
            change_desc = f"由盈转亏，同比减少 {_fmt_cny(abs(delta_cny))}"
        else:
            profit_turnaround_label = "亏损收窄" if delta_cny > 0 else "亏损扩大"
            change_desc = f"{profit_turnaround_label} {_fmt_cny(abs(delta_cny))}"
        fact_p = (
            f"{span}，归母净利润由 {_fmt_cny(old.parent_profit_cny)} 变更为 {_fmt_cny(new.parent_profit_cny)}"
            f"（{change_desc}）{ex_note}{gm_note}。"
        )
        q_gm = _match_quote_for_keywords(all_quotes, ("毛利率", "利润", "成本", "产品结构", "费用"))
        if profit_turnaround_label == "扭亏为盈":
            p_dir: Any = "improving"
            p_infer = "盈利由负转正，经营拐点初步显现，后续需核查扣非净利润与现金流是否同步转正。"
        elif profit_turnaround_label in {"由盈转亏", "亏损扩大"}:
            p_dir = "pressured"
            p_infer = "归母净利润承压转亏或亏损扩大，需重点排查主业毛利下滑、减值计提或费用刚性。"
            uncertainties.append("盈利处于亏损或转亏状态，止损与毛利修复节奏仍待后续季报验证。")
        elif profit_turnaround_label == "亏损收窄":
            p_dir = "improving"
            p_infer = "亏损幅度同比收窄，但尚未实现全面盈利，扭亏节奏仍需结合订单与费用控制跟踪。"
            uncertainties.append("公司仍处于亏损收窄阶段，盈亏平衡时点尚未确认。")
        elif profit_growth is not None and rev_growth is not None and abs(profit_growth - rev_growth) >= 8:
            p_dir = "diverging"
            p_infer = (
                f"归母净利润增速高于收入增速 {profit_growth - rev_growth:.2f} 个百分点，需拆分毛利、费用和非经常性损益贡献。"
                if profit_growth > rev_growth
                else "利润增速落后于收入增速（增收不增利或利润率承压），需重点核查竞争降价、原材料成本或阶段性费用投入。"
            )
            if profit_growth < rev_growth:
                uncertainties.append("利润增速慢于收入增速，毛利率与费用率修复节奏尚待后续季报验证。")
        else:
            p_dir = "improving" if (profit_growth or 0) > 3 else "pressured" if (profit_growth or 0) < -3 else "stable"
            p_infer = f"{span} 归母净利润变化 {_fmt_cny(delta_cny)}。需对照扣非利润和经营现金流判断持续性。"
        if ex_growth is not None and profit_growth is not None:
            if ex_growth - profit_growth >= Decimal("5.0"):
                p_infer += f" 扣非归母净利润增速（{_fmt_pct(ex_growth, signed=True)}）显著快于表观归母净利润（{_fmt_pct(profit_growth, signed=True)}），核心主业盈利质量实质改善与否还需结合主营毛利和回款验证。"
            elif profit_growth - ex_growth >= Decimal("8.0"):
                p_infer += f" 扣非归母净利润增速（{_fmt_pct(ex_growth, signed=True)}）明显落后于表观归母净利润（{_fmt_pct(profit_growth, signed=True)}），需关注非经常性收益（政府补助或投资收益）对表观利润的阶段性拉动。"
                uncertainties.append("扣非净利润增速明显低于表观归母净利润，非经常性损益的可持续性需结合附注复核。")
        profit_metrics = ["归属于上市公司股东的净利润"]
        if ex_note:
            profit_metrics.append("扣非归母净利润")
        if gm_note or rev_growth is not None:
            profit_metrics.append("营业收入")
        if gm_note:
            profit_metrics.append("营业成本")
        prof_m_labels, prof_m_targets = _metric_anchors_for((new, old), profit_metrics)
        p_fact_labels, p_fact_targets = tuple(prof_m_labels), tuple(prof_m_targets)
        p_labels = [*p_fact_labels, *([format_clickable_anchor(q_gm)] if q_gm else [])]
        p_targets = [*p_fact_targets, *([q_gm.click_target] if q_gm else [])]
        inflections.append(OperatingInflection(
            dimension="profitability",
            title="盈利能力与利润率分化",
            period_span=span,
            direction=p_dir,
            disclosed_fact=fact_p,
            management_explanation=q_gm.exact_text if q_gm else no_mgmt_note,
            ai_inference=p_infer,
            evidence_labels=tuple(dict.fromkeys(p_labels)),
            evidence_targets=tuple(dict.fromkeys(p_targets)),
        ))
        facts.append(LayeredStatement(
            layer="disclosed_fact",
            topic="利润与毛利率",
            statement=fact_p,
            evidence_labels=p_fact_labels,
            evidence_targets=p_fact_targets,
        ))
        if q_gm and q_gm.click_target not in {m.evidence_targets[0] for m in mgmt_items if m.evidence_targets}:
            mgmt_items.append(LayeredStatement(
                layer="management_explanation",
                topic="毛利与盈利归因",
                statement=q_gm.exact_text,
                evidence_labels=(format_clickable_anchor(q_gm),),
                evidence_targets=(q_gm.click_target,),
            ))
        inferences.append(LayeredStatement(
            layer="ai_inference",
            topic="盈利质量判断",
            statement=p_infer,
            evidence_labels=tuple(dict.fromkeys(p_labels)),
            evidence_targets=tuple(dict.fromkeys(p_targets)),
        ))

    # 3. Cash Flow Quality Inflection
    if new.operating_cash_flow_cny is not None:
        ocf_new = new.operating_cash_flow_cny
        ocf_old = old.operating_cash_flow_cny
        ratio_note = ""
        c_dir: Any = "stable"
        c_infer = "需核对销售收现、应付账款和存货变动，判断现金流变化的来源。"
        if new.parent_profit_cny and new.parent_profit_cny > 0:
            ocf_ratio = ocf_new / new.parent_profit_cny
            ratio_note = f"，经营现金流/归母净利润为 {ocf_ratio.quantize(Decimal('0.01'))} 倍"
            if ocf_ratio >= Decimal("1.0"):
                c_dir = "improving"
                c_infer = "经营现金流达到或超过归母净利润。需对照销售收现与采购付款，区分回款增加和付款时点变化。"
            elif ocf_ratio < Decimal("0.7"):
                c_dir = "pressured"
                c_infer = "净现比偏低，利润向现金流转化偏慢，需警惕大客户账期拉长或备货占用营运资金。"
                uncertainties.append("经营性现金流低于归母净利润，回款与营运资金占用改善节奏仍待观察。")
        fact_c = (
            f"{new.period} 经营活动现金流量净额为 {_fmt_cny(ocf_new)}"
            + (f"（对比 {old.period} 的 {_fmt_cny(ocf_old)}）" if ocf_old is not None else "")
            + f"{ratio_note}。"
        )
        q_cf = _match_quote_for_keywords(all_quotes, ("现金流", "回款", "应收", "存货", "周转"))
        cf_metrics = ["经营活动产生的现金流量净额"]
        if ratio_note:
            cf_metrics.append("归属于上市公司股东的净利润")
        cf_m_labels, cf_m_targets = _metric_anchors_for((new, old), cf_metrics)
        c_labels = tuple(dict.fromkeys([*cf_m_labels, *([format_clickable_anchor(q_cf)] if q_cf else [])]))
        c_targets = tuple(dict.fromkeys([*cf_m_targets, *([q_cf.click_target] if q_cf else [])]))
        inflections.append(OperatingInflection(
            dimension="cash_flow",
            title="现金流与回款质量",
            period_span=span,
            direction=c_dir,
            disclosed_fact=fact_c,
            management_explanation=q_cf.exact_text if q_cf else no_mgmt_note,
            ai_inference=c_infer,
            evidence_labels=c_labels,
            evidence_targets=c_targets,
        ))
        facts.append(LayeredStatement(
            layer="disclosed_fact", topic="经营现金流", statement=fact_c,
            evidence_labels=tuple(cf_m_labels), evidence_targets=tuple(cf_m_targets),
        ))
        if q_cf and q_cf.click_target not in {m.evidence_targets[0] for m in mgmt_items if m.evidence_targets}:
            mgmt_items.append(LayeredStatement(
                layer="management_explanation", topic="现金流变动说明", statement=q_cf.exact_text,
                evidence_labels=(format_clickable_anchor(q_cf),), evidence_targets=(q_cf.click_target,),
            ))
        inferences.append(LayeredStatement(
            layer="ai_inference", topic="现金转化含义", statement=c_infer,
            evidence_labels=c_labels, evidence_targets=c_targets,
        ))
    else:
        uncertainties.append("当前期间缺少经营活动现金流量净额原格数据，盈利含金量尚未完全核验。")

    # 4. Capital Allocation / CapEx Inflection
    if new.capex_cny is not None:
        cap_new = abs(new.capex_cny)
        cap_old = abs(old.capex_cny) if old.capex_cny is not None else None
        fcf_note = ""
        cap_dir: Any = "stable"
        cap_infer = "缺少同期经营现金流，无法判断当期经营流入能否覆盖资本开支。"
        if new.operating_cash_flow_cny is not None:
            fcf = new.operating_cash_flow_cny - cap_new
            fcf_note = f"，扣除资本开支后经营现金流余量约 {_fmt_cny(fcf)}"
            if fcf >= 0:
                cap_dir = "improving"
                cap_infer = "当期经营现金流覆盖购建长期资产支出，尚需核对债务偿还和分红支出。"
            else:
                cap_dir = "pressured"
                cap_infer = "购建长期资产支出高于当期经营现金流，需核对现金储备和融资流入。"
                uncertainties.append("资本开支高于经营现金流，新产能投产进度与投资回报期仍待后续验证。")
        fact_cap = (
            f"{new.period} 购建长期资产资本开支为 {_fmt_cny(cap_new)}"
            + (f"（对比 {old.period} 的 {_fmt_cny(cap_old)}）" if cap_old is not None else "")
            + f"{fcf_note}。"
        )
        q_cap = _match_quote_for_keywords(all_quotes, ("产能", "工厂", "扩产", "资本开支", "固定资产", "研发", "在建工程"))
        cap_metrics = ["购建长期资产资本开支"]
        if fcf_note:
            cap_metrics.append("经营活动产生的现金流量净额")
        cap_m_labels, cap_m_targets = _metric_anchors_for((new, old), cap_metrics)
        cap_labels = tuple(dict.fromkeys([*cap_m_labels, *([format_clickable_anchor(q_cap)] if q_cap else [])]))
        cap_targets = tuple(dict.fromkeys([*cap_m_targets, *([q_cap.click_target] if q_cap else [])]))
        inflections.append(OperatingInflection(
            dimension="capital_allocation",
            title="资本投入与产能节奏",
            period_span=span,
            direction=cap_dir,
            disclosed_fact=fact_cap,
            management_explanation=q_cap.exact_text if q_cap else no_mgmt_note,
            ai_inference=cap_infer,
            evidence_labels=cap_labels,
            evidence_targets=cap_targets,
        ))
        facts.append(LayeredStatement(
            layer="disclosed_fact", topic="资本开支", statement=fact_cap,
            evidence_labels=tuple(cap_m_labels), evidence_targets=tuple(cap_m_targets),
        ))
        if q_cap and q_cap.click_target not in {m.evidence_targets[0] for m in mgmt_items if m.evidence_targets}:
            mgmt_items.append(LayeredStatement(
                layer="management_explanation", topic="产能与资本投入说明", statement=q_cap.exact_text,
                evidence_labels=(format_clickable_anchor(q_cap),), evidence_targets=(q_cap.click_target,),
            ))
        inferences.append(LayeredStatement(
            layer="ai_inference", topic="投入产出判断", statement=cap_infer,
            evidence_labels=cap_labels, evidence_targets=cap_targets,
        ))
    else:
        uncertainties.append("当前期间尚未提取购建长期资产资本开支原格，产能投入周期暂未完整评估。")

    # Never drop verified MD&A quotes when available even if dimension keywords did not overlap
    if not mgmt_items and all_quotes:
        seen_q: set[str] = set()
        for q in all_quotes:
            if q.click_target in seen_q:
                continue
            seen_q.add(q.click_target)
            mgmt_items.append(LayeredStatement(
                layer="management_explanation",
                topic="管理层披露说明",
                statement=q.exact_text,
                evidence_labels=(format_clickable_anchor(q),),
                evidence_targets=(q.click_target,),
            ))
            if len(mgmt_items) >= 3:
                break

    if not mgmt_items:
        uncertainties.append("当前未绑定管理层讨论与分析原文引句，结论仅停留在已披露财务事实与财务联动推论层。")

    # Compose dynamic hero headline without fabricated placeholders
    engine_str = "、".join(driver_profile.primary_engines[:2]) if driver_profile.primary_engines else "主营业务"
    headline_metrics: list[str] = []
    if rev_growth is not None:
        headline_metrics.append(f"营收{_fmt_pct(rev_growth, signed=True)}")
    if profit_turnaround_label:
        headline_metrics.append(f"归母净利{profit_turnaround_label}")
    elif profit_growth is not None:
        headline_metrics.append(f"归母净利{_fmt_pct(profit_growth, signed=True)}")
    metric_clause = f"实现{'、'.join(headline_metrics)}" if headline_metrics else "呈现核心分部结构演变"
    headline = f"{span}，{company}以{engine_str}为核心主线，{metric_clause}；关键观察点集中在利润率延续性与现金回款节奏。"

    if facts and mgmt_items and inferences:
        depth_reached: Literal["facts_only", "facts_and_management", "facts_and_inference", "full_three_layers"] = "full_three_layers"
    elif facts and mgmt_items:
        depth_reached = "facts_and_management"
    elif facts and inferences:
        depth_reached = "facts_and_inference"
    else:
        depth_reached = "facts_only"
    if quarter_headline:
        headline = quarter_headline

    return TwoYearFinancialReview(
        company=company,
        stock_code=stock_code,
        window_start=window_start or (ordered[0].published_at if ordered and ordered[0].published_at else (periods[0] if periods else "")),
        window_end=window_end or (ordered[-1].published_at if ordered and ordered[-1].published_at else (periods[-1] if periods else "")),
        periods_covered=periods,
        quarterly_metrics=quarter_rows,
        period_metrics=tuple(periods_to_export),
        evidence_depth_reached=depth_reached,
        headline=headline,
        how_it_makes_money=driver_profile,
        what_changed=tuple(inflections),
        disclosed_facts=tuple(facts),
        management_explanations=tuple(mgmt_items),
        ai_inferences=tuple(inferences),
        uncertainties=tuple(dict.fromkeys(uncertainties)),
        generation_mode="deterministic_grounded",
        outline_prompt_version=outline.prompt_version,
    )


def period_snapshot_from_evidence_bundle(
    bundle: DocumentEvidenceBundle,
    *,
    revenue_cny: Decimal | None = None,
    parent_profit_cny: Decimal | None = None,
    parent_profit_ex_nonrecurring_cny: Decimal | None = None,
    operating_cash_flow_cny: Decimal | None = None,
    capex_cny: Decimal | None = None,
    gross_margin_pct: Decimal | None = None,
    extra_segments: Sequence[SegmentMetricPoint] = (),
) -> PeriodFinancialSnapshot:
    """Convert a Step-3 DocumentEvidenceBundle directly into a PeriodFinancialSnapshot."""
    seg_points: list[SegmentMetricPoint] = list(extra_segments)
    auto_metrics: dict[str, Decimal] = {}
    headline_key_map = {
        **{title: field.removesuffix("_cny") for field, title in _METRIC_TITLES.items()},
        "归属于上市公司股东的所有者权益": "parent_equity",
        "实收资本（或股本）": "total_shares",
    }

    for anchor in bundle.anchors:
        if anchor.anchor_kind == "table_cell" and anchor.label.startswith("看核心财务指标 · "):
            row_title = anchor.label.replace("看核心财务指标 · ", "", 1).strip()
            m_key = headline_key_map.get(row_title)
            if not m_key or m_key in auto_metrics:
                continue
            if not _current_column(anchor, bundle.original.report_period, stock=m_key in {"parent_equity", "total_shares"}):
                continue
            scaled = _anchor_amount(anchor)
            if scaled is not None:
                auto_metrics[m_key] = scaled
        elif anchor.anchor_kind == "table_cell" and "看分业务毛利" in anchor.label and anchor.table_coord is not None:
            raw_label = (
                anchor.label.replace("看分业务毛利 · ", "", 1)
                if anchor.label.startswith("看分业务毛利 · ")
                else (anchor.table_coord.row_label or anchor.label)
            )
            category = "分产品"
            seg_name = raw_label
            if " / " in raw_label:
                category, seg_name = raw_label.split(" / ", 1)
            elif seg_name.strip().endswith(("制造业", "行业", "业")):
                category = "分行业"
            margin_val = None
            rev_val = None
            cost_val = None
            m_margin = re.search(r"毛利率[^：:]*[：:]\s*([-+]?\d+(?:\.\d+)?)\s*%?", anchor.exact_text)
            if m_margin:
                margin_val = _dec(m_margin.group(1))
            m_rev = re.search(r"(?:主营业务|营业)收入[：:]\s*([-+]?[\d,]+(?:\.\d+)?)", anchor.exact_text)
            m_cost = re.search(r"(?:主营业务|营业)成本[：:]\s*([-+]?[\d,]+(?:\.\d+)?)", anchor.exact_text)
            if m_rev:
                rev_val = _scale_to_cny(_dec(m_rev.group(1)), anchor.basis)
            if m_cost:
                cost_val = _scale_to_cny(_dec(m_cost.group(1)), anchor.basis)
            if margin_val is None and rev_val and rev_val > 0 and cost_val is not None:
                margin_val = ((rev_val - cost_val) / rev_val * Decimal(100)).quantize(Decimal("0.01"))
            seg_points.append(SegmentMetricPoint(
                period=bundle.original.report_period or "未知期",
                segment_name=seg_name.strip(),
                category=category.strip(),
                revenue_cny=rev_val,
                cost_cny=cost_val,
                gross_margin_pct=margin_val,
                anchor_id=anchor.anchor_id,
                evidence_label=format_clickable_anchor(anchor),
                click_target=anchor.click_target,
            ))

    eff_rev = revenue_cny if revenue_cny is not None else auto_metrics.get("revenue")
    eff_cost = auto_metrics.get("cost_of_sales")
    eff_gm = gross_margin_pct
    if eff_gm is None and eff_rev is not None and eff_rev > 0 and eff_cost is not None:
        eff_gm = ((eff_rev - eff_cost) / eff_rev * Decimal(100)).quantize(Decimal("0.01"))

    mgmt_quotes = tuple(a for a in bundle.anchors if a.anchor_kind == "management_explanation")
    return PeriodFinancialSnapshot(
        period=bundle.original.report_period or "未知期",
        published_at=bundle.original.verifiable_published_at,
        document_id=bundle.original.document_id,
        source_sha256=bundle.original.source_sha256,
        revenue_cny=eff_rev,
        cost_of_sales_cny=eff_cost,
        parent_profit_cny=parent_profit_cny if parent_profit_cny is not None else auto_metrics.get("parent_profit"),
        parent_profit_ex_nonrecurring_cny=(
            parent_profit_ex_nonrecurring_cny
            if parent_profit_ex_nonrecurring_cny is not None
            else auto_metrics.get("parent_profit_ex_nonrecurring")
        ),
        operating_cash_flow_cny=(
            operating_cash_flow_cny
            if operating_cash_flow_cny is not None
            else auto_metrics.get("operating_cash_flow")
        ),
        capex_cny=capex_cny if capex_cny is not None else auto_metrics.get("capex"),
        shareholders_equity_cny=auto_metrics.get("parent_equity"),
        total_shares=auto_metrics.get("total_shares"),
        gross_margin_pct=eff_gm,
        segments=tuple(seg_points),
        management_quotes=mgmt_quotes,
        evidence_anchors=bundle.anchors,
    )


def _expected_period_end_prefix(period: str) -> str:
    m = _PERIOD_RE.fullmatch(period)
    if not m:
        return ""
    year, kind = m.group(1), m.group(2)
    month = {"Q1": "03", "H1": "06", "Q3": "09", "FY": "12"}[kind]
    return f"{year}-{month}"


def period_snapshots_from_financial_result(snapshot: dict[str, Any]) -> list[PeriodFinancialSnapshot]:
    """Extract PeriodFinancialSnapshot records from an existing RunArchive financial_result snapshot."""
    financial = snapshot.get("financial_result") or {}
    reports = [*(financial.get("reports") or []), *(financial.get("supporting_reports") or [])]
    out: list[PeriodFinancialSnapshot] = []
    seen_periods: set[str] = set()
    for raw in reports:
        if not isinstance(raw, dict):
            continue
        filing_id = str(raw.get("filing_id") or "")
        m = re.search(r"(20\d{2}(?:FY|H1|Q1|Q3))", filing_id)
        if not m:
            continue
        period = m.group(1)
        if period in seen_periods:
            continue
        seen_periods.add(period)

        end_prefix = _expected_period_end_prefix(period)
        metrics: dict[str, Decimal] = {}
        dims = raw.get("dimensions") or (raw.get("analysis") or {}).get("dimensions") or {}
        raw_values = dims.get("values") or []
        # A single quarter and YTD can have the same end date. Raw observations
        # are unresolved candidates until the financial dimensions bind them.
        for val in sorted(
            (v for v in raw_values if isinstance(v, dict)),
            key=lambda v: (bool(v.get("end")), bool(v.get("start"))), reverse=True,
        ):
            if val.get("scope") not in (None, "", "consolidated") or val.get("currency") not in (None, "", "CNY"):
                continue
            metric = str(val.get("metric") or "")
            if val.get("end") and not str(val["end"]).startswith(end_prefix):
                continue
            if metric not in {"total_equity", "parent_equity", "total_shares"}:
                if val.get("start") and not str(val["start"]).startswith(period[:4] + "-01-01"):
                    continue
                if not period.endswith("Q1") and val.get("period_basis") in {"single_quarter", "quarterly"}:
                    continue
            amt = _dec(val.get("amount_cny"))
            if metric and amt is not None:
                metrics.setdefault(metric, amt)

        rev = metrics.get("revenue", metrics.get("total_revenue"))
        cost = metrics.get("cost_of_sales")
        gm = None
        if rev and rev > 0 and cost is not None:
            gm = ((rev - cost) / rev * Decimal(100)).quantize(Decimal("0.01"))

        segments: list[SegmentMetricPoint] = []
        bs = raw.get("business_segments") or {}
        for row in bs.get("rows") or []:
            if not isinstance(row, dict):
                continue
            name = str(row.get("name") or row.get("segment") or row.get("label") or "").strip()
            if not name:
                continue
            seg_rev = _dec(row.get("revenue_cny") or row.get("revenue"))
            seg_cost = _dec(row.get("cost_cny") or row.get("cost"))
            seg_gm = _dec(row.get("gross_margin_pct") or row.get("gross_margin"))
            if seg_gm is None and seg_rev and seg_rev > 0 and seg_cost is not None:
                seg_gm = ((seg_rev - seg_cost) / seg_rev * Decimal(100)).quantize(Decimal("0.01"))
            segments.append(SegmentMetricPoint(
                period=period,
                segment_name=name,
                category=str(row.get("category") or "分产品"),
                revenue_cny=seg_rev,
                cost_cny=seg_cost,
                gross_margin_pct=seg_gm,
            ))

        out.append(PeriodFinancialSnapshot(
            period=period,
            published_at=str(raw.get("published_at") or ""),
            document_id=str(raw.get("document_id") or ""),
            source_sha256=str(raw.get("source_sha256") or ""),
            revenue_cny=rev,
            cost_of_sales_cny=cost,
            parent_profit_cny=metrics.get("parent_profit"),
            parent_profit_ex_nonrecurring_cny=metrics.get("parent_profit_ex_nonrecurring"),
            operating_cash_flow_cny=metrics.get("operating_cash_flow"),
            capex_cny=metrics.get("cash_capex"),
            shareholders_equity_cny=metrics.get("parent_equity", metrics.get("total_equity")),
            total_shares=metrics.get("total_shares"),
            gross_margin_pct=gm,
            segments=tuple(segments),
        ))
    return sorted(out, key=lambda s: _period_sort_key(s.period))


class TwoYearFinancialReviewGenerator:
    """Orchestrate grounded two-year financial review generation with caching & incremental updates."""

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
        snapshots: Sequence[PeriodFinancialSnapshot],
        *,
        stock_code: str = "",
        window_start: str = "",
        window_end: str = "",
        use_ai: bool = True,
        output_dir: Path | None = None,
        reasoning_effort: ReasoningEffort | None = None,
        high_intensity: bool = False,
        cancelled: Callable[[], bool] | None = None,
    ) -> TwoYearFinancialReview:
        """Generate a 3-layer, evidence-bound two-year financial review."""
        base = _build_deterministic_review(
            company, stock_code, snapshots, window_start=window_start, window_end=window_end
        )
        if not use_ai or self.provider is None or self.router is None or not base.what_changed:
            return base

        # Build verified evidence catalog so AI can ONLY cite real click_targets
        valid_targets: dict[str, str] = {}
        for snap in base.period_metrics:
            for anchor in snap.evidence_anchors:
                valid_targets[anchor.click_target] = format_clickable_anchor(anchor)
            for seg in snap.segments:
                if seg.click_target:
                    valid_targets[seg.click_target] = seg.evidence_label or seg.segment_name

        accepted_quotes = {t for item in base.management_explanations for t in item.evidence_targets}
        for snap in snapshots:
            for q in _company_quotes(snap):
                if q.click_target in accepted_quotes:
                    valid_targets[q.click_target] = format_clickable_anchor(q)
        has_mgmt_quotes = bool(accepted_quotes)
        priority_keys = list(dict.fromkeys([
            *(t for item in base.what_changed for t in item.evidence_targets),
            *(t for f in base.disclosed_facts for t in f.evidence_targets),
            *accepted_quotes,
            *valid_targets.keys(),
        ]))[:24]
        prompt_targets = {k: valid_targets[k] for k in priority_keys if k in valid_targets}
        substrate_payload = {
            "company": company,
            "stock_code": stock_code,
            "periods": list(base.periods_covered),
            "quarterly_metrics": [r.model_dump(mode="json") for r in base.quarterly_metrics],
            "writing_rules": (
                "所有金额和比率以输入为准。累计毛利率不可代替单季毛利率，空值表示缺数。"
                "只在 ai_inferences 提出可证伪的定性假说。以问题形式给出核查方法和反例，"
                "引证该指标的真实链接。不得自造数字、核验状态或推断管理层归因。"
            ),
            "how_it_makes_money": base.how_it_makes_money.model_dump(mode="json"),
            "deterministic_inflections": [item.model_dump(mode="json") for item in base.what_changed],
            "disclosed_facts": [f.model_dump(mode="json") for f in base.disclosed_facts],
            "verified_management_quotes": [
                {
                    "period": snap.period,
                    "page": q.physical_page,
                    "text": q.exact_text,
                    "target": q.click_target,
                }
                for snap in snapshots
                for q in _company_quotes(snap) if q.click_target in accepted_quotes
            ][:10],
            "valid_evidence_targets": prompt_targets,
            "uncertainties": list(base.uncertainties),
            "evidence_ceiling_rule": (
                "cited_targets 只能引用 valid_evidence_targets 中的链接，事实与管理层解释归档时保留原文。"
                if has_mgmt_quotes
                else "当前无已核验管理层原句，management_explanations 必须为空列表，严禁编造管理层解释。"
            ),
        }

        target_dir = output_dir or (self.cache.db_path.parent / "financial-review-calls")
        target_dir.mkdir(parents=True, exist_ok=True)
        routed = self.router.execute(
            "financial_two_year_review",
            substrate_payload,
            _strict_schema(_AiTwoYearNarrative.model_json_schema()),
            provider=self.provider,
            output_dir=target_dir / f"call-{len(base.periods_covered)}",
            reasoning_effort=reasoning_effort,
            high_intensity=high_intensity,
            cancelled=cancelled,
        )
        ai_out = _AiTwoYearNarrative.model_validate(routed.result)

        # Keep all calculations, source rows, issuer quotes and evidence ceilings
        # immutable. Only grounded, qualitative research questions may be appended.
        def qualitative(text: str) -> bool:
            return not re.search(r"\d|已核验|核实|连续|逐季|单季毛利率", re.sub(r"20\d{2}(?:年|FY|H1|Q[1-4])", "", text))

        questions: list[LayeredStatement] = []
        for item in ai_out.ai_inferences:
            targets = tuple(dict.fromkeys(t for t in item.cited_targets if t in valid_targets))
            if not targets or not qualitative(item.topic + item.statement) or not item.statement.endswith(("？", "?")):
                continue
            if not any(set(targets).issubset(inf.evidence_targets) for inf in base.what_changed):
                continue
            questions.append(LayeredStatement(
                layer="ai_inference", topic=item.topic, statement=item.statement,
                evidence_labels=tuple(valid_targets[t] for t in targets), evidence_targets=targets,
            ))
        headline = base.headline
        if not base.quarterly_metrics and qualitative(ai_out.headline) and valid_targets:
            headline = f"{ai_out.headline} {base.headline}"
        return base.model_copy(update={
            "headline": headline,
            "ai_inferences": (*base.ai_inferences, *questions[:2]),
            "generation_mode": "ai_synthesized",
            "model_calls": routed.model_calls,
            "cached": routed.cached,
            "reasoning_effort": routed.reasoning_effort,
        })

    def update_with_new_quarter(
        self,
        run_id: str,
        company: str,
        previous_snapshots: Sequence[PeriodFinancialSnapshot],
        current_snapshots: Sequence[PeriodFinancialSnapshot],
        previous_review: TwoYearFinancialReview,
        *,
        stock_code: str = "",
        use_ai: bool = True,
        output_dir: Path | None = None,
        cancelled: Callable[[], bool] | None = None,
    ) -> TwoYearFinancialReview:
        """Incrementally update a prior two-year review using Step 4's IncrementalUpdateEngine."""
        prev_docs = [
            SourceDocDescriptor(
                doc_id=s.document_id or s.period,
                source_sha256=s.source_sha256 or s.period,
                kind="disclosure",
                report_period=s.period,
                published_at=s.published_at,
                topics=tuple(seg.segment_name for seg in s.segments[:4]) or ("整体业绩",),
            )
            for s in previous_snapshots
        ]
        curr_docs = [
            SourceDocDescriptor(
                doc_id=s.document_id or s.period,
                source_sha256=s.source_sha256 or s.period,
                kind="disclosure",
                report_period=s.period,
                published_at=s.published_at,
                topics=tuple(seg.segment_name for seg in s.segments[:4]) or ("整体业绩",),
            )
            for s in current_snapshots
        ]
        prior_judgments = [
            PriorJudgmentRecord(
                judgment_id=f"dim:{inf.dimension}",
                topic=inf.dimension,
                target_periods=(inf.period_span.split("→")[-1].strip(),),
                evidence_doc_ids=tuple(d.doc_id for d in prev_docs),
                payload=inf.model_dump(mode="json"),
            )
            for inf in previous_review.what_changed
        ]
        plan = plan_incremental_update(prev_docs, curr_docs, prior_judgments)
        if not plan.rebuild_final_prose:
            if not previous_review.period_metrics and current_snapshots:
                previous_review = self.generate(company, current_snapshots, stock_code=stock_code, use_ai=False)
            return previous_review.model_copy(update={
                "cached": True,
                "model_calls": 0,
                "incremental_report": {
                    "run_id": run_id,
                    "reused_doc_ids": list(plan.reused_doc_ids),
                    "new_or_changed_doc_ids": [],
                    "model_calls_made": 0,
                },
            })

        if self.cache is None:
            refreshed = self.generate(
                company, current_snapshots, stock_code=stock_code, use_ai=False
            )
            return refreshed.model_copy(update={"incremental_report": plan.model_dump(mode="json")})

        engine = IncrementalUpdateEngine(self.cache)
        snap_by_id = {(s.document_id or s.period): s for s in current_snapshots}

        def extract_fn(doc_id: str):
            s = snap_by_id[doc_id]
            return s.model_dump(mode="json"), True

        def judge_fn(jid: str, _exts: dict):
            return {"refreshed": jid}, True

        def prose_fn(_exts: dict, _juds: dict):
            rev = self.generate(
                company,
                current_snapshots,
                stock_code=stock_code,
                use_ai=use_ai,
                output_dir=output_dir,
                cancelled=cancelled,
            )
            return rev.model_dump(mode="json"), rev.cached

        out, report = engine.execute(
            run_id,
            plan,
            prior_extractions={d.doc_id: {"reused": True} for d in prev_docs},
            prior_judgments={j.judgment_id: j.payload for j in prior_judgments},
            prior_prose=previous_review.model_dump(mode="json"),
            extract_fn=extract_fn,
            judge_fn=judge_fn,
            prose_fn=prose_fn,
            cancelled=cancelled,
        )
        final_review = TwoYearFinancialReview.model_validate(out["final_prose"])
        return final_review.model_copy(update={"incremental_report": report.model_dump(mode="json")})
