"""Source-bound annual/interim operating context, without annualising a quarter.

Only revalidated statement cells enter this layer.  Duration amounts may be
subtracted to obtain a *single* quarter; balance-sheet amounts never enter that
calculation.  Repeated-period/version conflicts remain gaps rather than being
resolved by whichever document happened to be supplied last.
"""
from __future__ import annotations

import calendar
import copy
import hashlib
import json
from dataclasses import dataclass
from datetime import date
from decimal import ROUND_HALF_UP, Context, Decimal, localcontext
from pathlib import Path

from .financial_applicability import (
    BANK_METHOD_SOURCES,
    combine_financial_profiles,
    is_bank_profile,
    not_applicable,
    unknown_profile,
)
from .financial_dimensions import DimensionValue
from .financial_interpretation import LABELS, _Report, _Unavailable

METHOD_SOURCES = (
    {"title": "财政部：企业会计准则第32号——中期财务报告",
     "url": "https://kjs.mof.gov.cn/zt/kjzzss/kuaijizhunzeshishi/200806/t20080618_46249.htm"},
    {"title": "IFRS Foundation：IAS 34 中期财务报告",
     "url": "https://www.ifrs.org/issued-standards/list-of-standards/ias-34-interim-financial-reporting/"},
    {"title": "CFA Institute：财务分析技术",
     "url": "https://www.cfainstitute.org/insights/professional-learning/refresher-readings/2026/financial-analysis-techniques"},
    {"title": "CFA Institute：财务报告质量评价",
     "url": "https://www.cfainstitute.org/insights/professional-learning/refresher-readings/2026/evaluating-quality-financial-reports"},
)
_FLOW = ("revenue", "parent_profit", "parent_profit_ex_nonrecurring", "operating_cash_flow")
_BALANCE = ("cash", "total_assets", "total_liabilities", "trade_receivables", "inventory")
_QUARTER_BALANCES = frozenset((*_BALANCE, "cash_equivalents"))
_BOUNDARY = "仅确认匹配合并范围、币种、期间及调整标记后的列示算术；并购、会计政策、汇率及经营原因需结合附注核实。"


def rules_digest():
    digest = hashlib.sha256()
    directory = Path(__file__).parent
    for name in ("financial_operating_trends.py", "financial_interpretation.py", "financial_applicability.py", "financial_dimensions.py",
                 "_financial_values.py"):
        digest.update(name.encode())
        digest.update((directory / name).read_bytes())
    return digest.hexdigest()


def _display(value):
    return f"{value.quantize(Decimal('0.01'), rounding=ROUND_HALF_UP):,.2f}"


def _amount(value):
    for scale, unit in ((Decimal('100000000'), "亿元"), (Decimal('10000'), "万元")):
        if abs(value) >= scale:
            return _display(value / scale) + unit
    return _display(value) + "元"


def _label(metric):
    return LABELS.get(metric, {"cash": "货币资金", "total_liabilities": "负债合计",
                              "cash_equivalents": "期末现金及现金等价物余额"}.get(metric, "财务金额"))


def _period(start, end):
    if start == end:
        return f"{end.year}年{end.month}月{end.day}日"
    return f"{start.year}年{start.month}—{end.month}月"


def _end(year, month):
    return date(year, month, calendar.monthrange(year, month)[1])


def _calc(formula, result, unit="元"):
    return {"formula": formula, "result": str(result), "unit": unit,
            "display_value": _display(result) + unit}


@dataclass(frozen=True)
class _Input:
    value: DimensionValue
    document_id: str | None


@dataclass(frozen=True)
class _Point:
    metric: str
    start: date
    end: date
    temporal: str
    amount: Decimal
    signature: tuple
    inputs: tuple[_Input, ...]
    formula: str = "原文列示金额"
    derived: bool = False


def _compatible(*points):
    return bool(points) and len({point.signature for point in points}) == 1


def _inputs(points):
    result, seen = [], set()
    for point in points:
        for item in point.inputs:
            value = item.value
            key = (value.pdf_sha256, value.observation_id)
            if key not in seen:
                seen.add(key)
                result.append(item)
    return result


