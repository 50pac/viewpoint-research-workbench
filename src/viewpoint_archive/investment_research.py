"""Traceable operating views and explicitly conditional investment models.

No price service, consensus, probability or fair multiple is invented. Reported
estimates, analyst assumptions, arithmetic and investment views remain separate.
"""
from __future__ import annotations

import hashlib
import json
import re
from calendar import monthrange
from datetime import date
from decimal import Decimal, InvalidOperation, localcontext
from typing import Literal

from pydantic import Field, model_validator

from .domain import Quote, Record, verify_quote

METHOD_VERSION = "investment-chain-1"
METHOD_SOURCES = (
    ("CFA：股票估值流程", "https://www.cfainstitute.org/insights/professional-learning/refresher-readings/2026/equity-valuation-applications-and-processes"),
    ("CFA：财报质量", "https://www.cfainstitute.org/insights/professional-learning/refresher-readings/2026/evaluating-quality-financial-reports"),
    ("NYU Damodaran：DCF", "https://pages.stern.nyu.edu/~adamodar/New_Home_Page/valquestions/valquestions.htm"),
)
D = Decimal


def snapshot_digest(snapshot):
    return hashlib.sha256(json.dumps(snapshot, ensure_ascii=False, sort_keys=True,
        separators=(",", ":"), default=str, allow_nan=False).encode()).hexdigest()


def _num(value):
    try:
        x = D(str(value))
    except InvalidOperation as error:
        raise ValueError("模型输入必须是明确的十进制数字") from error
    if not x.is_finite():
        raise ValueError("模型输入必须是有限数字")
    return x


def _described(value):
    return bool(value.strip()) and not re.search(r"请补充|待填写|TODO", value, re.I)


def _quote(document, page, start, end):
    return verify_quote(Quote(document_id=document.id, page=page.number,
        text=page.text[start:end]), {document.id: document}).model_dump(mode="json")


def reported_market_context(document):
    """Retain a broker's explicit EPS and price; do not invent a quote date."""
    eps, prices, securities = [], [], set()
    for page in document.pages:
        if page.status != "text":
            continue
        positions = [i for i, c in enumerate(page.text) if not c.isspace()]
        text = "".join(page.text[i] for i in positions)
        if page.number == 1:
            issuer = "".join(document.meta.company.split())
            for match in re.finditer(re.escape(issuer)+r"[（(](\d{6}\.(?:SH|SZ)|\d{4,5}\.HK)[）)]", text, re.I):
                securities.add(match[1].upper())
        for match in re.finditer(r"EPS[=＝](\d+(?:\.\d+)?(?:/\d+(?:\.\d+)?){1,5})元", text, re.I):
            # Bind to the enclosing explicitly dated profit forecast, never table order.
            prefix = text[max(0, match.start()-350):match.start()]
            years = list(re.finditer(r"预计(?:公司)?(20\d{2})[-—–至](20\d{2})年(?:归母利润|归母净利润)", prefix))
            if not years:
                continue
            ym = years[-1]
            first, last = map(int, ym.groups())
            amounts = match[1].split("/")
            if last-first+1 != len(amounts) or not 1 <= last-first <= 5:
                continue
            lo = max(0, match.start()-350) + ym.start()
            constraint = bool(re.search(r"不低于|不超过|至少|至多|如果|假设|情景|约|左右|区间", text[lo:match.end()]))
            quote = _quote(document, page, positions[lo], positions[match.end()-1]+1)
            for year, value in zip(range(first, last+1), amounts, strict=True):
                eps.append({"year": year, "eps": value, "currency": "CNY", "nature": "reported_estimate",
                    "point_estimate": not constraint, "quote": quote,
                    "basis": "券商正文列示EPS；非工作台独立预测，股本/调整口径须按原文确认。"})
        for match in re.finditer(r"收盘价(\d+(?:\.\d+)?)元", text):
            prices.append({"price": match[1], "currency": "CNY", "price_as_of": None,
                "publication_date": str(document.meta.published_at or ""),
                "quote": _quote(document, page, positions[match.start()], positions[match.end()-1]+1),
                "basis": "研报列示参考价，报价日期未明；不可冒充今日价格。"})
    return {"reported_eps": eps, "reported_prices": prices, "securities": sorted(securities),
        "consensus": None, "scope": "单家券商预测不等于市场一致预期；引用仅证明原文列示。"}


