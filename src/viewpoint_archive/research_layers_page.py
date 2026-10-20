"""Present required topics and reusable proof components ahead of long workpapers."""
import streamlit as st

from .chart_coverage import build_chart_coverage
from .evidence_display import display_term, format_evidence, format_formula, format_period


def show_research_layers(snapshot, documents=None):
    if snapshot.get("processing_mode") == "deterministic_research_refresh":
        st.info("本次已更新主题必检、事实复用与研究链；正文抽取、配对和视觉读数沿用父记录，没有重新调用模型。")
    chain = snapshot.get("investment_research")
    if chain:
        st.subheader("研究摘要与判断依据")
        st.write(chain["research_focus"])
        st.caption(chain["investment_view"]["label"]+"。这是历史记录中的研究判断，随旧版结果保留。")
        if chain.get("financial_dimensions"):
            with st.expander("补充财务维度与口径边界"):
                for item in chain["financial_dimensions"]:
                    st.write(item["name"]+"："+item["conclusion"])
                    for limitation in item.get("limitations") or []:
                        st.caption(limitation)
    review = snapshot.get("critical_topic_review")
    if review:
        st.subheader("重要主题必检")
        labels = {"compared": "已形成严格对照", "identified_unpaired": "已识别，独立列示", "not_mentioned": "未见明确原文"}
        collection = review.get("review_mode") in {"single", "collection"}
        st.dataframe([{"主题": t["label"], "检查结果": labels.get(t["status"], t["status"]),
            **({"材料原句": len(t["observations"]["new"])} if collection else {
                "旧研报原句": len(t["observations"]["old"]), "新研报原句": len(t["observations"]["new"])}),
            "已对照项目": len(t["comparisons"]), "独立披露结论": len(t.get("disclosures", []))}
            for t in review["topics"]], hide_index=True, width="stretch")
        st.caption(review["scope"])
        disclosures = [(topic, row) for topic in review["topics"] for row in topic.get("disclosures", [])]
        if disclosures:
            st.markdown("**已核研报披露：重要事项与限定条件**")
            st.caption("以下确认的是研报原文确有该项披露；未配成前后变化，不计入已确认经营变化。")
            for topic, row in disclosures:
                st.info(topic["label"] + " · " + row["conclusion"])
                st.caption(format_evidence(snapshot, row.get("quote") or {}) or "原文定位未记录")
                for limitation in row.get("unresolved", []):
                    st.caption(limitation)
        for topic in review["topics"]:
            if not any(topic["observations"].values()):
                continue
            with st.expander(topic["label"]+"：原文、限定词与结论"):
                for comparison in topic["comparisons"]:
                    st.success(comparison["conclusion"])
                    st.caption(comparison["scope"])
                for side, name in (("old", "旧研报"), ("new", "研报原文" if collection else "新研报")):
                    for row in topic["observations"][side]:
                        quote = row["quote"]
                        st.write(name+" · "+quote["text"])
                        st.caption(format_evidence(snapshot, quote) or "原文定位未记录")
                        st.caption(f"指标：{display_term(row.get('metric'))} · 期间：{format_period(row.get('period'))} · "
                                   f"数值：{row.get('value') if row.get('value') is not None else '未结构化'} · "
                                   f"限定：{display_term(row.get('relation'))} · 状态：{display_term(row.get('modality'))}")
    registry = snapshot.get("shared_fact_ledger") or snapshot.get("fact_registry")
    checks = [(f, c) for f in snapshot.get("findings", [])
              for c in f.get("shared_fact_checks", f.get("fact_checks", []))]
    if registry:
        with st.expander("统一事实与分量核验"):
            supported = sum(c.get("status") in {"supported", "level_supported", "numeric_level_supported"} for _, c in checks)
            st.write(f"已注册{len(registry.get('facts', []))}条来源/口径明确的事实或派生记录；"
                     f"{supported}/{len(checks)}项研报数值组件得到支持。事实记录数不等于独立投资结论数。")
            for finding, check in checks:
                topic = (finding.get("new") or finding.get("old") or {}).get("topic") or "本条观点"
                if check.get("status") == "conflict":
                    st.warning(topic+" · "+check["conclusion"])
                else:
                    st.success(topic+" · "+check["conclusion"])
                if check.get("formula"):
                    st.caption("复用公式：" + format_formula(check["formula"]))
                if check.get("citations") or check.get("source_values"):
                    st.caption(format_evidence(snapshot, check))
                for unresolved in check.get("unproven_components", []):
                    st.caption("仍需独立核查："+unresolved)
            for finding in snapshot.get("findings", []):
                for block in finding.get("shared_fact_blocks", []):
                    topic = (finding.get("new") or finding.get("old") or {}).get("topic") or "本条观点"
                    st.caption(topic + " · 数值未复用：" + block["reason"])
    coverage = build_chart_coverage(snapshot.get("chart_review"))
    if coverage["summary"]["catalogued_charts"]:
        s = coverage["summary"]
        st.subheader("图表实际核验覆盖")
        cols = st.columns(4)
        for column, label, key in zip(cols, ["目录图表总数", "已读取图表", "最新端点读点已核", "已核读点"],
                ["catalogued_charts", "charts_read", "charts_latest_endpoint_supported", "certified_read_points"], strict=True):
            column.metric(label, s[key])
        labels = {"exact_label_matched": "原始标注按显示精度吻合", "approximate_consistent": "估读区间吻合",
            "conflict": "原数对照有差异", "unchecked": "尚未核准", "definition_unproved": "指标定义未证明",
            "ambiguous_reading": "视觉读数有歧义", "forecast_unproven": "预测点不能用实际值认证",
            "scope_unproved": "系列对象或币种未证明"}
        st.dataframe([{"图点状态 互斥分类": labels.get(key, key), "数量": count}
            for key, count in coverage["point_status_counts"].items()], hide_index=True, width="stretch")
        st.caption(f"以上合计{s['unique_read_points']}个已读数值点；其中无有效同口径对照{s['uncompared_points']}个，"
                   f"包含完全没有数值对照{s['raw_uncompared_points']}个。"
                   f"未读取目录图{s['unreviewed_charts']}幅，预算外图{s['omitted_charts']}幅。差异为0只描述已比较范围。")
        st.caption(coverage["counting_note"])
        st.caption(coverage.get("scope_note", "局部支撑与最新端点支撑不等于整幅历史图已认证。"))
        with st.expander("逐图覆盖及未读清单"):
            st.dataframe([{"图表": c["title"], "最新期间": c.get("latest_period") or "未明",
                "最新系列已核": c["latest_supported_series_count"], "最新已读系列": c["latest_read_series_count"],
                "已读点": sum(p["read"] for p in c["points"]), "全图已核准": "未认证"}
                for c in coverage["charts"]], hide_index=True, width="stretch")
            for omitted in coverage["inventory"]["omitted"]:
                st.caption(f"物理页{omitted.get('page', '?')}：{'、'.join(omitted.get('titles') or [])}；{omitted.get('reason', '本轮未读')}")
