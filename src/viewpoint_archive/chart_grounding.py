"""Turn chart questions into bounded, reproducible source-table conclusions.

The proof belongs to a metric and an interval, never to an entire picture.  A
reproduced latest-period comparison does not validate an older visual trend.
"""
from __future__ import annotations

import copy
import hashlib
import json
import re
from datetime import date
from decimal import Decimal, InvalidOperation, localcontext

from ._financial_context import _numeric
from ._financial_values import BoundValue
from .financial_extended import ExtendedFinancialValue
from .financial_report_bindings import bind_financial_reports

_LABELS = {"revenue": "营业收入", "parent_profit": "归母净利润", "gross_margin": "毛利率",
    "consolidated_net_margin": "合并净利率", "parent_net_margin": "归母净利率",
    "selling_expense_ratio": "销售费用率", "administrative_expense_ratio": "管理费用率",
    "research_expense_ratio": "研发费用率", "finance_expense_ratio": "财务费用率",
    "research_expense": "研发费用", "period_expense_ratio": "销管研财合计费用率"}
_RATIOS = {
    "gross_margin": ("revenue", "cost_of_sales"),
    "consolidated_net_margin": ("consolidated_net_profit", "revenue"),
    "parent_net_margin": ("parent_profit", "revenue"),
    "selling_expense_ratio": ("selling_expense", "revenue"),
    "administrative_expense_ratio": ("administrative_expense", "revenue"),
    "research_expense_ratio": ("research_expense", "revenue"),
    "finance_expense_ratio": ("finance_expense", "revenue"),
    "period_expense_ratio": ("selling_expense", "administrative_expense", "research_expense",
                              "finance_expense", "revenue"),
}
_ALIASES = {"admin_expense_ratio": "administrative_expense_ratio"}
_CNY = {"元": Decimal(1), "千元": Decimal(1000), "万元": Decimal(10000), "亿元": Decimal(100000000),
        "CNY": Decimal(1), "人民币元": Decimal(1)}
_SCOPE = ("确定的是列示金额及公式得出的这一子期间比较；合并范围、重述与因果解释单列评估，"
          "不据此确认整幅图的历史走势或预测未来收益。")


def _number(value):
    try:
        number = Decimal(str(value).replace(",", "").replace("%", "").strip())
        return number if number.is_finite() else None
    except (InvalidOperation, TypeError, ValueError):
        return None


def _period(interval):
    start, end = date.fromisoformat(str(interval["start"])), date.fromisoformat(str(interval["end"]))
    if start.year != end.year or start.day != 1:
        raise ValueError("图表取证期间不是明确的同年区间")
    if (start.month, end.month) == (1, 12):
        return f"{end.year}FY", "annual", f"{end.year}年全年"
    if (start.month, end.month) == (1, 9):
        return f"{end.year}Q1-Q3", "cumulative", f"{end.year}年前三季度"
    if (start.month, end.month) == (1, 6):
        return f"{end.year}H1", "cumulative", f"{end.year}年上半年"
    if (start.month, end.month) in {(1, 3), (4, 6), (7, 9), (10, 12)}:
        q = (end.month - 1) // 3 + 1
        return f"{end.year}Q{q}", "quarterly", f"{end.year}年单季Q{q}"
    raise ValueError("图表取证期间未被支持")


def _validate_raw(value, report, *, extended=False):
    cls = ExtendedFinancialValue if extended else BoundValue
    item = cls.model_validate(value).model_dump(mode="json")
    state, original = _numeric(item["raw_value"])
    pieces = item["evidence"]
    if (item["pdf_sha256"] != report["pdf_sha256"] or item["filing_id"] != report["filing_id"]
            or item["scope"] != "consolidated" or item["currency"] != "CNY"
            or state != "numeric" or original != _number(item["original_decimal"])
            or original * _CNY[item["scale"]] != _number(item["amount_cny"])
            or not any(p["role"] == "scope" and "合并" in p["exact_text"] for p in pieces)
            or not any(p["role"] == "value" and p["id"] == item["row"]["value_id"]
                       and p["exact_text"] == item["raw_value"] for p in pieces)):
        raise ValueError("金额、财报原件、范围或原格证明不一致")
    _period(item["interval"])
    return item


def _signature(value):
    return tuple(value[k] for k in ("pdf_sha256", "filing_id", "scope", "currency", "scale", "adjustment"))


def _compatible(prior, current):
    if not prior or not current or len({_signature(v) for v in (*prior, *current)}) != 1:
        return False
    p, c = prior[0]["interval"], current[0]["interval"]
    if any(v["interval"] != p for v in prior) or any(v["interval"] != c for v in current):
        return False
    a, b = date.fromisoformat(p["start"]), date.fromisoformat(c["start"])
    return (b.year == a.year + 1 and p["start"][5:] == c["start"][5:]
            and p["end"][5:] == c["end"][5:])


