"""Streamlit views for the evidence-gap fill step and the per-claim reason tags.

Rendering never changes the selection.  Only the explicit confirmation
callbacks write the draft, and they go through ``apply_confirmation``.
"""
from __future__ import annotations

from datetime import datetime

import altair as alt
import pandas as pd
import streamlit as st

from .evidence_gap import REASONS, AtomicClaim, apply_confirmation, decompose_claims
from .temporal_material_plan import _mentioned_periods

_REASON_COLORS = {"缺材料（可补）": "#f4c078", "材料本身无此数据": "#9d9da4", "研报表述过模糊": "#a9dcff"}


def _percent(value):
    return f"{value * 100:.0f}%"


def reason_chart(counts):
    """Horizontal bar of the three insufficient-evidence reasons."""
    frame = pd.DataFrame([{"原因": REASONS[key], "条数": counts["reasons"].get(key, 0)} for key in REASONS])
    return alt.Chart(frame).mark_bar(cornerRadiusEnd=4).encode(
        x=alt.X("条数:Q", axis=alt.Axis(tickMinStep=1, title=None)),
        y=alt.Y("原因:N", sort=list(_REASON_COLORS), title=None),
        color=alt.Color("原因:N", scale=alt.Scale(domain=list(_REASON_COLORS), range=list(_REASON_COLORS.values())),
                        legend=None),
        tooltip=["原因", "条数"]).properties(height=120)


def show_before_after(summary):
    before, after = summary["before"], summary["after_projection"]
    total = before["total"]
    left, middle, right = st.columns(3)
    if summary.get("precheck"):
        need = before["reasons"]["missing_filing"]
        left.metric("研报引用的财报期间", total, border=True)
        middle.metric("本次选材未覆盖", need, f"补齐后剩 {after['reasons']['missing_filing']}",
                      delta_color="inverse", delta_arrow="off", border=True)
        right.metric("补齐后可核验", after["pending"], "开始分析后核验", delta_color="off", delta_arrow="off", border=True)
    else:
        verdict = summary["verdict_insufficient"]
        left.metric("依据不足（上次结果）", f"{verdict}/{total}", "占 " + _percent(verdict / total if total else 0),
                    delta_color="off", delta_arrow="off", border=True)
        middle.metric("依据不足（当前选材＋全部补齐，预计）", f"{after['insufficient']}/{total}", "占 " + _percent(after["insufficient_ratio"]),
                      delta_color="off", delta_arrow="off", border=True)
        right.metric("待重新核验", after["pending"], "补入的财报在新任务中核验", delta_color="off", delta_arrow="off",
                     border=True)
    st.markdown("**依据不足原因分布（按当前选材）**" if not summary.get("precheck") else "**未覆盖原因分布（按当前选材）**")
    st.altair_chart(reason_chart(before), width="stretch")
    st.caption(summary["scope"])


def _accept(key, widget, gaps, accepted, maximum, store):
    current = list(st.session_state.get(widget, []))
    try:
        selected, decisions = apply_confirmation(current, gaps, accepted, maximum=maximum,
                                                 decided_at=datetime.now().isoformat(timespec="seconds"))
    except ValueError as error:
        st.session_state[key + "-gap-error"] = str(error)
        return
    st.session_state[widget] = selected
    history = [*store.read(key).get("evidence_gap_decisions", []), *decisions]
    store.save(key, financial_ids=selected, evidence_gap_decisions=history)
    st.session_state[key + "-gap-done"] = len(decisions)


def _undo(key, widget, filing_ids, store):
    """Remove confirmed additions again; the decision history keeps an undo entry."""
    selected = [identifier for identifier in st.session_state.get(widget, []) if identifier not in filing_ids]
    st.session_state[widget] = selected
    stamp = datetime.now().isoformat(timespec="seconds")
    history = [*store.read(key).get("evidence_gap_decisions", []),
               *({"filing_id": identifier, "action": "undo", "decided_at": stamp} for identifier in filing_ids)]
    store.save(key, financial_ids=selected, evidence_gap_decisions=history)
    st.session_state[key + "-gap-undone"] = len(filing_ids)


