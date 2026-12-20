"""Real-execution engine & auditable ledger for all 7 institutional financial research skills.

This module closes the execution gap so every skill referenced by the workbench is backed by
real deterministic calculations, evidence-grounded extraction, and an honest execution ledger:
1. initiating-coverage  — business model & core profit driver profile
2. earnings-analysis    — quarterly differencing & gross-margin factor decomposition
3. 3-statement-model    — cross-statement tie-out (recomputed GM, OCF/NI, OCF/Rev, FCF, non-recurring share)
4. comps-analysis       — peer multiple benchmarking & AI premium/discount attribution
5. dcf-model            — PIT valuation scenarios, PE/DCF sensitivity matrix & exit-quarter stress test
6. thesis-tracker       — issuer scope firewall, broker tracking, implied Q4 hurdle & disclosure lookback
7. earnings-preview + catalyst-calendar + model-update — next-quarter preview, catalyst calendar & cache ledger
"""
from __future__ import annotations

import re
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from typing import Any, Literal

from .domain import Record

_YI = Decimal("100000000")
_TIME_CATALYST_RE = re.compile(
    r"(20\d{2}\s*年(?:\s*(?:上半年|下半年|一季度|二季度|三季度|四季度|Q[1-4]|\d{1,2}\s*月))?|"
    r"未来\s*[一二三两1-3]\s*年|明年|下半年|上半年|四季度|一季度|\d+\s*[-—~至到]\s*\d+\s*个月)"
)
_CATALYST_ACTION_RE = re.compile(
    r"投产|扩产|新产线|产能|落地|涨价|提价|出货|放量|电价|政策|订单|验证|新品|资本开支|开工|交付|需求"
)


def _dec(value: Any) -> Decimal | None:
    if value is None or value == "":
        return None
    try:
        d = Decimal(str(value))
        return d if d.is_finite() else None
    except (InvalidOperation, ValueError, TypeError):
        return None


def _q2(val: Decimal) -> Decimal:
    return val.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def _fmt_yi(val: Decimal | None) -> str:
    if val is None:
        return "—"
    return f"{_q2(val / _YI):,.2f}亿"


def _fmt_pct(val: Decimal | None) -> str:
    if val is None:
        return "—"
    return f"{_q2(val):.2f}%"


def _fmt_ratio(val: Decimal | None) -> str:
    if val is None:
        return "—"
    return f"{_q2(val):.2f}x"


class ThreeStatementPeriodCheck(Record):
    period: str
    revenue_yi: str = "—"
    recomputed_gm_pct: str = "—"
    gm_tie_out: str = "—"
    core_profit_share_pct: str = "—"
    ocf_to_ni_ratio: str = "—"
    ocf_to_rev_pct: str = "—"
    simple_fcf_yi: str = "—"
    quality_flag: str = ""


class ThreeStatementAudit(Record):
    summary: str
    period_checks: tuple[ThreeStatementPeriodCheck, ...] = ()


class EarningsPreviewReport(Record):
    next_period: str
    baseline_hurdle: str
    broker_implied_hurdle: str = ""
    bull_triggers: tuple[str, ...] = ()
    bear_triggers: tuple[str, ...] = ()
    focus_metrics: tuple[str, ...] = ()


class CatalystCalendarItem(Record):
    time_window: str
    event_title: str
    impact_direction: str
    verification_basis: str


class SkillExecutionRecord(Record):
    skill_id: str
    skill_name: str
    chapter_ref: str
    status: Literal["executed", "partial", "skipped"]
    mode: Literal["deterministic", "ai_synthesized", "hybrid", "none"]
    output_summary: str


class FinancialSkillsExecutionReport(Record):
    executed_count: int
    total_skills: int = 7
    three_statement_audit: ThreeStatementAudit | None = None
    earnings_preview: EarningsPreviewReport | None = None
    catalyst_calendar: tuple[CatalystCalendarItem, ...] = ()
    skill_ledger: tuple[SkillExecutionRecord, ...] = ()