def _facts(report):
    facts, rejected, primary = {}, [], {}
    for comparison in report.get("analysis", {}).get("comparisons", []):
        metric = comparison.get("metric")
        if comparison.get("result", {}).get("status") != "calculated":
            continue
        try:
            prior, current = (_validate_raw(comparison[side], report) for side in ("prior", "current"))
            if (prior["metric"] != metric or current["metric"] != metric or not _compatible([prior], [current])
                    or prior["row"]["row_id"] != current["row"]["row_id"]):
                raise ValueError("同表同行对应期间未证明")
            primary[metric] = (prior, current)
            if metric in {"revenue", "parent_profit"}:
                facts[metric] = _fact(metric, [prior], [current])
        except (ValueError, KeyError, TypeError) as error:
            rejected.append({"metric": metric, "reason": str(error)})
    values = []
    for value in report.get("extended", {}).get("values", []):
        try:
            values.append(_validate_raw(value, report, extended=True))
        except (ValueError, KeyError, TypeError) as error:
            rejected.append({"metric": value.get("metric"), "reason": str(error)})
    years = sorted({date.fromisoformat(v["interval"]["start"]).year for v in values})
    if len(years) == 2:
        for metric in ("research_expense",):
            pair = [[v for v in values if v["metric"] == metric and int(v["interval"]["start"][:4]) == year] for year in years]
            if all(len(side) == 1 for side in pair) and _compatible(*pair):
                facts[metric] = _fact(metric, *pair)
        for metric, ingredients in _RATIOS.items():
            groups = []
            for year in years:
                selected = []
                for component in ingredients:
                    choices = [v for v in values if v["metric"] == component
                               and int(v["interval"]["start"][:4]) == year]
                    if component == "parent_profit" and component in primary:
                        choices = [v for v in primary[component] if int(v["interval"]["start"][:4]) == year]
                    signatures = {(v["amount_cny"], _signature(v), json.dumps(v["interval"], sort_keys=True)) for v in choices}
                    if len(signatures) != 1:
                        selected = []
                        break
                    selected.append(choices[0])
                groups.append(selected)
            if all(groups) and _compatible(*groups):
                # Components belong to the same source statement, with an explicit
                # exception for the separately bound attributable-profit row.
                statement_ids = {v.get("statement_id", v["row"]["table_id"])
                                 for group in groups for v in group if v["metric"] != "parent_profit"}
                if len(statement_ids) == 1:
                    try:
                        facts[metric] = _fact(metric, *groups)
                    except (ValueError, KeyError, TypeError) as error:
                        rejected.append({"metric": metric, "reason": str(error)})
    return facts, rejected


def _compute(metric, values):
    amounts = {v["metric"]: Decimal(v["amount_cny"]) for v in values}
    if metric not in _RATIOS:
        amount = amounts[metric]
        return amount, f"原格金额 {amount} 元"
    revenue = amounts["revenue"]
    if revenue <= 0:
        raise ValueError("收入非正，未计算费用率或利润率")
    if metric == "gross_margin":
        numerator = revenue - amounts["cost_of_sales"]
        formula = f"({revenue} - {amounts['cost_of_sales']}) / {revenue} × 100"
    else:
        components = [amounts[k] for k in _RATIOS[metric] if k != "revenue"]
        numerator = sum(components, Decimal(0))
        formula = "(" + " + ".join(map(str, components)) + f") / {revenue} × 100"
    return numerator / revenue * 100, formula


def _fact(metric, prior, current):
    with localcontext() as context:
        context.prec = 50
        before, before_formula = _compute(metric, prior)
        after, after_formula = _compute(metric, current)
        delta = after - before
        percent = delta / before * 100 if metric not in _RATIOS and before > 0 else None
    p, basis, p_label = _period(prior[0]["interval"])
    c, _, c_label = _period(current[0]["interval"])
    return {"metric": metric, "unit": "%" if metric in _RATIOS else "CNY", "period_basis": basis,
        "prior_period": p, "current_period": c, "prior_label": p_label, "current_label": c_label,
        "prior": str(before), "current": str(after), "difference": str(delta),
        "change_percent": str(percent) if percent is not None else None,
        "prior_values": prior, "current_values": current,
        "formulas": {"prior": before_formula, "current": after_formula,
                     "change": f"{after} - {before} = {delta}"}}


def _targets(observation):
    series = observation.get("series") or []
    if series:
        targets = []
        for item in series:
            metric = _ALIASES.get(item.get("metric"), item.get("metric"))
            metric = {"revenue_yoy": "revenue", "parent_profit_yoy": "parent_profit"}.get(metric, metric)
            if metric in _LABELS and metric not in targets:
                targets.append(metric)
        if targets:
            return targets
    text = observation.get("title", "") + " " + observation.get("metric", "")
    if "归母净利润" in text:
        return ["parent_profit"]
    if "营业收入" in text:
        return ["revenue"]
    if "毛利率" in text:
        return ["gross_margin", "consolidated_net_margin"]
    if "期间费用" in text or "销售费用率" in text:
        return ["selling_expense_ratio", "administrative_expense_ratio", "research_expense_ratio", "finance_expense_ratio"]
    if "研发费用" in text:
        return ["research_expense", "research_expense_ratio"]
    return []


def _chart_basis(observation, metric):
    series = [s for s in observation.get("series", [])
              if _ALIASES.get(s.get("metric"), s.get("metric")) == metric]
    bases = {s.get("period_basis") for s in series}
    if len(bases) == 1 and next(iter(bases)) in {"annual", "cumulative", "quarterly"}:
        return next(iter(bases))
    text = observation.get("title", "") + " " + observation.get("metric", "")
    if "单季" in text or "当季" in text or ("研发费用率情况" in text and "当季" in observation.get("reading", "")):
        return "quarterly"
    period = re.sub(r"\s+", "", observation.get("period", ""))
    if "Q1-Q3" in period or "Q1—Q3" in period or "前三季度" in period:
        return "cumulative"
    if re.search(r"20\d{2}Q[1-4]", period):
        return "quarterly"
    return "annual" if re.search(r"20\d{2}", period) else "unknown"


def _normalize_period(text, basis):
    text = re.sub(r"\s+", "", str(text)).replace("年", "")
    year = re.search(r"20\d{2}", text)
    if not year:
        return None
    y = year[0]
    if any(t in text for t in ("Q1-Q3", "Q1—Q3", "前三季度", "1-9月", "9M")):
        return y + "Q1-Q3"
    if "H1" in text or "上半年" in text:
        return y + "H1"
    quarter = re.search(r"Q([1-4])", text)
    if quarter:
        return y + "Q" + quarter[1]
    return y + "FY" if basis == "annual" else None


