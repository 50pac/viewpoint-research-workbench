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


def _metric_anchors_for(
    snapshots: Sequence[PeriodFinancialSnapshot],
    metric_names: Sequence[str],
    *,
    limit: int = 2,
) -> tuple[list[str], list[str]]:
    """Collect clickable labels & targets for headline metric anchors across snapshots."""
    labels: list[str] = []
    targets: list[str] = []
    seen: set[str] = set()
    for snap in snapshots:
        for anchor in snap.evidence_anchors:
            if not anchor.label.startswith("看核心财务指标 · "):
                continue
            row_name = anchor.label.replace("看核心财务指标 · ", "", 1)
            if row_name in metric_names and anchor.click_target not in seen:
                seen.add(anchor.click_target)
                labels.append(format_clickable_anchor(anchor))
                targets.append(anchor.click_target)
                if len(targets) >= limit:
                    return labels, targets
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
    for kind in ("FY", "H1", "Q3", "Q1"):
        items = sorted(by_kind.get(kind, ()), key=lambda s: _period_sort_key(s.period))
        if len(items) < 2:
            continue
        # Prefer earliest vs latest pair that actually shares populated metrics
        for i in range(len(items) - 1):
            for j in range(len(items) - 1, i, -1):
                if _has_comparable_metrics(items[i], items[j]):
                    return items[i], items[j]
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
    if total_rev is None or total_rev <= 0:
        rev_sum = sum((s.revenue_cny for s in preferred if s.revenue_cny is not None and s.revenue_cny > 0), Decimal(0))
        total_rev = rev_sum if rev_sum > 0 else None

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

    summary = f"依据 {chosen_snap.period} 分业务披露，{company}的核心赚钱主线为：" + "；".join(parts) + "。"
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
    all_quotes = [q for s in reversed(ordered) for q in s.management_quotes]
    all_anchors = [a for s in ordered for a in s.evidence_anchors]

    driver_profile, driver_uncertainties = _identify_revenue_drivers(company, stock_code, ordered)
    pair = _select_like_for_like_pair(ordered)
    uncertainties: list[str] = [*driver_uncertainties]
    inflections: list[OperatingInflection] = []
    facts: list[LayeredStatement] = []
    mgmt_items: list[LayeredStatement] = []
    inferences: list[LayeredStatement] = []

    if pair is None:
        populated = [
            s for s in ordered
            if s.revenue_cny is not None or s.parent_profit_cny is not None or s.operating_cash_flow_cny is not None or s.segments
        ]
        latest = populated[-1] if populated else (ordered[-1] if ordered else None)
        no_mgmt_note = "当前已抽取材料未包含对应管理层归因原句，暂不补写管理层解释。"
        for snap in populated:
            parts: list[str] = []
            if snap.revenue_cny is not None:
                parts.append(f"营业收入 {_fmt_cny(snap.revenue_cny)}")
            if snap.parent_profit_cny is not None:
                parts.append(f"归母净利润 {_fmt_cny(snap.parent_profit_cny)}")
            if snap.gross_margin_pct is not None:
                parts.append(f"毛利率 {snap.gross_margin_pct:.2f}%")
            if snap.operating_cash_flow_cny is not None:
                parts.append(f"经营现金流 {_fmt_cny(snap.operating_cash_flow_cny)}")
            if snap.capex_cny is not None:
                parts.append(f"资本开支 {_fmt_cny(snap.capex_cny)}")
            if parts:
                facts.append(LayeredStatement(
                    layer="disclosed_fact",
                    topic=f"{snap.period} 财报核心指标",
                    statement=f"{snap.period}：" + "，".join(parts) + "。",
                    evidence_labels=tuple(format_clickable_anchor(a) for a in snap.evidence_anchors[:2]),
                    evidence_targets=tuple(a.click_target for a in snap.evidence_anchors[:2]),
                ))

        if len(populated) >= 2:
            by_period = {s.period: s for s in populated}
            # 1) 同年度单季拆解（Q1 / Q2=H1-Q1 / Q3=Q3累计-H1）
            years = sorted({int(m.group(1)) for s in populated if (m := re.match(r"^(20\d{2})(Q1|H1|Q3|FY)$", s.period))})
            for yr in reversed(years):
                q1 = by_period.get(f"{yr}Q1")
                h1 = by_period.get(f"{yr}H1")
                q3 = by_period.get(f"{yr}Q3")
                q_parts: list[str] = []
                q_anchors: list = []
                if q1 and q1.revenue_cny is not None and q1.parent_profit_cny is not None:
                    q_parts.append(f"{yr}Q1单季收入 {_fmt_cny(q1.revenue_cny)}、归母净利 {_fmt_cny(q1.parent_profit_cny)}")
                    q_anchors.extend(q1.evidence_anchors[:1])
                if q1 and h1 and q1.revenue_cny is not None and h1.revenue_cny is not None and q1.parent_profit_cny is not None and h1.parent_profit_cny is not None:
                    q2_rev = h1.revenue_cny - q1.revenue_cny
                    q2_prof = h1.parent_profit_cny - q1.parent_profit_cny
                    q_parts.append(f"{yr}Q2单季收入 {_fmt_cny(q2_rev)}、归母净利 {_fmt_cny(q2_prof)}")
                    q_anchors.extend(h1.evidence_anchors[:1])
                if h1 and q3 and h1.revenue_cny is not None and q3.revenue_cny is not None and h1.parent_profit_cny is not None and q3.parent_profit_cny is not None:
                    q3_rev = q3.revenue_cny - h1.revenue_cny
                    q3_prof = q3.parent_profit_cny - h1.parent_profit_cny
                    q_parts.append(f"{yr}Q3单季收入 {_fmt_cny(q3_rev)}、归母净利 {_fmt_cny(q3_prof)}")
                    q_anchors.extend(q3.evidence_anchors[:1])
                if len(q_parts) >= 2:
                    gm_notes = [f"{s.period}毛利率{s.gross_margin_pct:.2f}%" for s in (q1, h1, q3) if s and s.gross_margin_pct is not None]
                    gm_tail = f"；期间综合毛利率走势：{' → '.join(gm_notes)}" if len(gm_notes) >= 2 else ""
                    fact_txt = f"按同年度累计报拆解单季经营节奏：{'；'.join(q_parts)}{gm_tail}。"
                    inflections.append(OperatingInflection(
                        dimension="profitability",
                        title=f"{yr}年单季营收与盈利节奏拆解",
                        period_span=f"{yr}Q1 → {yr}Q3" if q3 else f"{yr}Q1 → {yr}Q2",
                        direction="diverging",
                        disclosed_fact=fact_txt,
                        management_explanation=no_mgmt_note,
                        ai_inference=(
                            "同年度单季拆解可直观呈现季度内盈利与毛利率的逐季波动（如前期高弹性后是否出现环比回落或成本压力），"
                            "但单季拆解不替代跨年同期同比验证。"
                        ),
                        evidence_labels=tuple(format_clickable_anchor(a) for a in q_anchors[:3]),
                        evidence_targets=tuple(a.click_target for a in q_anchors[:3]),
                    ))
                    break

            # 2) 次年累计期 vs 上一年全年进度对照（明确不作直接同比）
            fy_snaps = [s for s in populated if s.period.endswith("FY")]
            interim_snaps = [s for s in populated if not s.period.endswith("FY")]
            if fy_snaps and interim_snaps:
                prev_fy = fy_snaps[-1]
                cur_int = interim_snaps[-1]
                comp_parts: list[str] = []
                if prev_fy.revenue_cny and cur_int.revenue_cny is not None and prev_fy.revenue_cny > 0:
                    pct = (cur_int.revenue_cny / prev_fy.revenue_cny * Decimal(100)).quantize(Decimal("0.1"))
                    comp_parts.append(f"营业收入 {_fmt_cny(cur_int.revenue_cny)}（已达 {prev_fy.period} 全年 {_fmt_cny(prev_fy.revenue_cny)} 的 {pct}%）")
                if prev_fy.parent_profit_cny and cur_int.parent_profit_cny is not None and prev_fy.parent_profit_cny > 0:
                    pct = (cur_int.parent_profit_cny / prev_fy.parent_profit_cny * Decimal(100)).quantize(Decimal("0.1"))
                    comp_parts.append(f"归母净利润 {_fmt_cny(cur_int.parent_profit_cny)}（已达 {prev_fy.period} 全年 {_fmt_cny(prev_fy.parent_profit_cny)} 的 {pct}%）")
                if prev_fy.operating_cash_flow_cny is not None and cur_int.operating_cash_flow_cny is not None:
                    comp_parts.append(f"经营现金流 {_fmt_cny(cur_int.operating_cash_flow_cny)}（{prev_fy.period} 全年为 {_fmt_cny(prev_fy.operating_cash_flow_cny)}）")
                if comp_parts:
                    c_anchors = [*prev_fy.evidence_anchors[:1], *cur_int.evidence_anchors[:2]]
                    inflections.append(OperatingInflection(
                        dimension="business_mix",
                        title=f"{cur_int.period} 累计进度 vs {prev_fy.period} 全年基准",
                        period_span=f"{prev_fy.period} vs {cur_int.period}",
                        direction="improving",
                        disclosed_fact=f"{cur_int.period} 累计表现：{'；'.join(comp_parts)}（注：累计期与全年仅作完成进度对照，不作直接同比增速）。",
                        management_explanation=no_mgmt_note,
                        ai_inference=(
                            "若前三个季度累计收入或利润已显著超过上年全年，说明本年度经营景气度或盈利中枢已较上年发生实质性抬升；"
                            "后续需结合四季度单季表现确认全年兑现成色。"
                        ),
                        evidence_labels=tuple(format_clickable_anchor(a) for a in c_anchors),
                        evidence_targets=tuple(a.click_target for a in c_anchors),
                    ))

            # 3) 现金流与资本开支最新态势
            cf_snaps = [s for s in populated if s.operating_cash_flow_cny is not None]
            if cf_snaps:
                cf_latest = cf_snaps[-1]
                cf_prev = cf_snaps[0] if len(cf_snaps) >= 2 else None
                cf_txt = f"{cf_latest.period} 经营活动现金流净额 {_fmt_cny(cf_latest.operating_cash_flow_cny)}"
                if cf_latest.capex_cny is not None:
                    cf_txt += f"，资本开支 {_fmt_cny(cf_latest.capex_cny)}"
                if cf_prev is not None and cf_prev.period != cf_latest.period:
                    cf_txt += f"；对比 {cf_prev.period} 经营现金流 {_fmt_cny(cf_prev.operating_cash_flow_cny)}"
                    if cf_prev.capex_cny is not None:
                        cf_txt += f"、资本开支 {_fmt_cny(cf_prev.capex_cny)}"
                cf_txt += "。"
                inflections.append(OperatingInflection(
                    dimension="cash_flow",
                    title="现金流造血与资本开支节奏",
                    period_span=f"{cf_prev.period} → {cf_latest.period}" if cf_prev and cf_prev.period != cf_latest.period else cf_latest.period,
                    direction="improving" if (cf_latest.operating_cash_flow_cny or 0) > 0 else "pressured",
                    disclosed_fact=cf_txt,
                    management_explanation=no_mgmt_note,
                    ai_inference="经营现金流与资本开支的剪刀差决定公司自由现金流安全边际与扩产持续性。",
                    evidence_labels=tuple(format_clickable_anchor(a) for a in cf_latest.evidence_anchors[:2]),
                    evidence_targets=tuple(a.click_target for a in cf_latest.evidence_anchors[:2]),
                ))

            period_list_txt = "、".join(s.period for s in populated)
            headline = (
                f"{company}已覆盖 {period_list_txt} 共 {len(populated)} 期已核验财报，"
                f"已完成同年度单季拆解与全年进度对照；"
                f"（因未包含跨年同类型报告期，暂不作直接跨年同比增速）。"
            )
            uncertainties.append("当前财报清单未包含两个跨年同类型报告期（如连续两年年报），已通过单季拆解与全年进度对照呈现经营变化，暂不作跨年直接同比。")
        else:
            headline = (
                f"{company}当前仅具备 {latest.period} 单期可核验财报数据，已列出本期披露事实，尚不足以构成两年跨期经营转折判断。"
                if latest else f"{company}当前暂无已核验财报数据。"
            )
            uncertainties.append("缺少至少两个同类型报告期（如连续两年年报或连续两年半年报），暂不做跨期趋势推论。")

        for q in all_quotes[:3]:
            mgmt_items.append(LayeredStatement(
                layer="management_explanation",
                topic="管理层披露说明",
                statement=q.exact_text,
                evidence_labels=(format_clickable_anchor(q),),
                evidence_targets=(q.click_target,),
            ))
        for inf in inflections:
            inferences.append(LayeredStatement(
                layer="ai_inference",
                topic=inf.title,
                statement=inf.ai_inference,
                evidence_labels=inf.evidence_labels,
                evidence_targets=inf.evidence_targets,
            ))
        depth: Literal["facts_only", "facts_and_management", "full_three_layers"] = (
            "full_three_layers" if (inferences and mgmt_items)
            else "facts_and_management" if mgmt_items
            else "facts_only"
        )
        return TwoYearFinancialReview(
            company=company,
            stock_code=stock_code,
            window_start=window_start,
            window_end=window_end,
            periods_covered=periods,
            evidence_depth_reached=depth,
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
        infer_text = (
            f"收入变化主要由核心业务（{'、'.join(driver_profile.primary_engines[:2]) or '合并主业'}）驱动；"
            + ("高景气业务占比抬升正在重塑收入结构。" if rev_growth >= 10 else "整体规模趋稳，后续重点观察结构升级能否接力。")
        )
        ev_labels = [*rev_metric_labels, *driver_profile.evidence_labels[:2]]
        ev_targets = [*rev_metric_targets, *driver_profile.evidence_targets[:2]]
        if q_rev:
            ev_labels.append(format_clickable_anchor(q_rev))
            ev_targets.append(q_rev.click_target)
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
                "利润增速明显快于收入增速，体现高毛利产品占比提升或费用率摊薄带来的经营杠杆释放。"
                if profit_growth > rev_growth
                else "利润增速落后于收入增速（增收不增利或利润率承压），需重点核查竞争降价、原材料成本或阶段性费用投入。"
            )
            if profit_growth < rev_growth:
                uncertainties.append("利润增速慢于收入增速，毛利率与费用率修复节奏尚待后续季报验证。")
        else:
            p_dir = "improving" if (profit_growth or 0) > 3 else "pressured" if (profit_growth or 0) < -3 else "stable"
            p_infer = "盈利与收入基本同步变动，利润率中枢保持相对稳定。"
        if ex_growth is not None and profit_growth is not None:
            if ex_growth - profit_growth >= Decimal("5.0"):
                p_infer += f" 扣非归母净利润增速（{_fmt_pct(ex_growth, signed=True)}）显著快于表观归母净利润（{_fmt_pct(profit_growth, signed=True)}），非经常性损益依赖度下降，核心主业盈利质量实质改善。"
            elif profit_growth - ex_growth >= Decimal("8.0"):
                p_infer += f" 扣非归母净利润增速（{_fmt_pct(ex_growth, signed=True)}）明显落后于表观归母净利润（{_fmt_pct(profit_growth, signed=True)}），需关注非经常性收益（政府补助或投资收益）对表观利润的阶段性拉动。"
                uncertainties.append("扣非净利润增速明显低于表观归母净利润，非经常性损益的可持续性需结合附注复核。")
        prof_m_labels, prof_m_targets = _metric_anchors_for(
            (new, old), ("归属于上市公司股东的净利润", "扣非归母净利润", "营业成本"), limit=6
        )
        p_fact_labels = tuple(dict.fromkeys([*prof_m_labels, *driver_profile.evidence_labels[:1]]))
        p_fact_targets = tuple(dict.fromkeys([*prof_m_targets, *driver_profile.evidence_targets[:1]]))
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
        c_infer = "经营现金流已纳入核验，可结合应收账款与存货周转持续跟踪回款节奏。"
        if new.parent_profit_cny and new.parent_profit_cny > 0:
            ocf_ratio = ocf_new / new.parent_profit_cny
            ratio_note = f"，经营现金流/归母净利润为 {ocf_ratio.quantize(Decimal('0.01'))} 倍"
            if ocf_ratio >= Decimal("1.0"):
                c_dir = "improving"
                c_infer = "净现比达到或超过 1.0 倍，账面利润具备扎实的现金回款支撑。"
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
        cf_m_labels, cf_m_targets = _metric_anchors_for((new, old), ("经营活动产生的现金流量净额",), limit=2)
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
        cap_infer = "资本开支与经营现金流协同情况决定未来折旧压力与产能释放节奏。"
        if new.operating_cash_flow_cny is not None:
            fcf = new.operating_cash_flow_cny - cap_new
            fcf_note = f"，扣除资本开支后经营现金流余量约 {_fmt_cny(fcf)}"
            if fcf > 0:
                cap_dir = "improving"
                cap_infer = "经营现金流可覆盖当期资本开支，具备内生造血与扩产／分红平衡空间。"
            else:
                cap_dir = "pressured"
                cap_infer = "资本投入高于当期经营现金流，公司处于重投入扩产期，需跟踪新产能爬坡与折旧摊销影响。"
                uncertainties.append("资本开支高于经营现金流，新产能投产进度与投资回报期仍待后续验证。")
        fact_cap = (
            f"{new.period} 购建长期资产资本开支为 {_fmt_cny(cap_new)}"
            + (f"（对比 {old.period} 的 {_fmt_cny(cap_old)}）" if cap_old is not None else "")
            + f"{fcf_note}。"
        )
        q_cap = _match_quote_for_keywords(all_quotes, ("产能", "工厂", "扩产", "资本开支", "固定资产", "研发", "在建工程"))
        cap_m_labels, cap_m_targets = _metric_anchors_for((new, old), ("购建长期资产资本开支",), limit=2)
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
    del all_anchors

    return TwoYearFinancialReview(
        company=company,
        stock_code=stock_code,
        window_start=window_start or (ordered[0].published_at if ordered and ordered[0].published_at else (periods[0] if periods else "")),
        window_end=window_end or (ordered[-1].published_at if ordered and ordered[-1].published_at else (periods[-1] if periods else "")),
        periods_covered=periods,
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
        "营业收入": "revenue",
        "营业成本": "cost_of_sales",
        "归属于上市公司股东的净利润": "parent_profit",
        "扣非归母净利润": "parent_profit_ex_nonrecurring",
        "经营活动产生的现金流量净额": "operating_cash_flow",
        "购建长期资产资本开支": "capex",
        "归属于上市公司股东的所有者权益": "parent_equity",
        "实收资本（或股本）": "total_shares",
    }

    for anchor in bundle.anchors:
        if anchor.anchor_kind == "table_cell" and anchor.label.startswith("看核心财务指标 · "):
            row_title = anchor.label.replace("看核心财务指标 · ", "", 1).strip()
            m_key = headline_key_map.get(row_title)
            if m_key and m_key not in auto_metrics:
                m_val = re.search(r"[：:]\s*([-+]?[\d,]+(?:\.\d+)?)", anchor.exact_text)
                if m_val:
                    scaled = _scale_to_cny(_dec(m_val.group(1)), anchor.basis)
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
        # Match target reporting period's end date first (avoid picking prior-year column!)
        for prefer_exact_end in (True, False):
            for val in raw_values:
                if not isinstance(val, dict):
                    continue
                metric = str(val.get("metric") or "")
                if val.get("scope") not in (None, "", "consolidated"):
                    continue
                val_end = str(val.get("end") or "")
                if prefer_exact_end and end_prefix and not val_end.startswith(end_prefix):
                    continue
                if not prefer_exact_end and end_prefix and val_end and not val_end.startswith(end_prefix[:4]):
                    continue
                amt = _dec(val.get("amount_cny"))
                if metric and amt is not None and metric not in metrics:
                    metrics[metric] = amt
        for obs in raw.get("observations") or []:
            if not isinstance(obs, dict):
                continue
            metric = str(obs.get("metric_candidate") or obs.get("metric") or "")
            amt = _dec(obs.get("amount_cny"))
            if metric and amt is not None and metric not in metrics:
                metrics[metric] = amt

        rev = metrics.get("revenue") or metrics.get("total_revenue")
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
            parent_profit_cny=metrics.get("parent_profit"),
            parent_profit_ex_nonrecurring_cny=metrics.get("parent_profit_ex_nonrecurring"),
            operating_cash_flow_cny=metrics.get("operating_cash_flow"),
            capex_cny=metrics.get("cash_capex"),
            shareholders_equity_cny=metrics.get("parent_equity") or metrics.get("total_equity"),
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
        for snap in snapshots:
            for anchor in (*snap.evidence_anchors, *snap.management_quotes):
                valid_targets[anchor.click_target] = format_clickable_anchor(anchor)
            for seg in snap.segments:
                if seg.click_target:
                    valid_targets[seg.click_target] = seg.evidence_label or seg.segment_name

        has_mgmt_quotes = any(snap.management_quotes for snap in snapshots)
        substrate_payload = {
            "company": company,
            "stock_code": stock_code,
            "periods": list(base.periods_covered),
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
                for q in snap.management_quotes
            ][:10],
            "valid_evidence_targets": valid_targets,
            "uncertainties": list(base.uncertainties),
            "evidence_ceiling_rule": (
                "允许输出全部三层（披露事实/管理层解释/AI推论），cited_targets 只能引用 valid_evidence_targets 中的链接。"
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

        def _filter_targets(raw_targets: Sequence[str]) -> tuple[tuple[str, ...], tuple[str, ...]]:
            clean_t = tuple(dict.fromkeys(t for t in raw_targets if t in valid_targets))
            clean_l = tuple(valid_targets[t] for t in clean_t)
            return clean_l, clean_t

        inflections_out = []
        for item in ai_out.inflections:
            labels, targets = _filter_targets(item.cited_targets)
            inflections_out.append(OperatingInflection(
                dimension=item.dimension,
                title=item.title,
                period_span=item.period_span,
                direction=item.direction,
                disclosed_fact=item.disclosed_fact,
                management_explanation=(item.management_explanation if has_mgmt_quotes else "当前材料未包含管理层归因原句，暂不推断原因。"),
                ai_inference=item.ai_inference,
                evidence_labels=labels,
                evidence_targets=targets,
            ))

        def _convert_bullets(
            items: Sequence[_AiLayeredBullet],
            layer: Literal["disclosed_fact", "management_explanation", "ai_inference"],
        ) -> tuple[LayeredStatement, ...]:
            converted: list[LayeredStatement] = []
            for item in items:
                labels, targets = _filter_targets(item.cited_targets)
                converted.append(LayeredStatement(
                    layer=layer,
                    topic=item.topic,
                    statement=item.statement,
                    evidence_labels=labels,
                    evidence_targets=targets,
                ))
            return tuple(converted)

        mgmt_final = _convert_bullets(ai_out.management_explanations, "management_explanation") if has_mgmt_quotes else ()
        inf_final = _convert_bullets(ai_out.ai_inferences, "ai_inference") or base.ai_inferences
        return base.model_copy(update={
            "headline": ai_out.headline,
            "how_it_makes_money": base.how_it_makes_money.model_copy(update={"summary": ai_out.revenue_driver_summary}),
            "what_changed": tuple(inflections_out) or base.what_changed,
            "disclosed_facts": _convert_bullets(ai_out.disclosed_facts, "disclosed_fact") or base.disclosed_facts,
            "management_explanations": mgmt_final,
            "ai_inferences": inf_final,
            "uncertainties": tuple(dict.fromkeys([*ai_out.uncertainties, *base.uncertainties])),
            "evidence_depth_reached": "full_three_layers" if (mgmt_final and inf_final) else "facts_and_inference" if inf_final else "facts_only",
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
