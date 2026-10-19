"""Source-validated financial analysis that remains available without model inference."""
from __future__ import annotations

import hashlib
import json
from datetime import date, timedelta
from pathlib import Path

import streamlit as st

from viewpoint_archive._financial_exports import metric_label
from viewpoint_archive.financial_analysis import METHOD_SOURCES, rules_digest
from viewpoint_archive.financial_workspace import FinancialWorkspace, Pick, Selection
from viewpoint_archive.research_coverage import search_native_tables


def _dimension_panel(report) -> None:
    if report is None:
        return
    st.subheader("偿债、营运、资本回报与盈利质量")
    calculated = sum(d.status == "calculated" for d in report.dimensions)
    st.caption(f"{calculated}/{len(report.dimensions)}个分析维度具备本期计算依据；"
               f"{len(report.values)}个原格观测保留来源，含上期及母公司原格，未把观测数当成结论数。")
    for dimension in report.dimensions:
        if dimension.status != "calculated":
            continue
        st.markdown(f"**{dimension.name}**")
        st.success(dimension.conclusion)
        for limitation in dimension.limitations:
            st.caption(limitation)
        with st.expander(dimension.name + " · 公式与原格"):
            st.write(dimension.formula)
            for value in dimension.inputs:
                pages = sorted({p.physical_page for p in value.evidence if p.role == "value"})
                st.caption(f"{value.metric} · {value.start}至{value.end}：{value.raw_value}{value.scale}；"
                           f"{'合并' if value.scope == 'consolidated' else '母公司'}；物理页{pages}")
    with st.expander("财务维度覆盖矩阵与缺口"):
        st.dataframe([{"分析维度":d.name,"状态":"已计算" if d.status=="calculated" else "缺少依据" if d.status=="needs_evidence" else "口径冲突",
                       "缺口":"；".join(d.gaps),"结论":d.conclusion} for d in report.dimensions],hide_index=True,width="stretch")
        st.caption("周转天数使用期初期末平均余额与本期对应收入/成本；中期不自动年化。成本替代采购额的应付与现金循环只能作为参考。")
        if report.omitted_candidate_pages:
            st.warning(f"原格捕获窗口未纳入候选物理页：{list(report.omitted_candidate_pages)}")
        for refusal in report.refusals:
            st.caption(refusal)
    with st.expander("附注必查线索"):
        for note in report.notes:
            st.markdown(f"**{note.topic}**")
            st.caption(f"已定位物理页：{list(note.physical_pages)}" if note.physical_pages else "尚未定位可靠线索，不能视为无风险。")
            st.write(note.conclusion)
            for sample in note.samples:
                st.text(sample)


def _notes_panel(analysis, *, key, document=None):
    if not analysis:
        return
    from .financial_notes import rules_digest as note_rules
    if analysis.get("rules_sha256") != note_rules():
        st.warning("附注分析规则已更新，旧版附注判断不再展示；请重新准备材料。已绑定原格仍单独核验。")
        return
    st.subheader("附注事实、风险披露与财务影响")
    st.caption(analysis["scope"])
    labels = {"reported_fact": "原文事项陈述", "reported_adverse": "原文不利披露", "reported_absence": "原文未发生/不适用", "needs_context": "主题线索，未确认"}
    st.dataframe([{"附注主题": r["label"], "定位片段": r["observed_segments"], "实质陈述": r["substantive_statements"]} for r in analysis["topics"].values()], hide_index=True, width="stretch")
    findings = analysis["findings"]
    if findings:
        by = {r["id"]: r for r in findings}
        def location(row):
            if document is not None:
                from .materials import source_location_label
                return source_location_label(document, row["quote"]["page"])
            return f"物理页{row['quote']['page']}"
        selected = st.selectbox("查看附注原文与影响条件", list(by), key=key+"-note",
            format_func=lambda k: f"{by[k]['topic_label']} · {labels[by[k]['status']]} · {location(by[k])}")
        row = by[selected]
        st.write(row["conclusion"])
        st.text(row["reported_statement"])
        st.caption("条件影响："+row["conditional_impact"])
        for condition in row["verification_conditions"]:
            st.caption("验证条件："+condition)
        if row["reported_amounts"]:
            st.caption("原句数值只作线索，未自动升级为可计算事实："+"；".join(v["raw"] for v in row["reported_amounts"]))
    if analysis["omitted_segments"] or analysis["unread_pages"]:
        st.warning(f"受边界限制的片段{analysis['omitted_segments']}；无文字层未读页{analysis['unread_pages']}。未定位不等于没有风险。")


