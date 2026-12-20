"""Compact, natural-language result view, with an explicit full-workpaper switch."""
from __future__ import annotations

import streamlit as st

from .evidence_display import format_evidence, format_period
from .research_notes import visible_research_notes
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


def _broker_evidence(snapshot, observations, group, documents):
    from .broker_review import subsequent_actuals

    for row in observations:
        st.markdown(f"**{row['institution']} · {row['published_at']} · {format_period(row['period'])}**")
        st.write(row.get("statement") or row["quote"]["text"])
        if row.get("rationale"):
            st.caption("研报提取的理由或假设")
            st.write(row["rationale"])
        st.caption(format_evidence(snapshot, row["quote"]) or f"{row.get('title', '')} · 第 {row['quote']['page']} 页")
        st.text(row["quote"]["text"])
        if (row.get("source_url") or "").startswith(("https://", "http://")):
            st.link_button("打开研报出处", row["source_url"])
    for reason in group.get("comparability_reasons", []):
        st.write(reason)
    for variable in group.get("verification_variables", []):
        st.write(variable)
    actuals = subsequent_actuals(snapshot, observations, documents)
    if actuals:
        st.markdown("**后续财报披露的实际值**")
        for actual in actuals:
            st.write(f"{actual['published_at']} · {actual['title']} · {actual['amount']}亿元")
            st.caption(format_evidence(snapshot, actual["evidence"]))
            for difference in actual["differences"]:
                st.write(difference)
            if (actual.get("url") or "").startswith(("https://", "http://")):
                st.link_button("打开财报出处", actual["url"])
        st.caption("以上为该期间的合并报表实际金额。预测的调整口径、经营理由和产品级兑现可结合原文逐项核对。")
    elif any(row.get("nature") == "forecast" for row in observations):
        st.caption("当前材料缺少可绑定到本项预测的后续实际值。")


def _collect_review_evidence_targets(review) -> list[tuple[str, str]]:
    seen: set[str] = set()
    targets: list[tuple[str, str]] = []
    for layer_name, items in (
        ("披露事实", review.disclosed_facts),
        ("管理层解释", review.management_explanations),
        ("AI 推论", review.ai_inferences),
    ):
        for item in items:
            for idx, target in enumerate(item.evidence_targets or ()):
                if not target or not target.startswith("evidence://") or target in seen:
                    continue
                seen.add(target)
                ev_label = (
                    item.evidence_labels[idx]
                    if idx < len(item.evidence_labels)
                    else item.topic
                )
                targets.append((f"[{layer_name}] {item.topic} · {ev_label}", target))
    return targets


def _collect_lookback_evidence_targets(lookback) -> list[tuple[str, str]]:
    seen: set[str] = set()
    targets: list[tuple[str, str]] = []
    for pair in lookback.verification_pairs:
        claim = pair.left_claim
        if claim.click_target and claim.click_target.startswith("evidence://") and claim.click_target not in seen:
            seen.add(claim.click_target)
            label = claim.evidence_label or f"{claim.institution} · {claim.metric}"
            targets.append((f"[研报原话] {claim.institution} · {claim.metric} · {label}", claim.click_target))
        rd = pair.right_disclosure
        if rd is not None:
            for idx, target in enumerate(rd.evidence_targets or ()):
                if not target or not target.startswith("evidence://") or target in seen:
                    continue
                seen.add(target)
                ev_label = rd.evidence_labels[idx] if idx < len(rd.evidence_labels) else rd.period
                targets.append((f"[披露验证] {rd.period} · {claim.metric} · {ev_label}", target))
    return targets


def _show_evidence_preview_panel(targets, snapshot, documents, key, *, archive=None):
    if not targets:
        return
    from .pdf_evidence_viewer import resolve_evidence_preview

    with st.expander(
        f"核对 PDF 原页高亮证据（{len(targets)} 处可定位）",
        key=f"{key}-ev-preview",
        on_change="rerun",
    ) as section:
        if not section.open:
            return
        selected_idx = st.selectbox(
            "选择要核对的证据位置",
            range(len(targets)),
            format_func=lambda idx: targets[idx][0],
            key=f"{key}-ev-select",
        )
        full_page = st.checkbox(
            "查看整页（默认聚焦表格／段落附近）",
            value=False,
            key=f"{key}-ev-fullpage",
        )
        label, target = targets[selected_idx]
        preview = resolve_evidence_preview(
            target,
            snapshot=snapshot,
            documents=documents,
            archive=archive,
            crop_around_bbox=not full_page,
        )
        sha_short = preview["source_sha256"][:12] if preview.get("source_sha256") else ""
        meta_parts = [
            preview.get("title") or preview.get("document_id") or "",
            f"物理第 {preview['physical_page']} 页",
            f"SHA256 {sha_short}" if sha_short else "",
        ]
        st.caption(" · ".join(part for part in meta_parts if part))
        if preview.get("pdf_available") and preview.get("image_bytes"):
            st.image(
                preview["image_bytes"],
                caption=f"{label}（红框高亮原页坐标）",
                width="stretch",
            )
        else:
            note = "当前未找到本地 PDF 原件，已展示对应页码与核验原文。"
            if preview.get("render_error"):
                note += f"（{preview['render_error']}）"
            st.caption(note)
        if preview.get("exact_text"):
            st.text(preview["exact_text"])


