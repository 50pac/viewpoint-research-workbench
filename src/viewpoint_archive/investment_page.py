"""Nontechnical inputs for explicit forward scenarios and conditional judgments."""
from __future__ import annotations

import html
import json
from datetime import date
from decimal import Decimal

import streamlit as st

from .investment_cases import list_investment_cases, load_investment_case, save_investment_case
from .investment_inputs import annual_revenue_candidates, candidate_key
from .investment_research import build_research_chain, evaluate_investment_case, snapshot_digest


def _percent(label, value=0.0, *, low=-99.0, high=100.0, key):
    return Decimal(str(st.number_input(label, min_value=float(low), max_value=float(high), value=float(value), step=0.5, key=key)))/100


def _actual(snapshot, metric):
    if metric == "revenue":
        result = annual_revenue_candidates(snapshot)
        rows = result["candidates"]
        if rows and rows[0]["year"] not in result["conflicting_years"]:
            return Decimal(rows[0]["amount_cny"]), rows[0]["year"]
    return Decimal(0), date.today().year-1


def _case_html(result):
    def e(value):
        return html.escape(str(value))
    rows = "".join(f"<tr><td>{e(r['name'])}</td><td>{float(r['value_per_share']):.2f}</td>"
        f"<td>{float(r['price_gap_pct']):+.2f}%</td><td>{e(r['basis'])}</td></tr>" for r in result["scenarios"])
    return ("<!doctype html><html lang='zh-CN'><meta charset='utf-8'><title>条件估值与研究判断</title>"
        "<style>body{max-width:1100px;margin:40px auto;padding:25px;font:16px/1.8 sans-serif;color:#18324b}"
        "td,th{border:1px solid #ccd;padding:10px}table{border-collapse:collapse;width:100%}pre{white-space:pre-wrap;overflow-wrap:anywhere}</style>"
        f"<h1>{e(result['company'])}：条件估值与研究判断</h1><p>{e(result['security_id'])} · 截止{e(result['as_of'])} · {e(result['currency'])}</p>"
        f"<h2>{e(result['view']['label'])}</h2><p>{e(result['view']['reason'])}</p>"
        f"<p>价格基准：{e(result['price'])}；价格日期：{e(result['price_as_of'])}；估值时点：{e(result['valuation_date'])}</p>"
        f"<table><tr><th>情景</th><th>每股条件价值</th><th>相对价格空间</th><th>假设依据</th></tr>{rows}</table>"
        f"<p>观察触发：{e(result['catalyst'])}</p><p>证伪条件：{e(result['falsifier'])}</p>"
        +"".join(f"<p>{e(x)}</p>" for x in result["view"]["blocking_inputs"]+result["limitations"])
        +f"<details><summary>年度预测、敏感性、全部输入与计算记录</summary><pre>{e(json.dumps(result,ensure_ascii=False,indent=2))}</pre></details></html>").encode()


def show_case(result, *, key="current"):
    st.subheader(result["view"]["label"])
    st.write(result["view"]["reason"])
    for block in result["view"]["blocking_inputs"]:
        st.warning(block)
    names = {"bear": "悲观", "base": "基准", "bull": "乐观"}
    st.dataframe([{"情景": names[r["name"]], "条件每股价值": round(float(r["value_per_share"]), 2),
        "相对价格空间%": round(float(r["price_gap_pct"]), 2), "假设依据": r["basis"]}
        for r in result["scenarios"]], hide_index=True, width="stretch")
    st.caption(f"证券{result['security_id']} · 截止{result['as_of']} · 价格{result['price']} {result['currency']}（{result['price_as_of']}） · 估值时点{result['valuation_date']}")
    st.write("观察触发："+result["catalyst"])
    st.write("证伪条件："+result["falsifier"])
    if result.get("research_layers"):
        layers = result["research_layers"]
        st.write("事实 → 明示假设 → 逐年预测 → 条件估值 → 市场预期比较 → 研究判断")
        with st.expander("事实、假设与市场预期的边界"):
            st.json(layers["facts"])
            market = layers["market_expectations"]
            if market.get("consensus"):
                st.write(market["consensus"])
            else:
                st.info("未提供同年、同口径的市场共识；不能声称已经发现市场预期差。")
        rules = result["decision_rules"]
        st.caption(f"给定估值与策略门槛下，正面研究价格条件上限为{float(rules['conditional_research_price_ceiling']):.2f}元；{rules['interpretation']}")
        if rules.get("trigger_checks"):
            st.dataframe(rules["trigger_checks"], hide_index=True, width="stretch")
    for row in result["scenarios"]:
        with st.expander(names[row["name"]]+"：预测到估值的计算链"):
            st.dataframe(row["forecast"], hide_index=True, width="stretch")
            st.write(row["formula"])
            st.caption(row["valuation_basis"])
            if "implied_eps_at_assumed_pe" in row:
                st.write(f"在该情景PE假设下，价格隐含EPS为{float(row['implied_eps_at_assumed_pe']):.3f}；这不是市场一致预期。")
    with st.expander("敏感性与全部假设"):
        st.dataframe(result["sensitivity"], hide_index=True, width="stretch")
        st.json(result["inputs"])
    for limitation in result["limitations"]:
        st.caption(limitation)
    left, right = st.columns(2)
    left.download_button("下载条件估值研究稿", _case_html(result), file_name="条件估值与研究判断.html", mime="text/html", key=key+"-html")
    right.download_button("下载估值全部输入与公式", json.dumps(result, ensure_ascii=False, indent=2).encode(), file_name="估值计算记录.json", mime="application/json", key=key+"-json")