def _prepared_ledger_panel(config):
    from .prepared_ledger import compare_prepared_filings, list_prepared_filings
    rows = list_prepared_filings(config)
    if not rows:
        return
    with st.expander("新财报事实台账与跨期比较", expanded=True):
        st.caption("准备记录自动进入此台账，重新打开页面可继续使用。原始历史台账保留；下表声明公开日尚未独立认证，不用于宣称历史回测可用。")
        st.dataframe([{"公司":r["company"], "财报编号":r["filing_id"], "声明公开日":r["published_at"],
            "原格观测":len(r["values"]), "状态":"可选原格对比" if r["status"]=="available" else "门槛待补齐", "缺口":"；".join(r["issues"])} for r in rows], hide_index=True, width="stretch")
        available = [r for r in rows if r["status"] == "available"]
        companies = sorted({r["company"] for r in available})
        if not companies:
            st.info("需使原件身份页的公司及证券代码匹配、补齐公开日期依据且无冲突，并取得同期间原格；可以继续查看独立准备结果。")
            return
        company = st.selectbox("新台账比较公司", companies, key="prepared-ledger-company")
        cutoff = st.date_input("声明日期比较截止日", value=date.today(), key="prepared-ledger-cutoff")
        choices = {r["intake_id"]:r for r in available if r["company"]==company and r["published_at"] <= str(cutoff)}
        if len(choices) < 2:
            st.info("当前截止日需有两份同公司已准备财报，才能进行跨报告比较。")
            return
        ordered = sorted(choices, key=lambda k:(choices[k]["filing_id"], choices[k]["published_at"], k))
        def label(k):
            return str(choices[k]["filing_id"])+" · "+choices[k]["published_at"]+" · "+k[-6:]
        old_id = st.selectbox("旧财报原格", ordered, format_func=label, key="prepared-ledger-old")
        new_id = st.selectbox("新财报原格", ordered, index=len(ordered)-1, format_func=label, key="prepared-ledger-new")
        if st.button("对比新台账的两份财报", key="prepared-ledger-compare"):
            try:
                result = compare_prepared_filings(config, old_id, new_id, cutoff=cutoff)
                st.info(f"已计算{result['calculated']}项同口径列示金额比较；其他项目分别显示缺口。")
                st.caption(result["scope"])
                st.dataframe([{"指标":r["metric"], "状态":"已计算" if r["status"]=="calculated" else "暂不比较", "结论":r["conclusion"]} for r in result["comparisons"]], hide_index=True, width="stretch")
                st.download_button("下载新台账比较与双侧原格依据", json.dumps(result, ensure_ascii=False, indent=2).encode("utf-8"), file_name="新财报跨期比较.json", mime="application/json", key="prepared-ledger-download")
            except ValueError as error:
                st.error(str(error))