def _show_two_year_financial_review(snapshot, key, cache, *, documents=None, archive=None):
    from .two_year_financial_review import (
        TwoYearFinancialReview,
        TwoYearFinancialReviewGenerator,
        period_snapshots_from_financial_result,
    )

    review = cache.get("two_year_financial_review") if isinstance(cache, dict) else None
    if review is None:
        saved = snapshot.get("two_year_financial_review")
        if isinstance(saved, dict):
            try:
                review = TwoYearFinancialReview.model_validate(saved)
            except Exception:
                review = None
        if review is None:
            periods = period_snapshots_from_financial_result(snapshot)
            if not periods:
                return
            company_info = (snapshot.get("analysis_spec") or {}).get("company") or snapshot.get("company") or {}
            company_name = (
                company_info.get("name") or company_info.get("short_name")
                if isinstance(company_info, dict) else str(company_info or "目标公司")
            ) or "目标公司"
            stock_code = str(company_info.get("code") or "") if isinstance(company_info, dict) else ""
            review = TwoYearFinancialReviewGenerator().generate(
                company_name, periods, stock_code=stock_code, use_ai=False
            )
        if isinstance(cache, dict):
            cache["two_year_financial_review"] = review

    st.subheader("经营复盘与财务变化")
    st.info(review.headline)
    depth_labels = {
        "full_three_layers": "披露事实＋管理层解释＋AI推论",
        "facts_and_management": "披露事实＋管理层解释",
        "facts_and_inference": "披露事实＋财务联动推论（缺管理层原句）",
        "facts_only": "仅披露事实",
    }
    st.caption(
        f"覆盖期间：{' / '.join(review.periods_covered) or '待补充'} · "
        f"证据支撑层级：{depth_labels.get(review.evidence_depth_reached, review.evidence_depth_reached)}"
    )
    st.markdown(f"**靠什么赚钱**：{review.how_it_makes_money.summary}")
    for heading, items in (
        ("披露事实", review.disclosed_facts),
        ("管理层解释", review.management_explanations),
        ("AI 推论", review.ai_inferences),
    ):
        if not items:
            continue
        st.markdown(f"**{heading}**")
        for item in items:
            ev_suffix = f"  `{' · '.join(item.evidence_labels)}`" if item.evidence_labels else ""
            st.write(f"- **{item.topic}**：{item.statement}{ev_suffix}")
    if review.uncertainties:
        with st.expander(f"还有什么不确定（{len(review.uncertainties)}项）", key=key + "-two-year-uncertainties"):
            for note in review.uncertainties:
                st.write(f"- {note}")
    _show_evidence_preview_panel(
        _collect_review_evidence_targets(review),
        snapshot,
        documents or {},
        key + "-two-year",
        archive=archive,
    )


def _screen_brief_snapshot(snapshot):
    """Use the same issuer scope for the summary, comparison widgets and claims."""
    from .broker_thesis_tracker import classify_snapshot_observation, screen_archived_lookback

    projected = dict(snapshot)
    if snapshot.get("broker_thesis_lookback"):
        projected["broker_thesis_lookback"] = screen_archived_lookback(snapshot)
    company = (snapshot.get("analysis_spec") or {}).get("company") or snapshot.get("company")
    synthesis = snapshot.get("research_synthesis")
    if not company or not isinstance(synthesis, dict):
        return projected

    def belongs(row):
        return isinstance(row, dict) and classify_snapshot_observation(snapshot, row)[0] == "target"

    filtered = dict(synthesis)
    if "observations" in synthesis:
        filtered["observations"] = [r for r in synthesis["observations"] or () if belongs(r)]
    # Conclusions refer to the whole group. Dropping only the mismatched
    # observations would leave the old consensus or range in the brief.
    for field in ("consensus", "disagreements", "not_comparable", "unique_views"):
        if field not in synthesis:
            continue
        filtered[field] = []
        for group in synthesis[field] or ():
            if not isinstance(group, dict):
                continue
            members = group.get("observations") or group.get("sources")
            if members and all(belongs(row) for row in members):
                filtered[field].append(group)
    projected["research_synthesis"] = filtered
    return projected