def _chart_consistency(observation, fact):
    """Compare only readings with matching series definitions and exact intervals."""
    matches = []
    metric = fact["metric"]
    for series in observation.get("series", []):
        series_metric = _ALIASES.get(series.get("metric"), series.get("metric"))
        yoy = series_metric == metric + "_yoy" and metric in {"revenue", "parent_profit"}
        if series_metric != metric and not yoy:
            continue
        for point in series.get("points", []):
            period = _normalize_period(point.get("period", ""), series.get("period_basis"))
            side = "prior" if period == fact["prior_period"] else "current" if period == fact["current_period"] else None
            if side is None:
                continue
            unit = str(series.get("unit", "")).strip()
            if yoy and (side != "current" or fact["change_percent"] is None or fact["period_basis"] == "quarterly"):
                # Quarter-grid comparisons here are sequential QoQ, never the
                # year-on-year line drawn alongside a quarterly bar.
                continue
            factor = Decimal(1) if unit in {"%", "百分比"} and (fact["unit"] == "%" or yoy) else _CNY.get(unit) if fact["unit"] == "CNY" and not yoy else None
            if factor is None:
                matches.append({"period": period, "status": "unit_unknown"})
                continue
            source = Decimal(fact["change_percent"] if yoy else fact[side]) / factor
            read = _number(point.get("value"))
            if point.get("approximate") or point.get("read_method") == "axis_estimate":
                lower, upper = _number(point.get("lower")), _number(point.get("upper"))
                status = ("approximate_consistent" if lower is not None and upper is not None and lower <= source <= upper
                          else "conflict" if lower is not None and upper is not None else "unbounded_estimate")
            elif read is not None:
                tolerance = Decimal(1).scaleb(read.as_tuple().exponent) / 2
                status = "matched" if abs(source - read) <= tolerance else "conflict"
            else:
                status = "unreadable"
            matches.append({"period": period, "metric": series_metric, "status": status, "source_value": str(source), "unit": unit,
                            "visual_value": point.get("value")})
    statuses = {p["status"] for p in matches}
    status = ("conflict" if "conflict" in statuses else "matched" if statuses == {"matched"} else
              "approximate_consistent" if statuses and statuses <= {"matched", "approximate_consistent"} else "not_read")
    return {"status": status, "points": matches,
            "scope": "仅核对列明的指标、单位及期间，不替未读取的历史点或转折背书。"}


def _meaning(metric, delta):
    if metric == "revenue":
        return "收入规模扩大。" if delta > 0 else "收入规模收缩。" if delta < 0 else "收入规模持平。"
    if metric == "parent_profit":
        return "归属股东的账面盈利增加。" if delta > 0 else "归属股东的账面盈利减少。" if delta < 0 else "归属股东的账面盈利持平。"
    if metric == "research_expense":
        return "列示研发费用增加，反映本期研发费用投入规模扩大；不单凭投入金额判断研发产出。" if delta > 0 else "列示研发费用减少，需结合项目进度、资本化与费用分类判断原因。" if delta < 0 else "列示研发费用持平。"
    if metric == "gross_margin":
        return "收入扣除营业成本后的留存比例提高，毛利环节改善。" if delta > 0 else "收入扣除营业成本后的留存比例下降，毛利环节承压。" if delta < 0 else "毛利留存比例持平。"
    if metric in {"consolidated_net_margin", "parent_net_margin"}:
        return "对应盈利占收入的比例提高。" if delta > 0 else "对应盈利占收入的比例降低。" if delta < 0 else "对应盈利占收入的比例持平。"
    return ("相关费用占收入的比例降低，利润表结构中的费用占用减轻；不直接证明费用下降导致利润变化。"
            if delta < 0 else "相关费用占收入的比例提高，需结合投入用途和未来产出判断；不将研发投入增加直接视为经营恶化。"
            if delta > 0 else "相关费用占收入的比例持平。")