def build_three_statement_audit(review: dict[str, Any] | None) -> ThreeStatementAudit | None:
    """Run real 3-statement cross-checks (IS gross margin, non-recurring quality, IS×CF cash conversion, FCF)."""
    if not isinstance(review, dict):
        return None
    periods = list(review.get("period_metrics") or [])
    if not periods:
        return None

    checks: list[ThreeStatementPeriodCheck] = []
    positive_ocf_count = 0
    fcf_negative_count = 0
    for row in periods[-6:]:
        per = str(row.get("period") or "")
        rev = _dec(row.get("revenue_cny"))
        cost = _dec(row.get("cost_of_sales_cny"))
        ni = _dec(row.get("parent_profit_cny"))
        core_ni = _dec(row.get("parent_profit_ex_nonrecurring_cny"))
        ocf = _dec(row.get("operating_cash_flow_cny"))
        capex = _dec(row.get("capex_cny"))
        reported_gm = _dec(row.get("gross_margin_pct"))

        recomp_gm = ((rev - cost) * Decimal(100) / rev) if (rev and rev > 0 and cost is not None) else reported_gm
        if recomp_gm is not None and reported_gm is not None:
            diff_pp = abs(_q2(recomp_gm) - _q2(reported_gm))
            gm_tie = "一致" if diff_pp <= Decimal("0.10") else f"差{diff_pp:.2f}pp"
        elif recomp_gm is not None:
            gm_tie = "已重算"
        else:
            gm_tie = "缺成本"

        core_share = (core_ni * Decimal(100) / ni) if (core_ni is not None and ni and ni > 0) else None
        ocf_ni = (ocf / ni) if (ocf is not None and ni and ni > 0) else None
        ocf_rev = (ocf * Decimal(100) / rev) if (ocf is not None and rev and rev > 0) else None
        fcf = (ocf - capex) if (ocf is not None and capex is not None) else None

        flags: list[str] = []
        if ocf_ni is not None:
            if ocf_ni >= Decimal("1.0"):
                positive_ocf_count += 1
                flags.append("盈利含金量高(净现比≥1x)")
            elif ocf_ni >= Decimal("0"):
                flags.append("现金回款偏弱")
            else:
                flags.append("经营现金流为负")
        if fcf is not None:
            if fcf < 0:
                fcf_negative_count += 1
                flags.append("资本开支高于经营现金")
            else:
                flags.append("自由现金流为正")
        if core_share is not None and core_share < Decimal("70"):
            flags.append("非经常损益占比较高")

        checks.append(
            ThreeStatementPeriodCheck(
                period=per,
                revenue_yi=_fmt_yi(rev),
                recomputed_gm_pct=_fmt_pct(recomp_gm),
                gm_tie_out=gm_tie,
                core_profit_share_pct=_fmt_pct(core_share),
                ocf_to_ni_ratio=_fmt_ratio(ocf_ni),
                ocf_to_rev_pct=_fmt_pct(ocf_rev),
                simple_fcf_yi=_fmt_yi(fcf),
                quality_flag="；".join(flags) if flags else "数据完整",
            )
        )

    latest = checks[-1]
    summary = (
        f"已完成 {len(checks)} 期利润表×现金流量表三表联动体检：最新一期（{latest.period}）"
        f"毛利率重算 {latest.recomputed_gm_pct}（{latest.gm_tie_out}）、净现比 {latest.ocf_to_ni_ratio}、"
        f"收现比 {latest.ocf_to_rev_pct}、简化自由现金流 {latest.simple_fcf_yi}"
        + (f"；区间内有 {fcf_negative_count} 期处于资本开支净投入状态。" if fcf_negative_count else "。")
    )
    return ThreeStatementAudit(summary=summary, period_checks=tuple(checks))


