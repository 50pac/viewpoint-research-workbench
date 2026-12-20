"""Step 6: Comprehensive institutional judgment lookback & multi-dimension verification.

Merges Anthropic's ``thesis-tracker``, ``earnings-preview``, ``catalyst-calendar``,
and ``model-update`` frameworks (via Step 4 ``broker_thesis_tracker`` outline) onto
verifiable broker quotes and subsequent official disclosures.

Core invariants:
- Strict temporal compliance: a broker claim published at T_b is ONLY verified
  against official disclosures published strictly after T_b (and <= cutoff).
- Multi-dimension fulfillment verdicts (never binary right/wrong):
  ``fully_fulfilled`` (已兑现), ``direction_met_magnitude_missed`` (方向兑现·幅度未兑现),
  ``direction_missed`` (未兑现), ``pending_observation`` (仍待观察), ``not_comparable`` (口径不可比).
- Side-by-side evidence pairing: left column = verbatim broker quote + click_target,
  right column = subsequent disclosure actual + click_target.
- Peer broker divergence is NEVER treated as an actual company operating change.
- Omission in a later report is explicitly marked "未再提及不等于撤回".
- New filings/announcements automatically flag affected prior judgments for revision
  while reusing unaffected judgments via Step 4's IncrementalUpdateEngine.
"""
from __future__ import annotations

import hashlib
import json
import re
from calendar import monthrange
from collections import Counter, defaultdict
from collections.abc import Callable, Sequence
from datetime import date
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from pathlib import Path
from typing import Any, Literal

from pydantic import Field

from .clickable_evidence import (
    DocumentEvidenceBundle,
    TextSpanLocation,
    build_click_target,
    format_clickable_anchor,
)
from .domain import Record
from .company_claim_scope import MISSING_CONTEXT, classify_claim_scope, compact_quote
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
from .research_notes import cited_note
from .research_outlines import select_research_outline
from .two_year_financial_review import (
    PeriodFinancialSnapshot,
    _fmt_cny,
    _fmt_pct,
    _period_sort_key,
    period_snapshots_from_financial_result,
)

JudgmentDimension = Literal[
    "revenue_volume",
    "profitability_margin",
    "cash_flow_collection",
    "capex_capacity",
    "catalyst_event",
]
FulfillmentStatus = Literal[
    "fully_fulfilled",
    "direction_met_magnitude_missed",
    "direction_missed",
    "pending_observation",
    "not_comparable",
]
ExpectedDirection = Literal["up", "down", "stable", "unspecified"]

DIMENSION_LABELS: dict[JudgmentDimension, str] = {
    "revenue_volume": "营收与销量",
    "profitability_margin": "盈利与毛利率",
    "cash_flow_collection": "现金流与回款",
    "capex_capacity": "产能与资本开支",
    "catalyst_event": "关键催化与事件",
}
STATUS_LABELS: dict[FulfillmentStatus, str] = {
    "fully_fulfilled": "已兑现",
    "direction_met_magnitude_missed": "方向兑现·幅度未兑现",
    "direction_missed": "未兑现",
    "pending_observation": "仍待观察",
    "not_comparable": "口径不可比",
}

_PERIOD_RE = re.compile(r"^(20\d{2})(Q1|H1|Q3|FY)$")
_UNIT_MULT: dict[str, Decimal] = {
    "元": Decimal("1"),
    "千元": Decimal("1000"),
    "万元": Decimal("10000"),
    "百万元": Decimal("1000000"),
    "亿元": Decimal("100000000"),
}
_UP_CUES = ("增长", "提升", "改善", "放量", "高增", "加速", "扩大", "转正", "上行", "突破", "修复", "翻倍", "超预期", "景气")
_DOWN_CUES = ("下滑", "承压", "下降", "收窄", "回落", "放缓", "走弱", "恶化", "亏损", "下调", "拖累")
_FORWARD_CLAIM_CUES = ("预计", "有望", "预测", "预期", "展望", "上调", "下调", "目标", "维持", "测算", "预计将")
_STABLE_CUES = ("持平", "企稳", "稳健", "平稳", "保持稳定")
_NOISE_STMT_RE = re.compile(r"^(?:n|N/A|不适用)$|证券分析师|S\d{12}|净资产收益率.{0,6}是指|数据截至")


def _dec(value: Any) -> Decimal | None:
    if value is None or value == "":
        return None
    if isinstance(value, Decimal):
        return value if value.is_finite() else None
    text = str(value).strip().replace(",", "").replace("%", "").replace("％", "")
    if not text:
        return None
    try:
        val = Decimal(text)
        return val if val.is_finite() else None
    except InvalidOperation:
        return None


def _parse_date(value: Any) -> date | None:
    if isinstance(value, date):
        return value
    text = str(value or "").strip()[:10]
    if not text:
        return None
    try:
        return date.fromisoformat(text)
    except ValueError:
        return None


def _period_end_date(period: str) -> date | None:
    m = _PERIOD_RE.fullmatch(period)
    if not m:
        return None
    year = int(m.group(1))
    month = {"Q1": 3, "H1": 6, "Q3": 9, "FY": 12}[m.group(2)]
    return date(year, month, monthrange(year, month)[1])


def _stable_id(prefix: str, payload: dict[str, Any]) -> str:
    raw = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return f"{prefix}-{hashlib.sha256(raw.encode('utf-8')).hexdigest()[:20]}"


def _infer_dimension(metric: str, text: str = "") -> JudgmentDimension:
    # A paragraph can discuss earnings and cash while this particular claim is about revenue.
    if metric and text:
        explicit = _infer_dimension(metric, "")
        if explicit != "catalyst_event":
            return explicit
    probe = f"{metric} {text}"
    if any(k in probe for k in ("现金流", "回款", "应收", "账期", "周转", "净现比")):
        return "cash_flow_collection"
    if any(k in probe for k in ("资本开支", "产能", "扩产", "投产", "工厂", "产线", "固定资产", "折旧")):
        return "capex_capacity"
    if any(k in probe for k in ("毛利率", "净利率", "净利润", "归母", "扣非", "利润率", "盈利", "EPS", "ROE")):
        return "profitability_margin"
    if any(k in probe for k in ("收入", "营收", "销量", "出货", "订单", "份额", "渗透率")):
        return "revenue_volume"
    return "catalyst_event"


def _infer_direction(text: str) -> ExpectedDirection:
    up = sum(1 for kw in _UP_CUES if kw in text)
    down = sum(1 for kw in _DOWN_CUES if kw in text)
    stable = sum(1 for kw in _STABLE_CUES if kw in text)
    if up > down and up > 0:
        return "up"
    if down > up and down > 0:
        return "down"
    if stable > 0:
        return "stable"
    return "unspecified"


class BrokerClaimItem(Record):
    """One verifiable institutional judgment or forecast extracted from a broker report."""

    claim_id: str = Field(min_length=1)
    institution: str = Field(min_length=1)
    published_at: str = ""
    document_id: str = ""
    source_sha256: str = ""
    title: str = ""
    filing_event: str = ""
    target_period: str = ""
    dimension: JudgmentDimension
    metric: str = Field(min_length=1)
    subject: str = "公司整体"
    nature: Literal["forecast", "business_judgment", "catalyst", "rating", "risk"] = "forecast"
    measure: Literal["amount_cny", "growth_pct", "margin_pct", "ratio", "qualitative"] = "qualitative"
    predicted_value: Decimal | None = None
    predicted_low: Decimal | None = None
    predicted_high: Decimal | None = None
    expected_direction: ExpectedDirection = "unspecified"
    statement: str = Field(min_length=1)
    rationale: str = ""
    quote_text: str = Field(min_length=1)
    evidence_label: str = ""
    click_target: str = ""
    date_conflict: bool = False
    comparison_basis: tuple[str, ...] = ("", "", "", "")
    comparison_blocked: bool = False
    scope_status: Literal["", "target", "other", "uncertain", "review"] = ""
    scope_reason: str = ""


class SubsequentDisclosureEvidence(Record):
    """Official disclosure published strictly after the broker claim used for verification."""

    period: str = Field(min_length=1)
    published_at: str = ""
    document_id: str = ""
    title: str = ""
    actual_value: Decimal | None = None
    actual_growth_pct: Decimal | None = None
    actual_summary: str = Field(min_length=1)
    evidence_labels: tuple[str, ...] = ()
    evidence_targets: tuple[str, ...] = ()


class JudgmentVerificationPair(Record):
    """Side-by-side verification card: left broker quote vs right subsequent disclosure."""

    pair_id: str = Field(min_length=1)
    dimension: JudgmentDimension
    dimension_label: str = Field(min_length=1)
    left_claim: BrokerClaimItem
    quote_reference: str = ""
    right_disclosure: SubsequentDisclosureEvidence | None = None
    status: FulfillmentStatus
    status_label: str = Field(min_length=1)
    deviation_pct: Decimal | None = None
    verdict_detail: str = Field(min_length=1)
    needs_revision: bool = False
    revision_reason: str = ""


class DimensionFulfillmentSummary(Record):
    """Aggregated fulfillment badge for one operating/financial dimension."""

    dimension: JudgmentDimension
    dimension_label: str = Field(min_length=1)
    overall_status: FulfillmentStatus
    overall_status_label: str = Field(min_length=1)
    total_claims: int = Field(ge=0)
    fully_fulfilled: int = Field(default=0, ge=0)
    direction_met_magnitude_missed: int = Field(default=0, ge=0)
    direction_missed: int = Field(default=0, ge=0)
    pending_observation: int = Field(default=0, ge=0)
    not_comparable: int = Field(default=0, ge=0)
    summary: str = Field(min_length=1)


class InstitutionRevisionTrack(Record):
    """Chronological tracking of how one institution updated its judgment over time."""

    institution: str = Field(min_length=1)
    dimension: JudgmentDimension
    metric: str = Field(min_length=1)
    target_period: str = Field(min_length=1)
    points: tuple[BrokerClaimItem, ...] = ()
    revision_summary: str = Field(min_length=1)
    omission_note: str = ""


class ConsensusEstimateSummary(Record):
    """Aggregated multi-broker consensus (mean, median, min, max, spread) for one target period & metric."""

    dimension: JudgmentDimension
    metric: str = Field(min_length=1)
    target_period: str = Field(min_length=1)
    measure: Literal["amount_cny", "margin_pct", "growth_pct"]
    institution_count: int = Field(ge=2)
    institutions: tuple[str, ...] = ()
    mean_value: Decimal
    median_value: Decimal
    min_value: Decimal
    max_value: Decimal
    spread_pct: Decimal | None = None
    summary: str = Field(min_length=1)


class PeerDivergenceGroup(Record):
    """Cross-institution consensus or divergence (explicitly distinct from company operating change)."""

    dimension: JudgmentDimension
    metric: str = Field(min_length=1)
    target_period: str = Field(min_length=1)
    filing_event: str = ""
    institutions: tuple[str, ...] = ()
    stance: Literal["consensus", "divergent", "not_comparable"]
    summary: str = Field(min_length=1)
    claims: tuple[BrokerClaimItem, ...] = ()


class DisclosureEvent(Record):
    """A newly published official announcement or interim/annual disclosure event."""

    event_id: str = Field(min_length=1)
    period: str = ""
    published_at: str = Field(min_length=1)
    title: str = Field(min_length=1)
    summary: str = Field(min_length=1)
    dimension: JudgmentDimension | None = None
    direction: ExpectedDirection = "unspecified"
    document_id: str = ""
    click_target: str = ""


class JudgmentRevisionAlert(Record):
    """Alert emitted when a new filing or announcement requires revising or updating a prior judgment."""

    alert_id: str = Field(min_length=1)
    claim_id: str = Field(min_length=1)
    institution: str = Field(min_length=1)
    claim_published_at: str = ""
    target_period: str = ""
    metric: str = Field(min_length=1)
    previous_status: FulfillmentStatus
    new_status: FulfillmentStatus
    trigger_period: str = ""
    trigger_published_at: str = ""
    trigger_summary: str = Field(min_length=1)
    action: Literal["needs_revision", "newly_verified", "watch_closely"]
    reason: str = Field(min_length=1)
    evidence_targets: tuple[str, ...] = ()