def _conclusion(observation, fact, report):
    metric, delta = fact["metric"], Decimal(fact["difference"])
    label, before, after = _LABELS[metric], Decimal(fact["prior"]), Decimal(fact["current"])
    if fact["unit"] == "%":
        movement = f"提高{abs(delta):.2f}" if delta > 0 else f"下降{abs(delta):.2f}" if delta < 0 else "持平0.00"
        text = f"{fact['prior_label']}→{fact['current_label']}，{label}由{before:.2f}%变为{after:.2f}%，{movement}个百分点。"
    else:
        movement = f"同比{Decimal(fact['change_percent']):+.2f}%" if fact["change_percent"] is not None else f"金额变化{delta:,.2f}元"
        text = f"{fact['prior_label']}→{fact['current_label']}，{label}由{before / Decimal(100000000):.2f}亿元变为{after / Decimal(100000000):.2f}亿元，{movement}。"
    pieces = list({(p["id"], p["role"]): p for v in (*fact["prior_values"], *fact["current_values"]) for p in v["evidence"]}.values())
    consistency = _chart_consistency(observation, fact)
    limitations = [_SCOPE]
    linkage = "source_table_comparison"
    if fact["period_basis"] == "cumulative":
        limitations.append("同比基期由财报同期间原格补齐；图中全年柱与最新累计柱不直接比较。")
    if metric in {"consolidated_net_margin", "parent_net_margin"}:
        names = [s.get("name", "") for s in observation.get("series", []) if s.get("metric") == metric]
        marker = "合并" if metric == "consolidated_net_margin" else "归母"
        if not any(marker in name for name in names):
            definition = "合并净利润/营业收入（含少数股东损益）" if metric == "consolidated_net_margin" else "归母净利润/营业收入"
            limitations.append(f"这里明确计算{definition}；图中泛称‘净利率’未证明分子定义，未认证其曲线。")
            consistency["definition_status"] = "chart_net_profit_definition_unproved"
            consistency["status"] = "definition_unknown"
    if consistency["status"] == "conflict":
        limitations.append("本子结论按财报原格得出；图像读数与原表存在差异，差异待查，未将该图点认证为正确。")
    elif consistency["status"] == "matched" and consistency["points"]:
        linkage = "source_table_comparison_with_matched_chart_points"
    result = {"id": f"chart-grounded-{observation['chart_id']}-{metric}-{fact['current_period']}",
        "chart_id": observation["chart_id"], "title": label + "：已完成原格比较",
        "category": "confirmed_change" if delta != 0 else "unchanged", "status": "calculated",
        "metric": metric, "conclusion": text, "business_meaning": _meaning(metric, delta),
        "period_basis": fact["period_basis"], "prior_period": fact["prior_period"], "current_period": fact["current_period"],
        "scope": _SCOPE, "limitations": limitations, "proof_kind": linkage,
        "chart_source": observation.get("source", {}), "filing_id": report["filing_id"],
        "document_id": report["filing_document_id"], "pdf_sha256": report["pdf_sha256"],
        "values": [{"period": fact[s + "_period"], "value": fact[s], "unit": fact["unit"]} for s in ("prior", "current")],
        "calculations": [fact["formulas"]], "source_values": [*fact["prior_values"], *fact["current_values"]],
        "source_pieces": pieces, "chart_consistency": consistency}
    revenue = next((Decimal(v["amount_cny"]) for v in fact["current_values"] if v["metric"] == "revenue"), None)
    if revenue is not None and (metric == "gross_margin" or metric.endswith("expense_ratio")):
        sign = Decimal(1) if metric == "gross_margin" else Decimal(-1)
        with localcontext() as context:
            context.prec = 50
            equivalent = revenue * delta / 100 * sign
        item = "毛利额" if metric == "gross_margin" else "相关费用后的税前利润空间"
        result["conditional_implication"] = {
            "assumption": "固定本期营业收入，并假设其他成本费用及税收项目不变。",
            "conclusion": f"与上一比较期该比率的静态基准相比，这一比率变化对应{item}{equivalent / Decimal(100000000):+.2f}亿元。",
            "calculation": f"{revenue} × ({delta} / 100) × {sign} = {equivalent} 元",
            "limitation": "这是结构敏感性测算，不是实际利润变动的因果归因，也不是未来盈利预测。"}
    return result


def _quarter_values(item):
    """Validate original numeric cells; parent module proves title/header continuation."""
    from ._research_financial import _UNIT, _compact
    from .quarterly_facts import _HEADERS, _ROWS, _TITLE, _header

    labels = {metric: label for label, metric in _ROWS}
    accepted = []
    for raw in item.get("values", []):
        try:
            period = re.fullmatch(r"(20\d{2})Q([1-4])", raw["period"])
            amount = _number(raw["amount_cny"])
            pieces, row = raw["evidence"], raw["row"]
            values = [p for p in pieces if p["role"] == "value" and p["id"] == row["value_id"]]
            roles = {p["role"] for p in pieces}
            units = [p for p in pieces if p["role"] == "unit"]
            headers = [p for p in pieces if p["role"] == "header"]
            periods = [p for p in pieces if p["role"] == "period"]
            label = [p for p in pieces if p["role"] == "label" and p["id"] in row["label_ids"]]
            if (period is None or amount is None or len(values) != 1
                    or not {"value", "label", "header", "unit", "period"} <= roles
                    or not set(row["label_ids"]) <= {p["id"] for p in pieces if p["role"] == "label"}
                    or raw.get("unit") != "元" or raw.get("currency") != "CNY"
                    or raw.get("scope") != "issuer_reported_quarterly"
                    or raw.get("filing_id") != item["filing_id"] or raw.get("pdf_sha256") != item["pdf_sha256"]
                    or len(units) != 1 or not headers or len(periods) != 1 or not label
                    or _compact("".join(p["exact_text"] for p in label)) != labels.get(raw["metric"])
                    or _header("".join(p["exact_text"] for p in headers)) != _HEADERS[int(period[2]) - 1]
                    or not (title := _TITLE.fullmatch(_compact(periods[0]["exact_text"])))
                    or title[1] != period[1] or row["slot"] != int(period[2])
                    or not (unit := _UNIT.fullmatch(_compact(units[0]["exact_text"])))
                    or unit[1] != raw.get("scale")):
                continue
            state, original = _numeric(values[0]["exact_text"])
            if state != "numeric" or original * _CNY[raw["scale"]] != amount or raw.get("raw_value") != values[0]["exact_text"]:
                continue
            accepted.append(raw)
        except (ValueError, KeyError, TypeError):
            continue
    conflicts = {key for key in {(v["metric"], v["period"]) for v in accepted}
                 if len({v["amount_cny"] for v in accepted if (v["metric"], v["period"]) == key}) > 1}
    return [v for v in accepted if (v["metric"], v["period"]) not in conflicts]


