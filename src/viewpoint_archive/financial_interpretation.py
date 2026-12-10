"""Deterministic financial relationships from revalidated, source-bound cells.

This layer never promotes a keyword, model claim or precomputed ratio to a fact.
It joins matched statement cells, returns a small set of economic relationships,
and aggregates unavailable analysis angles rather than generating empty findings.
"""
from __future__ import annotations

import hashlib
import json
import re
from datetime import date
from decimal import ROUND_HALF_UP, Context, Decimal, localcontext
from pathlib import Path

from .financial_applicability import (
    BANK_METHOD_SOURCES,
    is_bank_profile,
    not_applicable,
    resolve_financial_profile,
)
from .financial_dimensions import (
    _JANUARY_OPENING_NOTE,
    DimensionValue,
    _calculation_amount,
    _filing,
    _matches_balance_point,
)

METHOD_SOURCES = (
    {"title": "CFA Institute：财务分析技巧", "url": "https://www.cfainstitute.org/insights/professional-learning/refresher-readings/2026/financial-analysis-techniques"},
    {"title": "IFRS Foundation：IAS 7 现金流量表", "url": "https://www.ifrs.org/issued-standards/list-of-standards/ias-7-statement-of-cash-flows/"},
    {"title": "IFRS Foundation：IAS 34 中期财务报告", "url": "https://www.ifrs.org/issued-standards/list-of-standards/ias-34-interim-financial-reporting/"},
)
LABELS = {
    "revenue": "营业收入", "consolidated_net_profit": "合并净利润", "parent_profit": "归母净利润",
    "operating_cash_flow": "经营活动现金流量净额", "cash_capex": "购建长期资产支付的现金",
    "current_assets": "流动资产", "current_liabilities": "流动负债", "inventory": "存货",
    "prepayments": "预付款项", "trade_receivables": "应收账款", "trade_payables": "应付账款",
    "total_assets": "资产总计", "total_equity": "所有者权益合计", "cost_of_sales": "营业成本",
    "parent_profit_ex_nonrecurring": "扣非归母净利润",
    "contract_assets": "合同资产", "credit_impairment": "信用减值损失",
    "investing_cash_flow": "投资活动现金流量净额", "financing_cash_flow": "筹资活动现金流量净额",
    "fx_cash_effect": "汇率变动对现金及现金等价物的影响", "cash_net_change": "现金及现金等价物净增加额",
}


def rules_digest() -> str:
    directory = Path(__file__).parent
    digest = hashlib.sha256()
    for name in ("financial_interpretation.py", "financial_applicability.py", "financial_dimensions.py", "financial_dimensions_words.py",
                 "_financial_context.py", "_financial_values.py", "_financial_periods.py",
                 "_research_financial.py", "domain.py"):
        digest.update(name.encode())
        digest.update((directory / name).read_bytes())
    summary_rules = directory / "financial_dimensions_summary.py"
    if summary_rules.is_file():
        digest.update(summary_rules.read_bytes())
    digest.update((directory / "financial_dimensions_annual.py").read_bytes())
    digest.update((directory / "financial_dimensions_annual_summary.py").read_bytes())
    digest.update((directory / "financial_dimensions_quarter.py").read_bytes())
    digest.update((directory / "financial_dimensions_halfyear.py").read_bytes())
    digest.update((directory / "financial_dimensions_reconciled_summary.py").read_bytes())
    return digest.hexdigest()


def _display(number):
    return f"{number.quantize(Decimal('0.01'), rounding=ROUND_HALF_UP):,.2f}"


def _amount(number):
    if abs(number) >= Decimal("100000000"):
        return _display(number / Decimal("100000000")) + "亿元"
    if abs(number) >= Decimal("10000"):
        return _display(number / Decimal("10000")) + "万元"
    return _display(number) + "元"


def _period(start, end):
    return f"{start.year}年{start.month}—{end.month}月" if start != end else str(end)


class _Unavailable(ValueError):
    def __init__(self, reason, missing=()):
        super().__init__(reason)
        self.missing = tuple(missing)


def _native_restatement_declaration(proof):
    """Read a declaration only after its complete native proof was validated."""
    if (not isinstance(proof, dict)
            or proof.get("version") not in {"quarter-relative-native-v1", "quarter-relative-native-v2", "quarter-relative-native-v3", "half-year-native-v1", "half-year-native-v2", "annual-summary-native-v1"}
            or type(proof.get("side")) is not int or proof["side"] not in (0, 1)
            or not isinstance(proof.get("restatement_question"), dict)
            or not isinstance(proof.get("restatement_answer"), dict)
            or not proof.get("restatement") or proof["restatement"] != proof["restatement_answer"]):
        return None
    return json.dumps({"question": proof["restatement_question"], "answer": proof["restatement_answer"]},
                      ensure_ascii=False, sort_keys=True)