class BrokerThesisLookbackReport(Record):
    """Complete Step-6 institutional judgment lookback report for the comprehensive page."""

    schema_version: Literal["broker-thesis-lookback-v1"] = "broker-thesis-lookback-v1"
    company: str = Field(min_length=1)
    stock_code: str = ""
    cutoff: str = ""
    linked_review_periods: tuple[str, ...] = ()
    total_broker_reports: int = Field(default=0, ge=0)
    total_claims_tracked: int = Field(default=0, ge=0)
    scope_audit: dict[str, Any] = Field(default_factory=dict)
    headline: str = Field(min_length=1)
    dimension_notes: tuple[str, ...] = ()
    divergence_note: str = ""
    dimension_summaries: tuple[DimensionFulfillmentSummary, ...] = ()
    verification_pairs: tuple[JudgmentVerificationPair, ...] = ()
    institution_revisions: tuple[InstitutionRevisionTrack, ...] = ()
    peer_divergences: tuple[PeerDivergenceGroup, ...] = ()
    consensus_estimates: tuple[ConsensusEstimateSummary, ...] = ()
    shared_risk_factors: tuple[str, ...] = ()
    revision_alerts: tuple[JudgmentRevisionAlert, ...] = ()
    limitations: tuple[str, ...] = ()
    generation_mode: Literal["ai_synthesized", "deterministic_grounded"] = "deterministic_grounded"
    outline_id: str = "broker_thesis_tracker"
    outline_prompt_version: str = ""
    model_calls: int = Field(default=0, ge=0)
    cached: bool = False
    reasoning_effort: str = ""
    incremental_report: dict[str, Any] | None = None


# --- Strict Pydantic schema for optional grounded AI synthesis ---


class _AiBrokerSynthesis(Record):
    headline: str = Field(min_length=1)
    dimension_notes: list[str] = Field(max_length=6)
    divergence_note: str
    limitations: list[str] = Field(max_length=6)


# --- Adapters: Snapshot & Step-3 Evidence Bundle -> BrokerClaimItem ---


def _issuer(snapshot: dict[str, Any]) -> tuple[str, str, str]:
    saved = snapshot.get("broker_thesis_lookback") or {}
    info = (snapshot.get("analysis_spec") or {}).get("company") or snapshot.get("company") or saved.get("company")
    if isinstance(info, dict):
        return (str(info.get("name") or info.get("short_name") or ""),
                str(info.get("code") or saved.get("stock_code") or ""), str(info.get("short_name") or ""))
    return str(info or ""), str(saved.get("stock_code") or ""), ""


def classify_snapshot_observation(
    snapshot: dict[str, Any], observation: dict[str, Any], *, cover_text: str = "",
) -> tuple[str, str]:
    """Classify the original text, never the model's paraphrase or query labels."""
    company, stock_code, short_name = _issuer(snapshot)
    quote = observation.get("quote") or {}
    doc_id = observation.get("document_id") or quote.get("document_id")
    reports = (snapshot.get("research_synthesis") or {}).get("reports") or []
    report = next((r for r in reports if isinstance(r, dict) and doc_id and
                   (r.get("document_id") or r.get("id")) == doc_id), {})
    checks = (snapshot.get("research_source_identity_review") or {}).get("reports") or []
    check = next((r for r in checks if isinstance(r, dict) and doc_id and r.get("document_id") == doc_id), {})
    if any(q.get("page") == quote.get("page") or not quote.get("page") for q in check.get("anomalies") or []):
        return "uncertain", "原文页眉和封面主体不一致"
    sources = snapshot.get("sources") or {}
    source = sources.get(doc_id) if isinstance(sources, dict) else None
    title = report.get("title") or check.get("title") or (source or {}).get("title") or observation.get("title")
    return classify_claim_scope(
        company, stock_code, title=str(title or ""), aliases=(short_name,),
        quote_text=str(quote.get("text") or ""), subject=str(observation.get("subject") or ""),
        cover_text=cover_text,
    )


def broker_claims_from_snapshot(
    snapshot: dict[str, Any],
    *,
    include_ratings_and_risks: bool = False,
    cover_texts: dict[str, str] | None = None,
) -> list[BrokerClaimItem]:
    """Extract verifiable BrokerClaimItem records from an archived research_synthesis snapshot."""
    synthesis = snapshot.get("research_synthesis") or {}
    observations = synthesis.get("observations") or []
    report_titles = {
        str(r.get("document_id") or r.get("id") or ""): str(r.get("title") or "")
        for r in (synthesis.get("reports") or [])
        if isinstance(r, dict)
    }
    cutoff = _parse_date(snapshot.get("cutoff") or (snapshot.get("analysis_spec") or {}).get("cutoff"))

    claims: list[BrokerClaimItem] = []
    seen_ids: dict[str, tuple] = {}
    for obs in observations:
        if not isinstance(obs, dict):
            continue
        nature = str(obs.get("nature") or "")
        # Never treat printed historical actual columns inside a broker report as broker predictions
        if nature == "actual":
            continue
        if nature in {"rating", "risk"} and not include_ratings_and_risks:
            continue
        stmt = str(obs.get("statement") or "").strip()
        if len(stmt) < 2 or _NOISE_STMT_RE.search(stmt):
            continue
        institution = str(obs.get("institution") or "").strip()
        if not institution:
            continue
        pub_str = str(obs.get("published_at") or "").strip()[:10]
        pub_dt = _parse_date(pub_str)
        if cutoff and pub_dt and pub_dt > cutoff:
            continue
        quote = obs.get("quote") or {}
        quote_text = str(quote.get("text") or stmt).strip()
        doc_id = str(obs.get("document_id") or quote.get("document_id") or "")
        page_no = int(quote["page"]) if isinstance(quote.get("page"), int) and quote["page"] >= 1 else None
        start = quote.get("start")
        end = quote.get("end")
        click_target = ""
        if doc_id and page_no is not None:
            span = (
                TextSpanLocation(physical_page=page_no, start=int(start), end=int(end))
                if isinstance(start, int) and isinstance(end, int) and start >= 0 and end > start
                else None
            )
            click_target = build_click_target(doc_id, page_no, text_span=span)

        metric = str(obs.get("metric") or "经营判断").strip()
        period = str(obs.get("period") or "").strip()
        subject = str(obs.get("subject") or "公司整体").strip() or "公司整体"
        raw_measure = str(obs.get("measure") or "qualitative").strip()
        unit = str(obs.get("unit") or "").strip()
        raw_val = _dec(obs.get("value"))

        measure: Any = "qualitative"
        pred_val: Decimal | None = None
        if raw_val is not None:
            if raw_measure == "amount" and unit in _UNIT_MULT:
                measure = "amount_cny"
                pred_val = raw_val * _UNIT_MULT[unit]
            elif "率" in metric or unit == "%":
                if "增速" in metric or "增长" in metric or raw_measure in {"growth", "growth_rate"}:
                    measure = "growth_pct"
                else:
                    measure = "margin_pct"
                pred_val = raw_val
            elif raw_measure in {"ratio", "multiple"}:
                measure = "ratio"
                pred_val = raw_val

        mapped_nature: Any = (
            nature if nature in {"forecast", "business_judgment", "rating", "risk"}
            else "catalyst" if nature == "reported_plan"
            else "business_judgment"
        )
        dim = _infer_dimension(metric, f"{subject} {stmt} {quote_text}")
        direction = (
            {"上升": "up", "下降": "down", "持平": "stable"}.get(obs["direction"], "unspecified")
            if "direction" in obs else _infer_direction(f"{stmt} {quote_text}")
        )
        if direction == "unspecified" and measure == "growth_pct" and pred_val is not None:
            direction = "up" if pred_val > 0 else "down" if pred_val < 0 else "stable"

        ev_label = f"{institution} · {pub_str or '日期未明'}" + (f" · 研报原文 P{page_no}" if page_no else "")
        cid = _stable_id("claim", {
            "inst": institution,
            "pub": pub_str,
            "doc": doc_id,
            "per": period,
            "metric": metric,
            "subj": subject,
            "stmt": stmt[:80],
        })
        # Preserve saved claim IDs for ordinary rows and disambiguate only real collisions.
        signature = (measure, pred_val, direction)
        if cid in seen_ids and seen_ids[cid] != signature:
            cid = _stable_id("claim", {"original": cid, "signature": str(signature)})
        if cid in seen_ids:
            continue
        seen_ids[cid] = signature
        scope, reason = classify_snapshot_observation(
            snapshot, obs, cover_text=(cover_texts or {}).get(doc_id, ""),
        )
        # Older single-period imports sometimes have only a generic broker
        # label. Keep the original as a pending note, never a peer vote or hit.
        if (reason == MISSING_CONTEXT and not snapshot.get("research_source_identity_review")
                and pred_val is not None and period and period[:4] in quote_text
                and quote.get("text") and re.fullmatch(r".{2,8}证券研报", report_titles.get(doc_id, ""))):
            scope = "review"
        if reason == MISSING_CONTEXT and not any(_issuer(snapshot)):
            scope = ""
        claims.append(BrokerClaimItem(
            claim_id=cid,
            scope_status=scope,
            scope_reason=reason,
            institution=institution,
            published_at=pub_str,
            document_id=doc_id,
            source_sha256=str(quote.get("source_sha256") or ""),
            title=report_titles.get(doc_id, ""),
            target_period=period,
            dimension=dim,
            metric=metric,
            subject=subject,
            nature=mapped_nature,
            measure=measure,
            predicted_value=pred_val,
            expected_direction=direction,
            statement=stmt,
            rationale=str(obs.get("rationale") or "").strip(),
            quote_text=quote_text,
            evidence_label=ev_label,
            click_target=click_target,
            date_conflict=bool(obs.get("date_conflict")),
            comparison_basis=tuple(str(obs.get(k) or "") for k in ("period_type", "scope", "basis", "data_as_of")),
            comparison_blocked=bool(
                synthesis.get("company") == "公司未统一"
                or obs.get("comparison_blockers")
                or (pred_val is not None and (
                    obs.get("numeric_located") is False
                    or obs.get("constraint") not in {None, "exact", "point"}
                    or (obs.get("quantity_company") and obs["quantity_company"] != obs.get("company"))
                    or (obs.get("quantity_nature") and obs["quantity_nature"] != nature)
                ))
            ),
        ))
    return claims


_RANGE_PCT_RE = re.compile(r"(\d+(?:\.\d+)?)\s*%?\s*[-—–~至]\s*(\d+(?:\.\d+)?)\s*%")
_SINGLE_PCT_RE = re.compile(r"(?:同比增长|增速|毛利率|净利率)[^0-9\-+]{0,8}([-+]?\d+(?:\.\d+)?)\s*%")
_YEAR_HINT_RE = re.compile(r"(20\d{2})\s*(?:年|FY|H1|Q[1-4]|上半年|一季|三季|全年)")


