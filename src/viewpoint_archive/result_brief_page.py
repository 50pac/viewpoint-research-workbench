"""Compact, natural-language result view, with an explicit full-workpaper switch."""
from __future__ import annotations

import streamlit as st

from .evidence_display import format_period
from .result_editorial import build_result_editorial, financial_binding_quality, natural_text


def _show_item(item, *, key):
    st.markdown("**" + item["title"] + "**")
    st.write(item["text"])
    labels = [item.get("category"), item.get("period")]
    st.caption(" · ".join(value for value in labels if value))
    if item.get("scope"):
        if len(item["scope"]) <= 180:
            st.caption("适用范围：" + item["scope"])
        else:
            with st.expander("适用口径与计算方式", key=key + "-scope", on_change="rerun") as section:
                if section.open:
                    st.write(item["scope"])
    evidence = item.get("evidence") or []
    if evidence:
        with st.expander("查看这条结论的证据出处", key=key + "-evidence", on_change="rerun") as section:
            if section.open:
                for value in evidence:
                    st.write(natural_text(value))
    if item.get("perspectives"):
        with st.expander("各机构的原文观点与依据", key=key + "-perspectives", on_change="rerun") as section:
            if section.open:
                for perspective in item["perspectives"]:
                    st.markdown("**" + perspective["institution"] + "**")
                    if perspective.get("published_at"):
                        st.caption(perspective["published_at"])
                    st.write(perspective["statement"])
                    if perspective["quote"] and perspective["quote"] != perspective["statement"]:
                        st.text(perspective["quote"])
                    if perspective["location"]:
                        st.caption("出处：" + perspective["location"])
    for value in item.get("follow_up", []):
        st.caption("区分这些观点需要跟踪：" + value)
    if item.get("unverified_explanations"):
        with st.expander("可能造成分歧的原因（尚待验证）", key=key + "-explanations", on_change="rerun") as section:
            if section.open:
                for value in item["unverified_explanations"]:
                    st.write(value)


def _show_review_triage(brief, key):
    from .review_triage import build_review_triage
    triage = build_review_triage(brief)
    st.markdown(f"**复核安排**：已核实、无需逐条复核 **{triage['settled']}** 条 · "
                f"需要你复核 **{triage['review']}** 条 · 无法靠复核解决 **{triage['no_action']}** 条")
    if triage["items"]:
        with st.container(border=True):
            st.caption("按优先级列出需要你看的结论（冲突最先，其次是补材料即可核验的，最后是候选判断）：")
            for index, item in enumerate(triage["items"]):
                st.markdown(f"**{index + 1}. {item.get('title') or '分析结论'}** · {item['category']}")
                st.write(item.get("text") or "")
                st.caption("建议：" + item["action"] + (" · " + item["period"] if item.get("period") else ""))
                if item.get("evidence"):
                    with st.expander("证据出处", key=f"{key}-triage-{index}", on_change="rerun") as section:
                        if section.open:
                            for value in item["evidence"]:
                                st.write(natural_text(value))
            if triage["omitted"]:
                st.caption(f"另有 {triage['omitted']} 条同类结论待复核，见下方分析条目底稿。")
    else:
        st.success("本次没有需要人工复核的结论。")
    st.caption(triage["scope"])