def build_research_chain(snapshot, documents=None):
    """Automatic, useful operating synthesis without manufacturing a buy rating."""
    financial = snapshot.get("financial_analysis") or {}
    operating = [{"title": r.get("title", "经营判断"), "conclusion": r["conclusion"],
        "basis": r.get("basis", []), "layer": "operating_interpretation"}
        for r in financial.get("readout", []) if r.get("conclusion")]
    forecast = [{"year": r["year"], "conclusion": r["conclusion"], "status": r["status"],
        "layer": "broker_estimate_revision"} for r in snapshot.get("forecast_comparisons", [])]
    risks = []
    for f in snapshot.get("findings", []):
        p = f.get("new") or {}
        if p.get("claim", {}).get("kind") == "risk":
            risks.append({"text": p.get("statement", ""), "quote": p.get("verified_quote")})
    context = {}
    document = (documents or {}).get(snapshot.get("new_document_id"))
    if document is not None:
        context = reported_market_context(document)
    latest_report = next((r for r in financial.get("reports", []) if r.get("side") == "new"), {})
    dimensions = latest_report.get("analysis", {}).get("dimensions") or {}
    lowered = [r for r in snapshot.get("forecast_comparisons", [])
        if r.get("status") == "reported_comparison" and _num(r.get("difference", 0)) < 0]
    cards = {r.get("id"): r for r in financial.get("conclusions", [])}
    cash_divergence = False
    try:
        profit, cash = cards["financial-parent_profit"], cards["financial-operating_cash_flow"]
        profit_delta = _num(profit["calculations"][0]["difference_cny"])
        cash_delta = _num(cash["calculations"][0]["difference_cny"])
        compatible = profit.get("pdf_sha256") and profit.get("pdf_sha256") == cash.get("pdf_sha256")
        cash_divergence = bool(compatible and profit_delta*cash_delta < 0)
    except (KeyError, IndexError, ValueError, TypeError):
        pass
    thesis = ("已核经营解读提示现金与利润表现分化，且同目标年券商盈利预测下修；研究重点是利润率、现金转化和回报兑现。"
              if lowered and cash_divergence else "同目标年券商盈利预测下修；应依据下方已核经营事实追查修订驱动和兑现条件。"
              if lowered else "依据列示经营变化追踪需求、利润率、现金转化与资本回报；前瞻结论另列假设。")
    return {"version": METHOD_VERSION, "operating": operating, "broker_forecasts": forecast,
        "financial_dimensions": [{k: r.get(k) for k in ("key", "name", "status", "conclusion", "result", "formula", "gaps", "limitations")}
            for r in dimensions.get("dimensions", [])],
        "market_context": context, "risks": risks, "research_focus": thesis,
        "investment_view": {"status": "operating_view_available" if operating else "needs_operating_inputs",
            "label": "经营判断已形成，估值与价格条件另行计算" if operating else "经营判断尚缺输入，可查看已提取研报事实",
            "reason": "经营涨跌不直接决定股票是否有吸引力。请在预测与估值工作区输入有日期的价格、情景假设与估值依据。"},
        "chain": ["来源核实", "经营含义", "驱动预测/引用券商预测", "条件估值", "价格比较与下行", "研究倾向与证伪条件"],
        "missing": ["可用时点的证券价格及股本口径", "独立的合理倍数或现金流/折现率假设", "有依据的下行情景和证伪条件"],
        "method_sources": [{"title": t, "url": u} for t, u in METHOD_SOURCES],
        "scope": "事实、预测和投资判断分层；同一驱动不因收入/利润/EPS三个表述重复计为三项利好。"}


class DecisionPolicy(Record):
    min_upside_pct: Decimal = Field(default=D(15), ge=0, le=200)
    max_downside_pct: Decimal = Field(default=D(25), gt=0, le=100)
    min_reward_risk: Decimal = Field(default=D(1), ge=0, le=20)
    max_price_age_days: int = Field(default=7, ge=0, le=365)
    max_input_age_days: int = Field(default=550, ge=1, le=1500)
    basis: str = "可修改的研究策略参数，非投资规律或收益保证。"


class SegmentDriver(Record):
    name: str = Field(min_length=1)
    base_revenue: Decimal = Field(gt=0)
    volume_growth_rates: tuple[Decimal, ...]
    price_mix_growth_rates: tuple[Decimal, ...]
    basis: str = Field(min_length=1)

    @model_validator(mode="after")
    def described(self):
        if not _described(self.name) or not _described(self.basis):
            raise ValueError("业务分部名称及量价依据必须明确")
        return self


class ThesisTrigger(Record):
    metric: str = Field(min_length=1)
    period: str = Field(min_length=1)
    unit: str = Field(min_length=1)
    operator: Literal["below", "above"]
    threshold: Decimal
    basis: str = Field(min_length=1)
    observed_value: Decimal | None = None
    observed_on: date | None = None
    observation_source: str = ""


