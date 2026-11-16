"""Deterministic financial readings from already verified source-bound observations.

This module never extracts new amounts or upgrades unresolved observations. A conclusion
describes listed numbers, and separates those facts from causal questions and missing data.
"""
from __future__ import annotations

import hashlib
import html
import json
from datetime import date
from decimal import ROUND_HALF_UP, Context, Decimal, localcontext
from pathlib import Path
from typing import Literal

from viewpoint_archive._financial_exports import metric_label
from viewpoint_archive._financial_periods import CalendarInterval
from viewpoint_archive._financial_values import (
    Arithmetic,
    BoundValue,
    EvidencePiece,
    FinancialValue,
    PositiveRatio,
    compare_values,
)
from viewpoint_archive.domain import Record
from viewpoint_archive.financial_dimensions import FinancialDimensions

METRICS = ("revenue", "total_revenue", "parent_profit", "parent_profit_ex_nonrecurring", "operating_cash_flow")
METHOD_SOURCES = (
    ("CFA Institute · 财务分析技术", "https://www.cfainstitute.org/insights/professional-learning/refresher-readings/2026/financial-analysis-techniques"),
    ("SEC · 如何阅读年报", "https://www.sec.gov/answers/reada10k.htm"),
    ("IFRS · 中期财务报告", "https://www.ifrs.org/issued-standards/list-of-standards/ias-34-interim-financial-reporting/"),
)


def rules_digest() -> str:
    return hashlib.sha256(Path(__file__).read_bytes()).hexdigest()


class ComparisonConclusion(Record):
    status: Literal["calculated", "not_comparable", "needs_evidence"]
    title: str
    conclusion: str
    basis: str
    next_checks: tuple[str, ...]


class MetricComparison(Record):
    metric: str
    result: ComparisonConclusion
    prior: BoundValue | None = None
    current: BoundValue | None = None
    arithmetic: Arithmetic | None = None
    unresolved_observations: int = 0


class AnalysisAngle(Record):
    name: str
    status: Literal["observed", "needs_evidence"]
    conclusion: str
    observation_ids: tuple[str, ...] = ()
    next_checks: tuple[str, ...]


class InsightInput(Record):
    name: str
    metric: str
    period: Literal["prior", "current"]
    amount_cny: Decimal
    observation_id: str
    pdf_sha256: str
    filing_id: str
    interval: CalendarInterval
    scope: str
    currency: str
    original_scale: str
    adjustment: str
    attribution: str
    source_ids: tuple[str, ...]
    physical_pages: tuple[int, ...]
    evidence: tuple[EvidencePiece, ...]


class InsightCheck(Record):
    dimension: str
    state: Literal["passed", "refused"]
    detail: str


class DecimalCalculation(Record):
    name: str
    formula: str
    inputs: dict[str, Decimal]
    result: Decimal
    unit: Literal["percent", "percentage_points", "multiple", "CNY"]
    display_value: str
    precision: int
    rounding: str = "ROUND_HALF_UP; display only: 2 decimal places"


class FinancialInsight(Record):
    key: str
    name: str
    status: Literal["calculated", "not_comparable", "needs_evidence"]
    signal: Literal["improving", "pressured", "diverging", "stable", "unavailable"]
    conclusion: str
    business_meaning: str
    inputs: tuple[InsightInput, ...]
    checks: tuple[InsightCheck, ...]
    calculations: tuple[DecimalCalculation, ...] = ()
    limitations: tuple[str, ...] = ()
    observation_ids: tuple[str, ...] = ()


class FinancialAnalysis(Record):
    schema_version: Literal["financial-analysis-v1"] = "financial-analysis-v1"
    filing_id: str
    verification_receipt_id: str
    rules_sha256: str
    source_review: dict
    comparisons: tuple[MetricComparison, ...]
    angles: tuple[AnalysisAngle, ...]
    insights: tuple[FinancialInsight, ...] = ()
    dimensions: FinancialDimensions | None = None
    project_model_calls: int = 0
    scope: str = "解释已核验的同披露原格：比较对应期间金额，并按匹配期间、主体与单位计算财务比率；变化原因、持续性和投资价值仍需独立证据。"


_RESTATED_LIMIT = ("采用本报告调整后的上期比较列；原金额与调整标记保留，"
                   "不代表旧原件跨版本冲突已解除，也不代表经营范围或内生增长已独立证明。")