def _show_broker_review(snapshot, key, cache, documents, *, archive=None):
    from .broker_review import build_broker_review
    from .broker_thesis_tracker import BrokerThesisLookbackReport, build_lookback_from_snapshot

    st.subheader("机构当时怎么判断，后来哪部分得到验证")
    lookback = cache.get("brief-scoped-lookback") if isinstance(cache, dict) else None
    if lookback is None:
        saved = snapshot.get("broker_thesis_lookback")
        if isinstance(saved, dict):
            try:
                lookback = BrokerThesisLookbackReport.model_validate(saved)
            except Exception:
                lookback = None
        if lookback is None:
            lookback = build_lookback_from_snapshot(snapshot)
        if isinstance(cache, dict):
            cache["brief-scoped-lookback"] = lookback

    audit = (snapshot.get("broker_thesis_lookback") or {}).get("scope_audit") or {}
    if not audit and lookback is not None:
        audit = lookback.scope_audit
    if audit:
        st.caption(
            f"原始观点 {audit.get('input_count', 0)} 条 · 本公司去重后 {audit.get('kept_count', 0)} 条"
            f" · 已核对 {audit.get('assessed_count', 0)} 条 · 待验证 {audit.get('pending_count', 0)} 条"
        )

    if lookback is not None and (
        lookback.verification_pairs
        or lookback.consensus_estimates
        or lookback.peer_divergences
        or lookback.shared_risk_factors
    ):
        if lookback.generation_mode == "ai_synthesized":
            st.caption("AI 研究判断 · 对照编号可查原文，因果解释需人工复核")
        st.info(lookback.headline)
        notes = visible_research_notes(
            lookback.model_dump(include={"dimension_notes", "divergence_note"}), min(6, len(lookback.verification_pairs))
        )
        if notes:
            st.markdown("**关键判断与待核问题**")
            for note in notes:
                st.text(note)
        if lookback.dimension_summaries:
            badges = "  ·  ".join(
                f"**{d.dimension_label}**：{d.overall_status_label}（{d.total_claims}条）"
                for d in lookback.dimension_summaries
            )
            st.markdown(badges)
        for index, pair in enumerate(lookback.verification_pairs[:6], 1):
            with st.container(border=True):
                left_col, right_col = st.columns(2)
                claim = pair.left_claim
                with left_col:
                    st.markdown(f"**[E{index}] 研报 · {claim.institution} · {claim.published_at or '日期未明'}**")
                    st.caption(f"{pair.dimension_label} · 目标期：{format_period(claim.target_period) if claim.target_period else '待明确'} · {claim.metric}")
                    st.write(claim.statement)
                    if pair.quote_reference:
                        st.caption(f"原文同 {pair.quote_reference}")
                    elif claim.quote_text and claim.quote_text != claim.statement:
                        st.text(claim.quote_text[:220])
                    if claim.evidence_label:
                        st.caption(claim.evidence_label)
                with right_col:
                    st.markdown(f"**后来公开披露验证 · {pair.status_label}**")
                    if pair.right_disclosure is not None:
                        rd = pair.right_disclosure
                        st.caption(f"{format_period(rd.period)}" + (f" · 披露日 {rd.published_at}" if rd.published_at else ""))
                        st.write(rd.actual_summary)
                        if rd.evidence_labels:
                            st.caption("证据：" + " · ".join(rd.evidence_labels))
                    else:
                        st.caption("本项暂无可比的后续披露")
                    st.write(pair.verdict_detail)
                    if pair.needs_revision and pair.revision_reason:
                        st.warning(f"需修正提示：{pair.revision_reason}")
        if len(lookback.verification_pairs) > 6:
            st.caption(f"另有 {len(lookback.verification_pairs) - 6} 条机构判断核验记录保留在完整底稿中。")
        if lookback.revision_alerts:
            with st.expander(f"新公告／新财报触发的旧判断修正提示（{len(lookback.revision_alerts)}条）", key=f"{key}-lookback-alerts"):
                for alert in lookback.revision_alerts:
                    st.write(f"- **{alert.institution} · {alert.metric}（{alert.target_period}）**：{alert.reason}")
        if lookback.consensus_estimates:
            with st.expander(f"多机构一致预期汇总（{len(lookback.consensus_estimates)}项）", key=f"{key}-lookback-consensus"):
                for ce in lookback.consensus_estimates:
                    st.write(f"- **{ce.target_period} · {ce.metric}**：{ce.summary}")
        if lookback.peer_divergences:
            with st.expander(f"多机构预期共识与分歧（{len(lookback.peer_divergences)}组）", key=f"{key}-lookback-peers"):
                st.caption("每家取同口径最新判断。金额以较低正值为基数，极差超过 8% 标为分歧。"
                           "增速与利润率按 2 个百分点区分。阈值只描述所选样本。")
                for div in lookback.peer_divergences:
                    st.write(f"- **{div.metric}（{div.target_period}）**：{div.summary}")
        if lookback.limitations:
            with st.expander("样本限制与待核事项", key=f"{key}-lookback-limits"):
                for note in lookback.limitations:
                    st.text(note)
        if lookback.shared_risk_factors:
            with st.expander(f"机构提示的核心风险清单（{len(lookback.shared_risk_factors)}条）", key=f"{key}-lookback-risks"):
                for risk in lookback.shared_risk_factors:
                    st.write(f"- {risk}")
        _show_evidence_preview_panel(
            _collect_lookback_evidence_targets(lookback),
            snapshot,
            documents,
            key + "-lookback",
            archive=archive,
        )

    if isinstance(cache, dict) and "brief-scoped-review" in cache:
        timeline, peers = cache["brief-scoped-review"]
    else:
        timeline, peers = build_broker_review(snapshot, documents)
        if isinstance(cache, dict):
            cache["brief-scoped-review"] = timeline, peers
    for label, hint, groups in (
        ("同一机构怎么改观点", "选择含同一券商、同一研究指标和目标期间的两份以上研报。", timeline),
        ("同一报告期，多家机构怎么看", "选择至少两家券商、且原文指向同一报告期和议题的研报。", peers),
    ):
        st.markdown(f"**{label}**")
        if not groups:
            st.caption(hint + " 当前结果还没有可对照的原文组。")
            continue
        suffix = "timeline" if groups is timeline else "peers"
        labels = [f"{group['title']} · {format_period(group['period'])}"
                  + (f" · 点评 {format_period(group['filing_event'])}" if group.get("filing_event") else "")
                  for group in groups]
        index = st.selectbox("对照议题", range(len(groups)), format_func=labels.__getitem__,
                             key=f"{key}-broker-{suffix}")
        group = groups[index]
        if suffix == "peers" and not group.get("filing_event"):
            st.caption("研究目标期间已对齐，所点评的财报期尚未确认。")
        st.write(group["conclusion"])
        with st.expander("查看判断、理由和后续证据", key=f"{key}-broker-{suffix}-{index}", on_change="rerun") as section:
            if section.open:
                _broker_evidence(snapshot, group["observations"], group, documents)