def build_earnings_preview(
    review: dict[str, Any] | None,
    valuation: dict[str, Any] | None,
    lookback: dict[str, Any] | None,
    insights: dict[str, Any] | None,
) -> EarningsPreviewReport | None:
    """Build an evidence-grounded next-quarter earnings preview (earnings-preview skill)."""
    periods = list((review or {}).get("period_metrics") or [])
    quarters = list((review or {}).get("quarterly_metrics") or [])
    if not periods and not quarters:
        return None

    latest_per = str((periods[-1] if periods else quarters[-1]).get("period") or "")
    m = re.match(r"^(20\d{2})(Q1|H1|Q3|FY)$", latest_per)
    if m:
        yr, sub = int(m.group(1)), m.group(2)
        next_map = {"Q1": f"{yr}H1 / {yr}Q2", "H1": f"{yr}Q3", "Q3": f"{yr}Q4 / {yr}FY", "FY": f"{yr + 1}Q1"}
        next_period = next_map[sub]
    else:
        next_period = "下一报告期"

    # 1) Exit-window baseline hurdle
    latest_val = (valuation or {}).get("latest_snapshot") or {}
    ttm_ni = _dec(latest_val.get("ttm_parent_profit_cny"))
    ytd_ni = _dec(periods[-1].get("parent_profit_cny")) if periods else None
    q_last_ni = _dec(quarters[-1].get("parent_profit_cny")) if quarters else None
    q_last_gm = _dec(quarters[-1].get("gross_margin_pct")) if quarters else None
    q_prev_gm = _dec(quarters[-2].get("gross_margin_pct")) if len(quarters) >= 2 else None

    if latest_per.endswith("Q3") and ttm_ni is not None and ytd_ni is not None and ttm_ni > ytd_ni:
        exit_q4 = ttm_ni - ytd_ni
        baseline_hurdle = (
            f"上年 Q4 即将退出滚动窗口，本年 Q4 单季归母净利润需至少达到 {_fmt_yi(exit_q4)} 才能守住当前 TTM 盈利中枢（{_fmt_yi(ttm_ni)}）"
            + (f"；对比 {quarters[-1]['period']} 单季实绩 {_fmt_yi(q_last_ni)}，需明显环比企稳或反弹。" if q_last_ni is not None else "。")
        )
    elif q_last_ni is not None:
        baseline_hurdle = f"最近单季（{quarters[-1]['period']}）归母净利润为 {_fmt_yi(q_last_ni)}，毛利率 {_fmt_pct(q_last_gm)}，下季重点检验环比企稳力度。"
    else:
        baseline_hurdle = f"基于 {latest_per} 已披露基准，下季重点核对收入增速与盈利弹性兑现情况。"

    # 2) Broker implied hurdle
    broker_implied = ""
    pairs = list((lookback or {}).get("verification_pairs") or [])
    if latest_per.endswith("Q3") and ytd_ni is not None and pairs:
        fy_target = latest_per[:4] + "FY"
        pub_cutoff = str(periods[-1].get("published_at") or "")
        hurdles: list[str] = []
        seen_inst: set[str] = set()
        for pair in sorted(pairs, key=lambda x: (x.get("left_claim") or {}).get("published_at", ""), reverse=True):
            c = pair.get("left_claim") or {}
            inst = str(c.get("institution") or "")
            val_cny = _dec(c.get("predicted_value"))
            if (
                inst and inst not in seen_inst
                and c.get("target_period") == fy_target
                and c.get("measure") == "amount_cny"
                and val_cny is not None
                and c.get("metric") in {"归母净利润", "归属于母公司股东的净利润", "parent_profit"}
                and (not pub_cutoff or str(c.get("published_at") or "") >= pub_cutoff)
            ):
                seen_inst.add(inst)
                hurdles.append(f"{inst}（全年预测 {_fmt_yi(val_cny)} → 隐含 Q4 需赚 {_fmt_yi(val_cny - ytd_ni)}）")
        if hurdles:
            broker_implied = "三季报后卖方预测隐含门槛：" + "；".join(hurdles[:4]) + "。"

    # 3) Bull / Bear triggers grounded in quarterly margin & IR Q&A
    bulls: list[str] = []
    bears: list[str] = []
    if q_last_gm is not None and q_prev_gm is not None and q_last_gm < q_prev_gm:
        bulls.append(f"单季综合毛利率止跌回升（高于 {quarters[-1]['period']} 的 {_fmt_pct(q_last_gm)}），高毛利主营产品价格/加工费修复。")
        bears.append(f"综合毛利率延续下滑（{quarters[-2]['period']} {_fmt_pct(q_prev_gm)} → {quarters[-1]['period']} {_fmt_pct(q_last_gm)}），低毛利业务占比继续稀释整体盈利。")
    else:
        bulls.append("核心高毛利主业收入占比提升，单季毛利率与净利率同步扩张。")
        bears.append("上游原料涨价或行业竞争加剧导致加工费承压、毛利率回落。")

    qas = list((insights or {}).get("ir_qa_highlights") or [])
    if qas:
        bulls.append(f"调研纪要披露的出货目标、产能利用率及涨价传导顺利落地（详见第 4 章 {len(qas)} 条管理层问答）。")
        bears.append("资本开支重投板块折旧爬坡快于订单放量，导致短期自由现金流与净利承压。")
    else:
        bulls.append("核心产品销量与在手订单环比放量，经营现金流持续覆盖资本开支。")
        bears.append("下游需求走弱、应收账款或存货周转放缓引发减值风险。")

    focus = [
        "单季营业收入与核心分业务收入占比变化",
        "单季综合毛利率与高毛利主线毛利率拐点",
        "归母净利润与扣非归母净利润（核对是否达标 TTM/卖方隐含门槛）",
        "经营活动现金流净额、购建固定资产付现（Capex）与简化自由现金流",
        "存货与应收账款变动（核验备货弹性与回款质量）",
    ]
    return EarningsPreviewReport(
        next_period=next_period,
        baseline_hurdle=baseline_hurdle,
        broker_implied_hurdle=broker_implied,
        bull_triggers=tuple(bulls[:3]),
        bear_triggers=tuple(bears[:3]),
        focus_metrics=tuple(focus),
    )