def _restated_inputs(values, dimensions):
    """Match projected values back to complete source proofs before bridging flags."""
    if (dimensions is None or not values
            or {getattr(value, "adjustment", None) for value in values} != {"not_stated", "restated"}):
        return ()
    from .financial_dimensions import DimensionValue
    from .financial_interpretation import same_disclosure_restated_comparison

    matched = []
    fields = ("filing_id", "observation_id", "pdf_sha256", "metric", "raw_value", "original_decimal",
              "amount_cny", "scale", "currency", "scope", "adjustment", "row", "evidence")
    try:
        for value in values:
            candidates = [v for v in dimensions.values if v.observation_id == value.observation_id]
            if len(candidates) != 1 or not isinstance(value, BoundValue):
                return ()
            source = DimensionValue.model_validate(candidates[0].model_dump(mode="python"))
            if (any(getattr(source, field) != getattr(value, field) for field in fields)
                    or source.temporal != "duration" or (source.start, source.end) !=
                    (value.interval.start, value.interval.end)
                    or source.filing_id != dimensions.filing_id or source.pdf_sha256 != dimensions.pdf_sha256):
                return ()
            matched.append(source)
        if not same_disclosure_restated_comparison(matched, dimensions.filing_id, dimensions.pdf_sha256):
            return ()
    except (TypeError, ValueError, KeyError, IndexError):
        return ()
    return tuple(matched)


def _compare_disclosed_values(left, right, dimensions=None):
    """Keep frozen comparison rules; permit only an independently proven bridge."""
    outcome = compare_values(left, right)
    if isinstance(outcome, Arithmetic) or not _restated_inputs((left, right), dimensions):
        return outcome
    # The issuer explicitly declares the prior column restated. Normalize only
    # the arithmetic checker after replaying that proof; saved inputs and their
    # original flags stay unchanged. Its same-row, scope, scale, source and period
    # checks still apply, including refusal of columns taken from another table.
    outcome = compare_values(left.model_copy(update={"adjustment": "restated"}),
                             right.model_copy(update={"adjustment": "restated"}))
    return outcome.model_copy(update={"limitation": _RESTATED_LIMIT}) if isinstance(outcome, Arithmetic) else outcome


def comparison_conclusion(values, outcome, *, dimensions=None) -> ComparisonConclusion:
    if not isinstance(outcome, Arithmetic) or len(values) != 2:
        detail = getattr(outcome, "detail", "两侧有效观测尚未齐全")
        return ComparisonConclusion(status="not_comparable", title="比较条件未满足",
            conclusion="本次无法给出有效的金额变化结论：" + detail + "。",
            basis="未将缺失、空白或口径冲突当作零值。",
            next_checks=("补齐或确认两侧原格、列头、期间、主体、币种尺度和调整口径。",))
    left, right = values
    # Recompute the proof rather than trusting a caller-supplied outcome or direction.
    verified = _compare_disclosed_values(left, right, dimensions)
    if verified != outcome:
        raise ValueError("结论所用金额与算术证明不一致")
    name = metric_label(left.metric)
    delta = outcome.difference_cny
    direction = "增加" if delta > 0 else "减少" if delta < 0 else "未变"
    amount = f"{delta.copy_abs():,} 元" if delta else ""
    sentence = f"{right.interval.start.year} 年对应期间的{name}较 {left.interval.start.year} 年{direction}{amount}"
    if isinstance(outcome.ratio, PositiveRatio):
        sentence += f"，列示变化率 {outcome.ratio.display_percent}%"
    else:
        sentence += "；基期为零或负数，未按普通增长率表达"
    if left.metric in {"parent_profit", "parent_profit_ex_nonrecurring"}:
        if left.amount_cny < 0 < right.amount_cny:
            sentence += "，列示金额由亏损转为盈利"
        elif right.amount_cny < 0 < left.amount_cny:
            sentence += "，列示金额由盈利转为亏损"
        elif left.amount_cny < 0 and right.amount_cny < 0:
            sentence += "，亏损" + ("收窄" if delta > 0 else "扩大" if delta < 0 else "持平")
    if left.metric == "operating_cash_flow":
        checks = ("结合应收、存货、应付及其他经营往来核查现金流变化。", "核查是否受一次性收付款、季节性或合并范围变化影响。")
    elif left.metric == "parent_profit_ex_nonrecurring":
        checks = ("对照归母净利润及非经常性损益明细核查利润来源。",)
    elif left.metric == "parent_profit":
        checks = ("核查扣非利润、成本费用、税率、少数股东损益及合并范围。",)
    else:
        checks = ("结合分部、销量价格、汇率及并购范围说明收入变化。",)
    restated = bool(_restated_inputs((left, right), dimensions))
    return ComparisonConclusion(status="calculated", title=f"{name}列示金额{direction}",
        conclusion=("按本报告调整后的上期比较列，" if restated else "") + sentence + "。",
        basis=_RESTATED_LIMIT if restated else "同一披露同一行的对应年度金额；经济可比性和原因仍待附注核查。",
        next_checks=checks)