def _card(key, title, conclusion, meaning, points, calculations, *, category="possible_change", limitations=()):
    originals = _inputs(points)
    evidence = []
    for item in originals:
        value = item.value
        label = "、".join(p.exact_text for p in value.evidence if p.role == "label")
        for piece in value.evidence:
            if piece.role == "value":
                evidence.append({"document_id": item.document_id, "source_sha256": value.pdf_sha256,
                    "physical_page": piece.physical_page, "row_label": label, "raw_value": value.raw_value,
                    "unit": value.scale, "period": _period(value.start, value.end), "scope": "合并报表",
                    "description": f"财报物理第{piece.physical_page}页，{label}原格为{value.raw_value}{value.scale}，"
                                   f"对应{_period(value.start, value.end)}。"})
    identity = {"key": key, "sources": [(i.value.pdf_sha256, i.value.observation_id) for i in originals]}
    digest = hashlib.sha256(json.dumps(identity, sort_keys=True, ensure_ascii=False).encode()).hexdigest()[:20]
    anchor = originals[-1] if originals else None
    derivations, seen_derivations = [], set()
    for point in points:
        proof_key = (point.metric, point.start, point.end)
        if point.derived and proof_key not in seen_derivations:
            seen_derivations.add(proof_key)
            derivations.append(_calc(point.formula + "（" + _label(point.metric) + "）", point.amount))
    result = {"id": "operating-context-" + digest, "key": key, "title": title, "category": category,
        "conclusion": conclusion, "business_meaning": meaning, "values": [
            {**item.value.model_dump(mode="json"), "document_id": item.document_id} for item in originals],
        "inputs": [item.value.model_dump(mode="json") for item in originals], "evidence": evidence,
        "calculations": [*calculations, *derivations], "limitations": [_BOUNDARY, *limitations],
        "fact_type": "financial_operating_context", "status": "calculated", "scope": _BOUNDARY,
        "document_id": anchor.document_id if anchor else None,
        "filing_id": anchor.value.filing_id if anchor else None,
        "pdf_sha256": anchor.value.pdf_sha256 if anchor else None,
        "observation_ids": [item.value.observation_id for item in originals]}
    if key.startswith("quarter-") and points:
        end = max(point.end for point in points)
        periods = {(point.start, point.end) for point in points if point.end == end and point.temporal == "duration"}
        if len(periods) == 1:
            result["current_period"] = _period(*next(iter(periods)))
    return result


def _fallback_report(raw):
    """Accept old source-bound amounts, never precomputed comparison outputs."""
    dimensions = raw.get("dimensions") or (raw.get("analysis") or {}).get("dimensions") or {}
    if dimensions.get("values"):
        return raw
    from ._financial_values import BoundValue

    projected = []
    for row in (raw.get("analysis") or {}).get("comparisons", []):
        for side in ("prior", "current"):
            try:
                value = BoundValue.model_validate(row.get(side))
                if value.scope != "consolidated":
                    continue
                payload = value.model_dump(mode="json")
                payload.update(statement="bound_bundle", temporal="duration", start=value.interval.start.isoformat(),
                               end=value.interval.end.isoformat())
                fields = DimensionValue.model_fields
                projected.append(DimensionValue.model_validate({k: v for k, v in payload.items() if k in fields})
                                 .model_dump(mode="json"))
            except (ValueError, TypeError):
                continue
    if not projected:
        return raw
    result = copy.deepcopy(raw)
    result["dimensions"] = {"filing_id": raw.get("filing_id"),
        "pdf_sha256": raw.get("source_sha256") or dimensions.get("pdf_sha256"), "values": projected}
    return result


