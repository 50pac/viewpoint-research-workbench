"""Chinese controls for the session-owned, original-source financial workspace."""

from __future__ import annotations

import hashlib
from datetime import date, timedelta
from pathlib import Path

import streamlit as st

from viewpoint_archive._financial_exports import (
    adjustment_label,
    decision_label,
    metric_label,
    outcome_summary,
    scope_label,
    value_label,
)
from viewpoint_archive._financial_values import Arithmetic, BoundValue, Incomplete
from viewpoint_archive.financial_workspace import FinancialWorkspace, Pick, Selection

_OWNER = "financial_owner"
_TOKEN = "financial_token"
_PREPARED = "financial_prepared"
_PREP_KEY = "financial_prepare_key"
_PENDING = "financial_pending"
_ERROR = "financial_error"


def clear_financial_selection() -> None:
    owner = st.session_state.get(_OWNER)
    if owner is not None:
        owner.clear()
    st.session_state.pop(_TOKEN, None)
    st.session_state.pop(_ERROR, None)


def leave_financial_page() -> None:
    clear_financial_selection()
    st.session_state.pop(_PENDING, None)


def _workspace(config: Path) -> FinancialWorkspace:
    try:
        identity = (str(config.resolve()), hashlib.sha256(config.read_bytes()).hexdigest())
    except Exception:
        clear_financial_selection()
        for key in (_OWNER, _PREPARED, _PREP_KEY, _PENDING, "financial_config_identity"):
            st.session_state.pop(key, None)
        raise
    if st.session_state.get("financial_config_identity") != identity:
        clear_financial_selection()
        for key in (_OWNER, _PREPARED, _PREP_KEY, _PENDING):
            st.session_state.pop(key, None)
        st.session_state[_OWNER] = FinancialWorkspace.open(config)
        st.session_state["financial_config_identity"] = identity
    return st.session_state[_OWNER]


def _filing_label(material) -> str:
    labels = {"FY": "年度报告", "H1": "半年度报告", "Q1": "第一季度报告", "Q3": "第三季度报告"}
    return f"{material.period[:4]}年{labels.get(material.period[4:], material.period[4:])}"


def _show_value(value, side: str) -> None:
    st.markdown(f"**{side} · {metric_label(value.metric)}**")
    st.text(f"原文金额：{value.raw_value or '空白'}")
    if value.amount_cny is not None:
        st.text(f"人民币金额：{value.amount_cny:,} 元")
    else:
        st.warning("币种或尺度尚未完整确认，未给出人民币换算金额。")
    interval = value.interval
    st.caption(f"{scope_label(value.scope)} · " +
               (f"{interval.start} 至 {interval.end}" if interval else "期间待核") +
               f" · {adjustment_label(value.adjustment)}")
    if not isinstance(value, BoundValue):
        st.warning("这条金额仍有未决依据，不能参与完整列示金额计算。")
    with st.expander(f"查看{side}的原格、表头和口径依据"):
        roles = {"value": "原金额", "label": "指标原文", "header": "列头", "unit": "单位依据",
                 "period": "期间依据", "scope": "主体依据", "adjustment": "调整标记",
                 "continuation": "续页依据"}
        for piece in value.evidence:
            st.caption(f"{roles.get(piece.role, '原文依据')} · PDF物理第{piece.physical_page}页")
            st.text(piece.exact_text)