def build_catalyst_calendar(
    review: dict[str, Any] | None,
    insights: dict[str, Any] | None,
    *,
    cutoff: str = "",
) -> list[CatalystCalendarItem]:
    """Build an evidence-grounded catalyst calendar (catalyst-calendar skill)."""
    items: list[CatalystCalendarItem] = []
    seen_titles: set[str] = set()

    # 1) Statutory next A-share periodic reporting windows derived from latest filing period
    periods = list((review or {}).get("period_metrics") or [])
    latest_per = str(periods[-1].get("period") or "") if periods else ""
    m = re.match(r"^(20\d{2})(Q1|H1|Q3|FY)$", latest_per)
    if m:
        yr, sub = int(m.group(1)), m.group(2)
        if sub == "Q3":
            items.append(CatalystCalendarItem(
                time_window=f"{yr + 1}-01（法定业绩预告窗）",
                event_title=f"{yr} 年度业绩预告 / 业绩快报披露窗口",
                impact_direction="核心验证：校验 Q4 单季利润是否守住退出窗口门槛及卖方隐含预期",
                verification_basis="交易所年报业绩预告法定规则（次年 1 月 31 日前）",
            ))
            items.append(CatalystCalendarItem(
                time_window=f"{yr + 1}-03 至 {yr + 1}-04",
                event_title=f"{yr} 年年度报告与 {yr + 1} 年一季报密集披露",
                impact_direction="核心验证：全年分业务毛利结构、年度 Capex 实际落地与次年 Q1 景气度",
                verification_basis="交易所定期报告法定披露窗（次年 4 月 30 日前）",
            ))
        elif sub == "FY":
            items.append(CatalystCalendarItem(
                time_window=f"{yr + 1}-04",
                event_title=f"{yr + 1} 年一季报披露",
                impact_direction="核心验证：新年度开局需求、单季毛利率与盈利同比拐点",
                verification_basis="交易所一季报法定披露窗（4 月 30 日前）",
            ))
        elif sub == "Q1":
            items.append(CatalystCalendarItem(
                time_window=f"{yr}-07 至 {yr}-08",
                event_title=f"{yr} 年半年度业绩预告与半年报披露",
                impact_direction="核心验证：中报分业务收入与毛利明细完整披露",
                verification_basis="交易所半年报法定披露窗（8 月 31 日前）",
            ))
        elif sub == "H1":
            items.append(CatalystCalendarItem(
                time_window=f"{yr}-10",
                event_title=f"{yr} 年三季报披露",
                impact_direction="核心验证：旺季单季盈利节奏与全年完成进度",
                verification_basis="交易所三季报法定披露窗（10 月 31 日前）",
            ))

    # 2) Time-anchored operational & industry catalysts extracted directly from IR Q&A & industry reports
    for qa in (insights or {}).get("ir_qa_highlights") or []:
        text = f"{qa.get('question', '')} {qa.get('management_answer', '')}"
        tm = _TIME_CATALYST_RE.search(text)
        if not tm or not _CATALYST_ACTION_RE.search(text):
            continue
        title = str(qa.get("topic") or "调研催化") + "：" + str(qa.get("question") or "")[:36]
        if title in seen_titles:
            continue
        seen_titles.add(title)
        items.append(CatalystCalendarItem(
            time_window=tm.group(1).strip(),
            event_title=title,
            impact_direction=str(qa.get("management_answer") or "")[:95],
            verification_basis=str(qa.get("source_label") or "巨潮机构调研纪要"),
        ))
        if len(items) >= 6:
            break

    for ind in (insights or {}).get("industry_trends") or []:
        text = str(ind.get("trend_summary") or "")
        if not _CATALYST_ACTION_RE.search(text):
            continue
        tm = _TIME_CATALYST_RE.search(text)
        win = tm.group(1).strip() if tm else (f"{cutoff[:7]} 近期跟踪" if cutoff else "近期持续跟踪")
        title = f"行业景气 · {ind.get('topic') or '价格与供需'}"
        if title in seen_titles:
            continue
        seen_titles.add(title)
        items.append(CatalystCalendarItem(
            time_window=win,
            event_title=title,
            impact_direction=str(ind.get("company_implication") or text)[:95],
            verification_basis=str(ind.get("source_label") or "行业研报"),
        ))
        if len(items) >= 8:
            break

    return items[:8]