def _intake_panel(config: Path) -> None:
    from .filing_intake import list_intakes, load_intake, prepare_intake, register_filing
    from .financial_dimensions import FinancialDimensions
    try:
        records = list_intakes(config)
        if not records:
            st.caption("新公司财报可从‘导入资料’上传，随后会出现在此处的新材料准备入口和财报阅读选择中。")
            return
        with st.expander("新上传财报：准备与独立分析",expanded=True):
            by_id = {r.id:r for r in records}
            selected = st.selectbox("新上传材料",list(by_id),key="intake-analysis-selected",
                format_func=lambda k:f"{by_id[k].metadata.company} · {by_id[k].metadata.title} · {by_id[k].filing_id or '期别待确认'} · {k[-8:]}")
            record = load_intake(config,selected)
            st.caption(f"原件{record.pages}页；来源散列{record.source_sha256[:16]}…；"
                       "独立注册记录保留，不改变既有历史台账。用户公开日尚未独立验证。")
            if record.filing_id is None:
                st.warning("期别尚未确认：可全文阅读；暂不拼接期间或计算财务比率。")
                identifier = st.text_input("确认财报编号（例如600690-2025FY）",key=f"intake-period-{selected}")
                if st.button("确认期别并建立准备分支",key=f"intake-confirm-{selected}"):
                    if not identifier.strip():
                        st.warning("请先填写财报编号。")
                    else:
                        new = register_filing(config,config.resolve().parent/record.pdf_relative_path,record.metadata,
                            filing_id=identifier,document_id=record.document_id)
                        st.success(f"已建立期别准备分支{new.id[-8:]}；原注册记录继续保留，请在选择框选取新分支。")
                        st.rerun()
            if st.button("完整读取并准备财务分析",key=f"intake-prepare-{selected}",type="primary"):
                with st.spinner("正在保留完整原文并核验主表原格；阅读完成不代表所有财务维度都可算…"):
                    result = prepare_intake(config,selected)
                st.session_state[f"intake-result-{selected}"] = result
            result = st.session_state.get(f"intake-result-{selected}")
            if result is None:
                from .prepared_ledger import load_latest_preparation
                loaded = load_latest_preparation(config, selected)
                result = loaded[0] if loaded else None
            if result is not None:
                if result.source_sha256 != record.source_sha256:
                    raise ValueError("新材料来源发生变化，准备结果已撤下")
                from .financial_dimensions import rules_digest as dimension_rules
                if result.dimension_report and result.dimension_report.get("rules_sha256") != dimension_rules():
                    st.session_state.pop(f"intake-result-{selected}",None)
                    st.warning("财务分析规则已更新，请重新准备这份材料；旧记录仍保留。")
                    return
                st.info(f"完整读取{result.reading_pages}页；可计算维度{result.coverage['calculated_dimensions']}项；"
                        f"明确缺口{result.coverage['dimension_gaps']}项。")
                if result.review_pages:
                    st.caption(f"原文图像或阅读待复核物理页：{list(result.review_pages)}；字符保留不等于全部数值已绑定。")
                if result.dimension_report:
                    _dimension_panel(FinancialDimensions.model_validate(result.dimension_report))
                _notes_panel(result.note_analysis, key=selected)
                st.download_button("下载新材料准备记录与事实依据",data=result.model_dump_json(indent=2).encode("utf-8"),
                    file_name=f"{selected}-准备记录.json",mime="application/json",key=f"intake-download-{selected}")
        _prepared_ledger_panel(config)
    except Exception as exc:
        st.error(f"新材料准备失败，不能作为已核实财务结果：{exc}")


def clear_analysis() -> None:
    owner = st.session_state.get("analysis-owner")
    if owner is not None:
        owner.clear()
    st.session_state.pop("analysis-token", None)
    st.session_state.pop("analysis-coverage-loaded", None)