def _target(filing_id: str) -> tuple[date, date]:
    period = filing_id.split("-")[-1]
    year = int(period[:4])
    month, day = {"FY": (12, 31), "H1": (6, 30), "Q1": (3, 31), "Q3": (9, 30)}[period[4:]]
    return date(year, 1, 1), date(year, month, day)


def _metric(values, filing_id: str, metric: str, dimensions=None) -> MetricComparison:
    relevant = [v for v in values if v.filing_id == filing_id and v.metric == metric]
    bound = [v for v in relevant if isinstance(v, BoundValue) and v.scope == "consolidated"]
    start, end = _target(filing_id)
    pairs, refused = [], []
    for current in bound:
        if (current.interval.start, current.interval.end) != (start, end):
            continue
        for prior in bound:
            outcome = _compare_disclosed_values(prior, current, dimensions)
            if isinstance(outcome, Arithmetic):
                pairs.append((prior, current, outcome))
            elif (prior.interval.start == start.replace(year=start.year - 1)
                    and prior.interval.end == end.replace(year=end.year - 1)
                    and prior.row.table_id == current.row.table_id and prior.row.row_id == current.row.row_id):
                refused.append(outcome)
    unresolved = sum(not isinstance(v, BoundValue) for v in relevant)
    if not pairs:
        if refused:
            details = "；".join(sorted({r.detail for r in refused}))
            for code, label in (("adjustment", "调整口径"), ("scale", "单位尺度"), ("currency", "币种"),
                                ("metric", "指标"), ("scope", "报表主体")):
                details = details.replace(code, label)
            return MetricComparison(metric=metric, unresolved_observations=unresolved,
                result=ComparisonConclusion(status="not_comparable", title=f"{metric_label(metric)}口径未一致",
                    conclusion="已找到对应期间的同行金额，但本次不能直接比较：" + details + "。",
                    basis="没有将调整前、调整后或其他不一致口径混用。",
                    next_checks=("核查对应调整、重述及口径说明后，再选择可比的金额列。",)))
        missing = []
        for attribute, label in (("interval", "期间"), ("scope", "报表主体"), ("scale", "单位尺度"),
                                 ("currency", "币种"), ("row", "原格行结构")):
            if any(getattr(v, attribute, None) is None for v in relevant):
                missing.append(label)
        gap = "；主要待证项目：" + "、".join(missing) if missing else "；合并表对应年度原格仍需核验"
        return MetricComparison(metric=metric, unresolved_observations=unresolved,
            result=ComparisonConclusion(status="needs_evidence", title=f"{metric_label(metric)}比较依据不足",
                conclusion="当前已核验观测中没有完整的合并报表对应年度同行金额对，暂不判断增减。",
                basis=f"发现 {len(relevant)} 条该指标观测，其中 {unresolved} 条尚未完成绑定{gap}。未据此认定原财报未披露。",
                next_checks=("定位本期及上年同期合并表原格，补齐单位、期间、主体和调整口径。",)))
    # Agreeing duplicate rows are retained in the evidence bundle, never added together.
    signatures = {(a.amount_cny, b.amount_cny, a.adjustment, a.interval, b.interval) for a, b, _ in pairs}
    if len(signatures) != 1:
        return MetricComparison(metric=metric, unresolved_observations=unresolved,
            result=ComparisonConclusion(status="not_comparable", title=f"{metric_label(metric)}存在多个候选口径",
                conclusion="已绑定候选金额或调整口径不一致，暂不自动选择其中一组。",
                basis="不同候选保留为独立来源，没有合并或平均。",
                next_checks=("核对重述、调整前后及摘要与主表差异，再明确本次比较口径。",)))
    a, b, outcome = sorted(pairs, key=lambda p: (p[0].observation_id, p[1].observation_id))[0]
    return MetricComparison(metric=metric, prior=a, current=b, arithmetic=outcome,
        unresolved_observations=unresolved, result=comparison_conclusion((a, b), outcome, dimensions=dimensions))