class _Series:
    def __init__(self, reports, cutoff):
        self.gaps, self.points, self.quarters, self.conflicts = [], {}, {}, set()
        self.profile, self.not_applicable, profiles = unknown_profile(), [], []
        collected, issuer_codes, ends = {}, set(), []
        for raw in reports:
            try:
                prepared = _fallback_report(raw)
                report = _Report(prepared)
                published = raw.get("published_at")
                if published and date.fromisoformat(str(published)[:10]) > cutoff:
                    raise _Unavailable("原件公开日晚于本次截止日，未纳入经营分析。")
                if published and report.end > date.fromisoformat(str(published)[:10]):
                    raise _Unavailable("所填公开日早于原件报告期末，未将该材料作为已披露经营数据。")
                if report.end > cutoff:
                    raise _Unavailable("财报期间晚于本次截止日，未纳入经营分析。")
            except (ValueError, TypeError, AttributeError) as error:
                self.gap("来源与期间", str(error))
                continue
            profiles.append(report.profile)
            issuer_codes.add(report.filing_id.split("-")[0])
            ends.append(report.end)
            if report.invalid:
                self.gap("原格验证", "部分指标原格未通过验证，相关指标未参与本次跨期推导。",
                         [_label(metric) for metric in sorted(report.invalid)])
            for value in report.values:
                if value.metric in report.invalid or value.end > report.end:
                    continue
                key = (value.metric, value.start, value.end, value.temporal)
                collected.setdefault(key, []).append(_Input(value, raw.get("document_id")))
        self.latest = max(ends) if ends else None
        if len(issuer_codes) > 1:
            self.gap("公司身份", "材料属于不同证券代码，未跨公司拼接经营序列。")
            self.latest = None
            return
        self.profile = combine_financial_profiles(profiles)
        for key, candidates in sorted(collected.items()):
            signatures = {(v.value.amount_cny, v.value.scope, v.value.currency, v.value.adjustment) for v in candidates}
            if len(signatures) != 1:
                self.conflicts.add(key)
                self.gap("版本与口径", f"{_period(key[1], key[2])}{_label(key[0])}存在竞争金额或调整口径，未自动选择版本。")
                continue
            item = sorted(candidates, key=lambda v: (v.value.pdf_sha256, v.value.observation_id, v.document_id or ""))[0]
            value = item.value
            self.points[key] = _Point(*key, value.amount_cny, (value.scope, value.currency, value.adjustment), (item,))
        self._quarters()

    def gap(self, angle, reason, missing=()):
        row = {"angle": angle, "reason": reason, "missing_evidence": list(missing)}
        if row not in self.gaps:
            self.gaps.append(row)

    def get(self, metric, start, end, temporal="duration"):
        return self.points.get((metric, start, end, temporal))

    def _quarters(self):
        for key, point in self.points.items():
            metric, start, end, temporal = key
            if metric in _QUARTER_BALANCES:
                if temporal == "duration":
                    self.gap("单季口径", _label(metric) + "属于期末余额；期末余额不按累计流量相减，也不将季度末余额作为直接单季流量。原值与原格保留，期间口径须核对。")
                continue
            quarter = (end.month + 2) // 3
            if temporal != "duration" or end.month not in {3, 6, 9, 12} or end != _end(end.year, end.month):
                continue
            qstart = date(end.year, quarter * 3 - 2, 1)
            if start == qstart:
                self.quarters[(metric, end.year, quarter)] = point
        for metric, year in sorted({(m, e.year) for m, _, e, t in self.points
                                   if t == "duration" and m not in _QUARTER_BALANCES}):
            for quarter in range(2, 5):
                ytd = self.get(metric, date(year, 1, 1), _end(year, quarter * 3))
                prior = self.get(metric, date(year, 1, 1), _end(year, (quarter - 1) * 3))
                if not ytd or not prior:
                    continue
                if not _compatible(ytd, prior):
                    self.gap("累计转单季", f"{year}年第{quarter}季度{_label(metric)}的两段累计调整口径不一致，未相减。")
                    continue
                derived = _Point(metric, date(year, quarter * 3 - 2, 1), ytd.end, "duration",
                    ytd.amount - prior.amount, ytd.signature, tuple(_inputs((ytd, prior))),
                    f"{year}年1—{quarter * 3}月累计－{year}年1—{(quarter - 1) * 3}月累计", True)
                key = (metric, year, quarter)
                if (metric, derived.start, derived.end, "duration") in self.conflicts:
                    self.gap("单季勾稽", f"{year}年第{quarter}季度{_label(metric)}直接原格有版本冲突，未用累计差分绕过该冲突。")
                    continue
                direct = self.quarters.get(key)
                if direct and (direct.amount != derived.amount or direct.signature != derived.signature):
                    self.quarters.pop(key, None)
                    self.gap("单季勾稽", f"{year}年第{quarter}季度{_label(metric)}直接列示额与累计差分不一致，未择一使用。")
                elif direct is None:
                    self.quarters[key] = derived


