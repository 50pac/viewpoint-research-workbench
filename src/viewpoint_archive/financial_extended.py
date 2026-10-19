"""Separate native consolidated-income-statement values and reproducible ratios.

Uses already captured supplemental pages. Frozen financial bundles and their
metric enums are untouched; causal attribution is deliberately left to notes.
"""
from __future__ import annotations

import calendar
import hashlib
import re
from datetime import date
from decimal import Decimal, localcontext
from pathlib import Path
from typing import Literal

from pydantic import model_validator

from ._financial_context import _numeric, _scale
from ._financial_pdf import PdfEvidence, _validate_evidence
from ._financial_periods import CalendarInterval
from ._financial_values import Adjustment, EvidencePiece, RowLocator
from ._research_financial import (
    _FORBIDDEN,
    _MONTH,
    _UNIT,
    _compact,
    _furniture,
    _hash,
    _interval,
    _lanes,
    _piece,
)
from .domain import Record

METRIC_LABELS = {"revenue": "营业收入", "cost_of_sales": "营业成本", "selling_expense": "销售费用",
    "administrative_expense": "管理费用", "research_expense": "研发费用", "finance_expense": "财务费用",
    "consolidated_net_profit": "合并净利润", "profit_before_tax": "利润总额", "income_tax_expense": "所得税费用"}
_LABEL_METRIC = {v: k for k, v in METRIC_LABELS.items()}
_LABEL_METRIC["净利润"] = "consolidated_net_profit"
_PROFIT_PREFIX = ("营业总收入", "营业收入", "利息收入", "已赚保费", "手续费及佣金收入", "营业总成本",
    "营业成本", "利息支出", "手续费及佣金支出", "退保金", "赔付支出净额", "提取保险责任准备金净额",
    "保单红利支出", "分保费用", "税金及附加", "销售费用", "管理费用", "研发费用", "财务费用",
    "利息费用", "利息收入", "其他收益", "投资收益", "对联营企业和合营企业的投资收益",
    "以摊余成本计量的金融资产终止确认收益", "汇兑收益", "净敞口套期收益", "公允价值变动收益",
    "信用减值损失", "资产减值损失", "资产处置收益", "营业利润", "营业外收入", "营业外支出",
    "利润总额", "所得税费用", "净利润")
_CONTEXT = re.compile(r"单位[：:]|(?:合并|母公司)(?:利润表|现金流量表|资产负债表)|20\d{2}年|调整前|调整后|经重述")


def _label(text):
    text = _compact(text)
    text = re.sub(r"^(?:[一二三四五六七八九十]+、|其中[：:]|加[：:]|减[：:])", "", text)
    return re.sub(r"[（(](?:净亏损|亏损总额|亏损|损失)以.+[）)]$", "", text)


class ExtendedFinancialValue(Record):
    filing_id: str
    observation_id: str
    pdf_sha256: str
    metric: str
    raw_value: str
    original_decimal: Decimal
    amount_cny: Decimal
    interval: CalendarInterval
    scope: Literal["consolidated"] = "consolidated"
    currency: Literal["CNY"] = "CNY"
    scale: Literal["元", "千元", "万元", "亿元"]
    adjustment: Adjustment
    statement_id: str
    row: RowLocator
    evidence: tuple[EvidencePiece, ...]
    human_confirmation: Literal["pending"] = "pending"

    @model_validator(mode="after")
    def complete_source(self):
        state, raw = _numeric(self.raw_value)
        if (state != "numeric" or raw != self.original_decimal or not self.original_decimal.is_finite()
                or not self.amount_cny.is_finite() or _scale(self.original_decimal, self.scale) != self.amount_cny):
            raise ValueError("扩展金额必须为有限原值与一致的人民币金额")
        roles = {p.role for p in self.evidence}
        if (not {"value", "label", "header", "unit", "period", "scope"} <= roles
                or not self.statement_id or self.metric not in METRIC_LABELS
                or self.row.value_id not in {p.id for p in self.evidence if p.role == "value"}
                or not set(self.row.label_ids) <= {p.id for p in self.evidence if p.role == "label"}
                or not any(p.role == "scope" and _compact(p.exact_text) == "合并利润表" for p in self.evidence)):
            raise ValueError("扩展金额缺少合并利润表原格、表头、单位、期间或行定位证明")
        value_pieces = [p for p in self.evidence if p.role == "value" and p.id == self.row.value_id]
        label_pieces = [p for p in self.evidence if p.role == "label" and p.id in self.row.label_ids]
        unit_pieces = [p for p in self.evidence if p.role == "unit"]
        caption_pieces = [p for p in self.evidence if p.role == "period"]
        headers = [p for p in self.evidence if p.role == "header"]
        if (len(value_pieces) != 1 or value_pieces[0].exact_text != self.raw_value
                or len(label_pieces) != 1 or _LABEL_METRIC.get(_label(label_pieces[0].exact_text)) != self.metric
                or len(unit_pieces) != 1 or not (unit_match := _UNIT.fullmatch(_compact(unit_pieces[0].exact_text)))
                or unit_match[1] != self.scale or len(caption_pieces) != 1 or len(headers) != 1
                or not (caption_match := _MONTH.fullmatch(_compact(caption_pieces[0].exact_text)))):
            raise ValueError("金额、指标、单位或期间与所绑定的原文片段不一致")
        y, first_month, last_month = map(int, caption_match.groups())
        caption = CalendarInterval(start=date(y, first_month, 1),
            end=date(y, last_month, calendar.monthrange(y, last_month)[1]), kind=self.interval.kind)
        parsed_header = _interval(headers[0].exact_text, caption)
        if parsed_header is None or parsed_header != (self.interval, self.adjustment):
            raise ValueError("年度列头与所绑定的期间或调整口径不一致")
        return self