def _schedule_values(rows, column, *, multiplier=Decimal(1)):
    values = []
    for row in rows:
        if row.get(column) is None:
            raise ValueError(f"逐年假设缺少{row.get('年度', '')}年的{column}")
        value = Decimal(str(row[column]))*multiplier
        if not value.is_finite():
            raise ValueError("逐年假设必须是有限数字")
        values.append(str(value))
    return values


def _history(archive):
    history = list_investment_cases(archive.root)
    if history["issues"]:
        st.warning(f"{len(history['issues'])}份历史估值记录未通过完整性检查，已停止展示这些记录。")
    if not history["cases"]:
        return
    cases = {row["id"]: row for row in history["cases"]}
    selected = st.selectbox("重开已保存估值案例", list(cases), index=None, key="investment-history",
        format_func=lambda k: f"{cases[k]['company']} · {cases[k]['as_of']} · {cases[k]['method']} · {k[:10]}")
    if selected:
        try:
            value = load_investment_case(archive.root, selected)
            inputs = value["inputs"]
            try:
                source = archive.read(inputs["source_snapshot_id"])
                if snapshot_digest(source) != inputs.get("source_snapshot_sha256"):
                    st.warning("该案例的经营来源与当前档案不一致，仅展示历史计算，不作为当前研究判断。")
            except (KeyError, ValueError, OSError):
                st.warning("该案例的原经营来源当前不可访问，仅展示已保存的历史计算，不作为当前研究判断。")
            st.caption("以下按原输入和原版本重开历史计算；重新观察价格或假设时，应另建案例，不能把历史日期当成实时行情。")
            with st.expander("历史案例："+value["company"], expanded=True):
                show_case(value, key="history-"+selected)
        except (KeyError, OSError, ValueError) as error:
            st.error("历史案例暂时无法重开："+str(error))