def _quarter_facts(items, document_id, observation, report, documents=None):
    """Use only direct quarterly grids available at the research publication time."""
    output = {}
    chart_period = observation.get("period", "")
    years = [int(y) for y in re.findall(r"20\d{2}", chart_period)]
    minimum, maximum = (min(years), max(years)) if years else (2000, 2100)
    end_quarters = re.findall(r"(20\d{2})Q([1-4])(?![-—]Q)", chart_period)
    final_quarter = "".join((end_quarters[-1][0], "Q", end_quarters[-1][1])) if end_quarters else None
    for item in items:
        if document_id not in item.get("available_before", []) or report is None:
            continue
        try:
            if (item["filing_id"].split("-")[0] != report["filing_id"].split("-")[0]
                    or date.fromisoformat(item["published_at"][:10]) >= date.fromisoformat(report["cutoff"][:10])):
                continue
            if documents is not None:
                filing, research = documents[item["document_id"]], documents[document_id]
                if filing.sha256 != item["pdf_sha256"] or filing.meta.company != research.meta.company:
                    continue
        except (KeyError, ValueError, TypeError, AttributeError):
            continue
        values = [v for v in _quarter_values(item) if minimum <= int(v["period"][:4]) <= maximum
                  and (final_quarter is None or v["period"] <= final_quarter)]
        grouped = {}
        for value in values:
            grouped.setdefault(value["metric"], {})[value["period"]] = value
        for metric in ("revenue", "parent_profit", "parent_net_margin"):
            ingredients = ("parent_profit", "revenue") if metric == "parent_net_margin" else (metric,)
            periods = sorted(set.intersection(*(set(grouped.get(k, {})) for k in ingredients)))
            choices = [(a, b) for a, b in zip(periods, periods[1:])
                       if a[:4] == b[:4] and int(b[-1]) == int(a[-1]) + 1]
            if not choices:
                continue
            prior, current = choices[-1]
            if metric in output and output[metric]["current_period"] >= current:
                continue
            before_values = [grouped[k][prior] for k in ingredients]
            after_values = [grouped[k][current] for k in ingredients]
            metadata = {tuple(v.get(k) for k in ("filing_id", "pdf_sha256", "currency", "scale", "scope", "adjustment"))
                        for v in (*before_values, *after_values)}
            if len(metadata) != 1:
                continue
            with localcontext() as context:
                context.prec = 50
                if metric == "parent_net_margin":
                    if any(Decimal(v["amount_cny"]) <= 0 for v in (before_values[-1], after_values[-1])):
                        continue
                    before = Decimal(before_values[0]["amount_cny"]) / Decimal(before_values[1]["amount_cny"]) * 100
                    after = Decimal(after_values[0]["amount_cny"]) / Decimal(after_values[1]["amount_cny"]) * 100
                    formulas = {s: f"{vs[0]['amount_cny']} / {vs[1]['amount_cny']} × 100"
                                for s, vs in (("prior", before_values), ("current", after_values))}
                else:
                    before, after = Decimal(before_values[0]["amount_cny"]), Decimal(after_values[0]["amount_cny"])
                    formulas = {s: "季度摘要原格金额 " + vs[0]["amount_cny"] + " 元"
                                for s, vs in (("prior", before_values), ("current", after_values))}
                delta = after - before
                percent = delta / before * 100 if metric != "parent_net_margin" and before > 0 else None
            output[metric] = {"metric": metric, "unit": "%" if metric == "parent_net_margin" else "CNY",
                "period_basis": "quarterly", "prior_period": prior, "current_period": current,
                "prior_label": prior[:4] + "年单季Q" + prior[-1],
                "current_label": current[:4] + "年单季Q" + current[-1],
                "prior": str(before), "current": str(after), "difference": str(delta),
                "change_percent": str(percent) if percent is not None else None,
                "prior_values": before_values, "current_values": after_values,
                "formulas": {**formulas, "change": f"{after} - {before} = {delta}"},
                "quarterly_source": item}
    return output


def _current_source_values(report):
    values = []
    for c in report.get("analysis", {}).get("comparisons", []):
        if c.get("current"):
            try:
                values.append(_validate_raw(c["current"], report))
            except (ValueError, KeyError, TypeError):
                pass
    for v in report.get("supplemental_values", []):
        try:
            values.append(_validate_raw(v, report))
        except (ValueError, KeyError, TypeError):
            pass
    for v in report.get("extended", {}).get("values", []):
        try:
            values.append(_validate_raw(v, report, extended=True))
        except (ValueError, KeyError, TypeError):
            pass
    year = report["filing_id"].split("-")[-1][:4]
    output = {}
    for metric in {v["metric"] for v in values}:
        choices = [v for v in values if v["metric"] == metric and v["interval"]["start"].startswith(year)]
        signatures = {(v["amount_cny"], _signature(v), json.dumps(v["interval"], sort_keys=True)) for v in choices}
        if len(signatures) == 1:
            output[metric] = choices[-1]
    return output


def _control_tieout(quarterly, source, final_quarter):
    """Every control is required; a matching revenue alone cannot prove scope."""
    original = _quarter_values(quarterly)
    result = []
    for metric in ("revenue", "parent_profit", "operating_cash_flow"):
        rows = [v for v in original if v["metric"] == metric and int(v["period"][-1]) <= final_quarter]
        if len(rows) != final_quarter or metric not in source:
            return None
        total = sum((Decimal(v["amount_cny"]) for v in rows), Decimal(0))
        target = Decimal(source[metric]["amount_cny"])
        if total != target:
            return None
        result.append({"metric": metric, "quarter_sum": str(total), "statement_value": str(target),
            "status": "matches", "quarterly_values": [{k: v[k] for k in ("id", "metric", "period", "amount_cny", "row")} for v in rows],
            "statement_value_source": {k: source[metric][k] for k in ("observation_id", "filing_id", "pdf_sha256", "metric", "amount_cny", "row")}})
    return result