def _restatement_declarations(value):
    proof = value.relative_proof
    native = _native_restatement_declaration(proof)
    if native:
        return {native} if proof["side"] == (0 if value.adjustment == "not_stated" else 1) else set()
    if (not isinstance(proof, dict) or proof.get("version") not in {"quarter-summary-native-v1", "quarter-summary-native-v2"}
            or type(proof.get("side")) is not int or proof["side"] not in (0, 1)
            or proof["side"] != (0 if value.adjustment == "not_stated" else 1)
            or not isinstance(proof.get("anchors"), list) or len(proof["anchors"]) != 6):
        return set()
    from .financial_proof_codec import decode_relative_proof

    declarations, periods = set(), set()
    for raw in proof["anchors"]:
        if (not isinstance(raw, dict) or raw.get("pdf_sha256") != value.pdf_sha256
                or raw.get("filing_id") != value.filing_id or raw.get("scope") != "consolidated"
                or raw.get("currency") != "CNY" or raw.get("temporal") != "duration"
                or raw.get("metric") not in {"revenue", "parent_profit", "operating_cash_flow"}):
            return set()
        anchor_proof = decode_relative_proof(raw.get("relative_proof"))
        declaration = _native_restatement_declaration(anchor_proof)
        if declaration is None:
            return set()
        expected_adjustment = "not_stated" if anchor_proof["side"] == 0 else "restated"
        if raw.get("adjustment") != expected_adjustment:
            return set()
        declarations.add(declaration)
        periods.add((raw["metric"], anchor_proof["side"]))
    expected = {(metric, side) for metric in ("revenue", "parent_profit", "operating_cash_flow") for side in (0, 1)}
    return declarations if periods == expected else set()


def same_disclosure_restated_comparison(values, filing_id, sha):
    """Validate a complete current/explicitly restated prior source bridge.

    Only paired duration metrics from one report and one declaration qualify.
    This is shared by relationship readings and the source-preserving YoY path;
    it does not reconcile competing originals or arbitrary adjustment labels.
    """
    start, end = _filing(filing_id)
    current = start, end
    prior = start.replace(year=start.year - 1), end.replace(year=end.year - 1)
    if (not values or {v.adjustment for v in values} != {"not_stated", "restated"}
            or {(v.start, v.end) for v in values} != {current, prior}
            or any({(v.start, v.end) for v in values if v.metric == metric} != {current, prior}
                   for metric in {v.metric for v in values})
            or any(v.temporal != "duration" or v.filing_id != filing_id
                   or v.pdf_sha256 != sha or v.scope != "consolidated" or v.currency != "CNY"
                   or v.adjustment not in ({"not_stated"} if (v.start, v.end) == current else {"restated", "not_stated"})
                   for v in values)):
        return False
    declarations = set()
    try:
        checked = [DimensionValue.model_validate(value.model_dump(mode="python")) for value in values]
        annual_anchors = []
        for value in checked:
            proof = value.relative_proof
            if proof and proof.get("version") == "annual-summary-native-v1":
                declaration = _native_restatement_declaration(proof)
                if declaration is None:
                    return False
                annual_anchors.extend((DimensionValue.model_validate(raw), declaration) for raw in proof["anchors"])
        for verified in checked:
            source_declarations = _restatement_declarations(verified)
            if (not source_declarations and verified.relative_proof
                    and verified.relative_proof.get("version") == "annual-native-v1"):
                # The annual main table leaves its flag unstated; a seven-column
                # summary may independently prove these exact six cells equal
                # the explicitly adjusted comparative. Never rewrite the flag
                # or extend this bridge to an unanchored cost/other original.
                source_declarations = {declaration for anchor, declaration in annual_anchors if anchor == verified}
            if len(source_declarations) != 1:
                return False
            declarations.update(source_declarations)
    except (ValueError, TypeError, KeyError, IndexError):
        return False
    return len(declarations) == 1