def _render_sensitivity_table(matrix):
    import pandas as pd

    rows = []
    for r_idx, r_lbl in enumerate(matrix.row_labels):
        row = {matrix.row_axis_label: r_lbl}
        for c_idx, c_lbl in enumerate(matrix.col_labels):
            val = matrix.values[r_idx][c_idx] if r_idx < len(matrix.values) and c_idx < len(matrix.values[r_idx]) else None
            up = matrix.upside_pct[r_idx][c_idx] if r_idx < len(matrix.upside_pct) and c_idx < len(matrix.upside_pct[r_idx]) else None
            if val is None:
                row[c_lbl] = "不适用"
            elif up is not None:
                sign = "+" if up > 0 else ""
                row[c_lbl] = f"{val} ({sign}{up}%)"
            else:
                row[c_lbl] = str(val)
        rows.append(row)
    st.markdown(f"**{matrix.title}**（单位：{matrix.value_unit}）")
    st.dataframe(pd.DataFrame(rows), hide_index=True, width="stretch")
    if matrix.base_note:
        st.caption(matrix.base_note)


def _valuation_for_view(snapshot, live, cache):
    """Ignore pre-PIT estimates in session state, rerun caches and stored results."""
    from .valuation_context import ValuationContextReport

    spec = snapshot.get("analysis_spec") or {}
    company = spec.get("company") or snapshot.get("company") or {}
    code = company.get("code") if isinstance(company, dict) else None
    cutoff = str(spec.get("cutoff") or snapshot.get("cutoff") or "")
    cached = cache.get("valuation_context") if isinstance(cache, dict) else None
    for raw in (live, cached, snapshot.get("valuation_context")):
        version = raw.get("calculation_version") if isinstance(raw, dict) else getattr(raw, "calculation_version", "")
        if version != "pit-v2":
            continue
        try:
            report = ValuationContextReport.model_validate(raw)
        except (TypeError, ValueError):
            continue
        if code and report.stock_code and report.stock_code != str(code):
            continue
        if cutoff and (
            (report.latest_snapshot and report.latest_snapshot.trade_date > cutoff)
            or any(point.trade_date > cutoff for point in report.history_series)
        ):
            continue
        return report
    return None


