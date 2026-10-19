"""Source-table readouts that answer financial questions suggested by charts.

These cards interpret original quarterly facts, not visual estimates.  They are
supplementary readouts and must not be counted again as independent changes.
"""
from __future__ import annotations

import copy
import hashlib
import re
from datetime import date
from decimal import Decimal, localcontext
from pathlib import Path

from .chart_grounding import _quarter_values

_VERSION = "chart-value-readouts-v1"
_LIMITS = ["仅比较同一年度同一份财报季度摘要中的原格；环比包含季节性，不能替代同比或据此外推未来。",
           "归母利润不等于营业利润；收入与利润变化的关联不能单独证明固定成本、经营杠杆或其他因果。"]


def _day(value):
    return date.fromisoformat(str(value)[:10])


def _eligible_sources(bundle, documents):
    candidates = []
    for report in bundle.get("reports", []):
        for item in bundle.get("quarterly_facts", []):
            try:
                report_id = report["report_document_id"]
                match = re.fullmatch(r"(\d{6})-(20\d{2})FY", item["filing_id"])
                if (not match or report_id not in item.get("available_before", [])
                        or report["filing_id"].split("-")[0] != match[1]
                        or not _day(item["published_at"]) < _day(report["cutoff"])
                        or not re.fullmatch(r"[a-f0-9]{64}", item["pdf_sha256"])):
                    continue
                if documents is not None:
                    research, filing = documents[report_id], documents[item["document_id"]]
                    if (research.meta.company != filing.meta.company or filing.sha256 != item["pdf_sha256"]
                            or _day(research.meta.published_at) != _day(report["cutoff"])
                            or _day(filing.meta.published_at) != _day(item["published_at"])):
                        continue
                values = [v for v in _quarter_values(item) if v["period"].startswith(match[2])]
                signatures = {tuple(v.get(key) for key in (
                    "filing_id", "pdf_sha256", "currency", "scale", "scope", "adjustment")) for v in values}
                if len(signatures) != 1:
                    continue
                grouped = {}
                for value in values:
                    grouped.setdefault(value["metric"], {})[value["period"]] = value
                if not all(f"{match[2]}Q{q}" in grouped.get(metric, {})
                           for metric in ("revenue", "parent_profit") for q in (3, 4)):
                    continue
                candidates.append((report, item, grouped, match[2]))
            except (KeyError, ValueError, TypeError, AttributeError):
                continue
    # One latest available table is enough. Do not duplicate cards across both
    # reports when the same annual table was already available at both cutoffs.
    return sorted(candidates, key=lambda c: (
        c[0].get("side") == "new", c[3], c[1]["published_at"], c[0]["cutoff"]), reverse=True)


def _amount(value):
    return Decimal(value["amount_cny"])


def _calc(name, formula, result, unit, inputs):
    return {"name": name, "formula": formula, "result": str(result), "unit": unit,
            "input_ids": [v["row"]["value_id"] for v in inputs]}


def _rate(before, after):
    return (after - before) / before * 100 if before > 0 else None


def _motion(value):
    return "增加" if value > 0 else "减少" if value < 0 else "持平"


def _change_text(label, before, after):
    rate = _rate(before, after)
    if rate is not None:
        return f"{label}环比{rate:+.2f}%"
    return f"{label}由{before / Decimal(100000000):.2f}亿元变为{after / Decimal(100000000):.2f}亿元（基期非正，不计算增速）"


def _card(kind, title, conclusion, meaning, values, calculations, report, item, year, extra_limits=()):
    source_values = list({v["row"]["value_id"]: v for v in values}.values())
    pieces = list({(p["id"], p["role"]): p for v in source_values for p in v["evidence"]}.values())
    return {"id": f"chart-readout-{item['pdf_sha256'][:16]}-{year}-{kind}",
        "schema_version": _VERSION, "role": "value_readout", "status": "calculated",
        "title": title, "conclusion": conclusion, "business_meaning": meaning,
        "filing_id": item["filing_id"], "document_id": item["document_id"], "pdf_sha256": item["pdf_sha256"],
        "report_document_id": report["report_document_id"], "cutoff": report["cutoff"],
        "source_values": copy.deepcopy(source_values), "evidence": copy.deepcopy(pieces),
        "source_pieces": copy.deepcopy(pieces), "calculations": calculations,
        "limitations": [*_LIMITS, *extra_limits],
        "scope": "财报原格的补充经营解读，不认证图像估值，不重复计入主结论数量。",
        "source_table_only": True, "rules_sha256": hashlib.sha256(Path(__file__).read_bytes()).hexdigest()}