class ExtendedRefusal(Record):
    physical_page: int
    table_id: str | None = None
    metric: str | None = None
    reason: str


class ExtendedRatioComparison(Record):
    metric: str
    title: str
    status: Literal["calculated", "needs_evidence", "not_comparable"]
    prior_year: int
    current_year: int
    prior_percent: Decimal | None = None
    current_percent: Decimal | None = None
    change_pp: Decimal | None = None
    formula: str
    substituted_formulas: dict[str, str] = {}
    conclusion: str
    basis: str
    next_checks: tuple[str, ...]
    observation_ids: tuple[str, ...] = ()
    source_pieces: tuple[EvidencePiece, ...] = ()
    prior_values: tuple[ExtendedFinancialValue, ...] = ()
    current_values: tuple[ExtendedFinancialValue, ...] = ()


class ExtendedFinancial(Record):
    schema_version: Literal["extended-native-income-v1"] = "extended-native-income-v1"
    filing_id: str
    pdf_sha256: str
    rules_sha256: str
    values: tuple[ExtendedFinancialValue, ...]
    refusals: tuple[ExtendedRefusal, ...]
    ratios: tuple[ExtendedRatioComparison, ...]
    project_model_calls: Literal[0] = 0
    scope: str = "仅解释同一披露合并利润表的对应期间原格比率；费用率变化不直接证明净利润变化的原因。"


def _target(filing_id):
    filing = re.fullmatch(r"\d{6}-(20\d{2})(FY|H1|Q1|Q3)", filing_id)
    if filing is None:
        raise ValueError("扩展分析财报编号无效")
    return int(filing[1]), {"FY": 12, "H1": 6, "Q1": 3, "Q3": 9}[filing[2]]


def _continuation(page, table, regions, following):
    """Prove the complete ordered income prefix before inheriting two year lanes."""
    if following is None or not following.tables:
        raise ValueError("净利润续页不在已捕获窗口内")
    target = following.tables[0]
    target_regions = {r.id: r for r in following.regions}
    if len(target.grid[0]) != len(table.grid[0]):
        raise ValueError("利润表续页列数不同")
    if (any(not _furniture(r, page) for r in page.regions if r.kind == "line" and r.bbox[1] > table.bbox[3])
            or any(not _furniture(r, following) for r in following.regions
                   if r.kind == "line" and r.bbox[3] < target.bbox[1])):
        raise ValueError("利润表页缝存在未解释说明或其他报表上下文")
    if any(_FORBIDDEN.search(r.exact_text) for r in following.regions):
        raise ValueError("利润表续页存在特殊口径或预测限定")
    if any(_CONTEXT.search(target_regions[x].exact_text) for row in target.grid for x in row if x):
        raise ValueError("利润表续页格内有另一期间、单位、范围或调整口径")
    if any(abs(a - b) > 1 for a, b in zip(table.bbox[::2], target.bbox[::2], strict=True)):
        raise ValueError("利润表续页外边界不一致")
    for col in range(len(table.grid[0])):
        a = regions[table.grid[0][col]].bbox
        bs = [target_regions[row[col]].bbox for row in target.grid if all(row)]
        if not bs or any(abs(a[i] - b[i]) > 1 for b in bs for i in (0, 2)):
            raise ValueError("利润表续页列边界不一致")
    labels = [_label(regions[row[0]].exact_text) if row[0] else "" for row in table.grid[1:]]
    labels += [_label(target_regions[row[0]].exact_text) if row[0] else "" for row in target.grid]
    if tuple(labels[:len(_PROFIT_PREFIX)]) != _PROFIT_PREFIX:
        raise ValueError("营业收入至合并净利润的完整有序行序未证明，禁止继承表头")
    boundary = tuple(_piece(r, "continuation") for r in (*regions.values(), *target_regions.values()) if r.kind == "line")
    return target, target_regions, boundary