def _show_valuation_context(snapshot, key, cache, *, documents=None, archive=None):
    from .valuation_context import build_valuation_context_from_snapshot

    live_key = f"{key}-valuation-live"
    live = st.session_state.get(live_key)
    valuation = _valuation_for_view(snapshot, live, cache)
    if valuation is None:
        if live is not None or snapshot.get("valuation_context") or (cache or {}).get("valuation_context"):
            st.subheader("历史估值与同行对照")
            st.warning("已隐藏口径过期或无法核实的估值。请在下方重新获取行情或导入 CSV，原归档保持不变。")
            _show_valuation_inputs(snapshot, key, documents=documents, archive=archive)
            return
        try:
            valuation = build_valuation_context_from_snapshot(
                snapshot, archive=archive, documents=documents, fetch_online_market=False
            )
        except (TypeError, ValueError, OSError):
            valuation = None
        if valuation is None:
            return
        if isinstance(cache, dict):
            cache["valuation_context"] = valuation

    st.subheader("历史估值与同行对照")
    st.info(valuation.headline)
    latest = valuation.latest_snapshot
    if latest and latest.ttm_basis:
        st.caption(f"{latest.trade_date} · 归母净利润口径 · {latest.ttm_basis}")

    if valuation.multiple_stats:
        cols = st.columns(min(4, len(valuation.multiple_stats)))
        for col, stat in zip(cols, valuation.multiple_stats[:4], strict=True):
            delta = (
                f"样本内 {stat.current_percentile}% 分位 · {stat.band_label}"
                if stat.current_percentile is not None
                else stat.band_label
            )
            col.metric(
                stat.metric_label,
                f"{stat.latest}x" if stat.latest is not None else "暂缺",
                delta=delta,
                delta_color="off",
            )

            period = f"{stat.sample_start} 至 {stat.sample_end} · " if stat.sample_start and stat.sample_end else ""
            col.caption(f"{period}{stat.sample_days} 个有效交易日")

    if valuation.history_series and valuation.multiple_stats:
        import altair as alt
        import pandas as pd

        metric_choices = [s.metric for s in valuation.multiple_stats]
        label_map = {s.metric: s.metric_label for s in valuation.multiple_stats}
        metric_choices.append("close_price")
        label_map["close_price"] = "未复权收盘价（元）"
        selected_metric = st.selectbox(
            "选择历史估值曲线指标",
            metric_choices,
            format_func=lambda m: label_map[m],
            key=f"{key}-val-metric",
        )
        rows = []
        segment = 0
        for pt in valuation.history_series:
            val = getattr(pt, selected_metric, None)
            if val is None:
                segment += 1
                continue
            rows.append({
                "区段": segment,
                "交易日": pt.trade_date,
                "数值": float(val),
                "可见财报期": pt.visible_period or "待补充",
                "口径": pt.ttm_basis if selected_metric == "pe_ttm" else label_map[selected_metric],
                "事件": pt.filing_event_label,
            })
        if rows:
            df = pd.DataFrame(rows)
            line = (
                alt.Chart(df)
                .mark_line(color="#087F79", strokeWidth=2)
                .encode(
                    x=alt.X("交易日:T", title="交易日"),
                    detail=alt.Detail("区段:N"),
                    y=alt.Y("数值:Q", title=label_map[selected_metric], scale=alt.Scale(zero=False)),
                    tooltip=["交易日:T", "数值:Q", "可见财报期:N", "口径:N", "事件:N"],
                )
            )
            layers = [line]
            marker_rows = [
                {"交易日": m.matched_trade_date, "事件": f"{m.label}（{m.published_at}）"}
                for m in valuation.filing_markers
            ]
            if marker_rows:
                mdf = pd.DataFrame(marker_rows)
                rules = (
                    alt.Chart(mdf)
                    .mark_rule(color="#D97706", strokeDash=[4, 4], opacity=0.75)
                    .encode(x="交易日:T", tooltip=["交易日:T", "事件:N"])
                )
                layers.append(rules)
            st.altair_chart(alt.layer(*layers).properties(height=280), width="stretch")
            if valuation.filing_markers:
                st.caption(
                    "虚线标注财报披露日："
                    + " · ".join(f"{m.label}({m.published_at})" for m in valuation.filing_markers[:8])
                )

    if valuation.return_decomposition is not None:
        dec = valuation.return_decomposition
        st.markdown(f"**市值变动拆解 · {dec.start_date} 至 {dec.end_date}**")
        st.write(dec.summary)
        c1, c2, c3, c4 = st.columns(4)
        c1.metric("区间总市值变动", f"{'+' if dec.market_cap_change_pct > 0 else ''}{dec.market_cap_change_pct}%")
        c2.metric(dec.fundamental_label + "变动", f"{'+' if dec.fundamental_change_pct > 0 else ''}{dec.fundamental_change_pct}%")
        c3.metric(dec.metric_label + "倍数变动", f"{'+' if dec.multiple_change_pct > 0 else ''}{dec.multiple_change_pct}%")
        c4.metric("交叉项", f"{'+' if dec.interaction_pct > 0 else ''}{dec.interaction_pct}%")
        if dec.log_fundamental_share_pct is not None and dec.log_multiple_share_pct is not None:
            st.caption(
                f"对数分解仅反映算术关系。{dec.fundamental_label}占 {dec.log_fundamental_share_pct}% · "
                f"{dec.metric_label}倍数占 {dec.log_multiple_share_pct}%。"
            )

    if valuation.peer_comparison is not None:
        import pandas as pd

        pc = valuation.peer_comparison
        st.markdown("**所选同行估值对照**")
        st.write(pc.summary)
        peer_rows = []
        for item in (pc.target, *pc.peers):
            is_target = item is pc.target
            peer_rows.append({
                "公司": f"★ {item.company}" if is_target else item.company,
                "代码": item.stock_code or "-",
                "观察日": item.as_of_date or "待核实",
                "PE(TTM)": f"{item.pe_ttm}x" if item.pe_ttm is not None else "-",
                "PB": f"{item.pb}x" if item.pb is not None else "-",
                "PS(TTM)": f"{item.ps_ttm}x" if item.ps_ttm is not None else "-",
                "营收增速": f"{item.revenue_growth_pct}%" if item.revenue_growth_pct is not None else "-",
                "ROE": f"{item.roe_pct}%" if item.roe_pct is not None else "-",
                "毛利率": f"{item.gross_margin_pct}%" if item.gross_margin_pct is not None else "-",
            })
        peer_rows.append({
            "公司": "同行中位数",
            "代码": "-",
            "观察日": "-",
            "PE(TTM)": f"{pc.peer_median_pe_ttm}x" if pc.peer_median_pe_ttm is not None else "-",
            "PB": f"{pc.peer_median_pb}x" if pc.peer_median_pb is not None else "-",
            "PS(TTM)": f"{pc.peer_median_ps_ttm}x" if pc.peer_median_ps_ttm is not None else "-",
            "营收增速": f"{pc.peer_median_revenue_growth_pct}%" if pc.peer_median_revenue_growth_pct is not None else "-",
            "ROE": f"{pc.peer_median_roe_pct}%" if pc.peer_median_roe_pct is not None else "-",
            "毛利率": f"{pc.peer_median_gross_margin_pct}%" if pc.peer_median_gross_margin_pct is not None else "-",
        })
        st.dataframe(pd.DataFrame(peer_rows), hide_index=True, width="stretch")
        for factor in pc.attribution_factors:
            st.caption("• " + factor)

    if valuation.scenario_cases or valuation.pe_sensitivity or valuation.dcf_sensitivity:
        with st.expander(
            "展开压力测试与敏感性矩阵（仅作假设演算）",
            expanded=False,
            key=f"{key}-val-sensitivity",
        ):
            if valuation.scenario_cases:
                import pandas as pd

                sc_rows = [
                    {
                        "情景": sc.label,
                        "相对基准盈利变动": f"{'+' if sc.earnings_growth_pct > 0 else ''}{sc.earnings_growth_pct}%",
                        "假设 PE": f"{sc.target_pe}x",
                        "隐含股价（元）": str(sc.implied_price) if sc.implied_price is not None else "-",
                        "相对现价变动": (
                            f"{'+' if sc.upside_downside_pct > 0 else ''}{sc.upside_downside_pct}%"
                            if sc.upside_downside_pct is not None
                            else "-"
                        ),
                        "假设依据": sc.assumption_note,
                    }
                    for sc in valuation.scenario_cases
                ]
                st.dataframe(pd.DataFrame(sc_rows), hide_index=True, width="stretch")
            if valuation.pe_sensitivity is not None:
                _render_sensitivity_table(valuation.pe_sensitivity)
            if valuation.dcf_sensitivity is not None:
                _render_sensitivity_table(valuation.dcf_sensitivity)

    if valuation.limitations:
        st.caption("估值口径提示 · " + " / ".join(valuation.limitations[:3]))
    if live is not None and valuation.latest_snapshot and _valuation_for_view({}, live, None) == valuation:
        st.success("本次会话已重算估值。可通过上方一键导出写入报告。")
    _show_valuation_inputs(snapshot, key, documents=documents, archive=archive)