class Scenario(Record):
    name: Literal["bear", "base", "bull"]
    growth_rates: tuple[Decimal, ...] = ()
    parent_margins: tuple[Decimal, ...] = ()
    diluted_shares: tuple[Decimal, ...] = ()
    segment_drivers: tuple[SegmentDriver, ...] = ()
    eps: Decimal | None = None
    pe: Decimal | None = None
    dividend_per_share: Decimal = Field(default=D(0), ge=0)
    ebit_margins: tuple[Decimal, ...] = ()
    tax_rates: tuple[Decimal, ...] = ()
    da_ratios: tuple[Decimal, ...] = ()
    capex_ratios: tuple[Decimal, ...] = ()
    nwc_ratios: tuple[Decimal, ...] = ()
    wacc: Decimal | None = None
    terminal_growth: Decimal | None = None
    terminal_roic: Decimal | None = None
    basis: str = Field(min_length=1)

    @model_validator(mode="after")
    def basis_is_explicit(self):
        if not _described(self.basis):
            raise ValueError("情景假设依据不能只填写空白")
        return self


class InvestmentCase(Record):
    company: str = Field(min_length=1)
    security_id: str = Field(min_length=1)
    source_security_id: str = ""
    currency: Literal["CNY", "HKD", "USD"] = "CNY"
    price_currency: Literal["CNY", "HKD", "USD"] = "CNY"
    as_of: date
    price: Decimal = Field(gt=0)
    price_as_of: date
    price_source: str = Field(min_length=1)
    input_available_on: date
    input_basis: str = Field(min_length=1)
    method: Literal["pe", "dcf"]
    forecast_mode: Literal["drivers", "business_drivers", "reported_eps"] = "drivers"
    base_year: int = Field(ge=2000, le=2100)
    target_year: int = Field(ge=2001, le=2110)
    horizon_months: int = Field(default=12, ge=1, le=60)
    base_revenue: Decimal | None = None
    base_period_type: Literal["annual", "interim", "quarter", "unknown"] = "annual"
    base_period_start: date | None = None
    base_period_end: date | None = None
    base_revenue_source: dict = Field(default_factory=dict)
    forecast_diluted_shares: Decimal | None = None
    current_diluted_shares: Decimal | None = None
    share_basis: str = Field(min_length=1)
    base_working_capital: Decimal | None = None
    net_debt: Decimal | None = None
    minority_interest: Decimal | None = None
    other_claims: Decimal | None = None
    nonoperating_assets: Decimal | None = None
    bridge_basis: str = ""
    valuation_basis: str = Field(min_length=1)
    multiple_independent_of_price: bool = False
    catalyst: str = Field(min_length=1)
    falsifier: str = Field(min_length=1)
    probabilities: dict[str, Decimal] | None = None
    probability_basis: str = ""
    consensus_eps: Decimal | None = None
    consensus_as_of: date | None = None
    consensus_source: str = ""
    consensus_year: int | None = None
    consensus_basis: str = ""
    source_snapshot_id: str = ""
    source_snapshot_sha256: str = ""
    thesis_triggers: tuple[ThesisTrigger, ...] = ()
    policy: DecisionPolicy = DecisionPolicy()
    scenarios: tuple[Scenario, ...]

    @model_validator(mode="after")
    def consistent(self):
        for field in ("company", "security_id", "price_source", "input_basis", "share_basis", "valuation_basis", "catalyst", "falsifier"):
            if not _described(getattr(self, field)):
                raise ValueError(f"{field}不能只填写空白")
        if self.currency != self.price_currency:
            raise ValueError("预测与股价币种不一致；本机不隐式换汇")
        if self.source_security_id and self.security_id.strip().upper() != self.source_security_id.upper():
            raise ValueError("证券代码与经营/EPS来源的证券不一致，不能将不同股票价格和盈利拼接")
        if self.price_as_of > self.as_of or self.input_available_on > self.as_of:
            raise ValueError("价格或模型依据晚于研究截止日，拒绝前视数据")
        if not 1 <= self.target_year-self.base_year <= 10:
            raise ValueError("预测期必须为基期之后1至10年")
        if self.base_year > self.as_of.year or self.target_year < self.as_of.year:
            raise ValueError("基期不能晚于截止年，目标期不能早于截止年")
        if self.input_available_on < date(self.base_year, 12, 31):
            raise ValueError("基期全年原始数据的可用日不能早于该年度结束")
        if self.forecast_mode != "reported_eps" or self.method == "dcf":
            if self.base_period_type != "annual":
                raise ValueError("驱动预测必须使用全年基期；中期、季度或未知期间不能静默年化")
            if bool(self.base_period_start) != bool(self.base_period_end):
                raise ValueError("全年基期须同时填写起止日期")
            if self.base_period_start and (self.base_period_start != date(self.base_year, 1, 1)
                    or self.base_period_end != date(self.base_year, 12, 31)):
                raise ValueError("全年基期必须为对应基期年的1月1日至12月31日，不支持隐式年化")
            source = self.base_revenue_source
            if source:
                if source.get("company") and source["company"] != self.company:
                    raise ValueError("全年基期来源公司与研究主体不一致")
                if (source.get("security_id") and source["security_id"].upper().split(".")[0]
                        != self.security_id.strip().upper().split(".")[0]):
                    raise ValueError("全年基期来源证券与研究证券不一致")
                if (source.get("scope") != "consolidated" or source.get("currency") != self.currency
                        or _num(source.get("amount_cny")) != self.base_revenue
                        or source.get("start") != str(date(self.base_year, 1, 1))
                        or source.get("end") != str(date(self.base_year, 12, 31))):
                    raise ValueError("全年基期数值、合并主体、币种或期间与来源不一致")
                if source.get("available_on") and date.fromisoformat(source["available_on"]) > self.input_available_on:
                    raise ValueError("全年基期来源公开日晚于模型依据日，拒绝前视数据")
        if self.forecast_mode != "reported_eps" and self.base_year < self.as_of.year-1:
            raise ValueError("自建驱动预测需要最近已结束年度的基期，不能把过去多年的预测冒充未来")
        if self.method == "pe":
            horizon_year = (self.as_of.year*12+self.as_of.month-1+self.horizon_months)//12
            if not horizon_year-1 <= self.target_year <= horizon_year+1:
                raise ValueError("PE目标盈利年必须明确落在估值期限附近（前一财政年至后一财政年）；远期EPS不能未经折现用于近期目标价")
        elif not (date(self.base_year, 12, 31) <= self.as_of <= date(self.base_year+1, 12, 31)):
            raise ValueError("DCF仅支持最近基期年末至下一年末的估值时点；不能把已经过去数年的现金流再当未来")
        if {s.name for s in self.scenarios} != {"bear", "base", "bull"} or len(self.scenarios) != 3:
            raise ValueError("必须提供互不重复的悲观、基准、乐观情景")
        # Reject NaN/Infinity even in nested tuples and optional fields.
        def check(value):
            if isinstance(value, Decimal):
                _num(value)
            elif isinstance(value, dict):
                for v in value.values():
                    check(v)
            elif isinstance(value, (tuple, list)):
                for v in value:
                    check(v)
        check(self.model_dump())
        if self.probabilities is not None:
            if (set(self.probabilities) != {"bear", "base", "bull"} or
                    any(p < 0 or p > 1 for p in self.probabilities.values()) or
                    sum(self.probabilities.values()) != 1 or not _described(self.probability_basis)):
                raise ValueError("概率须覆盖三个情景、合计1并注明依据；不提供时不计算概率加权")
        if self.consensus_eps is not None and (not self.consensus_source.strip() or
                self.consensus_as_of is None or self.consensus_as_of > self.as_of or
                self.consensus_year != self.target_year or not self.consensus_basis.strip() or self.consensus_eps <= 0):
            raise ValueError("共识基准必须注明来源、同目标年同EPS口径及不晚于截止日的日期")
        for trigger in self.thesis_triggers:
            if not all(_described(getattr(trigger, k)) for k in ("metric", "period", "unit", "basis")):
                raise ValueError("研究证伪观察项须注明指标、期间、单位和阈值依据")
            if trigger.observed_value is not None and (trigger.observed_on is None
                    or trigger.observed_on > self.as_of or not _described(trigger.observation_source)):
                raise ValueError("证伪观测值须有不晚于研究截止日的日期与来源")
        return self