def _extract_values(evidence, filing_id):
    _validate_evidence(evidence)
    expected_year, expected_end = _target(filing_id)
    pages = {p.physical_page: p for p in evidence.pages}
    values, refusals = [], []
    for page in evidence.pages:
        regions = {r.id: r for r in page.regions}
        lines = [r for r in page.regions if r.kind == "line"]
        for title in (r for r in lines if _compact(r.exact_text) == "合并利润表"):
            candidates = [t for t in page.tables if t.bbox[1] > title.bbox[3]]
            if not candidates:
                refusals.append(ExtendedRefusal(physical_page=page.physical_page, reason="合并利润表未找到同页原生表格"))
                continue
            table = min(candidates, key=lambda t: t.bbox[1])
            try:
                if _FORBIDDEN.search("\n".join(r.exact_text for r in lines)):
                    raise ValueError("页内存在预测、范围限制或特殊口径")
                context = [r for r in lines if title.bbox[3] <= r.bbox[1] < table.bbox[1]]
                captions = [r for r in context if _MONTH.fullmatch(_compact(r.exact_text))]
                units = [r for r in context if _UNIT.fullmatch(_compact(r.exact_text))]
                if len(captions) != 1 or len(units) != 1:
                    raise ValueError("主表缺少唯一明确的年月区间或人民币单位")
                y, m, em = map(int, _MONTH.fullmatch(_compact(captions[0].exact_text)).groups())
                if (y, m, em) != (expected_year, 1, expected_end):
                    raise ValueError("利润表期间与所选财报编号不符")
                caption = CalendarInterval(start=date(y, 1, 1), end=date(y, em, calendar.monthrange(y, em)[1]),
                    kind="annual" if em == 12 else "half_year" if em == 6 else "explicit_month_interval")
                allowed = {r.id for r in (*captions, *units)}
                if any(r.id not in allowed and not re.fullmatch(r"编制单位[：:].+(?:有限公司|有限责任公司)",
                    _compact(r.exact_text)) for r in context):
                    raise ValueError("标题至表格间存在无法解释的上下文")
                scale = _UNIT.fullmatch(_compact(units[0].exact_text))[1]
                lanes = _lanes(table, regions)
                headers = [regions[table.grid[0][col]] for col in lanes]
                periods = [_interval(h.exact_text, caption) for h in headers]
                if any(p is None for p in periods) or {p[0].start.year for p in periods} != {y, y - 1}:
                    raise ValueError("两金额列未明确同期间相邻年度")
                if any(_CONTEXT.search(regions[x].exact_text) for row in table.grid[1:] for x in row if x):
                    raise ValueError("主表格内存在另一期间、单位、范围或调整口径")
                targets = [(table, regions, list(enumerate(table.grid[1:], 1)), ())]
                if not any(_label(regions[row[0]].exact_text) == "净利润" for row in table.grid[1:] if row[0]):
                    try:
                        nxt, nr, boundary = _continuation(page, table, regions, pages.get(page.physical_page + 1))
                        targets.append((nxt, nr, list(enumerate(nxt.grid)), boundary))
                    except ValueError as exc:
                        refusals.append(ExtendedRefusal(physical_page=page.physical_page,
                            table_id=table.id, metric="consolidated_net_profit", reason=str(exc)))
                for target, target_regions, rows, boundary in targets:
                    for row_index, row in rows:
                        if not row[0]:
                            continue
                        label = target_regions[row[0]]
                        metric = _LABEL_METRIC.get(_label(label.exact_text))
                        if metric is None:
                            continue
                        for col, header, period in zip(lanes, headers, periods, strict=True):
                            value = target_regions[row[col]] if row[col] else None
                            state, number = _numeric(value.exact_text) if value else ("blank", None)
                            if state != "numeric":
                                refusals.append(ExtendedRefusal(physical_page=target.physical_page,
                                    table_id=target.id, metric=metric, reason=f"{header.exact_text}原格为{state}，没有作为零值"))
                                continue
                            pieces = (_piece(value, "value"), _piece(label, "label"), _piece(header, "header"),
                                _piece(title, "scope"), _piece(units[0], "unit"), _piece(captions[0], "period"), *boundary)
                            row_locator = RowLocator(kind="native_grid", table_id=target.id,
                                row_id=f"{target.id}:row:{row_index}", slot=col, value_id=value.id, label_ids=(label.id,))
                            values.append(ExtendedFinancialValue(filing_id=filing_id,
                                observation_id="extended-native-" + _hash({"rule": "extended-native-v1",
                                    "pdf": evidence.pdf_sha256, "value": value.id, "statement": table.id,
                                    "evidence": [p.model_dump(mode="json") for p in pieces]}),
                                pdf_sha256=evidence.pdf_sha256, metric=metric, raw_value=value.exact_text,
                                original_decimal=number, amount_cny=_scale(number, scale), interval=period[0],
                                scale=scale, adjustment=period[1], statement_id=table.id, row=row_locator, evidence=pieces))
            except (ValueError, KeyError, IndexError) as exc:
                refusals.append(ExtendedRefusal(physical_page=page.physical_page, table_id=table.id, reason=str(exc)))
    return tuple(values), tuple(refusals)