class _Report:
    def __init__(self, raw):
        self.raw = raw
        self.profile = resolve_financial_profile(raw)
        dimensions = raw.get("dimensions") or (raw.get("analysis") or {}).get("dimensions") or {}
        self.filing_id = raw.get("filing_id") or dimensions.get("filing_id")
        self.start, self.end = _filing(self.filing_id or "")
        self.sha = raw.get("source_sha256") or dimensions.get("pdf_sha256")
        if not self.sha or dimensions.get("pdf_sha256") != self.sha:
            raise _Unavailable("财报原件指纹与原格证明不一致，未建立分析关系。")
        self.values, self.invalid, self.restated_comparisons = [], set(), set()
        for value in dimensions.get("values", []):
            try:
                verified = DimensionValue.model_validate(value)
                if verified.filing_id != self.filing_id or verified.pdf_sha256 != self.sha:
                    self.invalid.add(verified.metric)
                elif verified.scope == "consolidated":
                    self.values.append(verified)
            except (TypeError, ValueError):
                self.invalid.add(value.get("metric", "未识别指标") if isinstance(value, dict) else "未识别指标")

    def pick(self, metric, side="current"):
        start, end = self.start, self.end
        if side == "prior":
            start = date(start.year - 1, start.month, start.day)
            # February is never a filing endpoint, but explicit month/day matching
            # is retained instead of relabelling FY/Q3 or annualising a quarter.
            end = date(end.year - 1, end.month, end.day)
        candidates = [v for v in self.values if v.metric == metric and (
            _matches_balance_point(v, self.start, self.end, side) if side in {"begin", "end"}
            else v.start == start and v.end == end and v.temporal == "duration"
        )]
        label = LABELS.get(metric, metric)
        description = {"current": "本期", "prior": "上年同期", "begin": "期初", "end": "期末"}[side] + label
        if metric in self.invalid:
            raise _Unavailable("所需原格未通过来源验证。", (description,))
        if not candidates:
            raise _Unavailable("缺少匹配期间与合并范围的原格。", (description,))
        if len({(v.amount_cny, v.adjustment, v.currency) for v in candidates}) != 1:
            raise _Unavailable("同一指标存在竞争金额或调整口径，未择优拼接。", (description,))
        return sorted(candidates, key=lambda v: v.observation_id)[0]

    def join(self, requests):
        values, missing, reasons = [], [], []
        for metric, side in requests:
            try:
                values.append(self.pick(metric, side))
            except _Unavailable as error:
                reasons.append(str(error))
                missing.extend(error.missing)
        if reasons:
            raise _Unavailable("；".join(dict.fromkeys(reasons)), tuple(dict.fromkeys(missing)))
        if len({(v.scope, v.currency, v.pdf_sha256) for v in values}) > 1:
            raise _Unavailable("跨指标主体、币种、调整状态或原件来源不一致。")
        if len({v.adjustment for v in values}) > 1:
            if not self._same_disclosure_restated_comparison(values):
                raise _Unavailable("跨指标主体、币种、调整状态或原件来源不一致。")
            self.restated_comparisons.add(frozenset(v.observation_id for v in values))
        return values

    def _same_disclosure_restated_comparison(self, values):
        """A current column may compare with this same report's restated prior.

        This exception never reconciles an old original with a later restatement
        and never treats arbitrary adjustment flags as a comparability bridge.
        """
        return same_disclosure_restated_comparison(values, self.filing_id, self.sha)

    def finding(self, key, title, text, meaning, values, calculations, *, changed=False, limitations=()):
        if any(v.temporal == "instant" and v.end == self.start for v in values):
            limitations = (*limitations, _JANUARY_OPENING_NOTE)
        observations = list(dict.fromkeys(v.observation_id for v in values))
        evidence, seen = [], set()
        for value in values:
            row_labels = [p.exact_text for p in value.evidence if p.role == "label"]
            for piece in value.evidence:
                if piece.role != "value" or piece.id in seen:
                    continue
                seen.add(piece.id)
                evidence.append({"document_id": self.raw.get("document_id"), "source_sha256": value.pdf_sha256,
                    "physical_page": piece.physical_page, "row_label": "、".join(row_labels),
                    "raw_value": value.raw_value, "unit": value.scale,
                    "period": _period(value.start, value.end), "scope": "合并报表",
                    "description": f"财报物理第{piece.physical_page}页，{'、'.join(row_labels)}原格为{value.raw_value}{value.scale}，"
                                   f"对应{_period(value.start, value.end)}。"})
        if frozenset(v.observation_id for v in values) in self.restated_comparisons:
            text = "按本报告重述后的比较口径，" + text
            limitations = (*limitations, "采用本份报告已重述的上年同期比较列；不等于旧原件跨版本冲突已解除，也不等于已独立剔除全部并购或会计政策影响。")
        return {"id": "financial-relationship-" + hashlib.sha256(
                    f"{self.raw.get('document_id')}:{self.filing_id}:{key}".encode()).hexdigest()[:20],
            "key": key, "title": title, "category": "confirmed_change" if changed else "verified_fact",
            "conclusion": text, "business_meaning": meaning, "period": _period(self.start, self.end),
            "status": "calculated", "fact_type": "financial_interpretation",
            "document_id": self.raw.get("document_id"), "filing_id": self.filing_id, "pdf_sha256": self.sha,
            "scope": "合并报表；人民币原格按披露单位换算；仅确认可回放的算术关系，原因和持续性分别保留。",
            "inputs": [v.model_dump(mode="json") for v in values], "evidence": evidence,
            "observation_ids": observations, "calculations": calculations, "limitations": list(limitations)}


def _calc(formula, result, unit):
    return {"formula": formula, "result": str(result), "unit": unit, "display_value": _display(result) + unit}


def _gross_margin(report):
    values = report.join([("revenue", "current"), ("cost_of_sales", "current"),
                          ("revenue", "prior"), ("cost_of_sales", "prior")])
    revenue, cost, old_revenue, old_cost = [v.amount_cny for v in values]
    if min(revenue, old_revenue) <= 0 or min(cost, old_cost) < 0:
        raise _Unavailable("收入分母非正或成本负号口径未明确，未输出普通毛利率变化。")
    margin, old_margin = (revenue - cost) / revenue * 100, (old_revenue - old_cost) / old_revenue * 100
    difference = margin - old_margin
    direction = "提高" if difference > 0 else "下降" if difference < 0 else "不变"
    text = f"同期间列示毛利率由{_display(old_margin)}%变为{_display(margin)}%，"
    text += f"{direction}{_display(abs(difference))}个百分点。" if difference else "保持不变。"
    return report.finding("gross_margin_relationship", "毛利率的同期间变化", text,
        "收入与营业成本共同决定毛利空间；具体由售价、产品结构、利用率或折旧等何者驱动，仍须业务及附注证据。",
        values, [_calc("(本期营业收入－本期营业成本)÷本期营业收入×100", margin, "%"),
                 _calc("(上年同期营业收入－上年同期营业成本)÷上年同期营业收入×100", old_margin, "%"),
                 _calc("本期列示毛利率－上年同期列示毛利率", difference, "个百分点")],
        changed=difference != 0,
        limitations=("仅确认来源列示的同期间算术；未认证跨期范围、重述或会计估计影响，不能据此单独认定原因及持续性。",))