def _confirmed_now(store, key, widget):
    """Additions confirmed through this step that are still in the selection (latest decision wins)."""
    latest = {}
    for decision in store.read(key).get("evidence_gap_decisions", []):
        latest[decision.get("filing_id")] = decision
    selected = set(st.session_state.get(widget, []))
    return [row for identifier, row in latest.items() if row.get("action") == "add" and identifier in selected]


def show_gap_fill(summary, *, key, widget, maximum, origin, store):
    """The 补齐建议 step shown between material selection and the start button."""
    gaps = summary["gaps"]
    confirmed = _confirmed_now(store, key, widget)
    with st.container(border=True):
        st.markdown("#### 补齐建议 · 依据不足从哪里来")
        st.caption(origin + "　系统只提示，不会自动加入任何材料；只有你点击确认，财报才会计入本次选材。")
        show_before_after(summary)
        if error := st.session_state.pop(key + "-gap-error", None):
            st.error(error)
        if done := st.session_state.pop(key + "-gap-done", None):
            st.toast(f"已补入 {done} 份财报")
        if undone := st.session_state.pop(key + "-gap-undone", None):
            st.toast(f"已撤销 {undone} 份补入")
        if confirmed:
            with st.container(border=True):
                st.markdown(f"**✓ 已按你的确认补入 {len(confirmed)} 份财报**")
                for row in confirmed:
                    st.caption(f"{row.get('title', '')} · 报告期 {row.get('period', '')} · "
                               f"本版本公开 {row.get('available_at') or row.get('first_announced_at', '')} · "
                               f"预计多验证 {row.get('unlock_count', 0)} 条 · 确认于 {row.get('decided_at', '')}")
                st.caption("开始分析后，这些财报会重新核验，确认记录会写入报告。也可以在上方财报清单中逐份取消。")
                st.button("撤销这些补入", key=key + "-gap-undo", on_click=_undo,
                          args=(key, widget, [row["filing_id"] for row in confirmed], store))
        if not gaps:
            remaining = summary["after_projection"]["insufficient"]
            if confirmed:
                st.success("可补的财报已全部补入。" + (f"剩余 {remaining} 条依据不足属于“材料本身无此数据”或“研报表述过模糊”，补材料也解决不了。"
                                                 if remaining else ""))
            elif summary["before"]["reasons"]["missing_filing"]:
                st.info("缺的财报不在当前候选或日期范围内：可放宽“材料发布日期”或先联网搜索，再回到这里补齐。")
            else:
                st.info("没有需要补的财报：剩余依据不足属于“材料本身无此数据”或“研报表述过模糊”。")
            return
        st.markdown(f"**可补 {len(gaps)} 份财报，预计共多验证 {sum(item['unlock_count'] for item in gaps)} 条**")
        chosen = []
        for item in gaps:
            with st.container(border=True):
                head, tail = st.columns([5, 2])
                checked = head.checkbox(f"**{item['label']}** · {item['title']}", key=f"{key}-gap-{item['gap_id']}")
                tail.markdown(f"<div style='text-align:right;font-size:1.05rem;color:var(--wb-amber, #f4c078)'>"
                              f"预计多验证 <b>{item['unlock_count']}</b> 条</div>", unsafe_allow_html=True)
                version = (f" · 本版本公开 {item['available_at']}"
                           if item.get("available_at") and item["available_at"] != item["first_announced_at"] else "")
                st.caption(f"报告期 {item['period']} · 首次公告 {item['first_announced_at']}{version}"
                           f" ＜ 研报发布 {item['earliest_report_published_at']} ✓ 时点合规（只用研报发布前已公开的文本）")
                if item.get("note"):
                    st.caption("版本说明：" + item["note"])
                if checked:
                    chosen.append(item["gap_id"])
        everything = [item["gap_id"] for item in gaps]
        first, second, third = st.columns([2, 2, 3])
        first.button(f"全部补齐（{len(gaps)} 份）", type="primary", key=key + "-gap-all",
                     on_click=_accept, args=(key, widget, gaps, everything, maximum, store))
        second.button(f"只补勾选的 {len(chosen)} 份", key=key + "-gap-some", disabled=not chosen,
                      on_click=_accept, args=(key, widget, gaps, chosen, maximum, store))
        third.caption("也可以不补，直接点下方「开始」：剩余条目仍标为依据不足，并注明原因。")