def _show_valuation_inputs(snapshot, key, *, documents=None, archive=None):
    from pathlib import Path

    from .valuation_context import (
        build_valuation_context_from_snapshot,
        fetch_eastmoney_peer_snapshots,
        parse_market_history_csv,
    )

    live_key = f"{key}-valuation-live"
    with st.expander("补充或刷新行情与同行数据（保留历史快照）", expanded=False, key=f"{key}-val-inputs"):
        peer_text = st.text_input(
            "可选：输入可比同行 6 位股票代码（逗号分隔）",
            placeholder="例如：300308,300502,300394",
            key=f"{key}-val-peer-codes",
        )
        csv_file = st.file_uploader(
            "可选：上传本地日行情 CSV（含日期、收盘价、总股本或总市值）",
            type=["csv"],
            key=f"{key}-val-csv",
        )
        val_cache_dir = (
            Path(archive.root) / "online-cache" / "valuation"
            if archive is not None and hasattr(archive, "root")
            else None
        )
        c_fetch, c_csv = st.columns(2)
        if c_fetch.button("联网获取未复权行情并重算", key=f"{key}-val-fetch-online"):
            codes = [c.strip() for c in peer_text.replace("，", ",").split(",") if c.strip()]
            fetched_peers = []
            if codes:
                fetched_peers, _ = fetch_eastmoney_peer_snapshots(codes, cache_dir=val_cache_dir)
            refreshed = build_valuation_context_from_snapshot(
                snapshot,
                peers=fetched_peers,
                archive=archive,
                documents=documents,
                fetch_online_market=True,
                cache_dir=val_cache_dir,
            )
            if refreshed is not None and refreshed.latest_snapshot:
                st.session_state[live_key] = refreshed
                st.rerun()
            else:
                st.warning("未取得可用于估值的行情和财报，请检查日期范围、资料和网络连接。")
        if c_csv.button("按上传 CSV 计算历史估值", disabled=csv_file is None, key=f"{key}-val-apply-csv") and csv_file is not None:
            try:
                pts = parse_market_history_csv(csv_file.getvalue(), source=csv_file.name)
            except (TypeError, ValueError):
                pts = []
            if not pts:
                st.warning("CSV 没有可用行情，请检查日期、收盘价和市值或股本列。")
                return
            codes = [c.strip() for c in peer_text.replace("，", ",").split(",") if c.strip()]
            fetched_peers = []
            if codes:
                fetched_peers, _ = fetch_eastmoney_peer_snapshots(codes, cache_dir=val_cache_dir)
            refreshed = build_valuation_context_from_snapshot(
                snapshot,
                market_points=pts,
                peers=fetched_peers,
                archive=archive,
                documents=documents,
                fetch_online_market=False,
                cache_dir=val_cache_dir,
            )
            if refreshed is not None and refreshed.latest_snapshot:
                st.session_state[live_key] = refreshed
                st.rerun()
            else:
                st.warning("缺少有效行情和财报，请检查 CSV 日期是否在本次分析范围内。")


def _get_skills_execution(snapshot, cache):
    """获取或实时计算 7 大金融技能执行审计与三表/前瞻/催化产物。"""
    if isinstance(cache, dict) and cache.get("financial_skills_execution") is not None:
        return cache["financial_skills_execution"]
    saved = snapshot.get("financial_skills_execution")
    if isinstance(saved, dict) and saved.get("skill_ledger"):
        result = saved
    else:
        from .financial_skills_engine import build_financial_skills_execution_report

        result = build_financial_skills_execution_report(snapshot).model_dump(mode="json")
    if isinstance(cache, dict):
        cache["financial_skills_execution"] = result
    return result