def _change(key, title, old, new, relationship, *, caveat=""):
    if not _compatible(old, new):
        return None
    difference = new.amount - old.amount
    text = (f"{_period(new.start, new.end)}{_label(new.metric)}为{_amount(new.amount)}，"
            f"较{relationship}的{_amount(old.amount)}，" +
            (f"增加{_amount(difference)}。" if difference > 0 else f"减少{_amount(-difference)}。" if difference < 0 else "金额不变。"))
    calculations = [_calc("本期列示金额－比较期间列示金额", difference)]
    if old.amount > 0:
        change = difference / old.amount * 100
        text += f"按正基期计算变化率{_display(change)}%。"
        calculations.append(_calc("(本期列示金额－比较期间列示金额)÷比较期间列示金额×100", change, "%"))
    else:
        text += "基期为零或负数，仅呈现金额变化，不套用普通增长率。"
    card = _card(key, title, text, caveat or "区分规模变化与盈利、现金流的联动，金额变化本身不能证明驱动原因。",
        (old, new), calculations, category="confirmed_change" if difference else "unchanged",
        limitations=(caveat,) if caveat else ())
    card["difference_cny"] = str(difference)
    return card


def _current_context(series, cards):
    end = series.latest
    start = date(end.year, 1, 1)
    old_end = _end(end.year - 1, end.month)
    for metric in _FLOW:
        current, prior = series.get(metric, start, end), series.get(metric, date(end.year - 1, 1, 1), old_end)
        if current and prior:
            card = _change("ytd-" + metric, _label(metric) + "累计同比", prior, current, "上年同期间")
            if card:
                cards.append(card)
            else:
                series.gap("累计同比", _label(metric) + "两期调整标记不同，未合并计算同比。")
        elif current:
            series.gap("累计同比", "缺少上年对应累计期间，未用全年金额替代。", [_label(metric) + "上年同期原格"])
    for metric in _BALANCE:
        old_point = date(end.year - 1, 12, 31)
        prior = series.get(metric, old_point, old_point, "instant")
        current = series.get(metric, end, end, "instant")
        if prior and current:
            card = _change("balance-" + metric, _label(metric) + "较上年末变化", prior, current, "上年末时点",
                caveat="这是两个资产负债表时点的余额变化；不能等同本期收入或实际收付款，也不自动代表偿债能力改善。")
            if card:
                cards.append(card)
    if end.month < 12:
        current = series.get("revenue", start, end)
        annual = series.get("revenue", date(end.year - 1, 1, 1), date(end.year - 1, 12, 31))
        if current and annual and _compatible(current, annual) and annual.amount > 0 and current.amount >= 0:
            progress = current.amount / annual.amount * 100
            cards.append(_card("revenue-progress", "当年收入相对上年全年规模",
                f"{_period(start, end)}营业收入{_amount(current.amount)}，相当于上年全年{_amount(annual.amount)}的{_display(progress)}%。",
                "该比例表示已实现规模相对上年全年的位置；它不是同比增速、年度目标完成率或全年预测。季节分布不均时不能按月数线性外推。",
                (annual, current), [_calc("本年累计营业收入÷上年全年营业收入×100", progress, "%")]))
        for metric in ("revenue", "parent_profit", "operating_cash_flow"):
            current = series.get(metric, start, end)
            annual = series.get(metric, date(end.year - 1, 1, 1), date(end.year - 1, 12, 31))
            prior = series.get(metric, date(end.year - 1, 1, 1), old_end)
            if current and annual and prior and _compatible(current, annual, prior):
                ttm = annual.amount + current.amount - prior.amount
                cards.append(_card("ttm-" + metric, _label(metric) + "最近十二个月",
                    f"截至{_period(end, end)}，按“上年全年＋本年累计－上年同期累计”推导最近十二个月{_label(metric)}为{_amount(ttm)}。",
                    "滚动十二个月连接完整年度与当年进展，减少单季规模错配；它是已披露历史金额的拼接，不是本年全年预测。",
                    (annual, current, prior), [_calc("上年全年＋本年累计－上年同期间累计", ttm)]))
            elif current:
                series.gap("最近十二个月", _label(metric) + "缺少同口径全年或上年同期累计原格，未拼接滚动年度。")