def _parent_profit_quality(report):
    values = report.join([("parent_profit", "current"), ("parent_profit_ex_nonrecurring", "current"),
                          ("parent_profit", "prior"), ("parent_profit_ex_nonrecurring", "prior")])
    profit, recurring, old_profit, old_recurring = [v.amount_cny for v in values]
    contribution, old_contribution = profit - recurring, old_profit - old_recurring
    calculations = [_calc("本期归母净利润－本期扣非归母净利润", contribution, "元"),
                    _calc("上年同期归母净利润－上年同期扣非归母净利润", old_contribution, "元")]
    text = f"归母净利润由{_amount(old_profit)}变为{_amount(profit)}，扣非归母净利润由{_amount(old_recurring)}变为{_amount(recurring)}。"
    if old_profit > 0 and old_recurring > 0:
        growth, recurring_growth = (profit / old_profit - 1) * 100, (recurring / old_recurring - 1) * 100
        text += f"归母增速{_display(growth)}%，扣非增速{_display(recurring_growth)}%。"
        calculations.extend([_calc("(本期归母净利润÷上年同期归母净利润－1)×100", growth, "%"),
                             _calc("(本期扣非归母净利润÷上年同期扣非归母净利润－1)×100", recurring_growth, "%")])
    else:
        text += "基期非正，保留金额变化，不套用普通增长率。"
    if min(profit, old_profit) > 0:
        share, old_share = contribution / profit * 100, old_contribution / old_profit * 100
        text += f"归母与扣非差额的净贡献占比由{_display(old_share)}%变为{_display(share)}%。"
        calculations.extend([_calc("(本期归母净利润－本期扣非归母净利润)÷本期归母净利润×100", share, "%"),
                             _calc("(上年同期归母净利润－上年同期扣非归母净利润)÷上年同期归母净利润×100", old_share, "%")])
    return report.finding("parent_profit_quality", "扣非利润与归母利润的盈利质量对照", text,
        "同时观察利润增长与非经常项目净贡献，防止仅依据归母增速推断经营收益的持续性；具体构成、税项及可持续性另核附注。",
        values, calculations, changed=profit != old_profit or recurring != old_recurring,
        limitations=("扣非口径只采用原文明示数值；差额是净贡献的列示算术，不代表该部分全部不可持续或存在操纵。",))


def _profit(report):
    values = report.join([("revenue", "current"), ("consolidated_net_profit", "current"),
                          ("revenue", "prior"), ("consolidated_net_profit", "prior")])
    revenue, profit, old_revenue, old_profit = [v.amount_cny for v in values]
    if min(revenue, old_revenue) <= 0:
        raise _Unavailable("收入分母非正，未计算普通利润率或增速。")
    margin, old_margin = profit / revenue * 100, old_profit / old_revenue * 100
    difference = margin - old_margin
    relation = "上升" if difference > 0 else "下降" if difference < 0 else "持平"
    text = (f"合并净利率由{_display(old_margin)}%变为{_display(margin)}%，"
            + (f"{relation}{_display(abs(difference))}个百分点。" if difference else "保持不变。"))
    calculations = [_calc("本期合并净利润÷本期营业收入×100", margin, "%"),
                    _calc("上年同期合并净利润÷上年同期营业收入×100", old_margin, "%"),
                    _calc("本期合并净利率－上年同期合并净利率", difference, "个百分点")]
    if old_profit > 0:
        revenue_growth, profit_growth = (revenue / old_revenue - 1) * 100, (profit / old_profit - 1) * 100
        growth_relation = "快于" if profit_growth > revenue_growth else "慢于" if profit_growth < revenue_growth else "等于"
        text += f"收入同比{_display(revenue_growth)}%，合并净利润同比{_display(profit_growth)}%，利润增速{growth_relation}收入。"
        calculations += [_calc("(本期营业收入÷上年同期营业收入－1)×100", revenue_growth, "%"),
                         _calc("(本期合并净利润÷上年同期合并净利润－1)×100", profit_growth, "%")]
    else:
        text += f"上年同期合并净利润为{_amount(old_profit)}，本期为{_amount(profit)}；基期非正，未给出普通利润增幅。"
    return report.finding("profit_relationship", "收入与利润的联动", text,
        f"每100元营业收入对应合并净利润{_display(margin)}元；该关系把规模变化与单位收入盈利分开。",
        values, calculations, changed=difference != 0 or revenue != old_revenue or profit != old_profit,
        limitations=("毛利、费用、税率、并购及非经常损益需分别解释；净利率变化不能自动归因于成本效率。",))


def _cash_support(report):
    values = report.join([("operating_cash_flow", "current"), ("consolidated_net_profit", "current")])
    cash, profit = [v.amount_cny for v in values]
    gap = cash - profit
    text = f"本期经营现金流净额{_amount(cash)}，合并净利润{_amount(profit)}，两者差额{_amount(gap)}。"
    calculations = [_calc("经营活动现金流量净额－合并净利润", gap, "元")]
    if profit > 0:
        multiple = cash / profit
        text += f"经营现金流相当于合并净利润的{_display(multiple)}倍。"
        meaning = ("账面盈利同时出现经营现金净流出，利润尚未形成同期间经营现金流支持。" if cash < 0 else
                   "同期间经营现金净流入低于账面净利润，需追踪应收、存货及付款时点。" if cash < profit else
                   "同期间经营现金净流入覆盖账面净利润；超出部分仍需区分营运资金释放和一次性收款。")
        calculations.append(_calc("经营活动现金流量净额÷合并净利润", multiple, "倍"))
    elif profit < 0 and cash > 0:
        meaning = "账面亏损同时取得经营现金净流入，应结合非现金费用和营运资金变动理解，未以负利润计算现金含量倍数。"
    else:
        meaning = "利润基数非正，使用现金与利润的金额差额呈现关系，未计算可能误导的普通现金含量倍数。"
    return report.finding("cash_profit_support", "利润的经营现金支持", text, meaning, values, calculations,
        limitations=("未将合并经营现金流与归母利润混用；单期差额不是舞弊或利润可持续性的证明。",))