def _show_financial_skills_ledger(skills_exec: dict, key: str) -> None:
    """在工作台结果页顶部直观展示 7 大金融技能的真实执行状态。"""
    ledger = skills_exec.get("skill_ledger") or []
    if not ledger:
        return
    executed = int(skills_exec.get("executed_count") or 0)
    total = int(skills_exec.get("total_skills") or len(ledger))
    status_badge = {"executed": "已执行", "partial": "部分执行", "skipped": "未激活"}
    mode_badge = {
        "deterministic": "确定性代码",
        "ai_synthesized": "AI 深度综合",
        "hybrid": "代码计算 + AI 综合",
        "none": "—",
    }
    label = f"7 大金融投研技能真实执行审计（已完整激活 {executed}/{total} 项）"
    with st.expander(label, expanded=(executed == total), key=key + "-skills-ledger"):
        rows = [
            {
                "金融技能": f"{r.get('skill_name', '')} ({r.get('skill_id', '')})",
                "对应章节": r.get("chapter_ref", ""),
                "状态": status_badge.get(r.get("status", ""), r.get("status", "")),
                "执行模式": mode_badge.get(r.get("mode", ""), r.get("mode", "")),
                "真实产出摘要": r.get("output_summary", ""),
            }
            for r in ledger
            if isinstance(r, dict)
        ]
        st.dataframe(rows, hide_index=True, width="stretch")


def _show_three_statement_audit_ui(skills_exec: dict, key: str) -> None:
    """在经营复盘下方展示 3-statement-model 三表联动勾稽体检。"""
    audit = skills_exec.get("three_statement_audit") or {}
    checks = audit.get("period_checks") or []
    if not checks:
        return
    with st.expander("三表联动勾稽与盈利质量体检（3-statement-model）", expanded=True, key=key + "-3stmt-audit"):
        if audit.get("summary"):
            st.caption(str(audit["summary"]))
        rows = [
            {
                "期间": c.get("period", ""),
                "营收": c.get("revenue_yi", "—"),
                "毛利率(重算)": c.get("recomputed_gm_pct", "—"),
                "勾稽校验": c.get("gm_tie_out", "—"),
                "扣非占比": c.get("core_profit_share_pct", "—"),
                "净现比(OCF/NI)": c.get("ocf_to_ni_ratio", "—"),
                "收现比(OCF/Rev)": c.get("ocf_to_rev_pct", "—"),
                "简化FCF": c.get("simple_fcf_yi", "—"),
                "质量标记": c.get("quality_flag") or "正常",
            }
            for c in checks
            if isinstance(c, dict)
        ]
        st.dataframe(rows, hide_index=True, width="stretch")


def _show_industry_ir_and_outlook_ui(snapshot: dict, skills_exec: dict, key: str) -> None:
    """展示第 4 章（机构调研与行业动态）和第 5 章（下季业绩前瞻与未来 1-2 季催化日历）。"""
    insights = snapshot.get("industry_ir_insights") or {}
    ir_items = insights.get("ir_qa_highlights") or []
    ind_items = insights.get("industry_trends") or []
    if ir_items or ind_items or insights.get("headline"):
        st.subheader("机构调研纪要与行业景气动态")
        if insights.get("headline"):
            st.info(str(insights["headline"]))
        if ir_items:
            st.markdown("**管理层调研核心问答（巨潮官方记录）**")
            for item in ir_items[:6]:
                if not isinstance(item, dict):
                    continue
                topic = item.get("topic") or "经营跟踪"
                q_txt = item.get("question") or ""
                ans = item.get("management_answer") or ""
                src = item.get("source_label") or item.get("published_at") or ""
                st.write(f"- **[{topic}] {q_txt}** — {ans}" + (f"  `{src}`" if src else ""))
        if ind_items:
            st.markdown("**行业价格、供需与政策动态（严格隔离本公司预测）**")
            for item in ind_items[:6]:
                if not isinstance(item, dict):
                    continue
                topic = item.get("topic") or "行业动态"
                txt = item.get("trend_summary") or ""
                imp = item.get("company_implication") or ""
                src = item.get("source_label") or ""
                line = f"- **{topic}**：{txt}"
                if imp:
                    line += f"（传导含义：{imp}）"
                if src:
                    line += f"  `{src}`"
                st.write(line)

    preview = skills_exec.get("earnings_preview") or {}
    catalysts = skills_exec.get("catalyst_calendar") or []
    if preview or catalysts:
        next_p = preview.get("next_period") or "下一季度"
        st.subheader(f"{next_p} 业绩前瞻与未来 1-2 季催化日历")
        if preview:
            if preview.get("baseline_hurdle"):
                st.info(f"基准门槛：{preview['baseline_hurdle']}")
            if preview.get("broker_implied_hurdle"):
                st.write(f"- **券商预测隐含门槛**：{preview['broker_implied_hurdle']}")
            bulls = preview.get("bull_triggers") or []
            bears = preview.get("bear_triggers") or []
            if bulls:
                st.write("- **看多超预期触发条件**：" + "；".join(str(x) for x in bulls))
            if bears:
                st.write("- **看空证伪触发条件**：" + "；".join(str(x) for x in bears))
            metrics = preview.get("focus_metrics") or []
            if metrics:
                st.caption("核心跟踪指标：" + " ｜ ".join(str(m) for m in metrics[:5]))
        if catalysts:
            st.markdown("**未来 1-2 季核心催化事件日历（catalyst-calendar）**")
            rows = [
                {
                    "预计窗口": c.get("time_window", ""),
                    "催化事件": c.get("event_title", ""),
                    "影响方向/关注点": c.get("impact_direction", ""),
                    "核验依据": c.get("verification_basis", ""),
                }
                for c in catalysts
                if isinstance(c, dict)
            ]
            st.dataframe(rows, hide_index=True, width="stretch")