def _insight_input(value: BoundValue, period: Literal["prior", "current"]) -> InsightInput:
    return InsightInput(name=f"{value.metric}_{period}", metric=value.metric, period=period,
        amount_cny=value.amount_cny, observation_id=value.observation_id, pdf_sha256=value.pdf_sha256,
        filing_id=value.filing_id, interval=value.interval, scope=value.scope, currency=value.currency,
        original_scale=value.scale, adjustment=value.adjustment,
        attribution="归属于母公司股东" if value.metric in {"parent_profit", "parent_profit_ex_nonrecurring"}
                    else "合并集团", source_ids=tuple(dict.fromkeys(p.id for p in value.evidence)),
        physical_pages=tuple(sorted({p.physical_page for p in value.evidence})), evidence=value.evidence)


def _finish_insight(data: dict) -> FinancialInsight:
    return FinancialInsight(**data)


def _insight_context(key, name, metrics, by_metric, dimensions=None):
    comparisons = tuple(by_metric[m] for m in metrics)
    inputs = tuple(_insight_input(value, period) for c in comparisons
                   for period, value in (("prior", c.prior), ("current", c.current)) if value is not None)
    data = {"key": key, "name": name, "status": "calculated", "signal": "stable",
            "conclusion": "", "business_meaning": "", "inputs": inputs, "checks": (),
            "calculations": (), "limitations": (),
            "observation_ids": tuple(dict.fromkeys(v.observation_id for v in inputs))}
    missing = [c for c in comparisons if c.arithmetic is None or c.prior is None or c.current is None]
    checks = [InsightCheck(dimension="required_metric_pairs", state="refused" if missing else "passed",
        detail="；".join(c.result.title for c in missing) if missing else "所需指标均有独立同表同行的年度金额对")]
    if missing:
        data.update(status="not_comparable" if any(c.result.status == "not_comparable" for c in missing)
                    else "needs_evidence", signal="unavailable", checks=tuple(checks),
                    conclusion=f"{name}暂不可计算：" + "、".join(metric_label(c.metric) for c in missing)
                               + "缺少合格金额对。",
                    business_meaning="缺口仅影响这一跨指标维度；其他已算出的金额变化和比重结论继续成立。")
        return _finish_insight(data)
    for c in comparisons:
        if _compare_disclosed_values(c.prior, c.current, dimensions) != c.arithmetic:
            raise ValueError("跨指标研判的原始年度比较证明不一致")
    values = tuple(v for c in comparisons for v in (c.prior, c.current))
    same_source = len({(v.filing_id, v.pdf_sha256) for v in values}) == 1
    same_intervals = all((a.interval.start, a.interval.end) == (b.interval.start, b.interval.end)
        for c in comparisons[1:] for a, b in ((comparisons[0].prior, c.prior),
                                             (comparisons[0].current, c.current)))
    restated = bool(_restated_inputs(values, dimensions))
    tests = (
        ("same_disclosure", same_source, "同一披露编号与原PDF散列"),
        ("same_reporting_intervals", same_intervals, "各指标本期、上期起止日期分别一致；未混用单季与累计"),
        ("same_statement_scope", all(v.scope == "consolidated" for v in values), "均来自合并报表"),
        ("same_currency", len({v.currency for v in values}) == 1, "币种一致"),
        ("same_adjustment", len({v.adjustment for v in values}) == 1 or restated,
         "同一原件、同一重述声明且各指标均为明确调整后上期列" if restated else "各原表列的调整标记一致"),
    )
    checks.extend(InsightCheck(dimension=dimension, state="passed" if okay else "refused", detail=detail)
                  for dimension, okay, detail in tests)
    checks.append(InsightCheck(dimension="normalized_scale", state="passed",
        detail="使用各自原单位已精确换算的人民币元金额；跨指标不直接相除原尺度数值"))
    data["checks"] = tuple(checks)
    if any(not okay for _, okay, _ in tests):
        failed = "、".join(detail for _, okay, detail in tests if not okay)
        data.update(status="not_comparable", signal="unavailable",
                    conclusion=f"{name}暂不可组合：未满足{failed}。",
                    business_meaning="各指标自己的年度比较仍独立保留，本次不把不同口径组合成比率。")
        return _finish_insight(data)
    if all(v.adjustment == "not_stated" for v in values):
        data["limitations"] = ("各原表调整状态均未声明，保留为未声明；列示比例不证明并购、重述等经济口径已可比。",)
    elif restated:
        data["limitations"] = (_RESTATED_LIMIT,)
    return data