def _quarter_context(series, cards):
    end = series.latest
    quarter = (end.month + 2) // 3
    for metric in ("revenue", "parent_profit", "operating_cash_flow"):
        current = series.quarters.get((metric, end.year, quarter))
        if not current:
            series.gap("最新单季", f"最新期间{_label(metric)}缺少直接单季或相邻累计原格，未把累计金额当成单季。")
            continue
        prior = series.quarters.get((metric, end.year - 1, quarter))
        previous = series.quarters.get((metric, end.year if quarter > 1 else end.year - 1, quarter - 1 if quarter > 1 else 4))
        for key, label, base, relation, caveat in (
            ("quarter-yoy-", "最新单季同比", prior, "上年同季度", "同季同比较少受固定季节分布影响；日历、基数和合并范围变化仍需核实。"),
            ("quarter-qoq-", "最新单季环比", previous, "紧邻上一季度", "环比包含季节性和业务节奏影响；单季环比回升不能单独认定经营趋势反转。"),
        ):
            if base:
                card = _change(key + metric, _label(metric) + label, base, current, relation, caveat=caveat)
                if card:
                    cards.append(card)
    if is_bank_profile(series.profile):
        series.not_applicable.append(not_applicable(series.profile, "quarter-gross-margin", "最新单季毛利率同比",
            "银行营业收入与支出不直接对应工业销售收入与销售成本，不按工业毛利率解释。"))
        return
    revenue = series.quarters.get(("revenue", end.year, quarter))
    cost = series.quarters.get(("cost_of_sales", end.year, quarter))
    old_revenue = series.quarters.get(("revenue", end.year - 1, quarter))
    old_cost = series.quarters.get(("cost_of_sales", end.year - 1, quarter))
    if all((revenue, cost, old_revenue, old_cost)) and _compatible(revenue, cost, old_revenue, old_cost):
        if min(revenue.amount, old_revenue.amount) > 0 and min(cost.amount, old_cost.amount) >= 0:
            margin = (revenue.amount - cost.amount) / revenue.amount * 100
            old_margin = (old_revenue.amount - old_cost.amount) / old_revenue.amount * 100
            difference = margin - old_margin
            cards.append(_card("quarter-gross-margin", "最新单季毛利率同比",
                f"{end.year}年第{quarter}季度毛利率{_display(margin)}%，上年同季度为{_display(old_margin)}%，相差{_display(difference)}个百分点。",
                "单季收入与成本配对后观察盈利空间，避免累计毛利率掩盖近期变化；售价、结构或利用率驱动须有业务证据。",
                (old_revenue, old_cost, revenue, cost), [_calc("(本季营业收入－本季营业成本)÷本季营业收入×100", margin, "%"),
                    _calc("(上年同季营业收入－上年同季营业成本)÷上年同季营业收入×100", old_margin, "%"),
                    _calc("本季毛利率－上年同季毛利率", difference, "个百分点")],
                category="confirmed_change" if difference else "unchanged"))


def _seasonality(series, cards):
    profiles = []
    for year in sorted({year for metric, year, _ in series.quarters if metric == "revenue"}):
        quarters = [series.quarters.get(("revenue", year, quarter)) for quarter in range(1, 5)]
        annual = series.get("revenue", date(year, 1, 1), date(year, 12, 31))
        if not annual or not all(quarters) or not _compatible(annual, *quarters):
            continue
        if annual.amount <= 0 or any(p.amount < 0 for p in quarters):
            continue
        if sum((p.amount for p in quarters), Decimal(0)) != annual.amount:
            series.gap("收入季节分布", f"{year}年四季收入之和与全年原格不一致，未纳入季节性样本。")
            continue
        shares = [point.amount / annual.amount * 100 for point in quarters]
        peaks = [index + 1 for index, value in enumerate(shares) if value == max(shares)]
        profiles.append((year, quarters, annual, shares, peaks))
    if not profiles:
        series.gap("收入季节分布", "尚无四个可比单季并能与全年勾稽的完整年度，不能判断收入旺淡季。")
        return
    descriptions = [f"{year}年四季收入占全年比例依次为" + "、".join(_display(v) + "%" for v in shares)
                    for year, _, _, shares, _ in profiles]
    consecutive = all(b[0] == a[0] + 1 for a, b in zip(profiles, profiles[1:]))
    repeated = len(profiles) >= 2 and consecutive and len({tuple(p[4]) for p in profiles}) == 1 and len(profiles[0][4]) == 1
    if repeated:
        summary = f"连续{len(profiles)}个完整年度的最高收入占比均在第{profiles[0][4][0]}季度，样本内可观察到重复的季度分布特征。"
    elif len(profiles) == 1:
        summary = "只有一个完整年度，只描述该年季度分布，不认定稳定季节性。"
    else:
        summary = "完整年度的旺季位置不一致、并列或年度不连续，尚未形成稳定的重复季度分布证据。"
    points = [point for _, quarters, annual, _, _ in profiles for point in (*quarters, annual)]
    calculations = [_calc(f"{year}年第{quarter}季度收入÷{year}年全年收入×100", share, "%")
        for year, _, _, shares, _ in profiles for quarter, share in enumerate(shares, 1)]
    cards.append(_card("revenue-seasonality", "收入的季度分布与季节性线索", "；".join(descriptions) + "。" + summary,
        "先用完整年度比较季度收入占比，再把当年单季同比和环比放回该分布理解；不能把收入旺季直接等同利润或现金流最好的季度。",
        points, calculations, limitations=("至少两个连续完整年度仅构成样本内重复分布线索；这不是统计显著性检验或未来季节规律保证。",)))