def _cash_capex(report):
    values = report.join([("operating_cash_flow", "current"), ("cash_capex", "current")])
    cash, capex = [_calculation_amount(v) for v in values]
    if capex < 0:
        raise _Unavailable("购建长期资产现金的负号含义尚未证明，未自动取绝对值。")
    remaining = cash - capex
    meaning = ("本期经营现金流覆盖列示的购建长期资产现金支出，差额为正。" if remaining > 0 else
               "本期经营现金流不足以覆盖列示的购建长期资产现金支出；资金缺口需结合期初现金和筹资现金流核验。" if remaining < 0 else
               "本期经营现金流与列示购建长期资产现金支出相等。")
    sign_notes = (("原表按扣减负数列示，计算支出时采用已验证的正额；原格符号和金额完整保留。",)
                  if capex != values[1].amount_cny else ())
    return report.finding("cash_investment_cover", "经营现金与资本支出的匹配",
        f"经营现金流{_amount(cash)}，购建长期资产支付现金{_amount(capex)}，扣除后的现金差额{_amount(remaining)}。",
        meaning, values, [_calc("经营活动现金流量净额－购建长期资产支付现金", remaining, "元")],
        limitations=("未区分维护与扩张支出，未含并购及其他投资；该差额不等同可分配现金或完整自由现金流。", *sign_notes))


_CASH_BRIDGE_METRICS = ("investing_cash_flow", "financing_cash_flow", "fx_cash_effect", "cash_net_change")


def _cash_rounding_bound(values):
    from .financial_dimensions import _dimension_numeric, _scale

    inputs = []
    for value in values:
        state, original = _dimension_numeric(value.raw_value)
        if state != "numeric":
            raise _Unavailable("现金桥接原格展示精度无法核验。")
        step = Decimal(1).scaleb(original.as_tuple().exponent)
        unit_cny = _scale(Decimal(1), value.scale)
        half_step = abs(step * unit_cny) / 2
        inputs.append({"metric": value.metric, "observation_id": value.observation_id,
            "raw_value": value.raw_value, "unit": value.scale,
            "display_decimal_places": max(0, -original.as_tuple().exponent),
            "display_step_original_unit": str(step), "unit_multiplier_cny": str(unit_cny),
            "half_display_step_cny": str(half_step)})
    return sum(Decimal(row["half_display_step_cny"]) for row in inputs), inputs


def _same_bank_word_cash_statement(report, values):
    """Recognize only revalidated bank-v2 rows from one scoped cash table.

    Generic word statements and a mixture of native/word sources retain their
    existing gap. The bank source preserves its actual title and original unit.
    """
    from .financial_bank_statements import VERSION

    if not is_bank_profile(report.profile):
        return False
    signatures = set()
    for value in values:
        if value.statement != "word_statement" or (value.word_proof or {}).get("schema_version") != VERSION:
            return False
        try:
            value = DimensionValue.model_validate(value.model_dump(mode="python"))
        except (ValueError, TypeError, KeyError, IndexError):
            return False
        proof = value.word_proof
        start = proof["statement_start_page"]
        titles = [piece for piece in value.evidence if piece.role == "continuation" and piece.physical_page == start]
        if (len(titles) != 1 or not re.fullmatch(r"(?:未经审计)?合并(?:及(?:本行|公司))?现金流量表",
                re.sub(r"\s+", "", titles[0].exact_text))
                or value.scope != "consolidated" or value.currency != "CNY"):
            return False
        signatures.add((value.filing_id, value.pdf_sha256, value.scope, value.currency, value.start, value.end,
                        value.temporal, value.adjustment, value.scale, start, value.row.table_id))
    return len(signatures) == 1