def _contribution(report, item, grouped, year):
    metrics = ("revenue", "parent_profit")
    if not all(f"{year}Q{q}" in grouped[metric] for metric in metrics for q in range(1, 5)):
        return None
    if any(item.get("annual_tieout", {}).get(metric, {}).get("status") == "mismatch" for metric in metrics):
        return None
    revenue_values, profit_values = ([grouped[metric][f"{year}Q{q}"] for q in range(1, 5)] for metric in metrics)
    annual_revenue = sum(map(_amount, revenue_values), Decimal(0))
    annual_profit = sum(map(_amount, profit_values), Decimal(0))
    if annual_revenue <= 0 or annual_profit <= 0 or _amount(revenue_values[-1]) <= 0:
        return None
    revenue_share = _amount(revenue_values[-1]) / annual_revenue * 100
    profit_share = _amount(profit_values[-1]) / annual_profit * 100
    gap = profit_share - revenue_share
    calculations = [_calc("q4_revenue_share", f"{_amount(revenue_values[-1])} / {annual_revenue} × 100", revenue_share, "%", revenue_values),
        _calc("q4_profit_share", f"{_amount(profit_values[-1])} / {annual_profit} × 100", profit_share, "%", profit_values),
        _calc("profit_minus_revenue_share", f"{profit_share} - {revenue_share}", gap, "个百分点", [*revenue_values, *profit_values])]
    relationship = "低于" if gap < 0 else "高于" if gap > 0 else "等于"
    meaning = ("末季收入对全年规模的贡献，高于其对全年归母盈利的贡献，末季收入的利润留存较全年结构偏弱。" if gap < 0 else
               "末季对全年归母盈利的贡献，高于其对全年收入规模的贡献，末季收入的利润留存较全年结构偏强。" if gap > 0 else
               "末季收入与归母利润的年度贡献占比一致。")
    return _card("contribution", "末季收入与利润的年度贡献", f"{year}Q4收入占四季合计{revenue_share:.2f}%，归母利润占{profit_share:.2f}%；利润贡献占比{relationship}收入{abs(gap):.2f}个百分点。",
        meaning, [*revenue_values, *profit_values], calculations, report, item, year,
        ["年度分母由同一季度摘要四季原格相加；若已与全年原表勾稽不符，则不生成本读数。贡献占比差异不证明其成因。"])


def _cash_profit(report, item, grouped, year):
    if not all(f"{year}Q{q}" in grouped.get("operating_cash_flow", {}) for q in (3, 4)):
        return None
    cash_values = [grouped["operating_cash_flow"][f"{year}Q{q}"] for q in (3, 4)]
    profit_values = [grouped["parent_profit"][f"{year}Q{q}"] for q in (3, 4)]
    cash_before, cash_after = map(_amount, cash_values)
    profit_before, profit_after = map(_amount, profit_values)
    cash_delta, profit_delta = cash_after - cash_before, profit_after - profit_before
    calculations = [_calc("cash_change", f"{cash_after} - {cash_before}", cash_delta, "CNY", cash_values),
                    _calc("profit_change", f"{profit_after} - {profit_before}", profit_delta, "CNY", profit_values)]
    for name, before, after, values in (("cash_qoq", cash_before, cash_after, cash_values), ("profit_qoq", profit_before, profit_after, profit_values)):
        rate = _rate(before, after)
        if rate is not None:
            calculations.append(_calc(name, f"({after} - {before}) / {before} × 100", rate, "%", values))
    divergent = cash_delta * profit_delta < 0
    meaning = ("现金与归母盈利呈反向变动，两者本季变化未同步；差异可从营运资金、收付时点和非现金项目进一步解释。"
               if divergent else "现金与归母盈利未呈反向变动；仍需分别审视现金收付节奏与利润确认，方向相同不证明利润已全部回款。")
    return _card("cash_profit", "末季现金与利润的变化是否一致", f"{year}Q3→Q4，{_change_text('经营现金流', cash_before, cash_after)}，{_change_text('归母利润', profit_before, profit_after)}；前者{_motion(cash_delta)}、后者{_motion(profit_delta)}。",
        meaning, [*cash_values, *profit_values], calculations, report, item, year,
        ["经营现金流为公司报告的合并经营现金净额，利润为归母净利润；分别观察变化，不把二者视为范围完全相同的回款率。"])