def broker_claims_from_evidence_bundle(
    bundle: DocumentEvidenceBundle,
    *,
    institution: str = "",
    cover_text: str = "",
    aliases: Sequence[str] = (),
) -> list[BrokerClaimItem]:
    """Convert verified broker forecast table cells & forward quote anchors into BrokerClaimItems."""
    # A title prefix, e.g. the company name, is not proof of broker identity.
    inst = institution.strip() or "未知机构"
    pub = bundle.original.verifiable_published_at
    claims: list[BrokerClaimItem] = []

    # 1. Extract structured numeric forecast anchors (BOTH gridded table_cell AND borderless 3-line quote_sentence!)
    seen_forecast_keys: set[tuple[str, str]] = set()
    for anchor in bundle.anchors:
        if not anchor.label.startswith("看研报预测 · "):
            continue
        rest = anchor.label.replace("看研报预测 · ", "", 1).strip()
        # Borderless 3-line format puts value in label: '2026FY 营业收入：330,637（单位：百万元）'
        # Gridded format puts value in exact_text: '2025FY 营业收入预测：16,325（单位：百万元）'
        if "：" in rest:
            head_part, val_part = rest.split("：", 1)
            parts = head_part.strip().split(" ", 1)
            m_val = re.search(r"([-+]?[\d,]+(?:\.\d+)?)\s*(%?)", val_part)
        else:
            parts = rest.split(" ", 1)
            m_val = re.search(r"预测[：:]\s*([-+]?[\d,]+(?:\.\d+)?)\s*(%?)", anchor.exact_text)
        if len(parts) != 2 or not _PERIOD_RE.fullmatch(parts[0]) or not m_val:
            continue
        period, metric = parts[0], parts[1].strip()
        if (period, metric) in seen_forecast_keys:
            continue
        raw_num = _dec(m_val.group(1))
        if raw_num is None:
            continue
        is_pct = bool(m_val.group(2)) or "毛利率" in metric
        measure: Any
        pred_val: Decimal | None
        if is_pct:
            measure = "margin_pct"
            pred_val = raw_num
        else:
            u_scale = anchor.basis.unit_scale if anchor.basis is not None else "unknown"
            mult = _UNIT_MULT.get(u_scale)
            if mult is None:
                continue
            measure = "amount_cny"
            pred_val = raw_num * mult
        seen_forecast_keys.add((period, metric))
        dim = _infer_dimension(metric, anchor.exact_text)
        cid = _stable_id("claim", {
            "inst": inst,
            "pub": pub,
            "doc": bundle.original.document_id,
            "per": period,
            "metric": metric,
            "target": anchor.click_target,
        })
        stmt = (
            f"预计 {period} {metric} {_fmt_pct(pred_val)}"
            if measure == "margin_pct" else f"预计 {period} {metric} {_fmt_cny(pred_val)}"
        )
        claims.append(BrokerClaimItem(
            claim_id=cid,
            institution=inst,
            published_at=pub,
            document_id=bundle.original.document_id,
            source_sha256=bundle.original.source_sha256,
            title=bundle.original.title,
            target_period=period,
            dimension=dim,
            metric=metric,
            subject="公司整体",
            nature="forecast",
            measure=measure,
            predicted_value=pred_val,
            expected_direction="unspecified",
            statement=stmt,
            quote_text=anchor.exact_text,
            evidence_label=f"{inst} · {pub or '日期未明'} · {format_clickable_anchor(anchor)}",
            click_target=anchor.click_target,
            date_conflict=bundle.original.date_conflict,
        ))

    # 2. Extract forward-looking qualitative / growth-rate quote sentences (skip forecast-table anchors)
    for anchor in bundle.anchors:
        if anchor.anchor_kind not in {"quote_sentence", "management_explanation"} or anchor.label.startswith("看研报预测"):
            continue
        text = anchor.exact_text.strip()
        if len(text) < 12 or _NOISE_STMT_RE.search(text):
            continue
        # Only convert forward-looking broker theses/forecasts (never retrospective quarter recaps!)
        if not any(kw in text for kw in _FORWARD_CLAIM_CUES):
            continue
        if not any(kw in text for kw in ("预计", "有望", "预测", "增速", "毛利率", "营业收入", "净利润", "现金流", "放量", "改善", "产能", "盈利")):
            continue
        period = ""
        ym = _YEAR_HINT_RE.search(text)
        if ym:
            yr = ym.group(1)
            tok = ym.group(0)
            if "上半年" in tok or "H1" in tok:
                period = f"{yr}H1"
            elif "一季" in tok or "Q1" in tok:
                period = f"{yr}Q1"
            elif "三季" in tok or "Q3" in tok:
                period = f"{yr}Q3"
            else:
                period = f"{yr}FY"
        elif pub and len(pub) >= 4 and any(kw in text for kw in ("今年", "全年", "本年")):
            period = f"{pub[:4]}FY"

        dim = _infer_dimension("", text)
        metric = (
            "综合毛利率" if "毛利率" in text
            else "经营现金流" if re.search(r"经营(?:活动|性)?(?:产生的)?现金流", text)
            else "现金流" if "现金流" in text
            else "扣非归母净利润" if "扣非" in text and "净利润" in text
            else "归母净利润" if "归母净利润" in text or "归属于上市公司股东的净利润" in text
            else "净利润" if "净利润" in text
            else "营业收入" if ("营业收入" in text or "营收" in text)
            else "销量" if "销量" in text
            else "资本开支" if "资本开支" in text
            else "产能" if "产能" in text
            else "核心经营判断"
        )
        measure: Any = "qualitative"
        pred_val = pred_low = pred_high = None
        rm = _RANGE_PCT_RE.search(text)
        sm = _SINGLE_PCT_RE.search(text)
        if rm:
            pred_low, pred_high = _dec(rm.group(1)), _dec(rm.group(2))
            if pred_low is not None and pred_high is not None:
                pred_val = ((pred_low + pred_high) / Decimal(2)).quantize(Decimal("0.01"))
                measure = "margin_pct" if "毛利率" in metric else "growth_pct"
        elif sm:
            pred_val = _dec(sm.group(1))
            if pred_val is not None:
                measure = "margin_pct" if "毛利率" in metric else "growth_pct"

        direction = _infer_direction(text)
        cid = _stable_id("claim", {
            "inst": inst,
            "pub": pub,
            "doc": bundle.original.document_id,
            "target": anchor.click_target,
        })
        claims.append(BrokerClaimItem(
            claim_id=cid,
            institution=inst,
            published_at=pub,
            document_id=bundle.original.document_id,
            source_sha256=bundle.original.source_sha256,
            title=bundle.original.title,
            target_period=period,
            dimension=dim,
            metric=metric,
            subject="公司整体",
            nature="forecast" if pred_val is not None else "business_judgment",
            measure=measure,
            predicted_value=pred_val,
            predicted_low=pred_low,
            predicted_high=pred_high,
            expected_direction=direction,
            statement=text[:120],
            quote_text=text,
            evidence_label=f"{inst} · {pub or '日期未明'} · {format_clickable_anchor(anchor)}",
            click_target=anchor.click_target,
            date_conflict=bundle.original.date_conflict,
        ))
    for i, claim in enumerate(claims):
        scope, reason = classify_claim_scope(
            bundle.original.company, bundle.original.stock_code, title=claim.title,
            quote_text=claim.quote_text, subject=claim.subject, cover_text=cover_text, aliases=aliases,
        )
        # A verified forecast-table cell from a dedicated company review may
        # have an abbreviated title, e.g. "国信25Q3点评".
        if (reason == MISSING_CONTEXT and claim.measure == "amount_cny"
                and re.search(r"(?:年报|季报|中报|Q[1-4])点评|首次覆盖", claim.title, re.I)):
            scope, reason = "target", "个股点评预测表原格"
        claims[i] = claim.model_copy(update={"scope_status": scope, "scope_reason": reason})
    return claims


# --- Core Verification & Pairing Engine ---


def _snapshot_metric_value(
    snap: PeriodFinancialSnapshot,
    claim: BrokerClaimItem,
) -> tuple[Decimal | None, str, tuple[str, ...], tuple[str, ...]]:
    """Lookup the corresponding verified actual value & clickable anchors on a PeriodFinancialSnapshot."""
    # Do not verify a net margin against gross margin or a segment against the consolidated total.
    missing = (None, "", (), ())
    if claim.measure == "margin_pct" and "毛利率" not in claim.metric:
        return missing
    if claim.measure == "ratio" or "每股" in claim.metric or "净利率" in claim.metric:
        return missing
    # 1. Segment-specific lookup if subject names a specific business segment
    if claim.subject and claim.subject != "公司整体":
        for seg in snap.segments:
            if claim.subject.strip() == seg.segment_name.strip():
                labels = (seg.evidence_label,) if seg.evidence_label else ()
                targets = (seg.click_target,) if seg.click_target else ()
                if claim.measure == "margin_pct" or "毛利率" in claim.metric:
                    if seg.gross_margin_pct is not None:
                        return seg.gross_margin_pct, f"{seg.segment_name}毛利率 {_fmt_pct(seg.gross_margin_pct)}", labels, targets
                elif ("收入" in claim.metric or "营收" in claim.metric) and seg.revenue_cny is not None:
                    return seg.revenue_cny, f"{seg.segment_name}收入 {_fmt_cny(seg.revenue_cny)}", labels, targets
        return missing

    # 2. Company-wide consolidated metric lookup
    metric_probe = f"{claim.metric} {claim.dimension}"
    want_names: tuple[str, ...] = ()
    val: Decimal | None = None
    desc = ""

    if "经营" in metric_probe and "现金流" in metric_probe:
        val = snap.operating_cash_flow_cny
        want_names = ("经营活动产生的现金流量净额",)
        if val is not None:
            desc = f"{snap.period} 经营活动现金流量净额 {_fmt_cny(val)}"
    elif "资本开支" in metric_probe and "产能" not in metric_probe:
        val = abs(snap.capex_cny) if snap.capex_cny is not None else None
        want_names = ("购建长期资产资本开支",)
        if val is not None:
            desc = f"{snap.period} 购建长期资产资本开支 {_fmt_cny(val)}"
    elif claim.measure == "margin_pct" or "毛利率" in claim.metric:
        val = snap.gross_margin_pct
        want_names = ("营业成本", "营业收入")
        if val is not None:
            desc = f"{snap.period} 综合毛利率 {_fmt_pct(val)}"
    elif "扣非" in claim.metric and "净利" in claim.metric:
        val = snap.parent_profit_ex_nonrecurring_cny
        want_names = ("扣非归母净利润",)
        if val is not None:
            desc = f"{snap.period} 扣非归母净利润 {_fmt_cny(val)}"
    elif "归母" in claim.metric and ("净利" in claim.metric or "利润" in claim.metric):
        val = snap.parent_profit_cny
        want_names = ("归属于上市公司股东的净利润",)
        if val is not None:
            desc = f"{snap.period} 归母净利润 {_fmt_cny(val)}"
    elif "营业收入" in metric_probe or "营收" in metric_probe:
        val = snap.revenue_cny
        want_names = ("营业收入",)
        if val is not None:
            desc = f"{snap.period} 营业收入 {_fmt_cny(val)}"

    labels_list: list[str] = []
    targets_list: list[str] = []
    for anchor in snap.evidence_anchors:
        if any(name in anchor.label for name in want_names):
            labels_list.append(format_clickable_anchor(anchor))
            targets_list.append(anchor.click_target)
            if len(targets_list) >= 2:
                break
    return val, desc, tuple(labels_list), tuple(targets_list)


def _find_prior_like_for_like(
    target_period: str,
    disclosures: Sequence[PeriodFinancialSnapshot],
) -> PeriodFinancialSnapshot | None:
    m = _PERIOD_RE.fullmatch(target_period)
    if not m:
        return None
    prior_period = f"{int(m.group(1)) - 1}{m.group(2)}"
    return next((d for d in disclosures if d.period == prior_period), None)


def _is_disclosure_strictly_after_claim(
    claim: BrokerClaimItem,
    disc: PeriodFinancialSnapshot,
) -> tuple[bool, str]:
    """Enforce zero look-ahead leakage: official disclosure must be published strictly after broker claim."""
    claim_dt = _parse_date(claim.published_at)
    if claim.date_conflict or claim_dt is None:
        return False, "研报缺少可核实公开日或存在日期冲突，不纳入事后验证。"
    disc_dt = _parse_date(disc.published_at)
    if disc_dt is not None:
        period_end = _period_end_date(disc.period)
        if period_end is not None and disc_dt < period_end:
            return False, "公告日早于目标报告期末，不能将期间内的预告当作最终披露。"
        if disc_dt > claim_dt:
            return True, ""
        return False, f"财报公开日（{disc.published_at}）不晚于研报发布日（{claim.published_at}），不属于事后验证。"
    return False, "披露原件缺少可核实公告日，不能用报告期末替代披露日。"