def _cash_movement_bridge(report):
    metrics = ("operating_cash_flow", *_CASH_BRIDGE_METRICS)
    values = report.join([(metric, "current") for metric in metrics])
    if ((not all(v.statement == "cash_flow" for v in values)
            and not _same_bank_word_cash_statement(report, values)) or len({v.adjustment for v in values}) != 1):
        raise _Unavailable("现金变动桥接须来自同一合并现金流量表、同一期间和同一调整口径。")
    operating, investing, financing, fx, reported = [v.amount_cny for v in values]
    total = operating + investing + financing + fx
    difference = total - reported
    non_financing = operating + investing + fx
    tolerance, rounding_inputs = _cash_rounding_bound(values)
    rounding = {row["metric"]: Decimal(row["half_display_step_cny"]) for row in rounding_inputs}
    non_financing_tolerance = sum(rounding[key] for key in ("operating_cash_flow", "investing_cash_flow", "fx_cash_effect"))
    reconciliation_state = "matched" if difference == 0 else "rounded" if abs(difference) <= tolerance else "conflict"
    conclusion = (f"本期经营现金流{_amount(operating)}，投资现金流{_amount(investing)}，"
        f"筹资现金流{_amount(financing)}，汇率影响{_amount(fx)}；分项合计{_amount(total)}，"
        f"原表现金及现金等价物净增加额{_amount(reported)}，勾稽差额{_amount(difference)}。")
    if reconciliation_state == "rounded":
        conclusion += (f"差额未精确闭合，但未超过原格披露精度的组合界限{_amount(tolerance)}；"
                       "仅判为披露精度容差内一致，不认定原表精确闭合。")
    if reconciliation_state == "conflict":
        meaning = "现金流分项合计与原表净增加额未闭合，已保留原格冲突；在核清差额前，不认定现金增加来自经营或筹资。"
    elif reported > 0 and financing > 0 and abs(non_financing) <= non_financing_tolerance:
        meaning = (f"不含筹资的三项合计{_amount(non_financing)}接近零，其披露精度界限为正负{_amount(non_financing_tolerance)}；"
                   "符号存在不确定性，不能据此认定剔除筹资后仍有现金净增，也不能强称现金增加必然依赖筹资。")
    elif reported > 0 and financing > 0 and non_financing <= 0:
        meaning = (f"剔除筹资净流入后，经营、投资及汇率影响合计为{_amount(non_financing)}；"
                   "本期现金净增加依赖筹资净流入，不能将现金增加直接理解为经营造血改善。")
    elif reported > 0 and financing > 0:
        meaning = (f"经营、投资及汇率影响合计贡献{_amount(non_financing)}，另有筹资净流入{_amount(financing)}。"
                   + ("筹资净流入贡献大于其他三项合计，现金增加主要由筹资净流入推动。" if financing > non_financing else
                      "剔除筹资净流入后现金仍净增加，不能把全部现金增长归于筹资。"))
    elif reported > 0:
        meaning = ("本期现金在没有筹资净流入的情况下仍净增加。"
                   + ("经营净流入为资金来源之一，但仍应同时考虑投资和汇率分项。" if operating > 0 else
                      "经营活动仍净流出，现金增加来自投资及汇率等非经营项，不能据此认定经营改善。"))
    else:
        meaning = "本期现金及现金等价物没有净增加；经营、投资、筹资和汇率影响已分别保留，单看某项净流入不能认定整体现金状况改善。"
    if is_bank_profile(report.profile) and reconciliation_state != "conflict":
        meaning = ("本项保留现金流四项与现金净增加额的原格勾稽。银行经营现金流还受贷款投放、客户存款及同业往来等业务影响；"
                   "不以经营现金流相对利润的倍数、同向背离或某项筹资流入单独评价盈利质量和偿债安全，原因须核对银行现金流分项。")
    finding = report.finding("cash_movement_bridge", "现金变动的经营、投资与筹资来源",
        conclusion, meaning, values, [
            _calc("经营现金流＋投资现金流＋筹资现金流＋汇率影响", total, "元"),
            _calc("现金流四项合计－原表现金及现金等价物净增加额", difference, "元"),
            _calc("经营现金流＋投资现金流＋汇率影响（不含筹资）", non_financing, "元")],
        limitations=("任一现金流分项缺失均不补零；净额桥接不等于资金的逐笔归因。",
            "筹资净流入可包含借款、股权及其他来源，不等于新增债务，也不能据此认定偿债无忧；仍须核对受限现金、债务到期和筹资明细。"))
    finding.update(reconciliation={"status": reconciliation_state,
        "computed_total_cny": str(total), "reported_net_change_cny": str(reported), "difference_cny": str(difference),
        "tolerance_cny": str(tolerance), "rounding_inputs": rounding_inputs,
        "rounding_assumption": "按各原格末位四舍五入的半步求和估计组合上界；不证明差额必然来自四舍五入。"})
    if reconciliation_state == "conflict":
        finding.update(status="conflict", category="conflict")
    elif reconciliation_state == "rounded":
        finding.update(status="rounded")
    return finding


def _working_capital(report):
    requests = [(metric, side) for metric in ("trade_receivables", "inventory", "trade_payables")
                for side in ("begin", "end")]
    values = report.join(requests)
    ar0, ar1, stock0, stock1, ap0, ap1 = [v.amount_cny for v in values]
    if min(ar0, ar1, stock0, stock1, ap0, ap1) < 0:
        raise _Unavailable("贸易往来或存货余额为负，未将异常余额直接解释为周转关系。")
    ar, stock, ap = ar1 - ar0, stock1 - stock0, ap1 - ap0
    delta = ar + stock - ap
    meaning = ("已覆盖的三项贸易营运资金净占用增加，对现金形成占用线索。" if delta > 0 else
               "已覆盖的三项贸易营运资金净占用减少，形成资金释放线索。" if delta < 0 else
               "已覆盖的三项贸易营运资金净占用未变，内部构成变化仍需分别阅读。")
    text = (f"应收账款较期初变化{_amount(ar)}，存货变化{_amount(stock)}，应付账款变化{_amount(ap)}；"
            f"“应收账款＋存货－应付账款”净占用变化{_amount(delta)}。")
    return report.finding("trade_working_capital", "贸易营运资金占用", text, meaning, values,
        [_calc("(期末应收账款－期初应收账款)＋(期末存货－期初存货)－(期末应付账款－期初应付账款)", delta, "元")],
        changed=any(x != 0 for x in (ar, stock, ap)),
        limitations=("仅覆盖这三项净账面余额，未含票据、合同资产负债、税项等；并购、汇率和减值亦会影响余额，不能等同现金流量表营运资金贡献。",))