def _profit_sensitivity(report, item, grouped, year):
    revenue_values = [grouped["revenue"][f"{year}Q{q}"] for q in (3, 4)]
    profit_values = [grouped["parent_profit"][f"{year}Q{q}"] for q in (3, 4)]
    revenue_before, revenue_after = map(_amount, revenue_values)
    profit_before, profit_after = map(_amount, profit_values)
    if revenue_before <= 0 or revenue_after <= 0:
        return None
    margin_before, margin_after = profit_before / revenue_before * 100, profit_after / revenue_after * 100
    margin_delta = margin_after - margin_before
    revenue_qoq, profit_qoq = _rate(revenue_before, revenue_after), _rate(profit_before, profit_after)
    calculations = [_calc("prior_parent_net_margin", f"{profit_before} / {revenue_before} × 100", margin_before, "%", [profit_values[0], revenue_values[0]]),
        _calc("current_parent_net_margin", f"{profit_after} / {revenue_after} × 100", margin_after, "%", [profit_values[1], revenue_values[1]]),
        _calc("margin_change", f"{margin_after} - {margin_before}", margin_delta, "个百分点", [*profit_values, *revenue_values])]
    meaning = "归母盈利占收入比例下降，末季的收入利润留存弱于前一季。" if margin_delta < 0 else "归母盈利占收入比例提高，末季的收入利润留存强于前一季。" if margin_delta > 0 else "归母盈利占收入比例持平。"
    if profit_qoq is not None:
        spread = profit_qoq - revenue_qoq
        calculations.extend([_calc("revenue_qoq", f"({revenue_after} - {revenue_before}) / {revenue_before} × 100", revenue_qoq, "%", revenue_values),
            _calc("profit_qoq", f"({profit_after} - {profit_before}) / {profit_before} × 100", profit_qoq, "%", profit_values),
            _calc("profit_minus_revenue_qoq", f"{profit_qoq} - {revenue_qoq}", spread, "个百分点", [*revenue_values, *profit_values])])
        if profit_qoq < revenue_qoq < 0:
            meaning += "归母利润降幅大于收入降幅，呈现利润下行被放大的现象；仅凭此不能认定固定成本杠杆为原因。"
    return _card("profit_sensitivity", "末季利润留存与收入变动敏感度", f"{year}Q3→Q4，归母净利率由{margin_before:.2f}%变为{margin_after:.2f}%，变化{margin_delta:+.2f}个百分点；{_change_text('营业收入', revenue_before, revenue_after)}，{_change_text('归母利润', profit_before, profit_after)}。",
        meaning, [*revenue_values, *profit_values], calculations, report, item, year,
        ["这里明确使用归母净利润/营业收入，不能冒充图中分子定义不明的‘净利率’。归母利润受所得税、少数股东损益分配及非经常项目影响，本卡未计算严格的营业利润经营杠杆系数。"])


def build_chart_value_readouts(financial_bundle, documents=None):
    """Return at most three cards from a source-verified financial bundle.

    Callers replay the financial bundle's PDF evidence before invoking this
    function, as with chart_grounding; this layer additionally rechecks each
    original numeric cell, issuer, date and quarterly header binding.
    """
    sources = _eligible_sources(financial_bundle, documents)
    if not sources:
        return []
    report, item, grouped, year = sources[0]
    with localcontext() as context:
        context.prec = 50
        cards = [function(report, item, grouped, year) for function in
                 (_contribution, _cash_profit, _profit_sensitivity)]
    return [card for card in cards if card is not None]