_RATIOS = (
    ("gross_margin", "毛利率", ("revenue", "cost_of_sales"), "(营业收入 - 营业成本) / 营业收入 × 100", "gross"),
    ("selling_expense_ratio", "销售费用率", ("selling_expense", "revenue"), "销售费用 / 营业收入 × 100", "expense"),
    ("administrative_expense_ratio", "管理费用率", ("administrative_expense", "revenue"), "管理费用 / 营业收入 × 100", "expense"),
    ("research_expense_ratio", "研发费用率", ("research_expense", "revenue"), "研发费用 / 营业收入 × 100", "expense"),
    ("finance_expense_ratio", "财务费用率", ("finance_expense", "revenue"), "财务费用 / 营业收入 × 100", "expense"),
    ("consolidated_net_margin", "合并净利率", ("consolidated_net_profit", "revenue"), "合并净利润 / 营业收入 × 100", "net"),
    ("period_expense_ratio", "期间费用合计率", ("selling_expense", "administrative_expense", "research_expense", "finance_expense", "revenue"),
     "(销售费用 + 管理费用 + 研发费用 + 财务费用) / 营业收入 × 100", "expense"),
)


def _formula(values, metric):
    amounts = {v.metric: v.amount_cny for v in values}
    revenue = amounts["revenue"]
    if metric == "gross_margin":
        numerator = revenue - amounts["cost_of_sales"]
        text = f"({revenue} - {amounts['cost_of_sales']}) / {revenue} × 100"
    else:
        numerator_values = [v.amount_cny for v in values if v.metric != "revenue"]
        numerator = sum(numerator_values, Decimal(0))
        text = "(" + " + ".join(str(v) for v in numerator_values) + f") / {revenue} × 100"
    return numerator / revenue * 100, text