def _liquidity(report):
    values = report.join([("current_assets", "end"), ("current_liabilities", "end"),
                          ("inventory", "end"), ("prepayments", "end")])
    assets, debt, inventory, prepay = [v.amount_cny for v in values]
    if debt <= 0 or min(assets, inventory, prepay) < 0 or inventory + prepay > assets:
        raise _Unavailable("流动负债非正或流动资产构成存在异常，未套用普通覆盖比率。")
    ratio, quick = assets / debt, (assets - inventory - prepay) / debt
    surplus = assets - debt
    return report.finding("liquidity_composition", "流动性与资产构成",
        f"流动资产{_amount(assets)}、流动负债{_amount(debt)}，净额{_amount(surplus)}；"
        f"流动比率{_display(ratio)}倍，扣除存货及预付款后为{_display(quick)}倍。",
        "同时呈现总量覆盖与扣除较难直接偿债资产后的参考覆盖，避免仅凭一个流动比率判断偿债安全。",
        values, [_calc("流动资产÷流动负债", ratio, "倍"),
                 _calc("(流动资产－存货－预付款项)÷流动负债", quick, "倍"),
                 _calc("流动资产－流动负债", surplus, "元")],
        limitations=("未确认受限资金、真实回款时间、其他流动资产质量及债务到期结构，不使用统一阈值判定安全。",))


def _dupont(report):
    values = report.join([("consolidated_net_profit", "current"), ("revenue", "current"),
        ("total_assets", "begin"), ("total_assets", "end"),
        ("total_equity", "begin"), ("total_equity", "end")])
    profit, revenue, assets0, assets1, equity0, equity1 = [v.amount_cny for v in values]
    if min(revenue, assets0, assets1, equity0, equity1) <= 0:
        raise _Unavailable("杜邦关系所需收入、资产或权益分母非正，未输出普通乘数。")
    assets, equity = (assets0 + assets1) / 2, (equity0 + equity1) / 2
    margin, turnover, leverage = profit / revenue, revenue / assets, assets / equity
    roe = profit / equity * 100
    return report.finding("dupont_relationship", "盈利、周转与权益回报的连接",
        f"合并净利率{_display(margin * 100)}% × 本期资产周转{_display(turnover)}次 × "
        f"平均资产／平均权益{_display(leverage)}倍，得到简单平均合并权益回报率{_display(roe)}%。",
        "把同一权益回报拆成销售盈利、资产利用和财务杠杆三个可回放环节，便于识别后续应追踪的经营因素。",
        values, [_calc("合并净利润÷营业收入×100", margin * 100, "%"),
                 _calc("营业收入÷((期初资产＋期末资产)÷2)", turnover, "次"),
                 _calc("平均资产÷平均合并权益", leverage, "倍"),
                 _calc("合并净利润÷平均合并权益×100", roe, "%")],
        limitations=("期间不年化；使用含少数股东的合并利润与合并权益，非披露的加权归母ROE；单期分解不声称已证明跨期驱动。",))


def _contract_occupation(report):
    values = report.join([("trade_receivables", "end"), ("contract_assets", "end"),
                          ("trade_receivables", "begin"), ("contract_assets", "begin"),
                          ("revenue", "current"), ("revenue", "prior")])
    receivables, contracts, old_receivables, old_contracts, revenue, old_revenue = [v.amount_cny for v in values]
    if min(receivables, contracts, old_receivables, old_contracts) < 0 or min(revenue, old_revenue) <= 0:
        raise _Unavailable("余额符号或收入分母不适合普通占用对照。")
    occupation, old_occupation = receivables + contracts, old_receivables + old_contracts
    change = occupation - old_occupation
    text = (f"应收账款与合同资产合计由期初{_amount(old_occupation)}变为期末{_amount(occupation)}，"
            f"变动{_amount(change)}；其中合同资产由{_amount(old_contracts)}变为{_amount(contracts)}。")
    growth = (revenue / old_revenue - 1) * 100
    text += f"同期营业收入同比{_display(growth)}%。"
    return report.finding("contract_asset_occupation", "应收账款与合同资产的资金占用", text,
        "同时观察结算前的合同资产与结算后的应收账款，识别经营资金沉淀；余额变化与收入增速采用不同时间基准，不能当作同期间增长率直接相减。",
        values, [_calc("期末应收账款＋期末合同资产", occupation, "元"),
                 _calc("期初应收账款＋期初合同资产", old_occupation, "元"),
                 _calc("期末合计－期初合计", change, "元"),
                 _calc("(本期营业收入÷上年同期营业收入－1)×100", growth, "%")], changed=change != 0,
        limitations=("合同资产不等于逾期应收款；未核实账龄、合同结算条件及回收情况，不直接认定坏账或收入虚增。",))


def _credit_impairment(report):
    values = report.join([("credit_impairment", "current"), ("credit_impairment", "prior")])
    for value in values:
        labels = "".join(piece.exact_text for piece in value.evidence if piece.role == "label")
        compact = "".join(labels.split()).translate(str.maketrans({"−": "-", "－": "-", "—": "-", "–": "-"}))
        if not any(marker in compact for marker in ('损失以“-”', '损失以"-"', "损失以负数")):
            raise _Unavailable("信用减值损益的正负号含义尚未由原行限定词证明。")
    current, prior = [v.amount_cny for v in values]
    delta = current - prior
    return report.finding("credit_impairment_change", "信用减值损益的同期间变化",
        f"信用减值损益列示额由{_amount(prior)}变为{_amount(current)}，差额{_amount(delta)}。正数为转回或收益，负数为损失。",
        "该损益项目的变化直接影响列示利润；具体来自应收账款、其他应收款或其他金融资产，仍须对应附注明细，不能自动归因为主营客户违约。",
        values, [_calc("本期信用减值损益－上年同期信用减值损益", delta, "元")], changed=delta != 0)