def _quarter_cash_quality(series, cards):
    if is_bank_profile(series.profile):
        series.not_applicable.append(not_applicable(series.profile, "quarter-cash-quality", "最新单季利润与现金支持",
            "银行存贷款及同业变动进入经营现金流，不以OCF/利润倍数评价单季现金含量；原格及各自同比仍保留。"))
        return
    end = series.latest
    quarter = (end.month + 2) // 3
    profit = series.quarters.get(("consolidated_net_profit", end.year, quarter))
    cash = series.quarters.get(("operating_cash_flow", end.year, quarter))
    if not profit or not cash or not _compatible(profit, cash):
        return
    difference = cash.amount - profit.amount
    text = (f"{end.year}年第{quarter}季度合并净利润{_amount(profit.amount)}，经营现金流净额{_amount(cash.amount)}，"
            f"现金流与利润的差额为{_amount(difference)}。")
    calculations = [_calc("本季经营现金流净额－本季合并净利润", difference)]
    if profit.amount > 0:
        multiple = cash.amount / profit.amount
        text += f"同季经营现金流相当于合并净利润的{_display(multiple)}倍。"
        calculations.append(_calc("本季经营现金流净额÷本季合并净利润", multiple, "倍"))
    else:
        text += "净利润非正，不用负数或零分母表达普通现金含量倍数。"
    meaning = ("单季盈利同时出现经营现金净流出，账面盈利暂未得到同季现金支持。" if profit.amount > 0 > cash.amount
               else "将同一季度的利润与经营现金流同时观察；回款、备货、税费和付款节奏可能使两者暂时背离。")
    cards.append(_card("quarter-cash-quality", "最新单季利润与现金支持", text, meaning, (profit, cash), calculations,
        limitations=("使用合并净利润而非归母净利润匹配合并经营现金流；差额不等同操纵利润，也不能据一季判断全年现金质量。",)))