def _positive_denominators(data, values, label):
    okay = all(value.amount_cny > 0 for value in values)
    data["checks"] += (InsightCheck(dimension="positive_denominators", state="passed" if okay else "refused",
        detail=f"两期{label}均大于零" if okay else f"至少一期{label}为零或负数，不作普通财务比率解释"),)
    if not okay:
        data.update(status="not_comparable", signal="unavailable",
            conclusion=f"{data['name']}暂不提供：至少一期{label}为零或负数。",
            business_meaning="保留原金额及增减、盈亏方向；不以负分母或补零得到误导性比率。")
        return _finish_insight(data)
    return None


def _calculation(name, formula, inputs, result, unit, precision):
    rounded = result.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    if not rounded:
        rounded = rounded.copy_abs()
    return DecimalCalculation(name=name, formula=formula, inputs=inputs, result=result, unit=unit,
                              display_value=format(rounded, "f"), precision=precision)


def _display(number):
    rounded = number.copy_abs().quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    return "不足0.01" if number and not rounded else format(rounded, "f")


def _growth_insight(by_metric, dimensions=None):
    data = _insight_context("growth_linkage", "收入与归母利润增长联动",
                            ("revenue", "parent_profit"), by_metric, dimensions)
    if isinstance(data, FinancialInsight):
        return data
    revenue, profit = by_metric["revenue"], by_metric["parent_profit"]
    refused = _positive_denominators(data, (revenue.prior, profit.prior), "增长基期金额")
    if refused:
        return refused
    precision = max(64, revenue.arithmetic.precision, profit.arithmetic.precision)
    with localcontext(Context(prec=precision, rounding=ROUND_HALF_UP)):
        growth = {}
        calculations = []
        for c in (revenue, profit):
            old, new = c.prior.amount_cny, c.current.amount_cny
            result = (new - old) / old * 100
            growth[c.metric] = result
            calculations.append(_calculation(f"{c.metric}_growth_percent",
                f"({c.metric}_current - {c.metric}_prior) / {c.metric}_prior * 100",
                {f"{c.metric}_prior": old, f"{c.metric}_current": new}, result, "percent", precision))
        gap = growth["parent_profit"] - growth["revenue"]
        calculations.append(_calculation("profit_less_revenue_growth_pp",
            "parent_profit_growth_percent - revenue_growth_percent", {
                "parent_profit_growth_percent": growth["parent_profit"],
                "revenue_growth_percent": growth["revenue"]}, gap, "percentage_points", precision))
        r, p = growth["revenue"], growth["parent_profit"]
        if r >= 0 > p:
            signal, meaning = "diverging", "收入增长而归母利润下降，收入与股东盈利方向分化，利润传导承压。"
        elif p >= 0 > r:
            signal, meaning = "diverging", "收入收缩而归母利润改善，股东盈利表现强于收入端，增长来源出现分化。"
        elif gap > 0:
            signal = "improving"
            meaning = ("归母利润增幅高于收入，股东盈利相对收入扩张更快。" if p >= 0 else
                       "归母利润降幅小于收入，股东盈利相对收入更抗压。")
        elif gap < 0:
            signal = "pressured"
            meaning = ("收入增长向归母利润的传导偏弱，股东盈利扩张速度承压。" if r >= 0 else
                       "归母利润降幅大于收入，股东盈利相对收入承压。")
        else:
            signal, meaning = "stable", "归母利润与收入按相同列示速度变化，二者的相对增长保持稳定。"
        relation = f"领先{_display(gap)}个百分点" if gap > 0 else (
            f"落后{_display(gap)}个百分点" if gap < 0 else "与收入变化率持平")
        data.update(signal=signal, calculations=tuple(calculations),
            conclusion=f"营业收入变化率{r:.2f}%，归母净利润变化率{p:.2f}%；归母利润变化率{relation}。",
            business_meaning=meaning, limitations=(*data["limitations"],
                "联动方向由金额直接算出；成本、价格、税率及非经常项目各自的贡献尚未拆分。"))
    return _finish_insight(data)


