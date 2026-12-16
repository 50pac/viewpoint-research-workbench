"""Compact, natural-language result view, with an explicit full-workpaper switch."""
from __future__ import annotations

import streamlit as st

from .evidence_display import format_evidence, format_period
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
                use_container_width=True,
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

    st.subheader("这家公司两年里发生了什么变化（两年经营复盘）")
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


def _show_broker_review(snapshot, key, cache, documents, *, archive=None):
    from .broker_review import build_broker_review
    from .broker_thesis_tracker import BrokerThesisLookbackReport, build_lookback_from_snapshot

    st.subheader("机构当时怎么判断，后来哪部分得到验证")
    lookback = cache.get("broker_thesis_lookback") if isinstance(cache, dict) else None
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
            cache["broker_thesis_lookback"] = lookback

    if lookback is not None and (
        lookback.verification_pairs
        or lookback.consensus_estimates
        or lookback.peer_divergences
        or lookback.shared_risk_factors
    ):
        st.info(lookback.headline)
        if lookback.dimension_summaries:
            badges = "  ·  ".join(
                f"**{d.dimension_label}**：{d.overall_status_label}（{d.total_claims}条）"
                for d in lookback.dimension_summaries
            )
            st.markdown(badges)
        for pair in lookback.verification_pairs[:6]:
            with st.container(border=True):
                left_col, right_col = st.columns(2)
                claim = pair.left_claim
                with left_col:
                    st.markdown(f"**当时研报原话 · {claim.institution} · {claim.published_at or '日期未明'}**")
                    st.caption(f"{pair.dimension_label} · 目标期：{format_period(claim.target_period) if claim.target_period else '待明确'} · {claim.metric}")
                    st.write(claim.statement)
                    if claim.quote_text and claim.quote_text != claim.statement:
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
                        st.caption("目标期后续披露尚未齐备")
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
                for div in lookback.peer_divergences:
                    st.write(f"- **{div.metric}（{div.target_period}）**：{div.summary}")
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

    if isinstance(cache, dict) and "broker-review" in cache:
        timeline, peers = cache["broker-review"]
    else:
        timeline, peers = build_broker_review(snapshot, documents)
        if isinstance(cache, dict):
            cache["broker-review"] = timeline, peers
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


def render_result_brief(snapshot, *, key_prefix="", cache=None, cache_token=None, documents=None, archive=None):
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
    mode = (snapshot.get("analysis_spec") or {}).get("mode") or snapshot.get("mode")
    if mode in {"financial", "comprehensive"}:
        _show_two_year_financial_review(snapshot, key, cache, documents=documents or {}, archive=archive)
    if mode in {"research", "comprehensive"}:
        _show_broker_review(snapshot, key, cache, documents or {}, archive=archive)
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