def _verify_single_claim(
    claim: BrokerClaimItem,
    disclosures: Sequence[PeriodFinancialSnapshot],
    *,
    cutoff: date | None = None,
) -> tuple[JudgmentVerificationPair, list[str]]:
    """Verify one BrokerClaimItem against strictly subsequent official disclosures."""
    dim_label = DIMENSION_LABELS[claim.dimension]
    notes: list[str] = []
    pair_id = _stable_id("pair", {"claim_id": claim.claim_id})

    if claim.scope_status == "review":
        return JudgmentVerificationPair(
            pair_id=pair_id, dimension=claim.dimension, dimension_label=dim_label, left_claim=claim,
            status="pending_observation", status_label=STATUS_LABELS["pending_observation"],
            verdict_detail=f"{claim.scope_reason}，仅保留原文待核，不纳入机构比较或兑现统计。",
        ), []

    claim_dt = _parse_date(claim.published_at)
    if claim.date_conflict or claim_dt is None or claim.comparison_blocked:
        return (
            JudgmentVerificationPair(
                pair_id=pair_id,
                dimension=claim.dimension,
                dimension_label=dim_label,
                left_claim=claim,
                right_disclosure=None,
                status="not_comparable",
                status_label=STATUS_LABELS["not_comparable"],
                verdict_detail=(
                    "原文数值、适用条件或比较口径待核，暂不判定兑现。"
                    if claim.comparison_blocked else
                    "该研报缺少可证实公开日或存在日期冲突，按合规时点规则不纳入事后兑现判定。"
                ),
            ),
            [],
        )

    eligible_disclosures = [
        d for d in disclosures
        if cutoff is None or _parse_date(d.published_at) is None or _parse_date(d.published_at) <= cutoff
    ]

    # 1. Try exact target_period disclosure first
    target_snap = next((d for d in eligible_disclosures if d.period == claim.target_period), None)
    if target_snap is not None:
        ok_time, time_note = _is_disclosure_strictly_after_claim(claim, target_snap)
        if time_note:
            notes.append(time_note)
        if not ok_time:
            return (
                JudgmentVerificationPair(
                    pair_id=pair_id,
                    dimension=claim.dimension,
                    dimension_label=dim_label,
                    left_claim=claim,
                    right_disclosure=None,
                    status="not_comparable",
                    status_label=STATUS_LABELS["not_comparable"],
                    verdict_detail=time_note or "目标报告期公开日不晚于研报发布日，属于事后点评而非事前预测。",
                ),
                notes,
            )

        actual_val, actual_desc, ev_labels, ev_targets = _snapshot_metric_value(target_snap, claim)
        prior_snap = _find_prior_like_for_like(target_snap.period, eligible_disclosures)
        prior_val = _snapshot_metric_value(prior_snap, claim)[0] if prior_snap is not None else None
        actual_growth: Decimal | None = None
        if actual_val is not None and prior_val is not None and prior_val > 0 and claim.measure != "margin_pct":
            actual_growth = ((actual_val - prior_val) / prior_val * Decimal(100)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)

        if actual_val is None:
            return (
                JudgmentVerificationPair(
                    pair_id=pair_id,
                    dimension=claim.dimension,
                    dimension_label=dim_label,
                    left_claim=claim,
                    right_disclosure=SubsequentDisclosureEvidence(
                        period=target_snap.period,
                        published_at=target_snap.published_at,
                        document_id=target_snap.document_id,
                        actual_summary=f"{target_snap.period} 报告已公开，但尚未提取到对应「{claim.metric}」原格数值。",
                    ),
                    status="pending_observation",
                    status_label=STATUS_LABELS["pending_observation"],
                    verdict_detail=f"{target_snap.period} 财报已披露，但缺少可对齐的「{claim.metric}」原格数据，暂列仍待观察。",
                ),
                notes,
            )

        # Evaluate by measure type (multi-dimension: direction vs magnitude!)
        status: FulfillmentStatus = "pending_observation"
        deviation: Decimal | None = None
        needs_rev = False
        rev_reason = ""
        verdict = ""

        if claim.measure == "amount_cny" and claim.predicted_value is not None and claim.predicted_value != 0:
            deviation = ((actual_val - claim.predicted_value) / abs(claim.predicted_value) * Decimal(100)).quantize(
                Decimal("0.01"), rounding=ROUND_HALF_UP
            )
            pred_str = _fmt_cny(claim.predicted_value)
            act_str = _fmt_cny(actual_val)
            if abs(deviation) <= Decimal("8.0"):
                status = "fully_fulfilled"
                verdict = f"实际 {act_str} 对比预测 {pred_str}（偏差 {_fmt_pct(deviation, signed=True)}），方向与幅度均在 ±8% 容忍区间内，判定已兑现。"
            elif prior_val is not None:
                pred_up = claim.predicted_value > prior_val
                act_up = actual_val > prior_val
                if pred_up and act_up and actual_val >= claim.predicted_value:
                    status = "fully_fulfilled"
                    verdict = f"实际 {act_str} 高于预测 {pred_str}（超预期 {_fmt_pct(deviation, signed=True)}），方向与幅度均超额兑现。"
                elif pred_up == act_up:
                    status = "direction_met_magnitude_missed"
                    needs_rev = abs(deviation) >= Decimal("12.0")
                    rev_reason = f"实际值较预测偏离 {_fmt_pct(deviation, signed=True)}，需下修幅度假设。" if needs_rev else ""
                    verdict = f"变动方向与预期一致，但实际 {act_str} 较预测 {pred_str} 偏离 {_fmt_pct(deviation, signed=True)}，判定方向兑现、幅度未兑现。"
                else:
                    status = "direction_missed"
                    needs_rev = True
                    rev_reason = f"实际经营方向与预测相反（实际 {act_str} vs 预测 {pred_str}），需修正原判断。"
                    verdict = f"实际 {act_str} 与前期 {_fmt_cny(prior_val)} 变动方向同预测 {pred_str} 相反，判定未兑现。"
            else:
                if actual_val >= claim.predicted_value:
                    status = "fully_fulfilled"
                    verdict = f"实际 {act_str} 达到或高于预测 {pred_str}（{_fmt_pct(deviation, signed=True)}），判定已兑现。"
                elif abs(deviation) <= Decimal("20.0"):
                    status = "direction_met_magnitude_missed"
                    needs_rev = True
                    rev_reason = f"实际 {act_str} 低于预测 {pred_str}（{_fmt_pct(deviation, signed=True)}），需校准预测幅度。"
                    verdict = f"实际 {act_str} 低于预测 {pred_str}（{_fmt_pct(deviation, signed=True)}），判定幅度未兑现。"
                else:
                    status = "direction_missed"
                    needs_rev = True
                    rev_reason = f"实际 {act_str} 大幅低于预测 {pred_str}（{_fmt_pct(deviation, signed=True)}），需重新审视核心逻辑。"
                    verdict = f"实际 {act_str} 大幅偏离预测 {pred_str}（{_fmt_pct(deviation, signed=True)}），判定未兑现。"

        elif claim.measure == "growth_pct" and (claim.predicted_value is not None or claim.predicted_low is not None):
            if actual_growth is None:
                status = "not_comparable"
                verdict = f"已取得 {target_snap.period} 当期金额（{actual_desc}），但缺少上年同期同口径基数，暂无法核验同比增速。"
            else:
                low = claim.predicted_low if claim.predicted_low is not None else claim.predicted_value
                high = claim.predicted_high if claim.predicted_high is not None else claim.predicted_value
                assert low is not None and high is not None
                mid = claim.predicted_value if claim.predicted_value is not None else ((low + high) / Decimal(2))
                deviation = (actual_growth - mid).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
                if low > 0:
                    if actual_growth >= low - Decimal("3.0"):
                        status = "fully_fulfilled"
                        verdict = f"实际同比增速 {_fmt_pct(actual_growth, signed=True)} 达到或超越预期区间（{_fmt_pct(low)}~{_fmt_pct(high)}），判定已兑现。"
                    elif actual_growth > 0:
                        status = "direction_met_magnitude_missed"
                        needs_rev = (low - actual_growth) >= Decimal("8.0")
                        rev_reason = f"增速虽为正但低于预期下限（实际 {_fmt_pct(actual_growth, signed=True)} vs 预期 {_fmt_pct(low)}），需校准节奏。" if needs_rev else ""
                        verdict = f"实际保持正增长（{_fmt_pct(actual_growth, signed=True)}），但未达到预期增速（{_fmt_pct(low)}~{_fmt_pct(high)}），判定方向兑现、幅度未兑现。"
                    else:
                        status = "direction_missed"
                        needs_rev = True
                        rev_reason = f"实际同比转负（{_fmt_pct(actual_growth, signed=True)}），与高增预期相反，需修正判断。"
                        verdict = f"实际同比为 {_fmt_pct(actual_growth, signed=True)}，与预期正增长相反，判定未兑现。"
                else:
                    if abs(deviation) <= Decimal("5.0"):
                        status = "fully_fulfilled"
                        verdict = f"实际同比增速 {_fmt_pct(actual_growth, signed=True)} 与预测 {_fmt_pct(mid, signed=True)} 吻合，判定已兑现。"
                    elif (actual_growth > 0) == (mid > 0):
                        status = "direction_met_magnitude_missed"
                        verdict = f"增速方向一致但幅度偏离 {deviation} 个百分点，判定方向兑现、幅度未兑现。"
                    else:
                        status = "direction_missed"
                        needs_rev = True
                        rev_reason = f"实际增速 {_fmt_pct(actual_growth, signed=True)} 与预测方向相反。"
                        verdict = f"实际增速 {_fmt_pct(actual_growth, signed=True)} 与预测方向相反，判定未兑现。"

        elif claim.measure == "margin_pct" and claim.predicted_value is not None:
            deviation = (actual_val - claim.predicted_value).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
            predicted_expansion = claim.expected_direction == "up" or (
                prior_val is not None and claim.predicted_value > prior_val + Decimal("0.3")
            )
            actually_contracted = prior_val is not None and actual_val < prior_val
            if predicted_expansion and actually_contracted:
                status = "direction_missed"
                needs_rev = True
                rev_reason = (
                    f"实际毛利率由 {_fmt_pct(prior_val)} 回落至 {_fmt_pct(actual_val)}，"
                    f"与扩张至 {_fmt_pct(claim.predicted_value)} 的预期方向相反，需修正盈利假设。"
                )
                verdict = (
                    f"实际毛利率由 {_fmt_pct(prior_val)} 降至 {_fmt_pct(actual_val)}，"
                    f"与预期提升至 {_fmt_pct(claim.predicted_value)} 方向相反，判定未兑现。"
                )
            elif actual_val >= claim.predicted_value - Decimal("0.8") and claim.expected_direction != "down":
                status = "fully_fulfilled"
                verdict = f"实际毛利率 {_fmt_pct(actual_val)} 达到预期目标 {_fmt_pct(claim.predicted_value)}（偏差 {'+' if deviation > 0 else ''}{deviation}pct），判定已兑现。"
            elif abs(deviation) <= Decimal("0.8"):
                status = "fully_fulfilled"
                verdict = f"实际毛利率 {_fmt_pct(actual_val)} 与预期 {_fmt_pct(claim.predicted_value)} 基本一致，判定已兑现。"
            elif prior_val is not None and (actual_val - prior_val) > Decimal("0.2") and claim.expected_direction != "down":
                status = "direction_met_magnitude_missed"
                needs_rev = abs(deviation) >= Decimal("1.5")
                rev_reason = f"毛利率虽同比改善但低于目标 {_fmt_pct(claim.predicted_value)}（差 {deviation}pct），需下修利润率假设。" if needs_rev else ""
                verdict = f"实际毛利率由 {_fmt_pct(prior_val)} 升至 {_fmt_pct(actual_val)}，改善方向兑现但未达目标 {_fmt_pct(claim.predicted_value)}，判定方向兑现、幅度未兑现。"
            else:
                status = "direction_missed"
                needs_rev = True
                rev_reason = f"实际毛利率 {_fmt_pct(actual_val)} 未达预期 {_fmt_pct(claim.predicted_value)}，需复核产品结构与成本假设。"
                verdict = f"实际毛利率 {_fmt_pct(actual_val)}" + (f"（对比前期 {_fmt_pct(prior_val)}）" if prior_val is not None else "") + f" 未能兑现预期 {_fmt_pct(claim.predicted_value)}，判定未兑现。"

        else:
            # Qualitative directional thesis checked against actual YoY movement
            if claim.expected_direction == "up":
                if claim.dimension == "cash_flow_collection" and actual_val is not None:
                    if actual_val > 0 and (prior_val is None or actual_val > prior_val * Decimal("1.05")):
                        status = "fully_fulfilled"
                        verdict = f"{actual_desc}，现金流改善方向得到后续财报验证。"
                    elif actual_val > 0:
                        status = "direction_met_magnitude_missed"
                        verdict = f"{actual_desc}，经营现金流维持为正但改善幅度有限，判定方向兑现、幅度未兑现。"
                    else:
                        status = "direction_missed"
                        needs_rev = True
                        rev_reason = f"{actual_desc} 为负，未见预期改善，需修正回款判断。"
                        verdict = f"{actual_desc} 仍为负值，未兑现显著改善预期，判定未兑现。"
                elif actual_growth is not None:
                    if actual_growth >= Decimal("5.0"):
                        status = "fully_fulfilled"
                        verdict = f"{actual_desc}（同比 {_fmt_pct(actual_growth, signed=True)}），向上方向得到后续披露兑现。"
                    elif actual_growth > Decimal("0"):
                        status = "direction_met_magnitude_missed"
                        verdict = f"{actual_desc}（同比 {_fmt_pct(actual_growth, signed=True)}），方向向上但增速偏温和。"
                    else:
                        status = "direction_missed"
                        needs_rev = True
                        rev_reason = f"{actual_desc}（同比 {_fmt_pct(actual_growth, signed=True)}），与向上预期相反。"
                        verdict = f"{actual_desc}（同比 {_fmt_pct(actual_growth, signed=True)}），与向上判断相反，判定未兑现。"
                else:
                    status = "pending_observation"
                    verdict = f"{actual_desc}，缺少可比基数或量化指标，暂列仍待观察。"
            elif claim.expected_direction == "down" and actual_growth is not None:
                if actual_growth <= Decimal("-3.0"):
                    status = "fully_fulfilled"
                    verdict = f"{actual_desc}（同比 {_fmt_pct(actual_growth, signed=True)}），承压/下行判断得到验证。"
                else:
                    status = "direction_missed"
                    needs_rev = True
                    rev_reason = f"{actual_desc}（同比 {_fmt_pct(actual_growth, signed=True)}），未出现预期下行。"
                    verdict = f"{actual_desc}（同比 {_fmt_pct(actual_growth, signed=True)}），未出现预期下滑，判定未兑现。"
            else:
                status = "pending_observation"
                verdict = f"{actual_desc}，原观点为定性表述且未明确方向阈值，已附后续披露供对照观察。"

        right_summary = actual_desc + (f"（同比 {_fmt_pct(actual_growth, signed=True)}）" if actual_growth is not None else "")
        return (
            JudgmentVerificationPair(
                pair_id=pair_id,
                dimension=claim.dimension,
                dimension_label=dim_label,
                left_claim=claim,
                right_disclosure=SubsequentDisclosureEvidence(
                    period=target_snap.period,
                    published_at=target_snap.published_at,
                    document_id=target_snap.document_id,
                    actual_value=actual_val,
                    actual_growth_pct=actual_growth,
                    actual_summary=right_summary,
                    evidence_labels=ev_labels,
                    evidence_targets=ev_targets,
                ),
                status=status,
                status_label=STATUS_LABELS[status],
                deviation_pct=deviation,
                verdict_detail=verdict,
                needs_revision=needs_rev,
                revision_reason=rev_reason,
            ),
            notes,
        )

    # 2. Target period not yet disclosed -> check if a same-year earlier interim disclosure WITH verified values exists
    target_year = claim.target_period[:4] if _PERIOD_RE.fullmatch(claim.target_period) else ""
    target_rank = _period_sort_key(claim.target_period)
    interim_candidates = [
        d for d in sorted(eligible_disclosures, key=lambda s: _period_sort_key(s.period), reverse=True)
        if target_year
        and d.period.startswith(target_year)
        and _period_sort_key(d.period) < target_rank
        and _is_disclosure_strictly_after_claim(claim, d)[0]
        and _snapshot_metric_value(d, claim)[0] is not None
    ]
    if interim_candidates:
        interim = interim_candidates[0]
        ival, idesc, ilabels, itargets = _snapshot_metric_value(interim, claim)
        right = SubsequentDisclosureEvidence(
            period=interim.period,
            published_at=interim.published_at,
            document_id=interim.document_id,
            actual_value=ival,
            actual_summary=idesc or f"{interim.period} 中期/季度报告已披露，目标期 {claim.target_period} 尚未完结。",
            evidence_labels=ilabels,
            evidence_targets=itargets,
        )
        return (
            JudgmentVerificationPair(
                pair_id=pair_id,
                dimension=claim.dimension,
                dimension_label=dim_label,
                left_claim=claim,
                right_disclosure=right,
                status="pending_observation",
                status_label=STATUS_LABELS["pending_observation"],
                verdict_detail=f"目标期 {claim.target_period} 尚未披露完整报告，当前仅可见 {interim.period} 阶段性进展，暂列仍待观察。",
            ),
            notes,
        )

    return (
        JudgmentVerificationPair(
            pair_id=pair_id,
            dimension=claim.dimension,
            dimension_label=dim_label,
            left_claim=claim,
            right_disclosure=None,
            status="pending_observation",
            status_label=STATUS_LABELS["pending_observation"],
            verdict_detail=(
                f"目标期 {claim.target_period} 的后续正式财报尚未披露（或晚于当前截止日），保持仍待观察。"
                if claim.target_period else "该观点未绑定明确目标报告期，待后续公告或定期报告进一步验证。"
            ),
        ),
        notes,
    )