def _ratio_insight(by_metric, *, key, name, numerator, denominator, reference=False, dimensions=None):
    data = _insight_context(key, name, (numerator, denominator), by_metric, dimensions)
    if isinstance(data, FinancialInsight):
        return data
    n, d = by_metric[numerator], by_metric[denominator]
    refused = _positive_denominators(data, (d.prior, d.current), metric_label(denominator))
    if refused:
        return refused
    precision = max(64, n.arithmetic.precision, d.arithmetic.precision)
    multiplier = Decimal(1 if reference else 100)
    with localcontext(Context(prec=precision, rounding=ROUND_HALF_UP)):
        ratios, calculations = [], []
        for period in ("prior", "current"):
            a, b = getattr(n, period).amount_cny, getattr(d, period).amount_cny
            ratio = a / b * multiplier
            ratios.append(ratio)
            calculations.append(_calculation(f"{key}_{period}",
                f"{numerator}_{period} / {denominator}_{period}" + ("" if reference else " * 100"),
                {f"{numerator}_{period}": a, f"{denominator}_{period}": b}, ratio,
                "multiple" if reference else "percent", precision))
        old, new = ratios
        change = new - old
        calculations.append(_calculation(f"{key}_change", f"{key}_current - {key}_prior",
            {f"{key}_prior": old, f"{key}_current": new}, change,
            "multiple" if reference else "percentage_points", precision))
        signal = "improving" if change > 0 else "pressured" if change < 0 else "stable"
        movement = f"提高{_display(change)}" if change > 0 else (
            f"下降{_display(change)}" if change < 0 else "保持不变")
        unit, change_unit = ("倍", "倍") if reference else ("%", "个百分点")
        conclusion = f"{name}由{old:.2f}{unit}变为{new:.2f}{unit}，{movement}"
        conclusion += (change_unit if change else "") + "。"
        limitations = list(data["limitations"])
        if key == "parent_profit_revenue_share":
            meaning = ("每单位营业收入对应的归母利润比重改善。" if change > 0 else
                       "每单位营业收入对应的归母利润比重下降，股东盈利转化承压。" if change < 0 else
                       "营业收入对应的归母利润比重保持稳定。")
            limitations.append("分子是归母净利润，分母是合并营业收入；该比重不称为合并净利率。")
        elif key == "cash_revenue_ratio":
            meaning = ("营业收入对应的经营现金净流量比例改善，经营现金转化表现走强。" if change > 0 else
                       "营业收入对应的经营现金净流量比例下降，经营现金转化表现承压。" if change < 0 else
                       "营业收入对应的经营现金净流量比例保持稳定。")
            if n.current.amount_cny < 0:
                meaning += "本期经营现金仍为净流出。"
            limitations.append("经营现金流并非销售收现；该比值不是回款率，不能单独定位现金变化原因。")
        elif key == "cash_parent_profit_multiple":
            meaning = ("合并经营现金流相对归母利润的参考倍数提高。" if change > 0 else
                       "合并经营现金流相对归母利润的参考倍数下降，现金形成相对利润承压。" if change < 0 else
                       "合并经营现金流相对归母利润的参考倍数保持稳定。")
            if n.arithmetic.difference_cny < 0 < d.arithmetic.difference_cny:
                signal = "diverging"
                conclusion = "经营现金流下降而归母净利润增长，现金与利润背离；" + conclusion
                meaning = "归母利润扩张未伴随经营现金流扩张，现金与利润表现分化，现金形成相对利润承压。"
            elif d.arithmetic.difference_cny < 0 < n.arithmetic.difference_cny:
                signal = "diverging"
                conclusion = "经营现金流增加而归母净利润下降，现金与利润方向分化；" + conclusion
            limitations.append("分子为含少数股东业务的合并经营现金流，分母仅为归母利润，归属范围不同；"
                               "只作参考倍数，不据此认定盈利质量、回款变化或舞弊。")
        else:
            meaning = ("扣非归母利润相对归母利润的权重提高。" if change > 0 else
                       "扣非归母利润相对归母利润的权重下降，利润构成向非经常项目倾斜。" if change < 0 else
                       "扣非归母利润相对归母利润的权重保持稳定。")
            if n.current.amount_cny < 0:
                meaning += "本期扣非归母利润为负，列示归母盈利由净正非经常项目支撑。"
            elif new > 100:
                meaning += "本期扣非金额超过归母利润，净非经常项目对列示归母利润构成拖累。"
            limitations.append("扣非与归母比例可为负或超过100%；它是金额比率，不是必在0至100%的组成占比，"
                               "也不单独证明利润可持续性。")
        data.update(signal=signal, conclusion=conclusion, business_meaning=meaning,
                    calculations=tuple(calculations), limitations=tuple(limitations))
    return _finish_insight(data)