def render_result_brief(snapshot, *, key_prefix="", cache=None, cache_token=None, documents=None, archive=None):
    """Render the default brief; return True only when full review is requested.

    Calling code retains original detailed result/correction widgets. There is
    no second mutable 'current result' and no analysis or source I/O here.
    ``cache`` belongs to one immutable finished checkpoint; the brief built
    from it is reused while the joined source metadata stays the same.
    """
    cached = cache.get("brief-scoped-v1") if cache is not None else None
    if cached is not None and cached[0] == cache_token:
        brief, binding, snapshot, scoped_cache = cached[1:]
    else:
        snapshot = _screen_brief_snapshot(snapshot)
        brief = build_result_editorial(snapshot)
        binding = financial_binding_quality(snapshot)
        scoped_cache = {}
        if cache is not None:
            cache["brief-scoped-v1"] = (cache_token, brief, binding, snapshot, scoped_cache)
    key = key_prefix or str(snapshot.get("id") or "result")
    mode = (snapshot.get("analysis_spec") or {}).get("mode") or snapshot.get("mode")
    st.subheader("本次分析要点")
    if binding["notice"]:
        st.warning(binding["notice"])

    # Unified Deep Research Executive Summary card (combining Operational + Valuation + Broker conclusions)
    skills_exec = _get_skills_execution(snapshot, cache)
    summary_pillars: list[tuple[str, str]] = []
    two_year_raw = snapshot.get("two_year_financial_review")
    if isinstance(two_year_raw, dict) and two_year_raw.get("headline"):
        summary_pillars.append(("经营与财务主线", str(two_year_raw["headline"])))
    live_val = st.session_state.get(f"{key}-valuation-live")
    valuation = _valuation_for_view(snapshot, live_val, cache)
    if valuation is not None and valuation.headline:
        peer_sum = valuation.peer_comparison.summary if valuation.peer_comparison else ""
        v_text = valuation.headline + (f" {peer_sum}" if peer_sum and peer_sum not in valuation.headline else "")
        summary_pillars.append(("历史估值与同行对照", v_text))
    lookback_raw = snapshot.get("broker_thesis_lookback")
    if isinstance(lookback_raw, dict) and lookback_raw.get("headline"):
        summary_pillars.append(("机构观点验证与分歧", str(lookback_raw["headline"])))
    if summary_pillars:
        with st.container(border=True):
            st.markdown("**深度研究总研判 · 执行摘要**")
            for title_lbl, body_txt in summary_pillars:
                st.write(f"- **{title_lbl}**：{body_txt}")
    _show_financial_skills_ledger(skills_exec, key)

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
        financial = mode == "financial"
        for column, label, field in zip(columns,
                ("独立当期核心发现", "当期已核实事实", "派生财务关系" if financial else "研报预测／评级修订", "历史对照"),
                ("core_total", "current_actual", "derived" if financial else "current_forecast", "historical"), strict=True):
            column.metric(label, counts[field])
    records = brief.get("record_counts") or {}
    with st.expander("底稿统计与核验覆盖口径", expanded=False, key=key + "-stats-detail"):
        if not brief.get("research_overview"):
            st.caption("核心发现统计期间：" + format_period(counts["target_period"]) + "。" + counts["scope"])
        st.caption(f"另列：派生关系 {counts['derived']} 项、同事实重复记录 {counts['duplicate_corroborations']} 项、"
                   f"勾稽对照 {counts.get('reconciliation', 0)} 项、研报原文披露 {counts.get('reported_disclosure', 0)} 项、"
                   f"待核 {counts['unresolved']} 项。完整底稿保留所有来源。")
        st.caption(f"资料底稿另含附注记录 {records.get('note_rows', 0)} 条、财务原格取证缺口 {records.get('evidence_gaps', 0)} 条；"
                   "空缺与同文重复不计作独立核心发现或同事实重复记录。")
    _show_review_triage(brief, key)

    # Numbered Deep Research Report Chapters
    if mode in {"financial", "comprehensive"}:
        _show_two_year_financial_review(snapshot, key, cache, documents=documents or {}, archive=archive)
        _show_three_statement_audit_ui(skills_exec, key)
        _show_valuation_context(snapshot, key, cache, documents=documents or {}, archive=archive)
    if mode in {"research", "comprehensive"}:
        _show_broker_review(snapshot, key, scoped_cache, documents or {}, archive=archive)
    _show_industry_ir_and_outlook_ui(snapshot, skills_exec, key)

    core = [item for item in brief["core_findings"]
            if item.get("target_scope") in {"current_actual", "current_forecast"}]
    if core:
        with st.expander(f"查看独立当期核心发现（{len(core)}项）",
                         key=key + "-core-findings", on_change="rerun") as section:
            if section.open:
                for index, item in enumerate(core):
                    _show_item(item, key=f"{key}-core-{index}")
    if brief["highlights"]:
        st.subheader("核心研究结论与原文证据")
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