def _bounded(values, n, name, low, high):
    if len(values) != n or any(not low <= x <= high for x in values):
        raise ValueError(f"{name}必须提供{n}个在{low}至{high}之间的年度假设")


def _forecasts(case, scenario):
    n = case.target_year-case.base_year
    if case.method == "pe" and case.forecast_mode == "reported_eps":
        if scenario.eps is None or scenario.eps <= 0:
            raise ValueError("PE估值需要明确、为正的目标年EPS；亏损不使用普通PE")
        return [{"year": case.target_year, "eps": str(scenario.eps),
            "nature": "reported_or_user_estimate", "basis": scenario.basis}]
    if case.base_revenue is None or case.base_revenue <= 0:
        raise ValueError("驱动预测需要为正的基期营业收入")
    if case.forecast_mode == "business_drivers":
        if not scenario.segment_drivers or len({s.name for s in scenario.segment_drivers}) != len(scenario.segment_drivers):
            raise ValueError("业务驱动需要名称唯一的收入分部及量价假设")
        if sum(s.base_revenue for s in scenario.segment_drivers) != case.base_revenue:
            raise ValueError("业务分部基期收入之和必须等于合并全年基期；抵销后口径需在依据中说明")
        for segment in scenario.segment_drivers:
            _bounded(segment.volume_growth_rates, n, "分部销量/客户数增速", D("-.99"), D(3))
            _bounded(segment.price_mix_growth_rates, n, "分部单价/组合增速", D("-.99"), D(3))
    else:
        _bounded(scenario.growth_rates, n, "收入增速", D("-0.99"), D(3))
    if case.method == "pe":
        _bounded(scenario.parent_margins, n, "归母净利率", D(-1), D(1))
        if scenario.diluted_shares:
            _bounded(scenario.diluted_shares, n, "逐年稀释加权股数", D(".00000001"), D("1e15"))
        elif case.forecast_diluted_shares is None or case.forecast_diluted_shares <= 0:
            raise ValueError("自建EPS需要预测稀释加权股数，不能混用历史加权股数或总市值")
    else:
        if case.base_working_capital is None:
            raise ValueError("FCFF需要基期非现金、无息经营营运资本")
        for key, low, high in (("ebit_margins", -1, 1), ("tax_rates", 0, 1),
                ("da_ratios", 0, 1), ("capex_ratios", 0, 1), ("nwc_ratios", -1, 1)):
            _bounded(getattr(scenario, key), n, key, D(low), D(high))
    revenue, nwc, rows = case.base_revenue, case.base_working_capital, []
    segment_revenues = {s.name: s.base_revenue for s in scenario.segment_drivers}
    for index in range(n):
        previous_revenue = revenue
        components = []
        if case.forecast_mode == "business_drivers":
            for segment in scenario.segment_drivers:
                prior = segment_revenues[segment.name]
                value = prior*(1+segment.volume_growth_rates[index])*(1+segment.price_mix_growth_rates[index])
                segment_revenues[segment.name] = value
                components.append({"name": segment.name, "revenue": str(value), "prior_revenue": str(prior),
                    "volume_growth": str(segment.volume_growth_rates[index]),
                    "price_mix_growth": str(segment.price_mix_growth_rates[index]), "basis": segment.basis})
            revenue = sum(segment_revenues.values())
        else:
            revenue *= 1+scenario.growth_rates[index]
        row = {"year": case.base_year+index+1, "revenue": str(revenue), "nature": "conditional_forecast"}
        row["revenue_growth"] = str(revenue/previous_revenue-1)
        if components:
            row["revenue_components"] = components
        if case.method == "pe":
            profit = revenue*scenario.parent_margins[index]
            shares = scenario.diluted_shares[index] if scenario.diluted_shares else case.forecast_diluted_shares
            row.update(parent_profit=str(profit), diluted_shares=str(shares), eps=str(profit/shares),
                formula="营业收入×归母净利率÷预测稀释加权股数")
        else:
            ebit = revenue*scenario.ebit_margins[index]
            # A loss does not automatically create an immediately usable tax refund.
            nopat = ebit-max(ebit, D(0))*scenario.tax_rates[index]
            da, capex = revenue*scenario.da_ratios[index], revenue*scenario.capex_ratios[index]
            next_nwc = revenue*scenario.nwc_ratios[index]
            change_nwc = next_nwc-nwc
            row.update(ebit=str(ebit), nopat=str(nopat), da=str(da), capex=str(capex),
                working_capital=str(next_nwc), change_working_capital=str(change_nwc),
                fcff=str(nopat+da-capex-change_nwc),
                formula="FCFF=EBIT×(1−税率)+折旧摊销−资本开支−非现金无息经营营运资本增量")
            nwc = next_nwc
        rows.append(row)
    return rows