def financial_insights(comparisons: tuple[MetricComparison, ...], dimensions=None) -> tuple[FinancialInsight, ...]:
    """Localize missing evidence to its dimension; derive five source-bound automatic readings."""
    by = {c.metric: c for c in comparisons}
    if set(METRICS) - set(by):
        raise ValueError("跨指标分析需要保留五类原始比较及其缺口状态")
    return (_growth_insight(by, dimensions),
        _ratio_insight(by, key="parent_profit_revenue_share", name="归母净利润占营业收入比重",
                       numerator="parent_profit", denominator="revenue", dimensions=dimensions),
        _ratio_insight(by, key="cash_revenue_ratio", name="经营现金流与营业收入比例",
                       numerator="operating_cash_flow", denominator="revenue", dimensions=dimensions),
        _ratio_insight(by, key="cash_parent_profit_multiple", name="经营现金流/归母利润参考倍数",
                       numerator="operating_cash_flow", denominator="parent_profit", reference=True, dimensions=dimensions),
        _ratio_insight(by, key="recurring_parent_profit_share", name="扣非归母利润与归母利润比例",
                       numerator="parent_profit_ex_nonrecurring", denominator="parent_profit", dimensions=dimensions))


def analyze_filing(values: tuple[FinancialValue, ...], filing_id: str, receipt_id: str,
                   source_review: dict | None = None, dimensions: FinancialDimensions | None = None) -> FinancialAnalysis:
    comparisons = tuple(_metric(values, filing_id, metric, dimensions) for metric in METRICS)
    by_metric = {c.metric: c for c in comparisons}
    revenue, profit, cash = (by_metric[m] for m in ("revenue", "parent_profit", "operating_cash_flow"))
    angles = []
    for name, comparison in (("收入增长", revenue), ("利润变化", profit), ("经营现金流", cash)):
        ids = tuple(v.observation_id for v in (comparison.prior, comparison.current) if v)
        angles.append(AnalysisAngle(name=name, status="observed" if ids else "needs_evidence",
            conclusion=comparison.result.conclusion, observation_ids=ids, next_checks=comparison.result.next_checks))
    if revenue.arithmetic and profit.arithmetic and all(isinstance(c.arithmetic.ratio, PositiveRatio)
                                                       for c in (revenue, profit)):
        a, b = revenue, profit
        compatible = all(getattr(x, field) == getattr(y, field)
            for x, y in ((a.prior, b.prior), (a.current, b.current))
            for field in ("filing_id", "pdf_sha256", "scope", "interval", "currency", "adjustment"))
        if compatible:
            relation = ("快于" if b.arithmetic.ratio.percent > a.arithmetic.ratio.percent else
                        "慢于" if b.arithmetic.ratio.percent < a.arithmetic.ratio.percent else "等于")
            angles.append(AnalysisAngle(name="收入与归母利润联动", status="observed",
                conclusion=f"本披露列示的归母净利润变化率{relation}营业收入变化率。仅据此不能确认成本效率、盈利质量或变化原因。",
                observation_ids=tuple(v.observation_id for c in (a, b) for v in (c.prior, c.current)),
                next_checks=("核对毛利率、费用、税率、非经常性损益和合并范围变化。",)))
    for name, conclusion, checks in (
        ("盈利质量", "尚不能判断利润的可持续性或现金含量。", "补齐扣非利润、非经常性损益明细，并联查现金流与利润口径。"),
        ("偿债与流动性", "当前证明包未覆盖完整资产负债表指标，暂不能判断偿债能力。", "补齐货币资金、受限资金、有息债务、流动资产负债及到期结构。"),
        ("营运效率", "当前证明包缺少平均余额及对应周转指标，暂不能判断营运效率。", "补齐期初期末应收、存货、应付以及对应收入成本。"),
        ("附注与风险", "数值变化原因及持续性尚未取得直接说明证据。", "阅读审计意见、会计政策、重述、关联交易、减值及分部附注。"),
    ):
        angles.append(AnalysisAngle(name=name, status="needs_evidence", conclusion=conclusion, next_checks=(checks,)))
    if dimensions is not None:
        replacements = (("偿债与流动性",("current_ratio","quick_ratio","liabilities_assets","net_cash","interest_bearing_debt_floor","net_cash_ceiling")),
                        ("营运效率",("receivables_days","inventory_days","cash_cycle_cost_proxy")),
                        ("盈利质量",("cash_net_profit","nonrecurring_parent_profit","recurring_parent_profit_share")))
        by_dimension = {d.key:d for d in dimensions.dimensions}
        for name,keys in replacements:
            available = [by_dimension[k] for k in keys if k in by_dimension and by_dimension[k].status == "calculated"]
            if available:
                angles = [a for a in angles if a.name != name]
                angles.append(AnalysisAngle(name=name,status="observed",
                    conclusion=" ".join(d.conclusion for d in available),
                    observation_ids=tuple(dict.fromkeys(i for d in available for i in d.observation_ids)),
                    next_checks=tuple(dict.fromkeys(limitation for d in available for limitation in d.limitations))))
    return FinancialAnalysis(filing_id=filing_id, verification_receipt_id=receipt_id,
                            rules_sha256=rules_digest(), source_review=source_review or {},
                            comparisons=comparisons, angles=tuple(angles), insights=financial_insights(comparisons, dimensions),dimensions=dimensions)