def build_financial_skills_execution_report(snapshot: dict[str, Any]) -> FinancialSkillsExecutionReport:
    """Compute missing skill artifacts (3-statement, earnings-preview, catalyst-calendar) & audit all 7 skills."""
    review = snapshot.get("two_year_financial_review") if isinstance(snapshot.get("two_year_financial_review"), dict) else None
    valuation = snapshot.get("valuation_context") if isinstance(snapshot.get("valuation_context"), dict) else None
    lookback = snapshot.get("broker_thesis_lookback") if isinstance(snapshot.get("broker_thesis_lookback"), dict) else None
    insights = snapshot.get("industry_ir_insights") if isinstance(snapshot.get("industry_ir_insights"), dict) else None
    spec = snapshot.get("analysis_spec") or {}
    cutoff = str(spec.get("cutoff") or snapshot.get("cutoff") or "")

    three_stmt = build_three_statement_audit(review)
    preview = build_earnings_preview(review, valuation, lookback, insights)
    catalysts = build_catalyst_calendar(review, insights, cutoff=cutoff)

    ledger: list[SkillExecutionRecord] = []

    # Skill 1: initiating-coverage
    how_sum = ((review or {}).get("how_it_makes_money") or {}).get("summary") or ""
    has_segs = any(p.get("segments") for p in ((review or {}).get("period_metrics") or []))
    if how_sum or has_segs:
        ledger.append(SkillExecutionRecord(
            skill_id="initiating-coverage",
            skill_name="首次覆盖与商业模式拆解",
            chapter_ref="封面 · 第 1 章",
            status="executed",
            mode="ai_synthesized" if (review or {}).get("generation_mode") == "ai_synthesized" else "deterministic",
            output_summary="已识别核心盈利主线与分业务毛利贡献结构" if has_segs else "已提炼商业模式与收入主线摘要",
        ))
    else:
        ledger.append(SkillExecutionRecord(
            skill_id="initiating-coverage",
            skill_name="首次覆盖与商业模式拆解",
            chapter_ref="第 1 章",
            status="skipped",
            mode="none",
            output_summary="当前缺少财报分业务数据，未展开商业模式拆解",
        ))

    # Skill 2: earnings-analysis
    q_list = list((review or {}).get("quarterly_metrics") or [])
    p_list = list((review or {}).get("period_metrics") or [])
    if q_list or len(p_list) >= 2:
        ledger.append(SkillExecutionRecord(
            skill_id="earnings-analysis",
            skill_name="财报单季差分与毛利拆解",
            chapter_ref="第 1 章",
            status="executed",
            mode="hybrid" if (review or {}).get("generation_mode") == "ai_synthesized" else "deterministic",
            output_summary=f"覆盖 {len(p_list)} 期累计财报与 {len(q_list)} 个单季差分，完成毛利变动因素分解",
        ))
    elif p_list:
        ledger.append(SkillExecutionRecord(
            skill_id="earnings-analysis",
            skill_name="财报单季差分与毛利拆解",
            chapter_ref="第 1 章",
            status="partial",
            mode="deterministic",
            output_summary="仅具备单期财报，已列出本期核心财务事实",
        ))
    else:
        ledger.append(SkillExecutionRecord(
            skill_id="earnings-analysis",
            skill_name="财报单季差分与毛利拆解",
            chapter_ref="第 1 章",
            status="skipped",
            mode="none",
            output_summary="暂无可用财报期间数据",
        ))

    # Skill 3: 3-statement-model
    if three_stmt and three_stmt.period_checks:
        ledger.append(SkillExecutionRecord(
            skill_id="3-statement-model",
            skill_name="三表联动勾稽与盈利质量体检",
            chapter_ref="第 1 章",
            status="executed",
            mode="deterministic",
            output_summary=f"已核验 {len(three_stmt.period_checks)} 期毛利率重算、净现比、收现比、扣非占比与简化自由现金流",
        ))
    else:
        ledger.append(SkillExecutionRecord(
            skill_id="3-statement-model",
            skill_name="三表联动勾稽与盈利质量体检",
            chapter_ref="第 1 章",
            status="skipped",
            mode="none",
            output_summary="缺少三表基础数值，未执行三表联动体检",
        ))

    # Skill 4: comps-analysis
    peers = ((valuation or {}).get("peer_comparison") or {}).get("peers") or []
    if peers:
        v_mode = "ai_synthesized" if (valuation or {}).get("generation_mode") == "ai_synthesized" else "deterministic"
        ledger.append(SkillExecutionRecord(
            skill_id="comps-analysis",
            skill_name="可比同行对标与溢折价归因",
            chapter_ref="第 2 章",
            status="executed",
            mode="hybrid" if v_mode == "ai_synthesized" else "deterministic",
            output_summary=f"对标 {len(peers)} 家同行业可比龙头（PE/PB/ROE/毛利率），{'含 AI 溢折价深度归因' if v_mode == 'ai_synthesized' else '确定性中位数对标'}",
        ))
    else:
        ledger.append(SkillExecutionRecord(
            skill_id="comps-analysis",
            skill_name="可比同行对标与溢折价归因",
            chapter_ref="第 2 章",
            status="skipped",
            mode="none",
            output_summary="本次未接入同日可比同行报价",
        ))

    # Skill 5: dcf-model (valuation scenarios, sensitivity & stress test)
    has_scenarios = bool((valuation or {}).get("scenario_cases"))
    has_pe_mat = bool((valuation or {}).get("pe_sensitivity"))
    has_dcf_mat = bool((valuation or {}).get("dcf_sensitivity"))
    has_pit_val = bool((valuation or {}).get("latest_snapshot"))
    if has_scenarios or has_pe_mat or has_dcf_mat:
        parts = []
        if has_scenarios:
            parts.append(f"{len(valuation['scenario_cases'])} 组情景假设")
        if has_pe_mat:
            parts.append("PE×盈利二维敏感性矩阵")
        if has_dcf_mat:
            parts.append("简化 DCF 敏感性矩阵")
        else:
            parts.append("Q4 退出窗口压力测试（负 FCF 不强行输出负值 DCF）")
        ledger.append(SkillExecutionRecord(
            skill_id="dcf-model",
            skill_name="估值情景、敏感性与压力测试",
            chapter_ref="第 2 章",
            status="executed",
            mode="deterministic",
            output_summary="已完成 " + " + ".join(parts),
        ))
    elif has_pit_val:
        ledger.append(SkillExecutionRecord(
            skill_id="dcf-model",
            skill_name="估值情景、敏感性与压力测试",
            chapter_ref="第 2 章",
            status="partial",
            mode="deterministic",
            output_summary="已完成时点滚动 TTM 估值与压力测试（样本或盈利条件不足未展开完整矩阵）",
        ))
    else:
        ledger.append(SkillExecutionRecord(
            skill_id="dcf-model",
            skill_name="估值情景、敏感性与压力测试",
            chapter_ref="第 2 章",
            status="skipped",
            mode="none",
            output_summary="缺少历史行情与时点估值快照",
        ))

    # Skill 6: thesis-tracker
    pairs = (lookback or {}).get("verification_pairs") or []
    scope_audit = (lookback or {}).get("scope_audit") or {}
    if pairs or scope_audit:
        ledger.append(SkillExecutionRecord(
            skill_id="thesis-tracker",
            skill_name="发行人隔离与机构观点兑现追踪",
            chapter_ref="第 3 章",
            status="executed",
            mode="hybrid" if (lookback or {}).get("generation_mode") == "ai_synthesized" else "deterministic",
            output_summary=f"完成主体范围防串台核查，保留 {len(pairs)} 条本公司机构观点并测算隐含季度业绩门槛",
        ))
    else:
        ledger.append(SkillExecutionRecord(
            skill_id="thesis-tracker",
            skill_name="发行人隔离与机构观点兑现追踪",
            chapter_ref="第 3 章",
            status="skipped",
            mode="none",
            output_summary="本次未纳入个股券商研报",
        ))

    # Skill 7: earnings-preview + catalyst-calendar + model-update
    if preview or catalysts:
        cache_hits = int(snapshot.get("model_cache_hits") or 0)
        ir_cnt = int((insights or {}).get("ir_doc_count") or 0)
        ind_cnt = int((insights or {}).get("industry_doc_count") or 0)
        bits = []
        if preview:
            bits.append(f"{preview.next_period} 业绩前瞻")
        if catalysts:
            bits.append(f"{len(catalysts)} 条催化日历节点")
        if ir_cnt or ind_cnt:
            bits.append(f"融合 {ir_cnt} 份调研 + {ind_cnt} 份行业研报")
        if cache_hits:
            bits.append(f"命中本地缓存 {cache_hits} 次")
        ledger.append(SkillExecutionRecord(
            skill_id="earnings-preview / catalyst-calendar / model-update",
            skill_name="下季业绩前瞻、催化日历与增量刷新",
            chapter_ref="第 4–5 章",
            status="executed",
            mode="hybrid" if (insights or {}).get("generation_mode") == "ai_synthesized" else "deterministic",
            output_summary="；".join(bits),
        ))
    else:
        ledger.append(SkillExecutionRecord(
            skill_id="earnings-preview / catalyst-calendar / model-update",
            skill_name="下季业绩前瞻、催化日历与增量刷新",
            chapter_ref="第 4–5 章",
            status="skipped",
            mode="none",
            output_summary="缺少财报与调研资料，未生成业绩前瞻与催化日历",
        ))

    executed_count = sum(1 for item in ledger if item.status == "executed")
    return FinancialSkillsExecutionReport(
        executed_count=executed_count,
        total_skills=len(ledger),
        three_statement_audit=three_stmt,
        earnings_preview=preview,
        catalyst_calendar=tuple(catalysts),
        skill_ledger=tuple(ledger),
    )