def _summarize_dimensions(pairs: Sequence[JudgmentVerificationPair]) -> tuple[DimensionFulfillmentSummary, ...]:
    by_dim: dict[JudgmentDimension, list[JudgmentVerificationPair]] = defaultdict(list)
    for pair in pairs:
        by_dim[pair.dimension].append(pair)

    summaries: list[DimensionFulfillmentSummary] = []
    order: tuple[JudgmentDimension, ...] = (
        "revenue_volume",
        "profitability_margin",
        "cash_flow_collection",
        "capex_capacity",
        "catalyst_event",
    )
    for dim in order:
        items = by_dim.get(dim)
        if not items:
            continue
        counts: dict[FulfillmentStatus, int] = {
            "fully_fulfilled": 0,
            "direction_met_magnitude_missed": 0,
            "direction_missed": 0,
            "pending_observation": 0,
            "not_comparable": 0,
        }
        for p in items:
            counts[p.status] += 1
        # Determine dominant dimension verdict cleanly
        if counts["direction_missed"] > 0 and counts["direction_missed"] >= counts["fully_fulfilled"]:
            overall: FulfillmentStatus = "direction_missed"
        elif counts["direction_met_magnitude_missed"] > 0 and counts["fully_fulfilled"] == 0:
            overall = "direction_met_magnitude_missed"
        elif counts["fully_fulfilled"] > 0 and counts["direction_missed"] == 0 and counts["direction_met_magnitude_missed"] == 0:
            overall = "fully_fulfilled"
        elif counts["fully_fulfilled"] > 0 and (counts["direction_met_magnitude_missed"] > 0 or counts["direction_missed"] > 0):
            overall = "direction_met_magnitude_missed"
        elif counts["pending_observation"] > 0:
            overall = "pending_observation"
        else:
            overall = "not_comparable"

        parts = []
        if counts["fully_fulfilled"]:
            parts.append(f"已兑现 {counts['fully_fulfilled']} 条")
        if counts["direction_met_magnitude_missed"]:
            parts.append(f"方向兑现·幅度未兑现 {counts['direction_met_magnitude_missed']} 条")
        if counts["direction_missed"]:
            parts.append(f"未兑现 {counts['direction_missed']} 条")
        if counts["pending_observation"]:
            parts.append(f"仍待观察 {counts['pending_observation']} 条")
        if counts["not_comparable"]:
            parts.append(f"口径不可比 {counts['not_comparable']} 条")

        summaries.append(DimensionFulfillmentSummary(
            dimension=dim,
            dimension_label=DIMENSION_LABELS[dim],
            overall_status=overall,
            overall_status_label=STATUS_LABELS[overall],
            total_claims=len(items),
            fully_fulfilled=counts["fully_fulfilled"],
            direction_met_magnitude_missed=counts["direction_met_magnitude_missed"],
            direction_missed=counts["direction_missed"],
            pending_observation=counts["pending_observation"],
            not_comparable=counts["not_comparable"],
            summary=f"{DIMENSION_LABELS[dim]}跟踪 {len(items)} 条判断，{'，'.join(parts)}。",
        ))
    return tuple(summaries)


def _basis(claim: BrokerClaimItem) -> tuple:
    return (
        claim.dimension, claim.metric, claim.target_period, claim.subject, claim.measure, claim.nature,
        claim.comparison_basis, claim.filing_event,
    )


def _comparable_claims(
    pairs: Sequence[JudgmentVerificationPair], limitations: list[str]
) -> list[BrokerClaimItem]:
    """Keep each case in the evidence table, even when it cannot enter the comparison sample."""
    series = defaultdict(list)
    for pair in pairs:
        c = pair.left_claim
        if c.scope_status == "review" or not c.target_period or c.nature not in {"forecast", "business_judgment"}:
            continue
        if not c.institution.strip() or c.institution in {"未知", "未知机构", "券商研报", "未识别"}:
            continue
        if not _parse_date(c.published_at) or c.date_conflict:
            continue
        if pair.status == "not_comparable" and not pair.right_disclosure and not c.comparison_blocked:
            # Includes post-announcement commentary, which is not an ex-ante forecast.
            continue
        series[(c.institution, _basis(c))].append(c)

    comparable = []
    for (inst, _), observations in sorted(series.items()):
        by_day = defaultdict(list)
        for c in observations:
            by_day[_parse_date(c.published_at)].append(c)
        clean = []
        for day, items in sorted(by_day.items()):
            first = min(items, key=lambda row: row.claim_id)
            signatures = {
                (c.predicted_value, c.expected_direction if c.predicted_value is None else None)
                for c in items
            }
            blocked = any(
                c.comparison_blocked or c.predicted_low is not None or c.predicted_high is not None
                for c in items
            )
            if len(signatures) != 1 or blocked:
                reason = "同日预测冲突" if len(signatures) != 1 else "存在区间或口径限制"
                limitations.append(f"{inst} {day} 的 {first.target_period} {first.metric}{reason}，仅列原文。")
                # Never fall back to a stale forecast after an ambiguous update.
                clean.clear()
                continue
            clean.append(first)
        comparable.extend(clean)
    return comparable


def _build_institution_revisions(claims: Sequence[BrokerClaimItem]) -> tuple[InstitutionRevisionTrack, ...]:
    """Track same-institution revisions chronologically; explicitly honor '未再提及不等于撤回'."""
    latest_doc_by_inst: dict[str, tuple[str, str]] = {}
    for c in claims:
        if c.published_at:
            cur = latest_doc_by_inst.get(c.institution)
            if cur is None or c.published_at > cur[0]:
                latest_doc_by_inst[c.institution] = (c.published_at, c.document_id)

    grouped = defaultdict(list)
    for c in claims:
        if c.target_period and c.published_at:
            grouped[(c.institution, _basis(c)[:-1])].append(c)

    tracks: list[InstitutionRevisionTrack] = []
    for (inst, (dim, metric, period, subject, *_)), items in sorted(grouped.items()):
        if subject != "公司整体":
            metric = f"{subject} · {metric}"
        ordered = sorted(items, key=lambda x: (x.published_at, x.document_id))
        distinct_dates = {x.published_at for x in ordered}
        latest_inst_pub, _ = latest_doc_by_inst.get(inst, ("", ""))
        omission_note = ""
        if latest_inst_pub and ordered[-1].published_at < latest_inst_pub:
            omission_note = f"{inst}在更新日期（{latest_inst_pub}）的后续研报中未再单独提及该项，按规则“未再提及不等于撤回”。"

        if len(distinct_dates) < 2 and not omission_note:
            continue

        if len(distinct_dates) >= 2:
            first, last = ordered[0], ordered[-1]
            if (
                first.measure == last.measure == "amount_cny"
                and first.predicted_value is not None
                and last.predicted_value is not None
            ):
                diff = last.predicted_value - first.predicted_value
                verb = "维持不变" if diff == 0 else f"上调 {_fmt_cny(diff)}" if diff > 0 else f"下调 {_fmt_cny(abs(diff))}"
                rev_summary = (
                    f"{inst}在 {first.published_at} 至 {last.published_at} 间对 {period} {metric}预测"
                    f"由 {_fmt_cny(first.predicted_value)} 调整至 {_fmt_cny(last.predicted_value)}（{verb}）。"
                )
            elif (
                first.measure == last.measure
                and first.measure in {"margin_pct", "growth_pct"}
                and first.predicted_value is not None
                and last.predicted_value is not None
            ):
                diff = (last.predicted_value - first.predicted_value).quantize(Decimal("0.01"))
                verb = "持平" if diff == 0 else f"上调 {diff}pct" if diff > 0 else f"下调 {abs(diff)}pct"
                rev_summary = (
                    f"{inst}对 {period} {metric}预测由 {_fmt_pct(first.predicted_value)} 调整至 "
                    f"{_fmt_pct(last.predicted_value)}（{verb}）。"
                )
            else:
                rev_summary = f"{inst}在 {len(distinct_dates)} 个时点持续跟踪 {period} {metric}，可对照前后原文演变。"
        else:
            rev_summary = f"{inst}在 {ordered[0].published_at} 提出对 {period} {metric}的判断，后续报告未重复提及。"

        tracks.append(InstitutionRevisionTrack(
            institution=inst,
            dimension=dim,
            metric=metric,
            target_period=period,
            points=tuple(ordered),
            revision_summary=rev_summary,
            omission_note=omission_note,
        ))
    return tuple(tracks)