def analysis_html(report: FinancialAnalysis) -> bytes:
    def esc(value):
        return html.escape(str(value))
    rows = "".join(f"<tr><td>{esc(metric_label(c.metric))}</td><td>{esc(c.result.conclusion)}</td>"
                   f"<td>{esc(c.result.basis)}</td><td>{esc('；'.join(c.result.next_checks))}</td></tr>"
                   for c in report.comparisons)
    angles = "".join(f"<h3>{esc(a.name)}</h3><p>{esc(a.conclusion)}</p><p>下一步：{esc('；'.join(a.next_checks))}</p>"
                     for a in report.angles)
    insights = "".join(f"<h3>{esc(a.name)}</h3><p>{esc(a.conclusion)}</p><p>{esc(a.business_meaning)}</p>"
                       f"<p>{esc('；'.join(a.limitations))}</p>" for a in report.insights)
    dimensions = ""
    if report.dimensions is not None:
        dimensions = "<h2>偿债、营运、资本回报与盈利质量</h2>" + "".join(
            f"<h3>{esc(d.name)}</h3><p>{esc(d.conclusion)}</p><p>{esc(d.formula)}</p>"
            f"<p>{esc('；'.join(d.limitations))}</p>" for d in report.dimensions.dimensions)
        dimensions += "<h2>附注覆盖线索</h2>"+"".join(f"<p>{esc(n.topic)}：物理页{esc(n.physical_pages)}；{esc(n.conclusion)}</p>" for n in report.dimensions.notes)
    data = esc(json.dumps(report.model_dump(mode="json"), ensure_ascii=False, indent=2))
    sources = " · ".join(f'<a href="{esc(url)}">{esc(title)}</a>' for title, url in METHOD_SOURCES)
    return (f'<!doctype html><html lang="zh-CN"><meta charset="utf-8"><title>{esc(report.filing_id)}财报分析</title>'
        '<style>body{max-width:1100px;margin:40px auto;padding:24px;font:16px/1.7 system-ui}table{border-collapse:collapse;width:100%}'
        'td,th{padding:12px;border:1px solid #ddd;text-align:left}pre{white-space:pre-wrap;overflow-wrap:anywhere}</style>'
        f'<h1>{esc(report.filing_id)} 财报分析</h1><p>{esc(report.scope)}</p>'
        '<table><tr><th>指标</th><th>结论</th><th>依据与边界</th><th>后续核查</th></tr>'
        f'{rows}</table>{insights}{dimensions}{angles}<p>方法参考：{sources}</p><details><summary>原始金额、证据及规则版本</summary><pre>{data}</pre></details></html>').encode()