def render_result_brief(snapshot, *, key_prefix="", cache=None, cache_token=None):
    """Render the default brief; return True only when full review is requested.

    Calling code retains original detailed result/correction widgets. There is
    no second mutable 'current result' and no analysis or source I/O here.
    ``cache`` belongs to one immutable finished checkpoint; the brief built
    from it is reused while the joined source metadata stays the same.
    """
    cached = cache.get("brief") if cache is not None else None
    if cached is not None and cached[0] == cache_token:
        brief, binding = cached[1], cached[2]
    else:
        brief = build_result_editorial(snapshot)
        binding = financial_binding_quality(snapshot)
        if cache is not None:
            cache["brief"] = (cache_token, brief, binding)
    key = key_prefix or str(snapshot.get("id") or "result")
    st.subheader("本次分析要点")
    if binding["notice"]:
        st.warning(binding["notice"])
    counts = brief["finding_counts"]
    overview = brief.get("status_overview")
    if overview:
        for column, item in zip(st.columns(len(overview)), overview, strict=True):
            column.metric(item["label"], item["count"])
        st.caption("历史记录按原状态展示；观察与计算维度可能重叠，未据此新增已确认经营变化。")
    elif brief.get("research_overview"):
        for column, item in zip(st.columns(4), brief["research_overview"], strict=True):
            column.metric(item["label"], item["count"])
        st.caption(brief["research_scope"])
    else:
        columns = st.columns(4)
        financial = ((snapshot.get("analysis_spec") or {}).get("mode") or snapshot.get("mode")) == "financial"
        for column, label, field in zip(columns,
                ("独立当期核心发现", "当期已核实事实", "派生财务关系" if financial else "研报预测／评级修订", "历史对照"),
                ("core_total", "current_actual", "derived" if financial else "current_forecast", "historical"), strict=True):
            column.metric(label, counts[field])
    if not brief.get("research_overview"):
        st.caption("核心发现统计期间：" + format_period(counts["target_period"]) + "。" + counts["scope"])
    st.caption(f"另列：派生关系 {counts['derived']} 项、同事实重复记录 {counts['duplicate_corroborations']} 项、"
               f"勾稽对照 {counts.get('reconciliation', 0)} 项、研报原文披露 {counts.get('reported_disclosure', 0)} 项、"
               f"待核 {counts['unresolved']} 项。完整底稿保留所有来源。")
    _show_review_triage(brief, key)
    records = brief.get("record_counts") or {}
    st.caption(f"资料底稿另含附注记录 {records.get('note_rows', 0)} 条、财务原格取证缺口 {records.get('evidence_gaps', 0)} 条；"
               "空缺与同文重复不计作独立核心发现或同事实重复记录。")
    core = [item for item in brief["core_findings"]
            if item.get("target_scope") in {"current_actual", "current_forecast"}]
    if core:
        with st.expander(f"查看独立当期核心发现（{len(core)}项）",
                         key=key + "-core-findings", on_change="rerun") as section:
            if section.open:
                for index, item in enumerate(core):
                    _show_item(item, key=f"{key}-core-{index}")
    if brief["highlights"]:
        for index, item in enumerate(brief["highlights"]):
            _show_item(item, key=f"{key}-highlight-{index}")
    else:
        st.info("本次尚未形成可提炼的完整结论。已识别的资料和待核范围保留在下方，补充依据后可重新分析。")
    disclosures = brief.get("financial_disclosures") or {}
    if disclosures.get("items"):
        st.subheader("经营解释与股东回报（原文披露）")
        st.caption(disclosures["scope"])
        for index, item in enumerate(disclosures["items"]):
            _show_item(item, key=f"{key}-financial-disclosure-{index}")
        if disclosures.get("omitted"):
            st.caption(f"另有 {disclosures['omitted']} 条相关原文陈述保留在完整附录中。")
    for group_index, group in enumerate(brief["research_groups"]):
        st.subheader(group["title"])
        for index, item in enumerate(group["items"][:4]):
            _show_item(item, key=f"{key}-research-{group_index}-{index}")
        if len(group["items"]) > 4:
            with st.expander("展开本类其余结论", key=f"{key}-research-extra-{group_index}",
                             on_change="rerun") as section:
                if section.open:
                    for index, item in enumerate(group["items"][4:], start=4):
                        _show_item(item, key=f"{key}-research-{group_index}-{index}")
    if brief["financial_meaning"]:
        st.subheader("财务关系与经营含义")
        for index, item in enumerate(brief["financial_meaning"][:4]):
            _show_item(item, key=f"{key}-financial-{index}")
        if len(brief["financial_meaning"]) > 4:
            with st.expander("展开其余财务关系", key=key + "-financial-extra", on_change="rerun") as section:
                if section.open:
                    for index, item in enumerate(brief["financial_meaning"][4:], start=4):
                        _show_item(item, key=f"{key}-financial-{index}")
    if brief["questions"]:
        with st.expander(f"待补依据与复核重点（{brief['working_note_count']}项记录）",
                         key=key + "-questions", on_change="rerun") as section:
            if section.open:
                for question in brief["questions"]:
                    st.markdown("**" + question["title"] + "**")
                    st.write(question["text"])
                    if question["count"] > 1:
                        st.caption(f"同主题共有 {question['count']} 项底稿记录，完整条目见下方。")
    with st.expander(f"分析条目底稿（{brief['conclusion_count']}条，含历史与派生关系、原文陈述）",
                     key=key + "-all-conclusions", on_change="rerun") as section:
        if section.open:
            for index, item in enumerate(brief["conclusions"]):
                _show_item(item, key=f"{key}-conclusion-{index}")
    st.caption(brief["scope"])
    st.caption("需要纠正某条观点或重新核对时，可展开下方全部底稿；每次修订都会保留原结果。")
    return st.checkbox("展开全部分析底稿与逐项复核", key=key + "-full-workpaper")