def _value(case, scenario):
    rows = _forecasts(case, scenario)
    if case.method == "pe":
        eps = _num(rows[-1]["eps"])
        if eps <= 0 or scenario.pe is None or scenario.pe <= 0:
            raise ValueError("普通PE需要正EPS与正倍数；不能用亏损制造负目标价")
        value = eps*scenario.pe
        return {"name": scenario.name, "value_per_share": str(value), "forecast": rows,
            "price_gap_pct": str((value/case.price-1)*100),
            "dividend_assumption": str(scenario.dividend_per_share),
            "total_scenario_return_pct": str(((value+scenario.dividend_per_share)/case.price-1)*100),
            "implied_eps_at_assumed_pe": str(case.price/scenario.pe),
            "formula": f"目标年EPS {eps} × 独立假设PE {scenario.pe} = {value}",
            "basis": scenario.basis, "valuation_basis": f"研究期限末按指定财政年{case.target_year}EPS的条件价格；不是自动TTM/滚动12月EPS或收益承诺"}
    if any(v is None for v in (case.current_diluted_shares, case.net_debt,
            case.minority_interest, case.other_claims, case.nonoperating_assets)) or not _described(case.bridge_basis):
        raise ValueError("DCF需要完整企业价值到股权价值桥、适用稀释股本及口径说明；缺项不补零")
    if case.current_diluted_shares <= 0 or any(v < 0 for v in
            (case.minority_interest, case.other_claims, case.nonoperating_assets)):
        raise ValueError("稀释股本应为正，少数股权、其他索偿权及非经营资产不能为负")
    w, g, roic = scenario.wacc, scenario.terminal_growth, scenario.terminal_roic
    if w is None or g is None or roic is None or not 0 <= g < w < 1 or not g < roic <= 1:
        raise ValueError("终值须满足0≤稳定增长率<WACC<1、稳定ROIC>增长率，不能无限增长而不再投资")
    terminal_nopat = _num(rows[-1]["nopat"])*(1+g)
    if terminal_nopat <= 0:
        raise ValueError("稳定期NOPAT不为正，不能直接套永续增长终值")
    terminal_fcff = terminal_nopat*(1-g/roic)
    terminal_value = terminal_fcff/(w-g)
    pv_operating = D(0)
    for row in rows:
        end = date(row["year"], 12, 31)
        days = (end-case.as_of).days
        time_years = D(days)/365
        if end <= case.as_of:
            weight = D(0)
        elif row["year"] == case.as_of.year:
            weight = D(days)/D((end-date(row["year"]-1, 12, 31)).days)
        else:
            weight = D(1)
        timed = _num(row["fcff"])*weight
        row.update(cash_flow_date=str(end), discount_years=str(time_years),
            remaining_year_weight=str(weight), valued_fcff=str(timed))
        if weight:
            pv_operating += timed/(1+w)**time_years
    terminal_time = D((date(rows[-1]["year"], 12, 31)-case.as_of).days)/365
    if terminal_time <= 0:
        raise ValueError("DCF预测终点必须晚于估值日")
    pv_terminal = terminal_value/(1+w)**terminal_time
    enterprise = pv_operating+pv_terminal
    equity = enterprise-case.net_debt-case.minority_interest-case.other_claims+case.nonoperating_assets
    if equity <= 0:
        raise ValueError("DCF股权剩余不为正，普通持续经营每股估值不适用，需另作困境/期权分析")
    value = equity/case.current_diluted_shares
    return {"name": scenario.name, "value_per_share": str(value), "forecast": rows,
        "price_gap_pct": str((value/case.price-1)*100), "formula": "股权价值=经营企业价值−净债务−少数股权−其他索偿权+非经营资产",
        "pv_explicit_fcff": str(pv_operating), "pv_terminal": str(pv_terminal),
        "terminal_fcff": str(terminal_fcff), "terminal_reinvestment_rate": str(g/roic),
        "enterprise_value": str(enterprise), "equity_value": str(equity),
        "terminal_value_share_pct": str(pv_terminal/enterprise*100) if enterprise else None,
        "basis": scenario.basis, "valuation_basis": "截止日的条件内在价值，未直接折算为持有期收益"}