def _cross_filing_quarters(financial_bundle, document_id, target, documents=None):
    """Strict, current-year FY−9M and 9M−H1 listed differences.

    Three independent control amounts must tie to the same FY quarterly grid at
    every cumulative boundary.  That establishes useful scope consistency; it
    does not establish that every expense classification remained unchanged.
    """
    if target is None:
        return {}, []
    pools = [*financial_bundle.get("reports", []), *financial_bundle.get("supplemental_reports", [])]
    selected = {}
    for source in pools:
        try:
            if (source["filing_id"].split("-")[0] != target["filing_id"].split("-")[0]
                    or source["filing_id"].split("-")[-1][:4] != target["filing_id"].split("-")[-1][:4]
                    or ("available_before" in source and document_id not in source["available_before"])
                    or date.fromisoformat(source["cutoff"][:10]) > date.fromisoformat(target["cutoff"][:10])):
                continue
            if documents is not None:
                original, research = documents[source["filing_document_id"]], documents[document_id]
                if (original.sha256 != source["pdf_sha256"] or original.meta.company != research.meta.company
                        or original.meta.published_at is None or original.meta.published_at >= research.meta.published_at):
                    continue
            values = _current_source_values(source)
            if "revenue" not in values:
                continue
            _, _, label = _period(values["revenue"]["interval"])
            end = int(values["revenue"]["interval"]["end"][5:7])
            if values["revenue"]["interval"]["start"][5:] != "01-01" or end not in {6, 9, 12}:
                continue
            selected[end] = (source, values, label)
        except (ValueError, KeyError, TypeError, AttributeError):
            continue
    if not {9, 12} <= set(selected):
        return {}, []
    annual, annual_values, _ = selected[12]
    grid = next((q for q in financial_bundle.get("quarterly_facts", [])
                 if q["pdf_sha256"] == annual["pdf_sha256"] and document_id in q.get("available_before", [])), None)
    if grid is None:
        return {}, [{"reason": "缺少在研报时点可用的同年年度四季原表。"}]
    controls = {}
    for month, (_, values, _) in selected.items():
        proof = _control_tieout(grid, values, month // 3)
        if proof is not None:
            controls[month] = proof
    if not {9, 12} <= set(controls):
        return {}, [{"reason": "FY及9M收入、归母、经营现金流三项未全部与四季摘要完全勾稽。"}]
    quarters, refusals = {}, []
    for later, earlier, quarter in ((12, 9, 4), (9, 6, 3)):
        if earlier not in controls or later not in controls:
            continue
        end_source, end_values, _ = selected[later]
        start_source, start_values, _ = selected[earlier]
        derived = {}
        for metric in set(end_values) & set(start_values):
            a, b = end_values[metric], start_values[metric]
            if (any(a[k] != b[k] for k in ("currency", "scale", "scope", "adjustment"))
                    or any(v["scope"] != "consolidated" for v in (a, b))
                    or a["interval"]["start"] != b["interval"]["start"]):
                refusals.append({"metric": metric, "quarter": quarter, "reason": "单位、合并范围、调整标记或起始期间不一致。"})
                continue
            difference = Decimal(a["amount_cny"]) - Decimal(b["amount_cny"])
            derived[metric] = {"metric": metric, "amount_cny": str(difference), "period": a["interval"]["start"][:4] + f"Q{quarter}",
                "scope": "cross_filing_listed_difference", "currency": "CNY", "scale": "元",
                "evidence": [dict(p, pdf_sha256=v["pdf_sha256"], filing_id=v["filing_id"]) for v in (a, b) for p in v["evidence"]],
                "sources": [a, b], "calculation": f"{a['amount_cny']} - {b['amount_cny']} = {difference} 元"}
        quarters[quarter] = {"values": derived, "source": end_source,
            "proof": {"rule": "three-control-current-year-listed-difference-v1", "later_boundary": controls[later],
                "earlier_boundary": controls[earlier], "source_filings": [end_source["filing_id"], start_source["filing_id"]],
                "prior_versions_used": False,
                "prior_versions": [{"filing_id": s["filing_id"], "period": v["interval"], "adjustment": v["adjustment"]}
                    for s in (end_source, start_source) for c in s.get("analysis", {}).get("comparisons", [])
                    for v in [c.get("prior")] if v is not None]}}
    return quarters, refusals


def _derived_chart_fact(metric, quarters):
    ingredients = _RATIOS.get(metric, (metric,))
    if 4 not in quarters or any(k not in quarters[4]["values"] for k in ingredients):
        return None
    if 3 not in quarters or any(k not in quarters[3]["values"] for k in ingredients):
        return None  # A lone derived level is published separately below.
    previous = [quarters[3]["values"][k] for k in ingredients]
    current = [quarters[4]["values"][k] for k in ingredients]
    with localcontext() as context:
        context.prec = 50
        before, before_formula = _compute(metric, previous)
        after, after_formula = _compute(metric, current)
        delta = after - before
        percent = delta / before * 100 if metric not in _RATIOS and before > 0 else None
    year = current[0]["period"][:4]
    return {"metric": metric, "unit": "%" if metric in _RATIOS else "CNY", "period_basis": "quarterly",
        "prior_period": year + "Q3", "current_period": year + "Q4", "prior_label": year + "年单季Q3派生值",
        "current_label": year + "年单季Q4派生值", "prior": str(before), "current": str(after),
        "difference": str(delta), "change_percent": str(percent) if percent is not None else None,
        "prior_values": previous, "current_values": current,
        "formulas": {"prior": before_formula, "current": after_formula, "change": f"{after} - {before} = {delta}"},
        "derivation_proof": {"prior": quarters[3]["proof"], "current": quarters[4]["proof"]},
        "derived_source": quarters[4]["source"]}


def _single_derived_conclusion(observation, metric, quarters):
    if 4 not in quarters:
        return None
    quarter = quarters[4]
    ingredients = _RATIOS.get(metric, (metric,))
    if any(k not in quarter["values"] for k in ingredients):
        return None
    values = [quarter["values"][k] for k in ingredients]
    with localcontext() as context:
        context.prec = 50
        amount, formula = _compute(metric, values)
    period = values[0]["period"]
    unit = "%" if metric in _RATIOS else "CNY"
    displayed = f"{amount:.2f}%" if unit == "%" else f"{amount / Decimal(100000000):.2f}亿元"
    source = quarter["source"]
    fact = {"metric": metric, "unit": unit, "period_basis": "quarterly", "prior_period": None,
            "current_period": period, "current": str(amount), "change_percent": None}
    return {"id": f"chart-derived-level-{observation['chart_id']}-{metric}-{period}", "chart_id": observation["chart_id"],
        "semantic_key": f"{source['pdf_sha256']}:{metric}:{period}:derived_level",
        "title": _LABELS[metric] + "：已完成本期列示差额测算", "category": "confirmed_fact", "status": "calculated",
        "comparison_type": "single_period_derived", "proof_kind": "cross_filing_listed_arithmetic",
        "metric": metric, "period_basis": "quarterly", "current_period": period,
        "conclusion": f"按FY−9M列示值推导，{period}的{_LABELS[metric]}差额口径为{displayed}；缺少同范围上一季组合，没有据此判断升降。",
        "business_meaning": "该数值可用于局部图点及量级核对；相关行分类保持一致时才对应真实单季经营口径。",
        "scope": "只确认本期两披露列示金额差额及公式，不把单一期水平写成已确认变化。",
        "limitations": ["收入、归母及经营现金流与四季摘要逐边界完全勾稽；总额勾稽不单独证明所有费用行没有重分类。"],
        "filing_id": source["filing_id"], "document_id": source["filing_document_id"], "pdf_sha256": source["pdf_sha256"],
        "chart_source": observation.get("source", {}), "values": [{"period": period, "value": str(amount), "unit": unit}],
        "calculations": [{"current": formula}], "source_values": values,
        "source_pieces": [p for v in values for p in v["evidence"]], "derivation_proof": quarter["proof"],
        "chart_consistency": _chart_consistency(observation, fact)}


def ground_chart_review(review, financial_bundle, documents=None, *, legacy_period_wording=False):
    """Return a copy with independently proved subclaims and residual visual scope.

    ``financial_bundle`` must be produced/verified by research_financial_bridge.
    Its report-document binding also prevents using future annual data in an
    earlier quarterly research report.  No chart text can override that binding.
    """
    result = copy.deepcopy(review)
    financial_bundle, rejected = bind_financial_reports(financial_bundle, documents)
    source_pool = financial_bundle.get("reference_scope", {}).get("schema_version") == "selected-chart-sources-v1"
    reports = {r["report_document_id"]: r for r in financial_bundle.get("reports", [])}
    conclusions = []
    facts_by_doc = {}
    derived_by_doc = {}
    fact_pools = {}
    if source_pool:
        for source in financial_bundle.get("reports", []):
            if documents is not None:
                try:
                    research = documents[source["report_document_id"]]
                    filing = documents[source["filing_document_id"]]
                    if (research.meta.company != filing.meta.company or filing.sha256 != source["pdf_sha256"]
                            or filing.meta.published_at is None or research.meta.published_at is None
                            or filing.meta.published_at >= research.meta.published_at):
                        continue
                except (KeyError, ValueError, TypeError, AttributeError):
                    continue
            facts, errors = _facts(source)
            fact_pools.setdefault(source["report_document_id"], []).append((source, facts))
            rejected.extend({"document_id": source["report_document_id"], **error} for error in errors)
    for document_id, report in reports.items():
        if documents is not None:
            try:
                research, filing = documents[document_id], documents[report["filing_document_id"]]
                if (research.meta.company != filing.meta.company or filing.sha256 != report["pdf_sha256"]
                        or filing.meta.published_at is None or research.meta.published_at is None
                        or filing.meta.published_at >= research.meta.published_at):
                    raise ValueError("发行主体、原件或历史可用时点不符")
            except (KeyError, ValueError, TypeError, AttributeError) as error:
                rejected.append({"document_id": document_id, "reason": str(error)})
                continue
        facts_by_doc[document_id], errors = _facts(report)
        rejected.extend({"document_id": document_id, **error} for error in errors)
        derived_by_doc[document_id], errors = _cross_filing_quarters(financial_bundle, document_id, report, documents)
        rejected.extend({"document_id": document_id, **error} for error in errors)
    for observation in result.get("observations", []):
        document_id = observation.get("source", {}).get("document_id")
        report, facts = reports.get(document_id), facts_by_doc.get(document_id, {})
        accepted, unavailable = [], []
        targets = _targets(observation)
        quarterly = _quarter_facts(financial_bundle.get("quarterly_facts", []), document_id, observation, report, documents)
        # A clearly named supplementary attributable-profit ratio can answer the
        # quarterly profitability question even when the plot's generic net-
        # margin numerator is undefined.  It never certifies that generic line.
        derived_quarters = derived_by_doc.get(document_id, {})
        if "毛利率" in observation.get("title", "") and _chart_basis(observation, "gross_margin") == "quarterly":
            if "parent_net_margin" in quarterly and "parent_net_margin" not in targets and not _derived_chart_fact("consolidated_net_margin", derived_quarters):
                targets.append("parent_net_margin")
        for metric in targets:
            fact = facts.get(metric)
            basis = _chart_basis(observation, metric)
            source_report = report
            if source_pool and basis in {"annual", "cumulative"}:
                choices = [(source, pool[metric]) for source, pool in fact_pools.get(document_id, [])
                    if metric in pool and pool[metric]["period_basis"] == basis]
                if choices:
                    source_report, fact = max(choices, key=lambda pair: pair[1]["current_period"])
            if basis == "quarterly":
                fact = quarterly.get(metric)
                if fact:
                    q_source = fact["quarterly_source"]
                    source_report = {"filing_id": q_source["filing_id"], "filing_document_id": q_source["document_id"],
                                     "pdf_sha256": q_source["pdf_sha256"]}
                else:
                    try:
                        fact = _derived_chart_fact(metric, derived_quarters)
                    except (ValueError, KeyError, TypeError):
                        fact = None
                    if fact:
                        source_report = fact["derived_source"]
            if fact is None or (basis == "annual" and fact["period_basis"] != "annual"):
                if basis == "quarterly":
                    try:
                        level = _single_derived_conclusion(observation, metric, derived_quarters)
                    except (ValueError, KeyError, TypeError):
                        level = None
                    if level:
                        accepted.append(level)
                        conclusions.append(level)
                        continue
                unavailable.append(_LABELS[metric] + "：当前图示期间尚无对应原表组合，未套用全年或累计口径。")
                continue
            try:
                conclusion = _conclusion(observation, fact, source_report)
                if basis == "quarterly":
                    conclusion["conclusion"] = conclusion["conclusion"].replace("同比", "环比")
                    conclusion["limitations"].append("仅比较同一年度同一份季度摘要中的相邻两季，环比包含季节性；不能据此认定同比改善或恶化。")
                    if metric == "parent_net_margin":
                        conclusion["limitations"].append("独立补充计算的是归母净利润/营业收入，未将其冒充图中定义不明的‘净利率’曲线。")
                if fact.get("derivation_proof"):
                    conclusion["proof_kind"] = "cross_filing_listed_arithmetic"
                    conclusion["comparison_type"] = "current_year_cross_filing_qoq"
                    conclusion["derivation_proof"] = fact["derivation_proof"]
                    conclusion["conclusion"] = "按FY−9M及9M−H1的列示值推导：" + conclusion["conclusion"]
                    conclusion["scope"] = "已确认三份披露列示值的差额及比率变化；同年收入、归母、经营现金流与年度季度摘要逐边界完全勾稽。费用重分类及经济口径仍另行评估，不推导上年季度同比。"
                    conclusion["business_meaning"] = "在三份披露相关行分类保持一致的前提下，" + conclusion["business_meaning"]
                    conclusion["limitations"].append("三项总额勾稽不证明各费用行绝无重分类；保留各披露原值与调整版本，未用上年不同呈报版本作同比。")
                conclusion["semantic_key"] = f"{conclusion['pdf_sha256']}:{metric}:{fact['prior_period']}:{fact['current_period']}"
                if legacy_period_wording and conclusion.get("conditional_implication"):
                    implication = conclusion["conditional_implication"]
                    implication["conclusion"] = implication["conclusion"].replace("与上一比较期该比率", "与上年该比率")
                accepted.append(conclusion)
                conclusions.append(conclusion)
            except (ValueError, KeyError, TypeError) as error:
                unavailable.append(_LABELS[metric] + "：" + str(error))
        if source_pool:
            # Earlier selected originals can prove older *read* endpoints. This
            # does not expand one latest annual fact over the historical curve.
            keys = {(claim["metric"], claim.get("prior_period"), claim.get("current_period"), claim.get("pdf_sha256"))
                for claim in accepted}
            for source, pool in fact_pools.get(document_id, []):
                for metric in targets:
                    fact = pool.get(metric)
                    if not fact or _chart_basis(observation, metric) != fact["period_basis"]:
                        continue
                    key = (metric, fact["prior_period"], fact["current_period"], source["pdf_sha256"])
                    if key in keys:
                        continue
                    consistency = _chart_consistency(observation, fact)
                    if not consistency["points"]:
                        continue
                    try:
                        claim = _conclusion(observation, fact, source)
                        claim["id"] += "-" + source["pdf_sha256"][:12]
                        claim.update(fact_type="historical_chart_support", comparison_type="historical_source_comparison")
                        claim["semantic_key"] = f"{source['pdf_sha256']}:{metric}:{fact['prior_period']}:{fact['current_period']}"
                        claim["scope"] += "仅补充已有读取端点对应的历史原表，不计为新的当期经营变化。"
                        keys.add(key)
                        accepted.append(claim)
                        conclusions.append(claim)
                    except (ValueError, KeyError, TypeError) as error:
                        unavailable.append(_LABELS[metric] + "：" + str(error))
        unsupported = ["较早年份的连续单调、转折点及全历史走势尚未由逐期原值覆盖。", *unavailable]
        observation["grounding"] = {"status": "partially_verified" if accepted else "no_source_comparison",
            "confirmed_subclaims": accepted, "unsupported_scope": unsupported}
    result["chart_conclusions"] = conclusions
    result["grounding"] = {"schema_version": "chart-grounding-v1", "project_model_calls": 0,
        "charts_with_source_conclusions": len({c["chart_id"] for c in conclusions}),
        "confirmed_subclaims": sum(c["category"] == "confirmed_change" for c in conclusions),
        "unchanged_subclaims": sum(c["category"] == "unchanged" for c in conclusions),
        "chart_point_conflicts": sum(c["chart_consistency"]["status"] == "conflict" for c in conclusions),
        "rejected_sources": rejected,
        "scope": "按指标和期间确认局部结论，图数、结论数和图点一致性分别计数。"}
    if not legacy_period_wording:
        result["grounding"]["wording_version"] = "chart-wording-v2"
    if source_pool:
        result["grounding"]["source_pool_version"] = "selected-chart-sources-v1"
    payload = json.dumps(result["chart_conclusions"], ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()
    result["grounding"]["conclusions_sha256"] = hashlib.sha256(payload).hexdigest()
    return result