@st.fragment(run_every="2s")
def _live_result(workspace: FinancialWorkspace, token: str | None) -> None:
    st.subheader("本次核对结果")
    if token is None:
        st.info("先核验财报原件，再选择两列金额并点击核对。改变选择会撤下上次结果。")
        return
    try:
        view = workspace.current(token)
        if view is None:
            st.info("选择已改变，上一结果和下载已撤下。请重新核对。")
            return
        receipt = view.receipt
        if isinstance(receipt.outcome, Incomplete):
            st.info("财报原件与表格证据已读取，请在左侧选择两列金额。")
            return
        if isinstance(receipt.outcome, Arithmetic):
            st.success("已完成本披露列示金额的算术核对，金融含义与经济可比性仍待复核。")
            st.metric("列示金额差额（人民币元）", f"{receipt.outcome.difference_cny:,}")
        else:
            st.warning("本次不能计算完整比较结果。")
        st.write(outcome_summary(receipt.outcome))
        from viewpoint_archive.financial_analysis import comparison_conclusion

        conclusion = comparison_conclusion(receipt.values, receipt.outcome)
        st.markdown("**本组数据结论**")
        st.write(conclusion.conclusion)
        st.caption("下一步：" + "；".join(conclusion.next_checks))
        st.caption("人工复核尚未完成。原件核验、机械口径与算术通过，不代表金融结论已经确认。")
        for value, side in zip(receipt.values, ("基准列", "对照列")):
            _show_value(value, side)
        with st.expander("查看原表页面"):
            if not view.previews:
                st.caption("本次没有可展示的合格原表页。")
            for preview in view.previews:
                st.image(preview.png, caption=f"{preview.filing_id} · PDF物理第{preview.physical_page}页",
                         width="stretch")
        with st.expander("查看核验步骤与来源记录"):
            for step in receipt.steps:
                st.text(f"{step.name}：{step.detail}")
            st.caption(f"核对记录：{receipt.id}")
            st.caption(f"财务证明包：{receipt.facts_ref.sha256}")
            st.caption(f"历史台账：{receipt.ledger_sha256}")
        st.caption("下载时会再次核对当前来源；发现变化后，本次结果与下载会撤下。")
        for column, extension in zip(st.columns(3), ("pdf", "csv", "json")):
            column.download_button(
                f"下载核对 {extension.upper()}",
                data=lambda extension=extension: workspace.download(token, extension).content,
                file_name=f"财务核对-{receipt.id[:12]}.{extension}",
                mime={"pdf": "application/pdf", "csv": "text/csv", "json": "application/json"}[extension],
                key=f"financial-download-{token}-{extension}", on_click="ignore",
            )
        for side, label in (("prior", "基准列原财报"), ("current", "对照列原财报")):
            pick = getattr(receipt.selection, side)
            if pick and any(value.filing_id == pick.filing_id for value in receipt.values):
                st.download_button(label,
                    data=lambda side=side: workspace.download(token, f"{side}_pdf").content,
                    file_name=f"原财报-{pick.filing_id}.pdf", mime="application/pdf",
                    key=f"financial-original-{token}-{side}", on_click="ignore")
        if st.button("从原件重新回放本次核对", key=f"financial-replay-{token}"):
            with st.spinner("正在重新解析本次财报的完整有界证据页…"):
                replayed = workspace.replay(receipt.id)
            if replayed.status == "matches":
                st.success(replayed.detail)
            else:
                if st.session_state.get(_TOKEN) == token:
                    st.session_state.pop(_TOKEN, None)
                    st.session_state[_ERROR] = replayed.detail
                st.rerun()
    except Exception as exc:
        st.error(f"当前核对结果已撤下：{exc}")


def _default_index(values, *, current: bool) -> int:
    usable = [(i, v) for i, v in enumerate(values)
              if isinstance(v, BoundValue) and v.scope == "consolidated"]
    if not usable:
        return 0
    choose = max if current else min
    return choose(usable, key=lambda pair: pair[1].interval.end)[0]