def evaluate_investment_case(spec):
    case = InvestmentCase.model_validate(spec)
    with localcontext() as context:
        context.prec = 40
        values = [_value(case, s) for s in case.scenarios]
        by = {r["name"]: r for r in values}
        bear, base, bull = (_num(by[k]["value_per_share"]) for k in ("bear", "base", "bull"))
        if not bear <= base <= bull:
            raise ValueError("情景估值未满足悲观≤基准≤乐观；请检查相互关联的增长、盈利与估值假设，不能自动排序掩盖问题")
        upside, downside = (base/case.price-1)*100, max(D(0), (1-bear/case.price)*100)
        reward_risk = max(upside, D(0))/downside if downside else None
        blocks = []
        if (case.as_of-case.price_as_of).days > case.policy.max_price_age_days:
            blocks.append("价格早于策略允许的有效期")
        if (case.as_of-case.input_available_on).days > case.policy.max_input_age_days:
            blocks.append("模型依据早于策略允许的有效期")
        if case.method == "pe" and not case.multiple_independent_of_price:
            blocks.append("合理PE未独立于当前价格论证；当前价格/EPS的复算不能证明低估")
        if blocks:
            stance, label = "valuation_only", "估值可计算，暂不形成投资倾向"
        elif upside <= 0:
            stance, label = "unattractive", "条件估值下价格偏高，谨慎研究"
        elif downside > case.policy.max_downside_pct or (reward_risk is not None and reward_risk < case.policy.min_reward_risk):
            stance, label = "downside_dominates", "下行情景约束较强，优先控制风险"
        elif upside >= case.policy.min_upside_pct:
            stance, label = "constructive", "条件性正面研究倾向，可进入重点尽调"
        else:
            stance, label = "watch", "基准估值空间有限，保持观察"
        if case.method == "pe" and case.horizon_months:
            y, m = divmod(case.as_of.year*12+case.as_of.month-1+case.horizon_months, 12)
            horizon_date = date(y, m+1, min(case.as_of.day, monthrange(y, m+1)[1]))
        else:
            horizon_date = case.as_of
        weighted = None
        if case.probabilities is not None:
            weighted = str(sum(_num(by[k]["value_per_share"])*p for k, p in case.probabilities.items()))
        consensus = None
        if case.consensus_eps is not None and case.consensus_eps > 0 and case.method == "pe":
            consensus = {"label": "相对用户提供的共识基准（未独立验证）", "source": case.consensus_source,
                "as_of": str(case.consensus_as_of), "eps_gap_pct": str((_num(by["base"]["forecast"][-1]["eps"])/case.consensus_eps-1)*100)}
        trigger_checks = []
        for trigger in case.thesis_triggers:
            observed = trigger.observed_value
            triggered = None if observed is None else (observed < trigger.threshold
                if trigger.operator == "below" else observed > trigger.threshold)
            trigger_checks.append({**trigger.model_dump(mode="json"), "triggered": triggered,
                "status": "needs_observation" if observed is None else "reunderwrite" if triggered else "not_triggered",
                "scope": "阈值为明示研究规则；观测由用户提供，需自行核对相同期间、单位和来源。"})
        if any(row["triggered"] for row in trigger_checks):
            stance, label = "reunderwrite", "研究证伪条件已触发，应重做预测与判断"
        ceilings = {"upside_requirement": base/(1+case.policy.min_upside_pct/100),
            "reward_risk_requirement": (base+case.policy.min_reward_risk*bear)/(1+case.policy.min_reward_risk)}
        if case.policy.max_downside_pct < 100:
            ceilings["downside_requirement"] = bear/(1-case.policy.max_downside_pct/100)
        binding, ceiling = min(ceilings.items(), key=lambda item: item[1])
        decision_rules = {"conditional_research_price_ceiling": str(ceiling), "binding_constraint": binding,
            "thresholds": {key: str(value) for key, value in ceilings.items()},
            "interpretation": "仅按本案例估值及用户策略门槛反推的价格条件，不是交易指令；来源/假设失效或证伪触发时不适用。",
            "policy_input_gates_passed": not blocks, "applicable": not blocks and not any(r["triggered"] for r in trigger_checks),
            "trigger_checks": trigger_checks}
        output = {"version": METHOD_VERSION, "status": "calculated", "method": case.method,
            "company": case.company, "security_id": case.security_id, "as_of": str(case.as_of),
            "currency": case.currency, "price": str(case.price), "price_as_of": str(case.price_as_of),
            "valuation_date": str(horizon_date), "scenarios": values,
            "view": {"stance": stance, "label": label, "blocking_inputs": blocks,
                "base_price_gap_pct": str(upside), "bear_downside_pct": str(downside),
                "reward_risk": str(reward_risk) if reward_risk is not None else None,
                "reason": f"基准价值/价格空间{upside:+.2f}%；悲观情景价格下行{downside:.2f}%。判断按本案例明示策略门槛计算。"},
            "catalyst": case.catalyst, "falsifier": case.falsifier,
            "consensus_comparison": consensus, "probability_weighted_value": weighted,
            "policy": case.policy.model_dump(mode="json"), "inputs": case.model_dump(mode="json"),
            "limitations": ["全部预测、倍数、折现率与终值均为明确情景输入，不是已实现事实。",
                "本机计算验证算术与必要口径，不独立认证用户填写的来源、盈利预测或假设合理性。",
                "研究倾向不自动转成仓位、交易指令或收益保证；现金分红假设与回购用途需分别核查。",
                "PE研究倾向仅依据资本价格空间及下行；含息情景回报另列，不与资本价格空间混称。",
                "没有概率输入时仅并列情景；没有共识输入时不声称市场一致预期或预期差。"],
            "method_sources": [{"title": t, "url": u} for t, u in METHOD_SOURCES]}
        sensitivity = []
        if case.method == "pe":
            for eps_row in values:
                eps = _num(eps_row["forecast"][-1]["eps"])
                for assumption in case.scenarios:
                    sensitivity.append({"eps_case": eps_row["name"], "pe_case": assumption.name,
                        "eps": str(eps), "pe": str(assumption.pe),
                        "value_per_share": str(eps*assumption.pe)})
        else:
            base_scenario = next(s for s in case.scenarios if s.name == "base")
            for dw in (D("-.01"), D(0), D(".01")):
                for dg in (D("-.005"), D(0), D(".005")):
                    w, g = base_scenario.wacc+dw, base_scenario.terminal_growth+dg
                    cell = {"wacc": str(w), "terminal_growth": str(g)}
                    try:
                        cell["value_per_share"] = _value(case, base_scenario.model_copy(update={"wacc": w, "terminal_growth": g}))["value_per_share"]
                    except ValueError as error:
                        cell.update(value_per_share=None, reason=str(error))
                    sensitivity.append(cell)
        output["sensitivity"] = sensitivity
        if downside == 0:
            output["limitations"].append("给定悲观情景未显示相对价格下行，因此收益空间/下行比未定义；这不代表实际没有风险。")
        if case.method == "dcf" and any(r.get("terminal_value_share_pct") is not None and _num(r["terminal_value_share_pct"]) > 75 for r in values):
            output["limitations"].append("部分DCF情景超过75%价值来自终值，对WACC、稳定增长与稳定ROIC较敏感；75%为提示阈值。")
        if case.method == "dcf":
            output["limitations"].append("DCF以实际年末日期按ACT/365折现；估值所在首年的全年FCFF按剩余天数均匀分配为stub，未单独预测月度现金流。")
        output["version"] = "investment-case-2"
        output["method_sources"].append({"title": "IFRS Foundation：IAS 34中期财务报告的期间定义",
            "url": "https://www.ifrs.org/issued-standards/list-of-standards/ias-34-interim-financial-reporting/"})
        output["decision_rules"] = decision_rules
        output["research_layers"] = {
            "facts": {"source_snapshot_id": case.source_snapshot_id,
                "source_snapshot_sha256": case.source_snapshot_sha256,
                "annual_base": {"year": case.base_year, "revenue": str(case.base_revenue) if case.base_revenue is not None else None,
                    "period_type": case.base_period_type, "start": str(case.base_period_start) if case.base_period_start else None,
                    "end": str(case.base_period_end) if case.base_period_end else None,
                    "source": case.base_revenue_source},
                "scope": "原格来源及调用方声明分开保存；来源可定位不代表假设或首次公开日已独立认证。"},
            "assumptions": {"forecast_mode": case.forecast_mode,
                "scenarios": [s.model_dump(mode="json") for s in case.scenarios],
                "basis": case.input_basis, "share_basis": case.share_basis},
            "valuation": {"method": case.method, "basis": case.valuation_basis,
                "range": {"bear": str(bear), "base": str(base), "bull": str(bull)}},
            "market_expectations": {"consensus": consensus,
                "status": "user_provided_comparison" if consensus else "not_supplied",
                "scope": "单家券商预测及在假定PE下反推EPS不等于市场一致预期。"},
            "conditional_judgment": {"stance": stance, "label": label, "catalyst": case.catalyst,
                "falsifier": case.falsifier, "trigger_checks": trigger_checks},
        }
        if not case.base_period_start and (case.method == "dcf" or case.forecast_mode != "reported_eps"):
            output["limitations"].append("调用方仅声明了基期年份及全年口径，未提供完整起止日期；本机没有独立证明该输入确为全年原格。")
        if case.base_revenue_source.get("historical_eligibility") in {"not_verified", "not_independently_certified"}:
            output["limitations"].append("基期数值有原格支撑，但首次公开日未独立认证；历史可用性仍依赖保存的日期依据。")
        output["calculation_sha256"] = snapshot_digest(output)
        return output