def analyze_extended_values(values, filing_id: str) -> tuple[ExtendedRatioComparison, ...]:
    """Select compatible source rows independently for each ratio; never average conflicts."""
    year, month = _target(filing_id)
    current_interval = (date(year, 1, 1), date(year, month, calendar.monthrange(year, month)[1]))
    prior_interval = (date(year - 1, 1, 1), date(year - 1, month, calendar.monthrange(year - 1, month)[1]))
    relevant, invalid_metrics = [], set()
    for value in values:
        if value.filing_id != filing_id:
            continue
        try:
            # Recheck models as well: model_copy can bypass Pydantic validation.
            relevant.append(ExtendedFinancialValue.model_validate(value.model_dump()))
        except ValueError:
            invalid_metrics.add(value.metric)
    output = []
    for metric, title, ingredients, formula, kind in _RATIOS:
        kwargs = dict(metric=metric, title=title, prior_year=year - 1, current_year=year, formula=formula,
            basis="同一披露合并利润表，年度列头、行标签、单位、期间与调整口径分别绑定；变化单位为百分点。",
            next_checks=("结合分部结构、收入确认、成本费用附注及合并范围核查经济可比性。",
                         "费用率变化不直接证明净利润变化的原因。"))
        pairs, conflicts, incomplete = [], [], []
        if invalid_metrics.intersection(ingredients):
            conflicts.append("金额或口径与所绑定的原文片段不一致")
        statement_ids = sorted({v.statement_id for v in relevant if v.metric in ingredients})
        for statement_id in statement_ids:
            sides, invalid = [], False
            for interval in (prior_interval, current_interval):
                selected = []
                for component in ingredients:
                    choices = [v for v in relevant if v.statement_id == statement_id and v.metric == component
                               and (v.interval.start, v.interval.end) == interval]
                    signatures = {(v.amount_cny, v.original_decimal, v.scale, v.adjustment, v.currency, v.scope) for v in choices}
                    if not choices:
                        incomplete.append(METRIC_LABELS[component])
                        invalid = True
                    elif len(signatures) > 1:
                        conflicts.append(METRIC_LABELS[component] + "存在冲突候选")
                        invalid = True
                    else:
                        selected.append(sorted(choices, key=lambda v: v.observation_id)[0])
                sides.append(tuple(selected))
            if invalid:
                continue
            prior, current = sides
            metadata = {(v.pdf_sha256, v.currency, v.scale, v.scope, v.adjustment) for v in (*prior, *current)}
            if len(metadata) != 1:
                conflicts.append("币种、单位、范围或调整口径不一致")
                continue
            if any(a.row.table_id != b.row.table_id or a.row.row_id != b.row.row_id or a.row.slot == b.row.slot
                   for a, b in zip(prior, current, strict=True)):
                conflicts.append("对应年度未证明来自同一行的两个金额列")
                continue
            if any(v.amount_cny <= 0 for v in (*prior, *current) if v.metric == "revenue"):
                conflicts.append("营业收入为零或负数，不计算普通收入比率")
                continue
            with localcontext() as context:
                context.prec = 50
                before, before_formula = _formula(prior, metric)
                after, after_formula = _formula(current, metric)
                pairs.append((prior, current, before, after, after - before, before_formula, after_formula))
        signatures = {tuple(v.amount_cny for v in (*p[0], *p[1])) for p in pairs}
        if conflicts or len(signatures) > 1:
            detail = "；".join(sorted(set(conflicts))) if conflicts else "不同合并利润表候选金额不一致"
            output.append(ExtendedRatioComparison(**kwargs, status="not_comparable",
                conclusion=f"{title}暂不比较：{detail}。其余指标独立核验。"))
            continue
        if not pairs:
            detail = "、".join(sorted(set(incomplete))) or "同披露同期间的完整原格组合"
            output.append(ExtendedRatioComparison(**kwargs, status="needs_evidence",
                conclusion=f"{title}缺少{detail}的完整两年可比证据，未将缺失值当作零。"))
            continue
        prior, current, before, after, delta, before_formula, after_formula = pairs[0]
        direction = "提高" if delta > 0 else "降低" if delta < 0 else "持平"
        meaning = ("营业收入扣除营业成本后的列示占比" if kind == "gross" else
                   "合并净利润占营业收入的列示比例（包含少数股东损益，区别于归母净利率）" if kind == "net" else
                   "相关费用占营业收入的列示比例；不据此单独归因净利润变化")
        pieces = tuple({(p.id, p.role): p for v in (*prior, *current) for p in v.evidence}.values())
        output.append(ExtendedRatioComparison(**kwargs, status="calculated", prior_percent=before,
            current_percent=after, change_pp=delta,
            substituted_formulas={"prior": before_formula + f" = {before}%",
                                  "current": after_formula + f" = {after}%",
                                  "change": f"{after}% - {before}% = {delta}个百分点"},
            conclusion=f"{year}年对应期间{title}由{before:.2f}%变为{after:.2f}%，{direction}{abs(delta):.2f}个百分点；反映{meaning}。",
            observation_ids=tuple(v.observation_id for v in (*prior, *current)), source_pieces=pieces,
            prior_values=prior, current_values=current))
    return tuple(output)


def derive_extended(evidence: PdfEvidence, filing_id: str) -> ExtendedFinancial:
    """Use <=16 previously captured pages; no PDF reading, model or network calls."""
    values, refusals = _extract_values(evidence, filing_id)
    return ExtendedFinancial(filing_id=filing_id, pdf_sha256=evidence.pdf_sha256,
        rules_sha256=hashlib.sha256(Path(__file__).read_bytes()).hexdigest(), values=values,
        refusals=refusals, ratios=analyze_extended_values(values, filing_id))