_OPTIONAL_ANGLES = (("contract_assets", "应收账款与合同资产的资金占用", _contract_occupation),
                    ("credit_impairment", "信用减值损益的同期间变化", _credit_impairment))


_ANGLES = (("收入与利润的联动", _profit), ("利润的经营现金支持", _cash_support),
           ("经营现金与资本支出的匹配", _cash_capex), ("贸易营运资金占用", _working_capital),
           ("流动性与资产构成", _liquidity), ("盈利、周转与权益回报的连接", _dupont),
           ("毛利率的同期间变化", _gross_margin), ("扣非利润与归母利润的盈利质量对照", _parent_profit_quality))


_BANK_NOT_APPLICABLE = {
    "_gross_margin": ("gross_margin_relationship", "银行营业收入及支出不等同工业销售收入和成本，不按工业毛利率解释。"),
    "_cash_support": ("cash_profit_support", "银行经营现金流含存贷款、同业等业务变动，不以OCF/利润评价现金含量。"),
    "_cash_capex": ("cash_investment_cover", "银行OCF减固定资产支出不作为工业现金覆盖、完整自由现金流或可分配现金判断。"),
    "_working_capital": ("trade_working_capital", "不以贸易应收、存货和应付的工业营运资金模型解释银行核心业务。"),
    "_liquidity": ("liquidity_composition", "银行流动性按其监管及期限口径分析，不把工业流动/速动比率缺项当风险。"),
    "_dupont": ("dupont_relationship", "工业销售盈利与资产周转解释不直接用于银行；匹配的ROA/ROE原格和算术另保留。"),
    "_contract_occupation": ("contract_asset_occupation", "银行核心业务不以工业合同资产与销售应收占用模型判断。"),
}


def build_financial_interpretation(financial_result: dict) -> dict:
    """Return concise conclusions plus grouped gaps without changing input/history.

    Input is the existing ``financial_result`` with ``reports``. Each report must
    contain a filing_id and its source-bound dimensions.values. Already-written
    dimension conclusions and analysis cards are not used as numerical evidence.
    """
    conclusions, gaps, inapplicable = [], [], []
    reports = financial_result.get("reports", []) if isinstance(financial_result, dict) else []
    with localcontext(Context(prec=200, rounding=ROUND_HALF_UP)):
        for raw in reports:
            try:
                report = _Report(raw)
            except (TypeError, ValueError) as error:
                gaps.append({"title": "财报原格关系分析", "document_id": raw.get("document_id"),
                    "reason": str(error), "missing_evidence": list(getattr(error, "missing", ()))})
                continue
            unavailable = []
            optional = [(title, operation) for metric, title, operation in _OPTIONAL_ANGLES
                        if any(value.metric == metric for value in report.values)]
            if (set(_CASH_BRIDGE_METRICS) & report.invalid
                    or any(value.metric in _CASH_BRIDGE_METRICS for value in report.values)):
                optional.append(("现金变动的经营、投资与筹资来源", _cash_movement_bridge))
            for title, operation in (*_ANGLES, *optional):
                if is_bank_profile(report.profile) and operation.__name__ in _BANK_NOT_APPLICABLE:
                    key, reason = _BANK_NOT_APPLICABLE[operation.__name__]
                    inapplicable.append(not_applicable(report.profile, key, title, reason,
                        document_id=raw.get("document_id"), filing_id=report.filing_id))
                    continue
                try:
                    finding = operation(report)
                    if is_bank_profile(report.profile):
                        finding["limitations"].append("银行行业口径：营业收入及现金流按银行业务定义列示，不直接与工商业毛利和现金含量横比。")
                        if finding["key"] == "credit_impairment_change":
                            finding["business_meaning"] = ("列示信用减值损益影响当期利润；银行贷款、金融投资及其他信用敞口须按对应附注分别核查，"
                                "不由损益金额变化单独确认借款人违约、不良生成或资产质量改善。")
                    conclusions.append(finding)
                except _Unavailable as error:
                    unavailable.append({"title": title, "reason": str(error), "missing_evidence": list(error.missing)})
            if unavailable:
                gaps.append({"title": "待补充的财务分析依据", "document_id": raw.get("document_id"),
                    "filing_id": report.filing_id, "reason": f"{len(unavailable)}个分析角度缺少可比原格或存在口径边界。",
                    "affected_angles": unavailable,
                    "missing_evidence": list(dict.fromkeys(x for item in unavailable for x in item["missing_evidence"]))})
    return {"schema_version": "financial-interpretation-v1", "rules_sha256": rules_digest(),
        "conclusions": conclusions, "gaps": gaps, "not_applicable": inapplicable, "reports_checked": len(reports),
        "method_sources": [*METHOD_SOURCES, *(BANK_METHOD_SOURCES if inapplicable else ())], "project_model_calls": 0,
        "scope": "只解释重验通过的原格关系；变化结论与单期事实分别标记，缺口集中展示，不凭缺项生成无结论卡片。"}