def _build_peer_divergences(claims: Sequence[BrokerClaimItem]) -> tuple[PeerDivergenceGroup, ...]:
    """Compare multiple institutions on the same (target_period, metric) WITHOUT treating divergence as actual change."""
    grouped = defaultdict(list)
    for c in claims:
        if c.target_period and not c.date_conflict:
            grouped[_basis(c)].append(c)

    groups: list[PeerDivergenceGroup] = []
    for (dim, metric, period, subject, *_), items in sorted(grouped.items()):
        if subject != "公司整体":
            metric = f"{subject} · {metric}"
        # Keep latest claim per institution for fair peer comparison
        latest_by_inst: dict[str, BrokerClaimItem] = {}
        for item in sorted(items, key=lambda x: x.published_at):
            latest_by_inst[item.institution] = item
        if len(latest_by_inst) < 2:
            continue
        peer_claims = tuple(latest_by_inst.values())
        insts = tuple(sorted(latest_by_inst))
        measures = {c.measure for c in peer_claims}
        vals = [c.predicted_value for c in peer_claims if c.predicted_value is not None]

        stance: Literal["consensus", "divergent", "not_comparable"] = "not_comparable"
        if len(measures) == 1 and len(vals) == len(peer_claims):
            lo, hi = min(vals), max(vals)
            m_type = next(iter(measures))
            if m_type == "amount_cny" and lo > 0:
                spread_pct = ((hi - lo) / lo * Decimal(100)).quantize(Decimal("0.01"))
                if spread_pct <= Decimal("8.0"):
                    stance = "consensus"
                    summary = (
                        f"{'、'.join(insts)}对 {period} {metric}预测区间为 {_fmt_cny(lo)}~{_fmt_cny(hi)}"
                        f"（极差 {spread_pct}%），预期较为一致。"
                    )
                else:
                    stance = "divergent"
                    summary = (
                        f"{'、'.join(insts)}对 {period} {metric}存在明显预期分歧（{_fmt_cny(lo)} vs {_fmt_cny(hi)}，"
                        f"极差 {spread_pct}%）；机构预测分歧不等于公司实际经营变化。"
                    )
            elif m_type in {"margin_pct", "growth_pct"}:
                spread = (hi - lo).quantize(Decimal("0.01"))
                if spread <= Decimal("2.0"):
                    stance = "consensus"
                    summary = f"{'、'.join(insts)}对 {period} {metric}预期接近（{_fmt_pct(lo)}~{_fmt_pct(hi)}）。"
                else:
                    stance = "divergent"
                    summary = (
                        f"{'、'.join(insts)}对 {period} {metric}预期分化（{_fmt_pct(lo)} vs {_fmt_pct(hi)}，"
                        f"差 {spread}pct）；机构预测分歧不等于公司实际经营变化。"
                    )
            else:
                summary = f"{'、'.join(insts)}对 {period} {metric}均有列示观点，口径待对照原文复核。"
        else:
            dirs = {c.expected_direction for c in peer_claims if c.expected_direction != "unspecified"}
            if any(c.expected_direction == "unspecified" for c in peer_claims):
                summary = f"{'、'.join(insts)}对 {period} {metric} 未全部明确方向，无法判定共识或分歧。"
            elif len(dirs) >= 2:
                stance = "divergent"
                summary = f"{'、'.join(insts)}对 {period} {metric}方向判断存在分歧；机构预测分歧不等于公司实际经营变化。"
            elif len(dirs) == 1:
                stance = "consensus"
                summary = f"{'、'.join(insts)}对 {period} {metric}定性方向一致，可结合原文假设对比。"
            else:
                summary = f"{'、'.join(insts)}对 {period} {metric}口径或指标表达不同，暂列口径不可比。"

        if stance != "not_comparable":
            value_labels = []
            for c in peer_claims:
                if len(vals) != len(peer_claims):
                    label = {"up": "上升", "down": "下降", "stable": "持平"}[c.expected_direction]
                else:
                    label = (_fmt_cny if c.measure == "amount_cny" else _fmt_pct)(c.predicted_value)
                value_labels.append(f"{c.institution}（{c.published_at}）{label}")
            summary += "、".join(value_labels) + "。"
            if len({c.published_at for c in peer_claims}) > 1:
                summary += "发布日不同，需先核对发布期间的新增披露。"
        events = {c.filing_event for c in peer_claims if c.filing_event}
        groups.append(PeerDivergenceGroup(
            dimension=dim,
            metric=metric,
            target_period=period,
            filing_event=next(iter(events)) if len(events) == 1 else "",
            institutions=insts,
            stance=stance,
            summary=summary,
            claims=peer_claims,
        ))
    return tuple(groups)


def flag_judgments_for_new_disclosure(
    prior_report: BrokerThesisLookbackReport,
    new_disclosures: Sequence[PeriodFinancialSnapshot] = (),
    new_events: Sequence[DisclosureEvent] = (),
    *,
    all_disclosures: Sequence[PeriodFinancialSnapshot] = (),
) -> tuple[JudgmentRevisionAlert, ...]:
    """Automatically flag prior broker judgments that need revision or became verifiable after new disclosures."""
    alerts: list[JudgmentRevisionAlert] = []
    combined_disclosures = list(all_disclosures) if all_disclosures else list(new_disclosures)
    existing_periods = {d.period for d in combined_disclosures}
    for nd in new_disclosures:
        if nd.period not in existing_periods:
            combined_disclosures.append(nd)
            existing_periods.add(nd.period)
    new_periods = {d.period for d in new_disclosures}

    # 1. Re-evaluate prior pairs against newly arrived structured financial disclosures
    for pair in prior_report.verification_pairs:
        claim = pair.left_claim
        updated_pair, _ = _verify_single_claim(claim, combined_disclosures)
        triggered_by_new = (
            updated_pair.right_disclosure is not None
            and updated_pair.right_disclosure.period in new_periods
        )
        if not triggered_by_new:
            continue
        assert updated_pair.right_disclosure is not None
        if updated_pair.status != pair.status or updated_pair.needs_revision:
            action: Literal["needs_revision", "newly_verified", "watch_closely"] = (
                "needs_revision"
                if updated_pair.needs_revision or updated_pair.status == "direction_missed"
                else "newly_verified"
                if pair.status == "pending_observation" and updated_pair.status != "pending_observation"
                else "watch_closely"
            )
            reason = (
                updated_pair.revision_reason
                or f"新增 {updated_pair.right_disclosure.period} 披露后，原判断由「{pair.status_label}」更新为「{updated_pair.status_label}」。"
            )
            alerts.append(JudgmentRevisionAlert(
                alert_id=_stable_id("revalert", {"claim": claim.claim_id, "period": updated_pair.right_disclosure.period}),
                claim_id=claim.claim_id,
                institution=claim.institution,
                claim_published_at=claim.published_at,
                target_period=claim.target_period,
                metric=claim.metric,
                previous_status=pair.status,
                new_status=updated_pair.status,
                trigger_period=updated_pair.right_disclosure.period,
                trigger_published_at=updated_pair.right_disclosure.published_at,
                trigger_summary=updated_pair.right_disclosure.actual_summary,
                action=action,
                reason=reason,
                evidence_targets=updated_pair.right_disclosure.evidence_targets,
            ))
        elif (
            updated_pair.status == "pending_observation"
            and updated_pair.right_disclosure.period != claim.target_period
            and updated_pair.right_disclosure.actual_value is not None
        ):
            # Early-warning check: new interim disclosure (e.g. Q3) already moves opposite to full-year thesis
            interim_prior = _find_prior_like_for_like(updated_pair.right_disclosure.period, combined_disclosures)
            interim_prior_val = _snapshot_metric_value(interim_prior, claim)[0] if interim_prior is not None else None
            interim_val = updated_pair.right_disclosure.actual_value
            if interim_prior_val is not None and interim_prior_val > 0 and claim.expected_direction == "up":
                interim_yoy = (interim_val - interim_prior_val) / interim_prior_val * Decimal(100)
                if interim_yoy <= Decimal("-5.0"):
                    alerts.append(JudgmentRevisionAlert(
                        alert_id=_stable_id("revalert", {"claim": claim.claim_id, "interim": updated_pair.right_disclosure.period}),
                        claim_id=claim.claim_id,
                        institution=claim.institution,
                        claim_published_at=claim.published_at,
                        target_period=claim.target_period,
                        metric=claim.metric,
                        previous_status=pair.status,
                        new_status="pending_observation",
                        trigger_period=updated_pair.right_disclosure.period,
                        trigger_published_at=updated_pair.right_disclosure.published_at,
                        trigger_summary=updated_pair.right_disclosure.actual_summary,
                        action="watch_closely",
                        reason=(
                            f"新增阶段性报告 {updated_pair.right_disclosure.period} 同比变动 "
                            f"{_fmt_pct(interim_yoy, signed=True)}，与全年看多判断背离，建议重点复核原假设。"
                        ),
                        evidence_targets=updated_pair.right_disclosure.evidence_targets,
                    ))

    # 2. Match ad-hoc official announcements (业绩预告 / 重大订单 / 风险公告) strictly after claim date
    for event in new_events:
        ev_dt = _parse_date(event.published_at)
        for pair in prior_report.verification_pairs:
            claim = pair.left_claim
            claim_dt = _parse_date(claim.published_at)
            if claim_dt is None or ev_dt is None or ev_dt <= claim_dt:
                continue
            period_overlap = (not event.period) or (not claim.target_period) or event.period[:4] == claim.target_period[:4]
            dim_overlap = event.dimension is None or event.dimension == claim.dimension
            if not (period_overlap and dim_overlap):
                continue
            contradicts = (
                event.direction in {"up", "down"}
                and claim.expected_direction in {"up", "down"}
                and event.direction != claim.expected_direction
            )
            action_ev: Literal["needs_revision", "newly_verified", "watch_closely"] = (
                "needs_revision" if contradicts else "watch_closely"
            )
            new_st: FulfillmentStatus = "direction_missed" if contradicts else pair.status
            alerts.append(JudgmentRevisionAlert(
                alert_id=_stable_id("revalert", {"claim": claim.claim_id, "event": event.event_id}),
                claim_id=claim.claim_id,
                institution=claim.institution,
                claim_published_at=claim.published_at,
                target_period=claim.target_period,
                metric=claim.metric,
                previous_status=pair.status,
                new_status=new_st,
                trigger_period=event.period,
                trigger_published_at=event.published_at,
                trigger_summary=f"{event.title}：{event.summary}",
                action=action_ev,
                reason=(
                    f"新公告《{event.title}》披露方向与原判断相反，原判断需修正。"
                    if contradicts else f"新公告《{event.title}》涉及同一维度与期间，建议复核原假设。"
                ),
                evidence_targets=(event.click_target,) if event.click_target else (),
            ))
    return tuple(alerts)