def financial_page(config: Path) -> None:
    st.subheader("财务核对")
    st.caption("选择财报原列，核对历史资格、原件与金额。此工作区在本机读取材料，不调用项目模型。")
    try:
        workspace = _workspace(config)
    except Exception as exc:
        st.error(f"财报核对材料暂时无法打开：{exc}")
        return
    controls, results = st.columns([0.42, 0.58], gap="large")
    with results:
        _live_result(workspace, st.session_state.get(_TOKEN))
    with controls:
        companies = list(dict.fromkeys(m.company for m in workspace.ledger.bundle.materials))
        company = st.selectbox("公司", companies, key="financial_company", on_change=clear_financial_selection)
        days = [min(c.end, c.observed_day - timedelta(days=1)) for c in workspace.ledger.bundle.official.coverage
                if c.kind == "all" and c.observed_day is not None and c.state == "closed_bounded"]
        cutoff = st.date_input("历史截止日（仅使用此前已披露材料）", value=min(days) if days else date.today(),
                               key="financial_cutoff", on_change=clear_financial_selection)
        try:
            history = workspace.catalog(company=company, cutoff=cutoff)
        except Exception as exc:
            st.error(f"来源核验失败，不能读取金额：{exc}")
            return
        materials = {m.source.filing_id: m for m in history.materials if m.company == company}
        with st.expander("查看财报是否可用于这个历史日期"):
            for decision in history.decisions:
                if decision.filing_id in materials:
                    st.write(f"{_filing_label(materials[decision.filing_id])} · {decision_label(decision.code)}")
                    st.caption(decision.detail)
        filings = list(materials)
        default = next((i for i, f in enumerate(filings) if f.endswith("2025FY")), 0)
        for key in ("financial_prior_file", "financial_current_file"):
            if st.session_state.get(key) not in filings:
                st.session_state.pop(key, None)
        prior = st.selectbox("基准列所在财报", filings, index=default,
                             format_func=lambda f: _filing_label(materials[f]),
                             key="financial_prior_file", on_change=clear_financial_selection)
        current = st.selectbox("对照列所在财报", filings, index=default,
                               format_func=lambda f: _filing_label(materials[f]),
                               key="financial_current_file", on_change=clear_financial_selection)
        prepare_key = (company, cutoff.isoformat(), prior, current)
        if st.session_state.get(_PREP_KEY) != prepare_key:
            st.session_state.pop(_PREPARED, None)
        if st.button("核验原件并读取观测", type="primary", key="financial_prepare"):
            clear_financial_selection()
            st.session_state[_PENDING] = ("prepare", prepare_key,
                Selection(company=company, cutoff=cutoff, prior=Pick(filing_id=prior),
                          current=Pick(filing_id=current)))
            st.rerun()
        prepared = st.session_state.get(_PREPARED)
        if prepared is not None:
            indexed = {choice.filing_id: choice.values for choice in prepared}
            available = (*indexed.get(prior, ()), *indexed.get(current, ()))
            metrics = list(dict.fromkeys(value.metric for value in available))
            if metrics:
                metric = st.selectbox("财务指标", metrics, format_func=metric_label,
                                      key="financial_metric", on_change=clear_financial_selection)
                prior_values = [v for v in indexed.get(prior, ()) if v.metric == metric]
                current_values = [v for v in indexed.get(current, ()) if v.metric == metric]
                if prior_values and current_values:
                    before = st.selectbox("基准列", prior_values,
                        index=_default_index(prior_values, current=False), format_func=value_label,
                        key=f"financial_prior_obs-{prior}-{metric}", on_change=clear_financial_selection)
                    after = st.selectbox("对照列", current_values,
                        index=_default_index(current_values, current=True), format_func=value_label,
                        key=f"financial_current_obs-{current}-{metric}", on_change=clear_financial_selection)
                    if st.button("核对并试算", type="primary", key="financial_compare"):
                        clear_financial_selection()
                        st.session_state[_PENDING] = ("compare", prepare_key,
                            Selection(company=company, cutoff=cutoff,
                                      prior=Pick(filing_id=prior, observation_id=before.observation_id),
                                      current=Pick(filing_id=current, observation_id=after.observation_id)))
                        st.rerun()
                else:
                    st.info("本次有界提取尚无两侧对应指标，不代表原财报未披露。")
        pending = st.session_state.pop(_PENDING, None)
        if pending is not None:
            action, expected_key, selection = pending
            if expected_key == prepare_key:
                try:
                    with st.spinner("正在核对原件及完整有界表格证据，请稍候…"):
                        view = workspace.review(selection)
                    st.session_state[_TOKEN] = view.token
                    if action == "prepare":
                        st.session_state[_PREPARED] = view.choices
                        st.session_state[_PREP_KEY] = prepare_key
                except Exception as exc:
                    st.session_state[_ERROR] = str(exc)
                st.rerun()
        if st.session_state.get(_ERROR):
            st.error(f"本次核对未完成：{st.session_state[_ERROR]}")