def show_claim_reasons(summary):
    """Result page: per-claim reflection tags and the three-way breakdown."""
    tags = [tag for tag in summary["tags"] if tag["insufficient_reason"]]
    if not tags:
        return
    with st.expander(f"依据不足原因分类（{len(tags)} 条）", expanded=False):
        st.altair_chart(reason_chart(summary["before"]), width="stretch")
        for tag in tags:
            missing = "、".join(tag["missing_periods"])
            st.caption(f"〔{REASONS[tag['insufficient_reason']]}〕{tag['label']} · "
                       + (f"缺 {missing} · " if missing else "") + tag["detail"])
        if summary["gaps"]:
            st.info("有 " + str(len(summary["gaps"])) + " 份财报可补，预计多验证 "
                    + str(sum(item["unlock_count"] for item in summary["gaps"]))
                    + " 条。回到“新建分析”的选材页，在「补齐建议」中确认后重新分析；原结果保留不变。")


def first_pass_claims(archive, company, report_ids, documents):
    """Claims from the latest completed comprehensive run over these reports.

    Without such a run, fall back to a pre-check: the periods each report names
    in its title and first pages, marked unverified, so the user sees which
    filings the reports rely on before the first model pass.
    """
    local = [identifier for identifier in report_ids if not str(identifier).startswith("online:")]
    cache = st.session_state.setdefault("evidence-gap-first-pass", {})
    for row in archive.analysis_runs(company=company, mode="comprehensive")[:5]:
        if row.get("status") not in {"completed", "complete", "partial"}:
            continue
        if row["id"] not in cache:
            try:
                snapshot = archive.read(row["id"])
            except Exception:
                continue
            cache[row["id"]] = {"reports": list((snapshot.get("analysis_spec") or {}).get("report_document_ids") or []),
                                "cross": snapshot.get("cross_validation") or {},
                                "filings": _verdict_filings(snapshot)}
        entry = cache[row["id"]]
        if entry["cross"].get("rows") and entry["reports"] and set(entry["reports"]) <= set(local):
            return decompose_claims(entry["cross"], company=company.get("name", "")), (
                f"依据：上次综合分析（{row['id'][:10]}）的 {len(entry['cross']['rows'])} 条交叉验证。"), entry["filings"]
    claims = []
    for identifier in report_ids:
        row = documents.get(identifier) or {}
        published = str(row.get("published_at") or "")
        try:
            periods = _mentioned_periods(row.get("text", "") or row.get("title", ""), datetime.fromisoformat(published).date())
        except ValueError:
            continue
        for year, kind in periods:
            claims.append(AtomicClaim(claim_id=f"{identifier}:{year}{kind}", report_document_id=str(identifier),
                report_published_at=published, company=company.get("name", ""), metric="研报引用的财务数据",
                period=f"{year}{kind}", caliber="待核", kind="fact", text=row.get("title", ""),
                status="unverified", required=((year, kind),)))
    return claims, "预检：尚无本组研报的综合分析结果，按研报标题与前两页提及的期间估算。", []


def _verdict_filings(snapshot):
    """Filings the earlier verdict saw, including dated historical references in supporting ids."""
    spec = snapshot.get("analysis_spec") or {}
    return list(dict.fromkeys([*spec.get("financial_document_ids", []), *spec.get("supporting_document_ids", []),
                               *snapshot.get("source_ids", [])]))