def _build_consensus_estimates(groups: Sequence[PeerDivergenceGroup]) -> tuple[ConsensusEstimateSummary, ...]:
    """Compute multi-broker consensus (mean, median, min, max, spread) for numeric forecasts."""
    out: list[ConsensusEstimateSummary] = []
    for group in sorted(groups, key=lambda g: (g.target_period, g.metric)):
        first = group.claims[0]
        if (
            first.nature != "forecast" or first.subject != "公司整体"
            or first.measure not in {"amount_cny", "margin_pct", "growth_pct"}
            or any(c.predicted_value is None for c in group.claims)
        ):
            continue
        dim, metric, period, measure = group.dimension, group.metric, group.target_period, first.measure
        insts = group.institutions
        vals = sorted(c.predicted_value for c in group.claims if c.predicted_value is not None)
        n = len(vals)
        mean_v = (sum(vals, Decimal(0)) / Decimal(n)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
        median_v = (
            vals[n // 2]
            if n % 2 == 1
            else ((vals[n // 2 - 1] + vals[n // 2]) / Decimal(2)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
        )
        lo, hi = vals[0], vals[-1]
        spread_pct: Decimal | None = None
        if measure == "amount_cny":
            if lo > 0:
                spread_pct = ((hi - lo) / lo * Decimal(100)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
            summary = (
                f"{n} 家机构（{'、'.join(insts)}）对 {period} {metric} 一致预期均值 {_fmt_cny(mean_v)}、"
                f"中位数 {_fmt_cny(median_v)}（区间 {_fmt_cny(lo)}~{_fmt_cny(hi)}"
                + (f"，极差 {spread_pct}%" if spread_pct is not None else "")
                + "）。"
            )
        else:
            spread_pct = (hi - lo).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
            summary = (
                f"{n} 家机构（{'、'.join(insts)}）对 {period} {metric} 一致预期均值 {_fmt_pct(mean_v)}、"
                f"中位数 {_fmt_pct(median_v)}（区间 {_fmt_pct(lo)}~{_fmt_pct(hi)}，极差 {spread_pct}pct）。"
            )
        out.append(ConsensusEstimateSummary(
            dimension=dim,
            metric=metric,
            target_period=period,
            measure=measure,  # type: ignore[arg-type]
            institution_count=n,
            institutions=insts,
            mean_value=mean_v,
            median_value=median_v,
            min_value=lo,
            max_value=hi,
            spread_pct=spread_pct,
            summary=summary,
        ))
    return tuple(out)


def extract_broker_risks_from_document(document: Any, *, institution: str = "") -> list[tuple[str, str]]:
    """Extract clean risk items from '风险提示：...' blocks in a broker report Document."""
    inst = institution or getattr(getattr(document, "meta", None), "institution", "") or "券商研报"
    risks: list[tuple[str, str]] = []
    for page in getattr(document, "pages", ())[:3]:
        text = str(getattr(page, "text", "") or "")
        for m in re.finditer(r"风险提示[：:]\s*([^\n。]{6,220}[。]?)", text):
            chunk = re.sub(r"\s+", "", m.group(1))
            for part in re.split(r"[；;、]", chunk):
                clean = part.strip("。；;，, ")
                if 5 <= len(clean) <= 36 and not _NOISE_STMT_RE.search(clean) and "分析师" not in clean:
                    risks.append((inst, clean))
    return risks


def _aggregate_shared_risks(risk_pairs: Sequence[tuple[str, str]]) -> tuple[str, ...]:
    """Rank shared broker risk factors across distinct institutions."""
    by_risk: dict[str, set[str]] = defaultdict(set)
    for inst, risk in risk_pairs:
        norm = risk.strip("。；;，, ")
        if len(norm) < 5 or _NOISE_STMT_RE.search(norm):
            continue
        by_risk[norm].add(inst)
    ranked = sorted(by_risk.items(), key=lambda kv: (-len(kv[1]), kv[0]))
    out: list[str] = []
    for risk, insts in ranked[:8]:
        prefix = f"[{len(insts)}家机构提示：{'、'.join(sorted(insts))}] " if len(insts) >= 2 else f"[{next(iter(insts))}] "
        out.append(prefix + risk)
    return tuple(out)


def _quote_key(claim: BrokerClaimItem) -> tuple[str, ...]:
    return (claim.institution, claim.published_at, claim.source_sha256 or claim.document_id,
            compact_quote(claim.quote_text).strip("。.;；"))


def _screen_claims(
    company: str, stock_code: str, claims: Sequence[BrokerClaimItem],
) -> tuple[list[BrokerClaimItem], dict[str, Any]]:
    """Quarantine uncertain attributions before verification, peer votes or AI."""
    kept: list[BrokerClaimItem] = []
    reasons: Counter[str] = Counter()
    seen: set[tuple] = set()
    counts: Counter[str] = Counter()
    for claim in claims:
        scope, reason = claim.scope_status, claim.scope_reason
        if not scope:
            scope, reason = classify_claim_scope(
                company, stock_code, title=claim.title, subject=claim.subject, quote_text=claim.quote_text,
            )
            # The direct, typed API accepts already company-scoped claims.
            # Imports and archived runs go through the stricter adapters above.
            if reason == MISSING_CONTEXT and not claim.title and _PERIOD_RE.fullmatch(claim.target_period):
                scope = "target"
        if scope in {"uncertain", "other"}:
            reasons[reason] += 1
            counts[scope] += 1
            continue
        key = (_quote_key(claim), claim.target_period, claim.subject, claim.measure,
               claim.predicted_value, claim.predicted_low, claim.predicted_high,
               claim.metric if claim.measure != "qualitative" else claim.expected_direction, claim.comparison_basis,
               claim.comparison_blocked, claim.date_conflict)
        if key in seen:
            counts["duplicate"] += 1
            reasons["同一来源的重复引文"] += 1
            continue
        seen.add(key)
        kept.append(claim)
    return kept, {
        "version": 1, "input_count": len(claims), "kept_count": len(kept),
        "excluded_count": len(claims) - len(kept), "other_count": counts["other"],
        "uncertain_count": counts["uncertain"], "duplicate_count": counts["duplicate"],
        "reasons": dict(reasons),
    }


def build_deterministic_lookback(
    company: str,
    claims: Sequence[BrokerClaimItem],
    disclosures: Sequence[PeriodFinancialSnapshot],
    *,
    stock_code: str = "",
    cutoff: str = "",
    new_events: Sequence[DisclosureEvent] = (),
    broker_risks: Sequence[tuple[str, str]] = (),
) -> BrokerThesisLookbackReport:
    """Build a 100% deterministic, evidence-grounded Step-6 institutional lookback report (0 model calls)."""
    cutoff_dt = _parse_date(cutoff)
    filtered_claims = [
        c for c in claims
        if cutoff_dt is None or _parse_date(c.published_at) is None or _parse_date(c.published_at) <= cutoff_dt
    ]
    filtered_claims, audit = _screen_claims(company, stock_code, filtered_claims)
    ordered_claims = sorted(filtered_claims, key=lambda c: (c.published_at, c.institution, c.target_period, c.metric))
    ordered_disclosures = sorted(disclosures, key=lambda s: _period_sort_key(s.period))

    pairs: list[JudgmentVerificationPair] = []
    limitations: list[str] = []
    for claim in ordered_claims:
        pair, notes = _verify_single_claim(claim, ordered_disclosures, cutoff=cutoff_dt)
        pairs.append(pair)
        limitations.extend(notes)

    base_report = _assemble_lookback(
        company, stock_code, cutoff, pairs, audit, limitations, broker_risks,
        linked_periods=tuple(d.period for d in ordered_disclosures),
    )
    if new_events:
        alerts = flag_judgments_for_new_disclosure(base_report, new_events=new_events, all_disclosures=ordered_disclosures)
        base_report = base_report.model_copy(update={"revision_alerts": alerts})
    return base_report


def _assemble_lookback(
    company: str, stock_code: str, cutoff: str, pairs: list[JudgmentVerificationPair],
    audit: dict[str, Any], limitations: list[str], broker_risks: Sequence[tuple[str, str]],
    *, linked_periods: tuple[str, ...],
) -> BrokerThesisLookbackReport:
    outline = select_research_outline("broker_thesis_tracker")
    ordered_claims = [p.left_claim for p in pairs]
    _STATUS_SORT_RANK = {
        "direction_missed": 0,
        "direction_met_magnitude_missed": 1,
        "fully_fulfilled": 2,
        "pending_observation": 3,
        "not_comparable": 4,
    }
    pairs.sort(key=lambda p: (
        _STATUS_SORT_RANK[p.status],
        p.left_claim.target_period or "9999",
        p.left_claim.published_at,
        p.left_claim.institution,
        p.left_claim.metric,
    ))

    dim_summaries = _summarize_dimensions(pairs)
    comparable = _comparable_claims(pairs, limitations)
    revisions = _build_institution_revisions(comparable)
    divergences = _build_peer_divergences(comparable)
    consensus = _build_consensus_estimates(divergences)
    shared_risks = _aggregate_shared_risks(broker_risks)

    # Keep one complete disagreement visible in the six-row short report and in the model's evidence.
    # Other rows keep their original order, with missed judgments first.
    focus = next((g for g in divergences if g.stance == "divergent" and len(g.claims) <= 6), None)
    if focus:
        focus_ids = {c.claim_id for c in focus.claims}
        if not focus_ids.issubset({p.left_claim.claim_id for p in pairs[:6]}):
            pairs.sort(key=lambda p: p.left_claim.claim_id not in focus_ids)

    # Preserve every distinct forecast year, but print each original quote once.
    first_quote: dict[tuple[str, ...], int] = {}
    for i, pair in enumerate(pairs, 1):
        first = first_quote.setdefault(_quote_key(pair.left_claim), i)
        reference = f"[E{first}]" if first != i else ""
        if reference != pair.quote_reference:
            pairs[i - 1] = pair.model_copy(update={"quote_reference": reference})

    statuses = Counter(p.status for p in pairs)
    audit["assessed_count"] = len(pairs) - statuses["pending_observation"] - statuses["not_comparable"]
    audit["pending_count"] = statuses["pending_observation"]
    audit["not_comparable_count"] = statuses["not_comparable"]
    audit["distinct_quotes"] = len(first_quote)
    if audit["excluded_count"]:
        limitations.append(
            f"筛查 {audit['input_count']} 条原始记录，剔除非目标 {audit['other_count']} 条、"
            f"归属待核 {audit['uncertain_count']} 条、重复 {audit['duplicate_count']} 条。"
        )
    if audit["pending_count"]:
        limitations.append(f"仍待观察 {audit['pending_count']} 条，未纳入兑现统计。")
    report_ids = {c.document_id or f"{c.institution}-{c.published_at}" for c in ordered_claims}
    if not ordered_claims:
        headline = f"{company}当前尚未纳入可核验的券商研报判断记录，待导入研报原件后开展机构判断回看。"
        limitations.append("当前缺少研报观点记录；仅凭单一或零份研报不制造跨期变化。")
    else:
        badge_parts = [f"{s.dimension_label}·{s.overall_status_label}" for s in dim_summaries[:3]]
        headline = (
            f"围绕{company}共追踪 {len(report_ids)} 份研报、{len(ordered_claims)} 条核心机构判断："
            + ("；".join(badge_parts) if badge_parts else "各维度核验已列示")
            + "。"
        )
        if len(report_ids) == 1:
            limitations.append("当前仅纳入 1 份券商研报，单篇不制造机构修订或同行分歧。")

    base_report = BrokerThesisLookbackReport(
        company=company,
        stock_code=stock_code,
        cutoff=cutoff,
        linked_review_periods=linked_periods,
        scope_audit=audit,
        total_broker_reports=len(report_ids),
        total_claims_tracked=len(ordered_claims),
        headline=headline,
        dimension_summaries=dim_summaries,
        verification_pairs=tuple(pairs),
        institution_revisions=revisions,
        peer_divergences=divergences,
        consensus_estimates=consensus,
        shared_risk_factors=shared_risks,
        revision_alerts=(),
        limitations=tuple(dict.fromkeys(limitations)),
        generation_mode="deterministic_grounded",
        outline_prompt_version=outline.prompt_version,
    )

    return base_report


class BrokerThesisTracker:
    """Orchestrate Step-6 lookback generation with Step-4 exact SQLite cache & incremental refresh."""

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
        claims: Sequence[BrokerClaimItem],
        disclosures: Sequence[PeriodFinancialSnapshot],
        *,
        stock_code: str = "",
        cutoff: str = "",
        new_events: Sequence[DisclosureEvent] = (),
        broker_risks: Sequence[tuple[str, str]] = (),
        use_ai: bool = True,
        output_dir: Path | None = None,
        reasoning_effort: ReasoningEffort | None = None,
        high_intensity: bool = False,
        cancelled: Callable[[], bool] | None = None,
    ) -> BrokerThesisLookbackReport:
        """Generate the Step-6 institutional lookback report (deterministic substrate + optional grounded AI polish)."""
        base = build_deterministic_lookback(
            company,
            claims,
            disclosures,
            stock_code=stock_code,
            cutoff=cutoff,
            new_events=new_events,
            broker_risks=broker_risks,
        )
        if not use_ai or self.provider is None or self.router is None or not base.verification_pairs:
            return base

        evidence = base.verification_pairs[:16]
        indices = {p.left_claim.claim_id: i for i, p in enumerate(evidence, 1)}
        peer_groups = []
        peer_evidence = []
        for group in base.peer_divergences:
            ids = {indices[c.claim_id] for c in group.claims if c.claim_id in indices}
            if len(ids) < 2 or len(ids) != len(group.claims) or group.stance == "not_comparable":
                continue
            peer_groups.append(ids)
            peer_evidence.append({
                "references": [f"[E{i}]" for i in sorted(ids)],
                "stance": group.stance,
                "summary": group.summary,
            })
        substrate = {
            "company": company,
            "stock_code": stock_code,
            "cutoff": cutoff,
            "dimension_summaries": [s.model_dump(mode="json") for s in base.dimension_summaries],
            "verification_pairs": [
                {
                    "reference": f"[E{i}]",
                    "dimension": p.dimension_label,
                    "institution": p.left_claim.institution,
                    "published_at": p.left_claim.published_at,
                    "target_period": p.left_claim.target_period,
                    "metric": p.left_claim.metric,
                    "subject": p.left_claim.subject,
                    "measure": p.left_claim.measure,
                    "source": p.left_claim.evidence_label,
                    "quote": p.left_claim.quote_text[:180],
                    "rationale": p.left_claim.rationale[:160],
                    "actual": p.right_disclosure.actual_summary if p.right_disclosure else "无可比披露",
                    "disclosed_at": p.right_disclosure.published_at if p.right_disclosure else "",
                    "actual_sources": list(p.right_disclosure.evidence_labels) if p.right_disclosure else [],
                    "status": p.status_label,
                    "verdict": p.verdict_detail,
                }
                for i, p in enumerate(evidence, 1)
            ],
            "peer_divergences": peer_evidence,
            "rules": (
                "headline 用一句话概括证据最充分的判断，优先引用前六项。dimension_notes 最多三条，"
                "每条交代依据、相反信号或证据缺口，以及下一份披露中应核对的具体指标。"
                "divergence_note 只讨论 peer_divergences 中的一组，逐家列出判断差别及其明示依据，"
                "缺少假设依据时明确待核，禁止自行解释原因。没有合格跨机构组时留空。"
                "以上每条正文均须用原样标记引用，如 [E1]，跨机构对照须同组至少两家如 [E1][E2]。"
                "除标记外不用数字，所有数值由程序在证据表列示。不能重算、推翻程序判定或将预测写成事实。"
                "只写能从引文得到支持的内容，证据不足可以留空。"
            ),
        }
        target_dir = output_dir or (self.cache.db_path.parent / "broker-lookback-calls")
        target_dir.mkdir(parents=True, exist_ok=True)
        routed = self.router.execute(
            "broker_thesis_tracker",
            substrate,
            _strict_schema(_AiBrokerSynthesis.model_json_schema()),
            provider=self.provider,
            output_dir=target_dir / f"lookback-{len(base.verification_pairs)}",
            reasoning_effort=reasoning_effort,
            high_intensity=high_intensity,
            cancelled=cancelled,
        )
        ai_out = _AiBrokerSynthesis.model_validate(routed.result)
        dimension_notes = tuple(dict.fromkeys(
            n for note in ai_out.dimension_notes if (n := cited_note(note, len(evidence)))
        ))
        divergence = cited_note(ai_out.divergence_note, len(evidence), peer_groups=peer_groups)
        merged_limits = tuple(dict.fromkeys([*ai_out.limitations, *base.limitations]))
        return base.model_copy(update={
            "headline": cited_note(ai_out.headline, min(6, len(evidence))) or base.headline,
            "dimension_notes": dimension_notes[:3],
            "divergence_note": divergence,
            "limitations": merged_limits,
            "generation_mode": "ai_synthesized",
            "model_calls": routed.model_calls,
            "cached": routed.cached,
            "reasoning_effort": routed.reasoning_effort,
        })

    def update_with_new_disclosure(
        self,
        run_id: str,
        company: str,
        prior_report: BrokerThesisLookbackReport,
        claims: Sequence[BrokerClaimItem],
        previous_disclosures: Sequence[PeriodFinancialSnapshot],
        current_disclosures: Sequence[PeriodFinancialSnapshot],
        *,
        new_events: Sequence[DisclosureEvent] = (),
        broker_risks: Sequence[tuple[str, str]] = (),
        stock_code: str = "",
        cutoff: str = "",
        use_ai: bool = True,
        output_dir: Path | None = None,
        cancelled: Callable[[], bool] | None = None,
    ) -> BrokerThesisLookbackReport:
        """Incrementally refresh lookback when a new filing/announcement arrives, reusing unaffected judgments."""
        prev_docs = [
            SourceDocDescriptor(
                doc_id=d.document_id or d.period,
                source_sha256=d.source_sha256 or d.period,
                kind="disclosure",
                report_period=d.period,
                published_at=d.published_at,
                topics=("整体业绩",),
            )
            for d in previous_disclosures
        ]
        curr_docs = [
            SourceDocDescriptor(
                doc_id=d.document_id or d.period,
                source_sha256=d.source_sha256 or d.period,
                kind="disclosure",
                report_period=d.period,
                published_at=d.published_at,
                topics=("整体业绩",),
            )
            for d in current_disclosures
        ]
        for ev in new_events:
            curr_docs.append(SourceDocDescriptor(
                doc_id=ev.event_id,
                source_sha256=ev.event_id,
                kind="disclosure",
                report_period=ev.period,
                published_at=ev.published_at,
                topics=(ev.dimension or "catalyst_event",),
            ))

        prior_judgments = [
            PriorJudgmentRecord(
                judgment_id=p.pair_id,
                topic=p.dimension,
                target_periods=(p.left_claim.target_period,) if p.left_claim.target_period else (),
                evidence_doc_ids=tuple(
                    x for x in (p.left_claim.document_id, p.right_disclosure.document_id if p.right_disclosure else "") if x
                ),
                payload=p.model_dump(mode="json"),
            )
            for p in prior_report.verification_pairs
        ]

        plan = plan_incremental_update(prev_docs, curr_docs, prior_judgments)
        # The disclosure diff cannot see a newly selected broker, a corrected observation or a new cutoff.
        previous = {p.left_claim.claim_id: p.left_claim for p in prior_report.verification_pairs}
        current = {c.claim_id: c for c in claims}
        if (
            previous != current or cutoff != prior_report.cutoff
            or prior_report.scope_audit.get("version") != 1
            or company != prior_report.company or stock_code != prior_report.stock_code
            or _aggregate_shared_risks(broker_risks) != prior_report.shared_risk_factors
            or prior_report.outline_prompt_version != select_research_outline("broker_thesis_tracker").prompt_version
        ):
            plan = plan.model_copy(update={
                "rebuild_final_prose": True,
                "reused_judgment_ids": (),
                "impacted_judgment_ids": tuple(j.judgment_id for j in prior_judgments),
            })
        prev_period_set = {d.period for d in previous_disclosures}
        newly_added = [d for d in current_disclosures if d.period not in prev_period_set]
        alerts = flag_judgments_for_new_disclosure(
            prior_report,
            new_disclosures=newly_added,
            new_events=new_events,
            all_disclosures=current_disclosures,
        )

        if not plan.rebuild_final_prose and not alerts:
            return prior_report.model_copy(update={
                "cached": True,
                "model_calls": 0,
                "incremental_report": {
                    "run_id": run_id,
                    "reused_doc_ids": list(plan.reused_doc_ids),
                    "reused_judgment_ids": list(plan.reused_judgment_ids),
                    "new_or_changed_doc_ids": [],
                    "model_calls_made": 0,
                },
            })

        if self.cache is None:
            refreshed = self.generate(
                company,
                claims,
                current_disclosures,
                stock_code=stock_code,
                cutoff=cutoff,
                new_events=new_events,
                broker_risks=broker_risks,
                use_ai=False,
            )
            return refreshed.model_copy(update={
                "revision_alerts": alerts,
                "incremental_report": plan.model_dump(mode="json"),
            })

        engine = IncrementalUpdateEngine(self.cache)
        disc_by_id = {(d.document_id or d.period): d for d in current_disclosures}

        def extract_fn(doc_id: str):
            d = disc_by_id.get(doc_id)
            return (d.model_dump(mode="json") if d is not None else {"event_id": doc_id}), True

        def judge_fn(jid: str, _exts: dict):
            return {"refreshed": jid}, True

        def prose_fn(_exts: dict, _juds: dict):
            rev = self.generate(
                company,
                claims,
                current_disclosures,
                stock_code=stock_code,
                cutoff=cutoff,
                new_events=new_events,
                broker_risks=broker_risks,
                use_ai=use_ai,
                output_dir=output_dir,
                cancelled=cancelled,
            )
            return rev.model_dump(mode="json"), rev.cached

        out, inc_report = engine.execute(
            run_id,
            plan,
            prior_extractions={d.doc_id: {"reused": True} for d in prev_docs},
            prior_judgments={j.judgment_id: j.payload for j in prior_judgments},
            prior_prose=prior_report.model_dump(mode="json"),
            extract_fn=extract_fn,
            judge_fn=judge_fn,
            prose_fn=prose_fn,
            cancelled=cancelled,
        )
        final_report = BrokerThesisLookbackReport.model_validate(out["final_prose"])
        return final_report.model_copy(update={
            "revision_alerts": alerts,
            "incremental_report": inc_report.model_dump(mode="json"),
        })


def build_lookback_from_snapshot(
    snapshot: dict[str, Any],
    *,
    include_ratings_and_risks: bool = False,
) -> BrokerThesisLookbackReport:
    """Convenience one-call builder from an archived RunArchive comprehensive snapshot."""
    company_info = (snapshot.get("analysis_spec") or {}).get("company") or snapshot.get("company") or {}
    company_name = (
        company_info.get("name") or company_info.get("short_name")
        if isinstance(company_info, dict) else str(company_info or "目标公司")
    ) or "目标公司"
    stock_code = str(company_info.get("code") or "") if isinstance(company_info, dict) else ""
    cutoff = str(snapshot.get("cutoff") or (snapshot.get("analysis_spec") or {}).get("cutoff") or "")
    claims = broker_claims_from_snapshot(snapshot, include_ratings_and_risks=include_ratings_and_risks)
    disclosures = period_snapshots_from_financial_result(snapshot)
    risks = _scoped_snapshot_risks(snapshot)
    return build_deterministic_lookback(
        company_name,
        claims,
        disclosures,
        stock_code=stock_code,
        cutoff=cutoff,
        broker_risks=risks,
    )


def _scoped_snapshot_risks(snapshot: dict[str, Any]) -> list[tuple[str, str]]:
    risks: list[tuple[str, str]] = []
    for obs in (snapshot.get("research_synthesis") or {}).get("observations") or []:
        if isinstance(obs, dict) and obs.get("nature") == "risk" and obs.get("metric") == "风险事项":
            inst = str(obs.get("institution") or "").strip()
            stmt = str(obs.get("statement") or "").strip()
            if (inst and len(stmt) >= 5 and not _NOISE_STMT_RE.search(stmt)
                    and classify_snapshot_observation(snapshot, obs)[0] == "target"):
                risks.append((inst, stmt))
    return risks


def screen_archived_lookback(snapshot: dict[str, Any]) -> dict[str, Any]:
    """Project an older run without editing its frozen evidence or reusing stale AI references."""
    saved = snapshot.get("broker_thesis_lookback") or {}
    if not isinstance(saved, dict) or not saved:
        return {}
    company, stock_code, _ = _issuer(snapshot)
    cutoff = str(snapshot.get("cutoff") or (snapshot.get("analysis_spec") or {}).get("cutoff")
                 or saved.get("cutoff") or "")
    if not company and not stock_code:
        return dict(saved)
    if ((saved.get("scope_audit") or {}).get("version") == 1
            and saved.get("company") == company and saved.get("stock_code") == stock_code
            and saved.get("cutoff") == cutoff):
        return dict(saved)
    cutoff_dt = _parse_date(cutoff)
    candidates: list[BrokerClaimItem] = []
    original: dict[str, JudgmentVerificationPair] = {}
    invalid = 0
    for row in saved.get("verification_pairs") or ():
        try:
            pair = JudgmentVerificationPair.model_validate(row)
        except ValueError:
            invalid += 1
            continue
        c = pair.left_claim
        day = _parse_date(c.published_at)
        if cutoff_dt and day and day > cutoff_dt:
            continue
        page = re.search(r"[#&]page=(\d+)", c.click_target)
        scope, reason = classify_snapshot_observation(snapshot, {
            "document_id": c.document_id, "title": c.title, "subject": c.subject,
            "quote": {"text": c.quote_text, "page": int(page.group(1)) if page else None},
        })
        candidates.append(c.model_copy(update={"scope_status": scope, "scope_reason": reason}))
        original[c.claim_id] = pair
    kept, audit = _screen_claims(company, stock_code, candidates)
    if invalid:
        for field in ("input_count", "uncertain_count", "excluded_count"):
            audit[field] += invalid
        audit["reasons"]["历史核验记录不完整"] = invalid
    pairs = []
    for c in kept:
        pair = original[c.claim_id]
        right = pair.right_disclosure
        claim_day = _parse_date(c.published_at)
        actual_day = _parse_date(right.published_at) if right else None
        period_end = _period_end_date(right.period) if right else None
        # A period label, an interim update, and an unlocated number cannot
        # independently validate an accomplished forecast in an old archive.
        if (c.date_conflict or not claim_day or c.comparison_blocked
                or (right and (not actual_day or actual_day <= claim_day or (cutoff_dt and actual_day > cutoff_dt)))
                or (actual_day and period_end and actual_day < period_end)
                or (pair.status not in {"pending_observation", "not_comparable"}
                    and (not right or not c.target_period or right.period != c.target_period
                         or right.actual_value is None))):
            pair, _ = _verify_single_claim(c, (), cutoff=cutoff_dt)
        else:
            pair = pair.model_copy(update={"left_claim": c})
        pairs.append(pair)
    # Historical risk summaries have no per-quote document ids. Reconstruct
    # only those that can be traced to issuer-specific source observations.
    risks = _scoped_snapshot_risks(snapshot)
    projected = _assemble_lookback(
        company or "目标公司", stock_code, cutoff, pairs, audit, [], risks,
        linked_periods=tuple(saved.get("linked_review_periods") or ()),
    )
    return projected.model_dump(mode="json")