def _quarter_profit_cash_direction(series, cards):
    """Compare two same-quarter movements, without dividing group cash by parent profit."""
    end = series.latest
    quarter = (end.month + 2) // 3
    metric = "parent_profit"
    profit, old_profit = [series.quarters.get((metric, year, quarter)) for year in (end.year, end.year - 1)]
    cash, old_cash = [series.quarters.get(("operating_cash_flow", year, quarter)) for year in (end.year, end.year - 1)]
    if not all((profit, old_profit, cash, old_cash)) or not _compatible(profit, old_profit, cash, old_cash):
        return
    pd, cd = profit.amount - old_profit.amount, cash.amount - old_cash.amount
    def movement(value):
        return "增加" if value > 0 else "减少" if value < 0 else "不变"
    text = (f"{end.year}年第{quarter}季度归母净利润由上年同季{_amount(old_profit.amount)}变为{_amount(profit.amount)}，"
            f"{movement(pd)}{_amount(abs(pd)) if pd else ''}；合并经营现金流净额由{_amount(old_cash.amount)}变为"
            f"{_amount(cash.amount)}，{movement(cd)}{_amount(abs(cd)) if cd else ''}。")
    calculations = [_calc("本季归母净利润－上年同季归母净利润", pd),
                    _calc("本季合并经营现金流净额－上年同季合并经营现金流净额", cd)]
    for label, delta, prior in (("归母净利润", pd, old_profit), ("合并经营现金流净额", cd, old_cash)):
        if prior.amount > 0:
            rate = delta / prior.amount * 100
            text += f"{label}同比{_display(rate)}%。"
            calculations.append(_calc(f"{label}同比差额÷上年同季{label}×100", rate, "%"))
        else:
            text += f"{label}基期非正，保留金额变化。"
    meaning = ("利润与经营现金流同比方向背离，需结合应收、存货、税费和付款节奏验证现金转化原因。" if pd * cd < 0
               else "利润与经营现金流同比同向变化，可结合营运资金继续判断现金转化；同向不代表现金充裕或盈利可持续。" if pd and cd
               else "利润与经营现金流的同比变动幅度不同，需结合营运资金和收付款节奏解释。")
    if is_bank_profile(series.profile):
        meaning = ("本项分别列示同季度利润与经营现金流的变动。银行经营现金流受贷款投放、客户存款及同业往来等业务影响；"
                   "不能据两者同向或背离判断盈利现金转化质量，原因仍须对应银行现金流分项。")
    card = _card("quarter-profit-cash-direction", "最新单季盈利与现金流的同比对照", text, meaning,
        (old_profit, profit, old_cash, cash), calculations,
        category="confirmed_change" if pd or cd else "unchanged",
        limitations=("分别比较归母利润与合并经营现金流的同季变化，未将两者相除作为现金含量；同比方向不证明舞弊或经营因果。",))
    card["current_period"] = _period(profit.start, profit.end)
    cards.append(card)


def analyze_operating_trends(reports, cutoff, *, policy="annual_interim") -> dict:
    """Return natural-language cards and replayable arithmetic for selected filings.

    ``reports`` are immutable workflow financial reports (at most fourteen), not
    market estimates. The workflow owns public-date/source eligibility; this
    function additionally refuses a declared public date beyond ``cutoff``.
    """
    if policy not in {"annual_interim", "range_analysis"}:
        raise ValueError("不支持的跨期经营分析类型")
    if len(reports) > 14:
        raise ValueError("跨期经营分析最多接入十四份已选定财报，未静默截取材料")
    cutoff = cutoff if isinstance(cutoff, date) else date.fromisoformat(str(cutoff))
    with localcontext(Context(prec=50, rounding=ROUND_HALF_UP)):
        series = _Series(reports, cutoff)
        cards = []
        if series.latest:
            _current_context(series, cards)
            _quarter_context(series, cards)
            _quarter_cash_quality(series, cards)
            _quarter_profit_cash_direction(series, cards)
            _seasonality(series, cards)
            cards.sort(key=lambda row: (row["category"] != "confirmed_change",
                -abs(Decimal(row.get("difference_cny", "0"))), row["key"]))
        quarterly = [{"metric": point.metric, "label": _label(point.metric), "year": year, "quarter": quarter,
            "start": point.start.isoformat(), "end": point.end.isoformat(), "amount_cny": str(point.amount),
            "derived": point.derived, "formula": point.formula,
            "source_observation_ids": [i.value.observation_id for i in point.inputs],
            "source_document_ids": list(dict.fromkeys(i.document_id for i in point.inputs))}
            for (_, year, quarter), point in sorted(series.quarters.items())]
        return {"schema_version": "financial-operating-trends-v1", "policy": policy, "cutoff": str(cutoff),
            "rules_sha256": rules_digest(),
            "cards": cards, "quarterly_series": quarterly, "gaps": series.gaps,
            "analysis_profile": series.profile, "not_applicable": series.not_applicable,
            "method_sources": [*METHOD_SOURCES, *(BANK_METHOD_SOURCES if is_bank_profile(series.profile) else ())], "project_model_calls": 0,
            "scope": "以已选原件的合并报表原格推导累计同比、单季变化、年末余额、收入分布与滚动十二个月；未将全年与中期直接作增速比较，也未生成年度预测。"}