def _coverage_panel(workspace, token, filing):
    st.subheader("完整表格与图像核查")
    st.caption("检索全部物理页的原生表格，定位图像及图表标题。格槽原串和图像待核记录不自动成为财务事实。")
    signature = (token, filing)
    if st.button("加载完整表格与图像索引", key="analysis-coverage-load"):
        st.session_state["analysis-coverage-loaded"] = signature
    if st.session_state.get("analysis-coverage-loaded") != signature:
        return
    coverage = workspace.research_coverage(token, filing)
    st.caption(f"覆盖 {coverage.pages} 个物理页，{len(coverage.tables)} 个原生表格，"
               f"{len(coverage.visual_targets)} 个图像或图表待核对象。")
    query = st.text_input("检索原表关键词", value="现金流", key=f"analysis-table-query-{filing}")
    if query.strip():
        tables = search_native_tables(coverage, query, limit=20)
        if not tables:
            st.info("完整原生表格索引中没有匹配；不能据此断言原财报未披露。")
        else:
            by_id = {t.id: t for t in tables}
            selected = st.selectbox("查看原生表格", list(by_id),
                format_func=lambda key: f"物理第{by_id[key].physical_page}页 · "
                    + (by_id[key].nearby_title[-90:] or "原生表格"), key=f"analysis-table-{filing}")
            table = by_id[selected]
            st.text(f"物理第{table.physical_page}页；坐标 {table.bbox}")
            if table.cells is None:
                st.warning("表格结构已定位，格槽提取仍待核。")
            else:
                st.dataframe([list(row) for row in table.cells], hide_index=True, width="stretch")
            st.caption("空串、缺失槽和破折号保留各自状态；数字文字未自动确认单位、期间或合并范围。")
            if st.checkbox("显示所选原表物理页", key=f"analysis-table-preview-{filing}"):
                st.image(workspace.coverage_preview(token, filing, selected),
                    caption=f"原PDF物理第{table.physical_page}页", width="stretch")
    if coverage.visual_targets:
        with st.expander("图像与图表待核清单"):
            by_id = {t.id: t for t in coverage.visual_targets}
            selected = st.selectbox("查看图像或图表线索", list(by_id),
                format_func=lambda key: f"物理第{by_id[key].physical_page}页 · "
                    + (by_id[key].nearby_title[-90:] or by_id[key].reason), key=f"analysis-visual-{filing}")
            target = by_id[selected]
            st.write(target.nearby_title or "没有可靠的邻近标题")
            st.text(f"待核范围坐标：{target.bbox}")
            st.warning(target.reason)
            st.caption("区域内存在原生文字，图中数值尚未映射。" if target.native_text_in_region
                       else "区域内没有已映射的原生文字；未执行OCR。")
            for check in target.review_checks:
                st.write(check)
            if st.checkbox("显示待核图像所在物理页", key=f"analysis-visual-preview-{filing}"):
                st.image(workspace.coverage_preview(token, filing, selected),
                    caption=f"原PDF物理第{target.physical_page}页；图表数值仍待核", width="stretch")