def investment_page(archive):
    st.subheader("预测、估值与投资判断")
    st.caption("事实、明示假设、逐年预测、条件估值和研究判断分别保存；不伪造实时价格或市场一致预期。")
    _history(archive)
    runs = [r for r in archive.runs() if r.get("status") in {"complete", "completed", "partial"}]
    if not runs:
        st.info("先完成一项研报分析，取得经营证据和来源，再建立估值案例。")
        return
    selected = st.selectbox("经营证据来源", [r["id"] for r in runs], format_func=lambda k: k[:12], key="investment-source")
    snapshot = archive.read(selected)
    digest = snapshot_digest(snapshot)
    docs = {d.id: d for d in archive.documents()}
    chain = snapshot.get("investment_research") or build_research_chain(snapshot, docs)
    st.write(chain["research_focus"])
    for row in chain["operating"]:
        st.info(row["title"]+"："+row["conclusion"])
    market_context = chain.get("market_context") or {}
    reported = market_context.get("reported_eps", [])
    securities = market_context.get("securities", [])
    expected_security = securities[0] if len(securities) == 1 else ""
    if reported:
        st.write("研报列示EPS参考（券商预测，不是已实现盈利）：")
        st.dataframe([{"目标年": r["year"], "EPS": r["eps"], "原页": r["quote"]["page"]} for r in reported], hide_index=True)
    for reference in market_context.get("reported_prices", [])[:1]:
        st.caption(f"研报参考价{reference['price']}元；{reference['basis']}请自行填写有明确日期的价格。")
    document = docs.get(snapshot.get("new_document_id"))
    cutoff = document.meta.published_at if document and document.meta.published_at else date.today()
    company = document.meta.company if document else "待填写公司"
    as_of = st.date_input("研究截止日", value=cutoff, key="investment-asof-"+selected)
    prepared = ()
    config = getattr(archive, "financial_config", None)
    if config:
        try:
            from . import filing_intake
            reader = getattr(filing_intake, "list_prepared_filings", None)
            if reader:
                prepared = reader(config, company=company, cutoff=as_of)
        except (ValueError, OSError) as error:
            st.warning("新材料台账暂不可用于本次预测："+str(error))
    annual = annual_revenue_candidates(snapshot, prepared_filings=prepared, company=company, cutoff=as_of, documents=docs)
    candidates = {candidate_key(row): row for row in annual["candidates"]}
    choices = [*candidates, "manual"]
    selected_base = st.selectbox("全年营业收入基期来源", choices,
        index=None if annual["conflicting_years"] else 0,
        format_func=lambda k: "自行输入全年收入与依据" if k == "manual" else
        f"{candidates[k]['year']}全年 · {candidates[k]['filing_id']} · {Decimal(candidates[k]['amount_cny'])/100000000:,.2f}亿元",
        key="investment-annual-source-"+selected)
    annual_source = candidates.get(selected_base)
    if annual["conflicting_years"]:
        st.warning("同年全年收入存在不同来源值，请按更正、合并范围或重述口径明确选择；系统没有自动取平均或覆盖。")
    if annual["refusals"]:
        with st.expander("未采用的中期或口径不完整金额"):
            st.dataframe(annual["refusals"], hide_index=True, width="stretch")
    if annual_source:
        base_year = annual_source["year"]
        st.caption(f"全年基期：{annual_source['start']}至{annual_source['end']}，人民币合并营业收入；原格{annual_source['observation_id']}。公开日依据：{annual_source['date_basis']}。")
    else:
        base_year = int(st.number_input("自行声明的全年基期年份", min_value=2000, max_value=min(2100, as_of.year),
            value=max(2000, min(2100, as_of.year-1)), key="investment-manual-year-"+selected))
        st.info("未自动使用H1、前三季度或单季度金额。手工基期须为该年1月1日至12月31日的合并收入，并填写年度原件依据。")
    kind = st.radio("估值路径", ["PE情景估值", "FCFF现金流折现"], horizontal=True, key="investment-method")
    modes = ["引用/输入目标年EPS", "营业收入与归母净利率驱动", "业务分部量价驱动"] if kind == "PE情景估值" else ["合并收入增长驱动", "业务分部量价驱动"]
    mode = st.radio("盈利预测方法", modes, horizontal=True, key="investment-mode-"+kind)
    forecast_mode = "reported_eps" if mode == "引用/输入目标年EPS" else "business_drivers" if mode == "业务分部量价驱动" else "drivers"
    target_year = int(st.number_input("预测目标年", min_value=base_year+1, max_value=base_year+10,
        value=max(base_year+1, min(base_year+10, as_of.year)), key=f"investment-target-{selected}-{base_year}"))
    years = list(range(base_year+1, target_year+1))
    segment_count = int(st.number_input("业务分部数量（抵销后收入应合计至全年合并收入）", min_value=1, max_value=8, value=2,
        key="investment-segment-count")) if forecast_mode == "business_drivers" else 0
    consensus_enabled = st.checkbox("加入同年同口径的市场共识参考（需要来源和日期）", key="investment-use-consensus") if kind == "PE情景估值" else False
    trigger_enabled = st.checkbox("增加一项可核对阈值的证伪观察规则", key="investment-use-trigger")
    st.caption("金额为人民币亿元、股数为亿股；逐年表格各年可分别修改。量价增长和利润率均是用户假设，计算不代表独立盈利预测。")
    form_key = f"investment-form-{selected}-{selected_base}-{kind}-{mode}-{base_year}-{target_year}-{segment_count}"
    with st.form(form_key):
        a, b = st.columns(2)
        security = a.text_input("证券代码（确认对应股本与币种）", value=expected_security, key=form_key+"security")
        available = b.date_input("模型依据公开/取得日期", value=as_of, key=form_key+"available")
        a, b = st.columns(2)
        price = a.number_input("价格基准（元/股）", min_value=0.0, value=0.0, step=0.1, key=form_key+"price")
        price_date = b.date_input("价格所属日期（必须明确）", value=None, key=form_key+"pricedate")
        price_source = st.text_input("价格来源", key=form_key+"pricesource")
        input_basis = st.text_area("模型输入依据（注明原件、全年期间、EPS/股本口径）",
            value=f"经营证据来自任务{selected}；请补充全年基期、预测与股本依据。", key=form_key+"inputbasis")
        source_revenue = Decimal(annual_source["amount_cny"]) if annual_source else None
        a, b = st.columns(2)
        revenue_yi = a.number_input("全年基期营业收入（亿元；不得填中期累计）", min_value=0.0,
            value=float(source_revenue/100000000) if source_revenue is not None else None,
            disabled=annual_source is not None, key=form_key+"revenue")
        shares_yi = b.number_input("适用稀释股数（亿股；逐年预测表可单独填写）", min_value=0.0, value=None, key=form_key+"shares")
        share_basis = st.text_input("股本依据与口径（EPS用预测稀释加权股数，DCF用适用稀释股数）", key=form_key+"sharebasis")
        bridge = {}
        if kind != "PE情景估值":
            st.write("企业价值到股权价值的桥（缺项须补齐；零也需有依据）")
            a, b, c = st.columns(3)
            for index, (field, label) in enumerate((("base_working_capital", "基期非现金无息营运资本"), ("net_debt", "净债务（债务减可用现金）"), ("minority_interest", "少数股权价值"), ("other_claims", "其他优先索偿权"), ("nonoperating_assets", "非经营资产价值"))):
                typed = (a, b, c)[index%3].number_input(label+"（亿元）", value=None, key=form_key+field)
                bridge[field] = str(Decimal(str(typed))*100000000) if typed is not None else None
            bridge["bridge_basis"] = st.text_area("净债务、少数股权和零值依据（避免现金或少数股权重复计算）", key=form_key+"bridge")
        valuation_basis = st.text_area("合理倍数/折现率及行业竞争依据", key=form_key+"basis")
        independent = st.checkbox("PE来自独立同行、历史/驱动论证；不是用当前价格除EPS反算", key=form_key+"independent") if kind == "PE情景估值" else False
        scenarios, schedules, segment_inputs = [], [], []
        for name, label in (("bear", "悲观"), ("base", "基准"), ("bull", "乐观")):
            st.markdown("**"+label+"情景**")
            row = {"name": name, "basis": st.text_input(label+"：需求、竞争、成本与估值假设依据", key=form_key+name+"basis")}
            if forecast_mode != "reported_eps":
                if forecast_mode == "business_drivers":
                    segment_rows = st.data_editor([{"分部编号": i+1, "业务分部": f"业务{i+1}", "基期收入（亿元）": None, "量价与抵销口径依据": ""} for i in range(segment_count)],
                        disabled=["分部编号"], hide_index=True, num_rows="fixed", key=form_key+name+"segments", width="stretch")
                    quantity_rows = st.data_editor([{"分部编号": i+1, "年度": year, "数量增速%": 0.0, "单价与组合增速%": 0.0}
                        for i in range(segment_count) for year in years], disabled=["分部编号", "年度"],
                        hide_index=True, num_rows="fixed", key=form_key+name+"quantity", width="stretch")
                    segment_inputs.append((row, segment_rows, quantity_rows))
                rows = []
                for year in years:
                    item = {"年度": year}
                    if forecast_mode == "drivers":
                        item["收入增速%"] = 0.0
                    if kind == "PE情景估值":
                        item.update({"归母净利率%": 0.0, "稀释加权股数（亿股）": None})
                    else:
                        item.update({"EBIT利润率%": 0.0, "现金税率%": 25.0, "折旧摊销/收入%": 0.0,
                            "资本开支/收入%": 0.0, "非现金无息营运资本/收入%": 0.0})
                    rows.append(item)
                edited = st.data_editor(rows, disabled=["年度"], hide_index=True, num_rows="fixed",
                    key=form_key+name+"schedule", width="stretch")
                schedules.append((row, edited))
            a, b, c = st.columns(3)
            if kind == "PE情景估值":
                if forecast_mode == "reported_eps":
                    candidates_eps = {float(r["eps"]) for r in reported if r["year"] == target_year and r.get("point_estimate")}
                    candidate_eps = next(iter(candidates_eps)) if name == "base" and len(candidates_eps) == 1 else 0.0
                    row["eps"] = str(a.number_input(label+"目标年EPS（元）", min_value=0.0, value=candidate_eps, key=form_key+name+"eps"))
                row["pe"] = str(b.number_input(label+"合理PE（倍）", min_value=0.0, value=0.0, key=form_key+name+"pe"))
                row["dividend_per_share"] = str(c.number_input(label+"研究期现金分红假设（元/股）", min_value=0.0, value=0.0, key=form_key+name+"dividend"))
            else:
                row["wacc"] = str(_percent(label+"WACC%", 10, low=0, high=99, key=form_key+name+"wacc"))
                row["terminal_growth"] = str(_percent(label+"稳定期增长率%", 2, low=0, high=20, key=form_key+name+"g"))
                row["terminal_roic"] = str(_percent(label+"稳定期投入资本回报率%", 10, low=0, key=form_key+name+"roic"))
            scenarios.append(row)
        consensus = {}
        if consensus_enabled:
            st.write("市场共识参考：与目标年EPS及币种口径一致；一份券商研报不能填作全市场共识。")
            a, b = st.columns(2)
            consensus_eps = a.number_input("共识目标年EPS（元）", min_value=0.0, value=None, key=form_key+"consensuseps")
            consensus_date = b.date_input("共识所属日期", value=None, key=form_key+"consensusdate")
            consensus = {"consensus_eps": str(consensus_eps) if consensus_eps is not None else None,
                "consensus_as_of": str(consensus_date) if consensus_date else None, "consensus_year": target_year,
                "consensus_source": st.text_input("共识来源与覆盖说明", key=form_key+"consensussource"),
                "consensus_basis": st.text_input("共识EPS的归母/稀释/调整口径", key=form_key+"consensusbasis")}
        triggers = []
        if trigger_enabled:
            st.write("证伪观察规则：只有同期间、同单位的观测值才可与阈值比较。留空观测值时只保存待观察规则。")
            metric = st.text_input("证伪观察指标", key=form_key+"triggermetric")
            period = st.text_input("证伪指标适用期间（例如2026全年）", key=form_key+"triggerperiod")
            unit = st.text_input("证伪指标单位", key=form_key+"triggerunit")
            a, b, c = st.columns(3)
            operator = a.selectbox("触发重估的条件", ["低于", "高于"], key=form_key+"triggeroperator")
            threshold = b.number_input("重估阈值", value=None, key=form_key+"triggerthreshold")
            observed = c.number_input("已取得的同口径观测值，可留空", value=None, key=form_key+"triggerobserved")
            triggers = [{"metric": metric, "period": period, "unit": unit, "operator": "below" if operator == "低于" else "above",
                "threshold": str(threshold) if threshold is not None else None,
                "basis": st.text_input("阈值依据", key=form_key+"triggerbasis"),
                "observed_value": str(observed) if observed is not None else None,
                "observed_on": st.date_input("观测值所属公开/取得日，可留空", value=None, key=form_key+"triggerdate"),
                "observation_source": st.text_input("观测值来源，可留空", key=form_key+"triggersource")}]
        catalyst = st.text_area("可观察的价值兑现触发条件（事件/指标/时间）", key=form_key+"catalyst")
        falsifier = st.text_area("推翻判断的条件（具体指标或事件）", key=form_key+"falsifier")
        a, b, c = st.columns(3)
        upside = a.number_input("正面研究倾向所需基准空间%", min_value=0.0, value=15.0, key=form_key+"upside")
        downside = b.number_input("可接受悲观情景下行上限%", min_value=0.1, max_value=100.0, value=25.0, key=form_key+"downside")
        reward_risk = c.number_input("最低收益空间/下行比", min_value=0.0, value=1.0, key=form_key+"rr")
        horizon = st.number_input("PE研究期限（月）", min_value=1, max_value=60, value=12, key=form_key+"horizon")
        acknowledged = st.checkbox("我已逐项确认输入依据；未披露字段没有按零处理，情景数值均为明确假设", key=form_key+"ack")
        submitted = st.form_submit_button("计算预测、估值和条件研究判断", type="primary")
    if submitted:
        st.session_state.pop("investment-last-result", None)
        try:
            if not acknowledged or price_date is None:
                raise ValueError("请确认输入依据，并填写价格实际日期")
            if selected_base is None:
                raise ValueError("请先明确选择全年原格或自行输入全年依据")
            if consensus_enabled and (consensus["consensus_eps"] is None or consensus["consensus_as_of"] is None):
                raise ValueError("市场共识须填写同年EPS、日期、来源和口径")
            for row, table in schedules:
                if forecast_mode == "drivers":
                    row["growth_rates"] = _schedule_values(table, "收入增速%", multiplier=Decimal(".01"))
                if kind == "PE情景估值":
                    row["parent_margins"] = _schedule_values(table, "归母净利率%", multiplier=Decimal(".01"))
                    if all(item.get("稀释加权股数（亿股）") is None for item in table) and shares_yi is not None:
                        row["diluted_shares"] = [str(Decimal(str(shares_yi))*100000000)]*len(years)
                    else:
                        row["diluted_shares"] = _schedule_values(table, "稀释加权股数（亿股）", multiplier=Decimal(100000000))
                else:
                    for field, column in (("ebit_margins", "EBIT利润率%"), ("tax_rates", "现金税率%"),
                            ("da_ratios", "折旧摊销/收入%"), ("capex_ratios", "资本开支/收入%"), ("nwc_ratios", "非现金无息营运资本/收入%")):
                        row[field] = _schedule_values(table, column, multiplier=Decimal(".01"))
            for row, businesses, quantities in segment_inputs:
                segments = []
                for index, segment in enumerate(businesses):
                    base_amount = segment.get("基期收入（亿元）")
                    if base_amount is None:
                        raise ValueError("每项业务分部须有全年基期收入")
                    items = quantities[index*len(years):(index+1)*len(years)]
                    segments.append({"name": segment["业务分部"], "base_revenue": str(Decimal(str(base_amount))*100000000),
                        "basis": segment["量价与抵销口径依据"],
                        "volume_growth_rates": _schedule_values(items, "数量增速%", multiplier=Decimal(".01")),
                        "price_mix_growth_rates": _schedule_values(items, "单价与组合增速%", multiplier=Decimal(".01"))})
                row["segment_drivers"] = segments
            revenue = source_revenue if annual_source else Decimal(str(revenue_yi))*100000000 if revenue_yi is not None else None
            spec = {"company": company, "security_id": security, "source_security_id": expected_security, "as_of": str(as_of),
                "price": str(price), "price_as_of": str(price_date), "price_source": price_source,
                "input_available_on": str(available), "input_basis": input_basis,
                "method": "pe" if kind == "PE情景估值" else "dcf", "forecast_mode": forecast_mode,
                "base_year": base_year, "target_year": target_year, "base_revenue": str(revenue) if revenue is not None else None,
                "base_period_type": "annual", "base_period_start": f"{base_year}-01-01", "base_period_end": f"{base_year}-12-31",
                "base_revenue_source": annual_source or {},
                "forecast_diluted_shares": str(Decimal(str(shares_yi))*100000000) if shares_yi is not None else None,
                "current_diluted_shares": str(Decimal(str(shares_yi))*100000000) if shares_yi is not None else None,
                "share_basis": share_basis, "valuation_basis": valuation_basis, "multiple_independent_of_price": independent,
                "catalyst": catalyst, "falsifier": falsifier, "horizon_months": int(horizon), "scenarios": scenarios,
                "policy": {"min_upside_pct": str(upside), "max_downside_pct": str(downside), "min_reward_risk": str(reward_risk)},
                "source_snapshot_id": selected, "source_snapshot_sha256": digest, "thesis_triggers": triggers, **bridge, **consensus}
            if available < cutoff or as_of < cutoff:
                raise ValueError("已选择的经营来源公开日晚于模型依据/研究日期；请选择当时可用的任务")
            result = evaluate_investment_case(spec)
            identifier = save_investment_case(archive.root, result)
            st.session_state["investment-last-result"] = (selected, digest, result, identifier)
        except (ValueError, OSError, ArithmeticError) as error:
            st.error("本次未生成投资判断："+str(error))
    saved = st.session_state.get("investment-last-result")
    if saved and saved[:2] == (selected, digest):
        st.caption("以下为已提交计算并保存的案例；表单中的新编辑需再次提交后才会更新。可在上方历史入口重新打开。")
        show_case(saved[2])
    st.caption("方法与原理：[CFA股票估值流程](https://www.cfainstitute.org/insights/professional-learning/refresher-readings/2026/equity-valuation-applications-and-processes)")