def analysis_page(config: Path) -> None:
    st.subheader("财报分析")
    st.caption("先核原件、期间与口径，再分析增长、偿债、营运、资本回报和盈利质量；每项保留公式、原格与缺口。此环节在本机完成。")
    _intake_panel(config)
    try:
        identity = (str(config.resolve()), hashlib.sha256(config.read_bytes()).hexdigest(), rules_digest())
        if st.session_state.get("analysis-owner-id") != identity:
            clear_analysis()
            st.session_state["analysis-owner"] = FinancialWorkspace.open(config)
            st.session_state["analysis-owner-id"] = identity
        workspace = st.session_state["analysis-owner"]
        companies = list(dict.fromkeys(m.company for m in workspace.ledger.bundle.materials))
        company = st.selectbox("分析公司", companies, key="analysis-company", on_change=clear_analysis)
        days = [min(c.end, c.observed_day - timedelta(days=1)) for c in workspace.ledger.bundle.official.coverage
                if c.kind == "all" and c.observed_day is not None and c.state == "closed_bounded"]
        cutoff = st.date_input("分析历史截止日", value=min(days) if days else date.today(),
                               key="analysis-cutoff", on_change=clear_analysis)
        history = workspace.catalog(company=company, cutoff=cutoff)
        materials = {m.source.filing_id: m for m in history.materials if m.company == company}
        selected = {d.filing_id for d in history.decisions if d.code == "selected"}
        with st.expander("查看历史日期与材料资格"):
            for decision in history.decisions:
                if decision.filing_id in materials:
                    st.caption(f"{decision.filing_id}：{decision.detail}")
        filings = [f for f in materials if f in selected]
        if not filings:
            st.warning("当前历史日期没有通过资格核验的财报，不能据此推断公司没有披露。")
            return
        if st.session_state.get("analysis-filing") not in filings:
            st.session_state.pop("analysis-filing", None)
            clear_analysis()
        default = next((i for i, f in enumerate(filings) if f.endswith("2025FY")), len(filings) - 1)
        labels = {"FY": "年度报告", "H1": "半年度报告", "Q1": "第一季度报告", "Q3": "第三季度报告"}
        filing = st.selectbox("分析财报", filings, index=default,
            format_func=lambda f: f"{f.split('-')[-1][:4]}年{labels[f.split('-')[-1][4:]]}",
            key="analysis-filing", on_change=clear_analysis)
        if st.button("核验并生成分析", type="primary", key="analysis-start"):
            clear_analysis()
            with st.spinner("正在从原件核验金额与证据；首次读取需稍候…"):
                view = workspace.review(Selection(company=company, cutoff=cutoff,
                    prior=Pick(filing_id=filing), current=Pick(filing_id=filing)))
                workspace.analyze(view.token, filing)
                st.session_state["analysis-token"] = view.token
        token = st.session_state.get("analysis-token")
        if token is None:
            st.info("选择财报后生成分析。缺项、未决口径或冲突会得到明确说明，不会被当作零或编造原因。")
            return
        report = workspace.analyze(token, filing)
        count = sum(c.result.status == "calculated" for c in report.comparisons)
        a, b, c = st.columns(3)
        a.metric("已给出金额变化结论", count)
        b.metric("已明确的比较缺口", len(report.comparisons) - count)
        c.metric("本次模型调用", report.project_model_calls)
        st.caption(report.scope)
        for comparison in report.comparisons:
            st.markdown(f"**{metric_label(comparison.metric)}**")
            if comparison.result.status == "calculated":
                st.success(comparison.result.conclusion)
            else:
                st.warning(comparison.result.conclusion)
            with st.expander(f"{metric_label(comparison.metric)} · 依据与核查方向"):
                st.write(comparison.result.basis)
                for check in comparison.result.next_checks:
                    st.write(check)
                for value, label in ((comparison.prior, "上年同期"), (comparison.current, "本期")):
                    if value is not None:
                        pages = sorted({p.physical_page for p in value.evidence if p.role == "value"})
                        st.text(f"{label}：{value.raw_value} {value.scale}；物理页 {pages}")
        st.subheader("自动经营研判")
        for insight in report.insights:
            if insight.status != "calculated":
                continue
            st.markdown(f"**{insight.name}**")
            st.success(insight.conclusion)
            st.write(insight.business_meaning)
            with st.expander(insight.name + " · 计算依据"):
                for calculation in insight.calculations:
                    st.write(calculation.formula + " = " + calculation.display_value)
                for value in insight.inputs:
                    st.caption(f"{value.name}：{value.amount_cny}元；PDF物理页 {list(value.physical_pages)}")
                for limitation in insight.limitations:
                    st.caption(limitation)
        with st.expander("其他阅读角度与未覆盖范围"):
            for angle in report.angles:
                st.markdown(f"**{angle.name}**")
                st.write(angle.conclusion)
                for check in angle.next_checks:
                    st.caption(check)
        _dimension_panel(report.dimensions)
        try:
            _notes_panel(workspace.structured_notes(token, filing), key="qualified-"+filing)
        except (ValueError, OSError) as note_error:
            st.caption("附注结构化分析尚未准备："+str(note_error))
        for extension, label in (("html", "下载分析报告"), ("json", "下载分析与原文依据")):
            st.download_button(label,
                data=lambda ext=extension: workspace.download_analysis(token, filing, ext),
                file_name=f"{filing}-财报分析.{extension}",
                mime="text/html" if extension == "html" else "application/json", on_click="ignore")
        _coverage_panel(workspace, token, filing)
        with st.expander("财报阅读方法参考"):
            for label, url in METHOD_SOURCES:
                st.markdown(f"[{label}]({url})")
    except Exception as exc:
        clear_analysis()
        st.error(f"本次财报分析已撤下：{exc}")
