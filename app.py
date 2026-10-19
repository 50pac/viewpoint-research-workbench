"""Local Chinese interface for the source-backed viewpoint archive."""

from __future__ import annotations

import hashlib
import json
import os
import sys
import tempfile
import uuid
from pathlib import Path

import streamlit as st

sys.path.insert(0, str(Path(__file__).resolve().parent / "src"))

from viewpoint_archive.archive import RunArchive
from viewpoint_archive.chart_analysis import resolve_chart_image, verify_chart_sources
from viewpoint_archive.chart_coverage import build_chart_coverage
from viewpoint_archive.conclusion_groups import (
    GROUP_LABELS,
    classify_finding,
    conclusion_profile,
    group_results,
    model_usage,
)
from viewpoint_archive.domain import DocumentMeta
from viewpoint_archive.evidence_display import (
    display_term,
    format_calculation,
    format_claim,
    format_document,
    format_formula,
    format_source_value,
    with_source_documents,
)
from viewpoint_archive.exports import (
    EVIDENCE_LABELS,
    KIND_LABELS,
    PAIRING_DISPOSITION_LABELS,
    STATUS_LABELS,
    can_revise_snapshot,
    claim_summary,
    export_csv,
    export_pdf,
    finding_for_display,
    is_atomic_snapshot,
    number_summary,
    snapshot_format_note,
)
from viewpoint_archive.local_service import get_local_archive
from viewpoint_archive.research_layers_page import show_research_layers
from viewpoint_archive.research_review import analysis_revision, research_summary

ROOT = Path(__file__).resolve().parent
TERMINAL = {"complete", "completed", "partial", "cancelled", "failed", "interrupted", "blocked"}
STAGES = {
    "queued": "等待处理", "extract_old": "抽取旧研报观点", "extract_new": "抽取新研报观点",
    "extracting": "抽取研报观点", "align": "比较观点", "aligning": "比较观点",
    "evidence": "查找本地证据", "assessing": "核对解释证据", "complete": "处理完成",
    "done": "处理完成", "cancelled": "已取消", "failed": "处理失败",
}


def get_archive(root: str) -> RunArchive:
    return get_local_archive(root, str(ROOT))


@st.cache_data(show_spinner=False)
def download_bundle(frozen_json: bytes) -> dict[str, bytes]:
    snapshot = json.loads(frozen_json)
    return {"json": frozen_json, "csv": export_csv(snapshot), "pdf": export_pdf(snapshot)}


def go_to_results(run_id: str) -> None:
    st.session_state["workflow-next-run"] = run_id
    st.rerun()


def document_label(document) -> str:
    published = document.meta.published_at
    return (f"{document.meta.company} · {document.meta.institution} · "
            f"{published or '日期待核实'} · {document.meta.title}")


def show_documents(archive: RunArchive) -> None:
    documents = archive.documents()
    if not documents:
        st.info("还没有资料。先导入两份同公司、同券商的连续研报，也可加入公告作为证据。")
        return
    st.subheader("已导入资料")
    st.dataframe([{
        "标题": doc.meta.title,
        "公司": doc.meta.company,
        "机构": doc.meta.institution or "公司资料",
        "类型": "券商研报" if doc.meta.kind == "report" else "公告或定期报告",
        "公开日期": str(doc.meta.published_at or "未知"),
        "页数": len(doc.pages),
        "需 OCR 页数": sum(page.status == "needs_ocr" for page in doc.pages),
    } for doc in documents], hide_index=True, width="stretch")


def import_page(archive: RunArchive) -> None:
    st.subheader("导入研报与证据资料")
    st.caption("页码均指 PDF 物理页，封面也计入。请填写实际公开日期，并保留日期依据。")
    with st.form("import-document", clear_on_submit=False):
        uploaded = st.file_uploader("PDF 文件", type=["pdf"])
        left, right = st.columns(2)
        company = left.text_input("公司", placeholder="例如：海尔智家")
        institution = right.text_input("券商或资料发布机构", placeholder="研报需填写券商名称")
        title = st.text_input("标题", placeholder="留空时采用文件名")
        kind_label = st.selectbox("资料类型", ["券商研报", "公司公告或定期报告"])
        published = st.date_input("实际公开日期；未知可留空", value=None, format="YYYY-MM-DD")
        date_note = st.text_area("日期依据", placeholder="例如：报告封面日期，以及下载页面公开时间")
        conflict = st.checkbox("日期依据存在尚未解决的冲突")
        source_url = st.text_input("来源网址，可选", placeholder="保留原下载页面或文件地址")
        filing_id = st.text_input("定期财报编号，可选", placeholder="例如600690-2025FY；不明确可留空，登记为待确认期间")
        submitted = st.form_submit_button("保存资料", type="primary")
    if submitted:
        if uploaded is None or not company.strip():
            st.error("请选择 PDF 并填写公司。")
        elif kind_label == "券商研报" and not institution.strip():
            st.error("券商研报需要填写券商名称，才能进行同一券商的连续比较。")
        elif published is not None and not date_note.strip():
            st.error("请填写日期依据，便于核查历史时点。")
        else:
            try:
                meta = DocumentMeta(
                    company=company.strip(), institution=institution.strip(),
                    title=title.strip() or uploaded.name,
                    kind="report" if kind_label == "券商研报" else "disclosure",
                    published_at=published, source_url=source_url.strip(),
                    date_conflict=conflict, date_note=date_note.strip() or "公开日期未知",
                )
                with tempfile.TemporaryDirectory(prefix="viewpoint-import-") as folder:
                    path = Path(folder) / "source.pdf"
                    path.write_bytes(uploaded.getvalue())
                    with st.spinner("正在保存并读取 PDF…"):
                        document = archive.ingest(path, meta)
                        if meta.kind == "disclosure":
                            from viewpoint_archive.filing_intake import register_filing
                            config = Path(os.environ.get("VIEWPOINT_FINANCIAL_CONFIG") or ROOT / "financial-workspace.json")
                            try:
                                register_filing(config, path, meta, filing_id=filing_id.strip() or None, document_id=document.id)
                                st.caption("已登记到财报阅读与新材料准备入口。期间、原格和会计口径分别检查后才生成财务结论。")
                            except (ValueError, OSError) as registration_error:
                                st.warning(f"原PDF已保存；财报准备登记未完成：{registration_error}。原件仍可在资料库查看，不必重复上传。")
                unreadable = sum(page.status == "needs_ocr" for page in document.pages)
                if unreadable:
                    st.warning(f"已保存文件，共 {len(document.pages)} 页，其中 {unreadable} 页需要 OCR。"
                               "这些页尚不能自动核验，不能视为已完成全文抽取。")
                else:
                    st.success(f"已保存 {len(document.pages)} 页文字型资料。原文仍需结合页面复核。")
                reading = archive.reading_record(document.id)
                if reading is not None:
                    st.caption(f"已保留全部 {reading.pages} 页的逐字坐标，"
                               f"字符分配遗漏 {reading.unassigned_glyphs}；旧版本原文不会被覆盖。")
                    if reading.review_pages:
                        st.warning(f"另有 {len(reading.review_pages)} 页包含图片、未决字符或数字边界，"
                                   "仍需复核，不能视为全部内容已读懂。")
            except Exception as exc:
                st.error(f"资料未能导入：{exc}")
    show_documents(archive)


def analysis_page(archive: RunArchive) -> None:
    st.subheader("比较两份连续研报")
    documents = archive.documents()
    reports = sorted(
        (doc for doc in documents if doc.meta.kind == "report"
         and doc.meta.published_at is not None and not doc.meta.date_conflict),
        key=lambda doc: (doc.meta.company, doc.meta.institution, doc.meta.published_at, doc.meta.title),
    )
    if len(reports) < 2:
        st.info("需要至少两份公开日期明确、无日期冲突的券商研报。请先导入资料。")
        return
    by_id = {doc.id: doc for doc in reports}
    old_id = st.selectbox("旧研报", list(by_id), format_func=lambda key: document_label(by_id[key]))
    old = by_id[old_id]
    newer = {doc.id: doc for doc in reports
             if doc.meta.company == old.meta.company
             and doc.meta.institution == old.meta.institution
             and doc.meta.published_at > old.meta.published_at}
    if not newer:
        st.info("尚无同公司、同券商且日期更晚的研报。可选择其他旧研报或补充资料。")
        return
    new_id = st.selectbox("新研报", list(newer), format_func=lambda key: document_label(newer[key]))
    st.caption(f"比较范围：{old.meta.company} · {old.meta.institution}")
    st.info("开始分析会联网调用 Codex，并消耗你的 Codex 额度。每份新增研报最多 8 次模型尝试，"
            "失败尝试和纠正后的重算共享额度。任务在后台运行，可随时请求取消。")
    if archive.catalog is not None:
        st.caption("证据不足时会按历史时点补查已核验巨潮目录，每轮最多 3 份、最多 2 轮。不是全网搜索。")
    else:
        st.caption("当前仅检索已导入的本地资料，官网目录补查不可用。")
    st.caption("模型逐步限时；抽取最多75秒、配对45秒、每批证据核查50秒，任务执行时限300秒（不含排队与导入）。超时保留已核对原文与明确未决结论。")
    st.caption("默认按唯一的对象、指标、量度和期间规则配对；多义或语义未确认的条目保留待核。")
    st.caption("模型选择最多8个线索页、20000字符及18条核心观点；完整原文另行保留。金额变化可先使用本机“财报分析”。")
    if st.button("开始分析", type="primary"):
        try:
            with st.spinner("正在确认两份研报使用当前阅读版本；旧文档和旧任务保留…"):
                before = archive.ensure_reading_version(old_id)
                after = archive.ensure_reading_version(new_id)
            run_id = archive.submit(before.id, after.id, request_id=str(uuid.uuid4()))
            go_to_results(run_id)
        except Exception as exc:
            st.error(f"任务未能开始：{exc}")


def evidence_context(snapshot, documents):
    """Add display-only document metadata without replaying or changing a task."""
    return with_source_documents(snapshot, documents)


def show_quote(value, documents: dict, *, key_prefix="quote") -> None:
    quote = value.model_dump(mode="json") if hasattr(value, "model_dump") else value
    document = documents.get(quote.get("document_id"))
    title = document.meta.title if document else "来源资料（标题未记录）"
    with st.container(border=True):
        from viewpoint_archive.materials import source_location_label
        location = source_location_label(document, quote.get("page", 1)) if document else f"来源单元 {quote.get('page', '?')}"
        st.caption(f"{title} · {location}")
        st.text(quote.get("text", ""))
        if document is not None:
            page = next((item for item in document.pages if item.number == quote.get("page")), None)
            if page is not None:
                identity = hashlib.sha256(json.dumps(quote, ensure_ascii=False, sort_keys=True, default=str).encode("utf-8")).hexdigest()[:16]
                with st.expander("查看当时保存的该页原文", key=f"{key_prefix}-{identity}-full-page",
                                 on_change="rerun") as original:
                    if original.open:
                        st.caption("这是本任务引用的文字底稿；用于追溯，不表示程序暂停。")
                        st.text(page.text)


def show_finding(archive: RunArchive, snapshot: dict, finding: dict, documents: dict, *, expanded=False) -> None:
    finding = finding_for_display(finding)
    old, new = finding.get("old") or {}, finding.get("new") or {}
    previous = finding.get("previous_version") or {}
    topic = (new.get("topic") or old.get("topic") or (previous.get("new") or {}).get("topic")
             or (previous.get("old") or {}).get("topic") or "待复核观点")
    pending = finding.get("review_status") == "pending"
    kind = "等待重判" if pending else KIND_LABELS.get(finding.get("kind"), "可能变化")
    certainty = classify_finding(finding, snapshot.get("forecast_comparisons", []))
    with st.expander(f"{certainty['label']} · {topic}", expanded=expanded):
        st.markdown(f"**{certainty['label']}**")
        st.write(certainty["reason"])
        if certainty.get("scope"):
            st.caption(certainty["scope"])
        st.caption("原配对类型：" + kind)
        if pending:
            st.warning("本条纠正尚未完成重新判断，当前没有更新后的观点结果。旧版仅供对照。")
        if finding.get("verification") == "quoted":
            st.caption("引文与列示变化已核对；经营解释的证据见下方。" if certainty["category"] in {"confirmed_change", "unchanged"}
                       else "引文已核对；尚未形成可确认的同口径变化。")
        else:
            st.warning("候选结果，原文或判断尚待核对。")
        if finding.get("kind") == "fact_update":
            st.caption("不同观察期间的经营事实更新，不表示预测修订或同期间数值修订。")
        st.text(finding.get("explanation", ""))
        for check in finding.get("fact_checks", []):
            st.success("已复用原格证明："+check["conclusion"])
            for component in check.get("unproven_components", []):
                st.caption("仍需独立核查："+component)
        for conflict in finding.get("fact_conflicts", []):
            st.warning(conflict["conclusion"])
        for block in finding.get("shared_fact_blocks", []):
            st.caption("数值未复用：" + block["reason"])
        if finding.get("conclusion"):
            st.markdown("**本条结论**")
            st.write(finding["conclusion"]["comparison"])
            st.caption(finding["conclusion"]["historical_basis"])
            st.caption("下一步：" + finding["conclusion"]["next_step"])
        for column, label, viewpoint in zip(st.columns(2), ["旧研报", "新研报"], [old, new], strict=True):
            with column:
                st.markdown(f"**{label}观点**")
                if not viewpoint:
                    st.caption("等待重新判断，当前没有更新值。" if pending else "未配对到对应观点，不能据此推断撤回。")
                else:
                    summary = claim_summary(viewpoint)
                    if summary:
                        st.caption(summary)
                    st.text(viewpoint.get("statement", ""))
                    if viewpoint.get("rationale"):
                        st.caption("研报给出的解释")
                        st.text(viewpoint["rationale"])
        for quote_index, quote in enumerate(finding.get("quotes", [])):
            show_quote(quote, documents, key_prefix=f"{snapshot['id']}-{finding['id']}-quote-{quote_index}")
        number = finding.get("number") or {}
        numeric_text = number_summary(number, snapshot.get("schema_version", 1))
        if numeric_text:
            if number.get("status") == "needs_source_review" or (
                    number.get("status") == "computed" and snapshot.get("schema_version", 1) < 2):
                st.warning(numeric_text)
            else:
                st.info(numeric_text)
        if finding.get("questions"):
            st.markdown("**需要追问**")
            for question in finding["questions"]:
                st.text(f"• {question}")
        st.markdown("**解释的证据核查**")
        if not finding.get("evidence"):
            st.warning("尚无证据核查结果，不能据此认定解释正确或错误。")
        for evidence_index, evidence in enumerate(finding.get("evidence", [])):
            side = "旧研报解释" if evidence.get("side") == "old" else "新研报解释"
            label = EVIDENCE_LABELS.get(evidence.get("status"), "尚未核查")
            if evidence.get("status") in {"insufficient", "conflicts", "partial_conflict"}:
                st.warning(f"{side}：{label}")
            else:
                st.info(f"{side}：{label}")
            st.text(evidence.get("explanation", ""))
            if evidence.get("evaluated_as"):
                st.caption("本项核查对象：" + evidence["evaluated_as"])
            for quote_index, quote in enumerate(evidence.get("citations", [])):
                show_quote(quote, documents, key_prefix=f"{snapshot['id']}-{finding['id']}-evidence-{evidence_index}-{quote_index}")
            for question in evidence.get("follow_up", []):
                st.text(f"待追问：{question}")
        for gap in finding.get("evidence_gaps", []):
            side_label = "旧研报" if gap["side"] == "old" else "新研报"
            st.caption(f"{side_label}待核内容：{gap['missing']}。查阅：{gap['where']}。")
        if finding.get("correction"):
            if finding.get("review_status") == "pending":
                st.warning("人工纠正已保存，尚未完成重判。下方旧版记录不能视为已按本次意见更新。")
            elif finding.get("review_status") == "reassessed":
                st.info("受本次纠正影响的观点与解释已重新判断，仍需人工复核。")
            else:
                st.info("本修订已保留人工纠正。")
            st.text(finding["correction"])
        if previous:
            with st.expander("查看纠正前旧版，仅供对照，非当前结果", expanded=False):
                st.caption(KIND_LABELS.get(previous.get("kind"), "旧版判断"))
                st.text(previous.get("explanation", ""))
                for label, key in (("旧版旧研报观点", "old"), ("旧版新研报观点", "new")):
                    viewpoint = previous.get(key) or {}
                    st.markdown(f"**{label}**")
                    summary = claim_summary(viewpoint)
                    if summary:
                        st.caption(summary)
                    st.text(viewpoint.get("statement", "未配对到对应观点"))
                    if viewpoint.get("rationale"):
                        st.text(f"旧版解释：{viewpoint['rationale']}")
                for quote_index, quote in enumerate(previous.get("quotes", [])):
                    show_quote(quote, documents, key_prefix=f"{snapshot['id']}-{finding['id']}-previous-{quote_index}")
                if previous.get("questions"):
                    st.markdown("**旧版追问**")
                    for question in previous["questions"]:
                        st.text(question)
                previous_schema = finding.get("previous_schema_version", previous.get("schema_version", 1))
                numeric_text = number_summary(previous.get("number") or {}, previous_schema)
                if numeric_text:
                    st.warning(numeric_text)
                for evidence_index, evidence in enumerate(previous.get("evidence", [])):
                    side = "旧研报解释" if evidence.get("side") == "old" else "新研报解释"
                    verdict = EVIDENCE_LABELS.get(evidence.get("status"), "尚未核查")
                    st.caption(f"旧版{side}：{verdict}")
                    st.text(evidence.get("explanation", ""))
                    for quote_index, quote in enumerate(evidence.get("citations", [])):
                        show_quote(quote, documents, key_prefix=f"{snapshot['id']}-{finding['id']}-previous-evidence-{evidence_index}-{quote_index}")
                    for question in evidence.get("follow_up", []):
                        st.text(f"旧版待追问：{question}")
        if snapshot.get("status") in TERMINAL and not (getattr(archive, "read_only", False) or getattr(archive, "readonly", False)):
            if not can_revise_snapshot(snapshot):
                st.button("保存纠正并局部重算", disabled=True,
                          key=f"legacy-review-{snapshot['id']}-{finding['id']}")
                st.caption("此快照保留查看与导出；请从“分析研报”启动新版完整分析后再纠正。")
                return
            with st.form(f"review-{snapshot['id']}-{finding['id']}"):
                correction = st.text_area("纠正说明", placeholder="指出配对、原文或证据判断的问题，并说明依据。")
                st.caption("保存后创建新修订，保留当前记录；只重算受影响结果，共享原任务的模型额度。")
                submitted = st.form_submit_button("保存纠正并局部重算")
            if submitted:
                if not correction.strip():
                    st.error("请填写纠正内容和依据。")
                else:
                    try:
                        child_id = archive.fork(snapshot["id"], finding["id"], correction.strip(),
                                                request_id=str(uuid.uuid4()))
                        go_to_results(child_id)
                    except Exception as exc:
                        st.error(f"纠正未能提交：{exc}")


def show_conditional_implication(value) -> None:
    if isinstance(value, dict):
        if value.get("conclusion"):
            st.write("条件含义：" + value["conclusion"])
        for key, label in (("assumption", "条件假设"), ("calculation", "测算公式"),
                           ("limitation", "推断范围"), ("trigger", "验证条件"), ("next_indicator", "后续观察")):
            if value.get(key):
                text = format_calculation(value[key]) if isinstance(value[key], dict) else format_formula(value[key])
                st.caption(f"{label}：{text}")
    elif value:
        st.write("条件推断：" + str(value))


def show_chart_consistency(value: dict) -> None:
    labels = {"matched": "列明图点与原格相符", "approximate_consistent": "原格落在图点估计范围内",
              "conflict": "图点与原格有差异，计算结论采用原表", "not_read": "原表计算已完成；未据此认证图像全部读数"}
    message = labels.get(value.get("status"), "图点一致性尚未记录")
    (st.warning if value.get("status") == "conflict" else st.caption)(message)
    if value.get("points"):
        point_labels = {"matched": "数字相符", "approximate_consistent": "落在估读范围", "conflict": "存在差异",
                        "unit_unknown": "单位未明确", "unbounded_estimate": "估读范围未明确", "unreadable": "不可读",
                        "definition_unknown": "图中指标定义未明确"}
        st.dataframe([{"期间": point.get("period", ""), "原格值": point.get("source_value", ""),
            "图像读数": point.get("visual_value", ""), "单位": point.get("unit", ""),
            "核对状态": point_labels.get(point.get("status"), point.get("status", ""))} for point in value["points"]],
            hide_index=True, width="stretch")
    if value.get("scope"):
        st.caption(value["scope"])
    if value.get("definition_status"):
        st.caption("图中泛称‘净利率’的分子定义尚未证明；已明确计算的归母或合并净利率不替该曲线背书。")


def show_chart_references(row: dict, snapshot=None) -> None:
    references = row.get("chart_refs", row.get("chart_references", []))
    if references:
        st.caption(f"关联 {len(references)} 份图表取证记录，同一经营结论只计一次。")
        for reference in references:
            if not isinstance(reference, dict):
                st.caption(str(reference))
                continue
            source = reference.get("chart_source") or reference.get("source") or reference
            st.caption(f"{reference.get('title') or source.get('title', '研报图表')} · "
                       f"PDF物理页 {source.get('page', '?')}")


def show_chart_conclusion(row: dict, classification: dict, snapshot=None) -> None:
    with st.expander("图表结论 · " + row.get("title", "原格比较"), expanded=True):
        st.write(row.get("conclusion", classification.get("reason", "")))
        if row.get("business_meaning"):
            st.markdown("**经营含义**")
            st.write(row["business_meaning"])
        st.caption(f"已核对范围：{row.get('prior_period', '')} → {row.get('current_period', '')}；"
                   f"原表：{format_document(row.get('filing_id'), snapshot)}。局部比较不等于整幅历史图已全部认证。")
        show_conditional_implication(row.get("conditional_implication"))
        show_chart_references(row, snapshot)
        with st.expander("计算依据、原格与图点差异"):
            for value in row.get("source_values", []):
                st.write(format_source_value(value, snapshot))
            for calculation in row.get("calculations", []):
                st.text(format_calculation(calculation, snapshot))
            show_chart_consistency(row.get("chart_consistency") or {})
            for limitation in row.get("limitations", []):
                st.caption(limitation)
        st.caption(row.get("scope", classification.get("scope", "")))


def show_chart_observation(archive, snapshot: dict, row: dict, documents: dict, *, key_prefix="reading") -> None:
    source = row.get("source") or {}
    grounding = row.get("grounding") or {}
    subclaims = grounding.get("confirmed_subclaims") or []
    label = "原格局部已核对" if subclaims else "原表取证缺口" if grounding else "历史视觉线索"
    with st.expander(label + " · " + row.get("title", "研报图表")):
        if subclaims:
            st.caption(f"{len(subclaims)}项指标和期间已有原格比较；下方保留原图与剩余范围。关联主结论不重复计数。")
            for subclaim in subclaims:
                st.write(subclaim.get("conclusion", ""))
                if subclaim.get("business_meaning"):
                    st.write("经营含义：" + subclaim["business_meaning"])
                show_conditional_implication(subclaim.get("conditional_implication"))
                show_chart_consistency(subclaim.get("chart_consistency") or {})
        st.caption(f"{source.get('title', '来源研报')} · PDF 第 {source.get('page', '?')} 页 · "
                   f"{row.get('unit', '单位见系列')} · {row.get('period', '期间见系列')}")
        st.write("图形观察：" + (row.get("reading") or "当前图页尚未清晰读取。"))
        for series in row.get("series", []):
            axis = {"left": "左轴", "right": "右轴"}.get(series.get("axis"), series.get("axis", "未记录"))
            basis = {"annual": "全年", "cumulative": "累计", "quarterly": "单季"}.get(
                series.get("period_basis"), series.get("period_basis", "期间口径未记录"))
            st.caption(f"{series.get('name', series.get('metric', '未记录'))} · {series.get('unit', '单位未记录')} · "
                       f"{axis} · {basis}")
            if series.get("points"):
                methods = {"axis_estimate": "按坐标轴估读", "data_label": "直接数字标注", "native_text": "原生文字"}
                st.dataframe([{"期间": point.get("period", ""), "视觉读数": point.get("value", "不可读"),
                    "估读下限": point.get("lower", ""), "估读上限": point.get("upper", ""),
                    "读取方式": methods.get(point.get("read_method"), point.get("read_method", "视觉读取"))}
                    for point in series["points"]],
                    hide_index=True, width="stretch")
        if row.get("points") and not row.get("series"):
            st.caption("旧版视觉读数：" + "；".join(f"{p.get('period', '')} {p.get('value', '')}"
                       f"{'（近似）' if p.get('approximate') else ''}" for p in row["points"]))
        for scope in grounding.get("unsupported_scope", []):
            st.caption("超出已核对范围：" + scope)
        if not grounding and row.get("scope"):
            st.caption(row["scope"])
        if st.checkbox("显示对应原图页", key=f"chart-{key_prefix}-{snapshot['id']}-{row['chart_id']}"):
            try:
                verify_chart_sources(archive.root, snapshot["chart_review"], documents)
                st.image(str(resolve_chart_image(archive.root, source)), width="stretch")
            except (OSError, ValueError, KeyError) as exc:
                st.error(f"图表来源校验未通过：{exc}")


@st.fragment(run_every="2s" if st.session_state.get("research_auto_refresh", False) else None)
def results_page(archive: RunArchive, selected_run=None, scoped_rows=None, managed_exports=False) -> None:
    read_only = bool(getattr(archive, "read_only", False) or getattr(archive, "readonly", False))
    rows = scoped_rows if scoped_rows is not None else archive.runs()
    if not rows:
        st.info("尚无分析任务。导入资料后，在“分析研报”中开始。")
        return
    labels = {row["id"]: f"{row.get('created_at', '')} · "
              f"{STATUS_LABELS.get(row.get('status'), row.get('status', ''))} · {row['id'][:8]}"
              for row in rows}
    if selected_run is None:
        if st.session_state.get("selected_run") not in labels:
            st.session_state["selected_run"] = next(iter(labels))
        selected = st.selectbox("任务与历史修订", list(labels), format_func=labels.get, key="selected_run")
    else:
        selected = selected_run
    try:
        snapshot = archive.read(selected)
    except Exception as exc:
        st.error(f"记录暂时无法读取：{exc}")
        return
    status = snapshot.get("status", "")
    polling = status not in TERMINAL
    if st.session_state.get("research_auto_refresh", False) != polling:
        st.session_state["research_auto_refresh"] = polling
        st.rerun()
    columns = st.columns(3)
    columns[0].metric("处理状态", STATUS_LABELS.get(status, status))
    usage = model_usage(snapshot)
    columns[1].metric("本次新增模型调用", usage["new_attempts"])
    columns[2].metric("缓存复用", usage["cache_reuses"] if usage["cache_reuses"] is not None else "历史未记录")
    st.caption(f"任务及纠正共享调用额度：{snapshot.get('budget_used', 0)} / {snapshot.get('budget_limit', 8)}；缓存复用不计新增调用。")
    grouped = group_results(snapshot)
    columns = st.columns(3)
    for column, key in zip(columns, ("confirmed_change", "possible_change", "unchanged"), strict=True):
        column.metric("已确认的证据变化条目" if key == "confirmed_change" else GROUP_LABELS[key], len(grouped[key]))
    profile = conclusion_profile(snapshot)
    st.dataframe([{"结论性质": row["label"], "已确认变化条目": row["confirmed"], "未变对照": row["unchanged"]}
                  for row in profile["categories"]], hide_index=True, width="stretch")
    st.caption(profile["scope"])
    if status not in TERMINAL:
        stage = snapshot.get("stage", "")
        st.info(f"后台任务正在处理：{STAGES.get(stage, stage or '等待更新')}。页面会自动刷新。")
        if not read_only and st.button("请求取消", key=f"cancel-{selected}"):
            try:
                archive.cancel(selected)
                st.warning("已请求取消。任务实际停止后才会显示“已取消”。")
            except Exception as exc:
                st.error(f"取消请求未能提交：{exc}")
    elif status not in {"complete", "completed"}:
        st.warning("当前记录包含未完成工作。没有结果不能解释为没有变化。")
    st.caption(f"创建时间：{snapshot.get('created_at', '')} · 模型：{snapshot.get('model', '未记录')}")
    current_revision = analysis_revision()
    rebuild_financial = st.checkbox("同时从原件更新偿债、营运与盈利质量维度（本机核验，首次需稍候）", value=False,
        key=f"refresh-financial-{selected}") if status in TERMINAL and not snapshot.get("analysis_spec") and not read_only else False
    if not read_only and status in TERMINAL and not snapshot.get("analysis_spec") and st.button("更新主题必检与证据复用（不调用模型）", key=f"refresh-layers-{selected}"):
        try:
            with st.spinner("正在回放来源并生成新的确定性研究复核…"):
                refreshed = archive.refresh_research_layers(selected, str(uuid.uuid4()), rebuild_financial=rebuild_financial)
            go_to_results(refreshed)
        except Exception as exc:
            st.error(f"本次研究复核未完成：{exc}")
    if snapshot.get("analysis_revision") != current_revision:
        st.warning("你正在查看历史结果，尚未应用当前阅读与分析规则。旧记录会保留，重新分析会生成新任务。")
        replacements = [row for row in rows if row.get("supersedes") == selected]
        if replacements and not read_only and st.button("查看已重新分析的任务", key=f"replacement-{selected}"):
            go_to_results(replacements[0]["id"])
        if not read_only and status in TERMINAL and st.button("用当前规则重新分析这两份研报", key=f"reanalyze-{selected}"):
            try:
                with st.spinner("正在核验原文并创建新版分析…"):
                    new_run = archive.reanalyze(selected, str(uuid.uuid4()))
                go_to_results(new_run)
            except Exception as exc:
                st.error(f"新版分析未能开始：{exc}")
    else:
        st.caption("当前分析规则 · " + current_revision["version"])
    if snapshot.get("supersedes"):
        st.caption("这是历史任务的新版完整分析；原任务仍在历史列表中保留。")
    if is_atomic_snapshot(snapshot):
        st.caption(snapshot_format_note(snapshot))
    else:
        st.warning(snapshot_format_note(snapshot))
    if snapshot.get("parent"):
        st.caption(f"此任务是原记录 {snapshot['parent'][:12]} 的人工纠正修订，原记录仍可在上方选择。")
    for error in snapshot.get("errors", []):
        from viewpoint_archive.evidence_display import format_issue
        st.error(format_issue(error))
    if snapshot.get("limitations"):
        with st.expander("本次资料与分析范围说明"):
            for limitation in dict.fromkeys(snapshot["limitations"]):
                st.write(limitation)
    if snapshot.get("pending_imports"):
        st.warning(f"已保存 {len(snapshot['pending_imports'])} 份补查原件，尚未解析或用于证据判断。")
    if snapshot.get("pairing_rejections"):
        with st.expander(f"查看 {len(snapshot['pairing_rejections'])} 项配对校验说明"):
            st.caption("逐项记录拒绝配对、保留待核与分类调整，便于结合原文复核。")
            for rejection in snapshot["pairing_rejections"]:
                disposition = rejection.get("disposition", "rejected")
                label = PAIRING_DISPOSITION_LABELS.get(disposition, "待核说明")
                message = f"{label}：{rejection.get('reason') or '请结合原文复核配对依据'}"
                if disposition == "rejected":
                    st.warning(message)
                else:
                    st.info(message)
    from viewpoint_archive.workflow_page import _task_documents
    documents = _task_documents(archive, snapshot)
    display_snapshot = evidence_context(snapshot, documents)
    if snapshot.get("source_checks"):
        with st.expander(f"查看 {len(snapshot['source_checks'])} 项来源与口径校验"):
            for check in snapshot["source_checks"]:
                st.markdown("**原文观点口径核验** · " + format_document(check.get("document_id"), display_snapshot))
                for note in check.get("notes", []):
                    st.warning(str(note))
                st.caption("原候选：" + format_claim(check.get("proposed_claim")))
                st.caption("校验后：" + format_claim(check.get("accepted_claim")))
    if snapshot.get("coverage"):
        with st.expander("查看抽取覆盖记录"):
            source_documents = documents
            for document_id, coverage in snapshot["coverage"].items():
                source = source_documents.get(document_id)
                st.markdown(f"**{source.meta.title if source else '研报'}**")
                if isinstance(coverage, dict):
                    pages = coverage.get("pages_sent", [])
                    st.text(f"已送入分析的物理页：{', '.join(map(str, pages)) or '未记录'}；"
                            f"全文 {coverage.get('total_pages', '?')} 页")
                    if coverage.get("complete"):
                        st.caption("已提供本文件全部文本页。")
                        if not coverage.get("extraction_complete"):
                            st.caption("核心观点抽取仍有条数上限，未证明穷尽；未选择不代表未披露。")
                    else:
                        st.warning("尚未覆盖全文。新出现或未再提及的观点只能作为候选。")
                    if coverage.get("note"):
                        st.caption(coverage["note"])
                    group_labels = {"narrative": "经营机制与地域事实", "financial": "公司财务事实",
                                    "outlook": "预测与评级", "risks": "风险提示"}
                    coverage_labels = {"retained": "已保留候选", "not_seen": "未见明确线索",
                                       "omitted_budget": "达到上限后遗漏", "uncertain": "覆盖待核"}
                    for group, count in coverage.get("groups", {}).items():
                        st.caption(f"{group_labels.get(group, group)}：返回 {count.get('returned', '?')} 条，"
                                   f"通过来源核对 {count.get('accepted', '?')} 条，"
                                   f"上限 {count.get('limit', '?')} 条")
                    if coverage.get("model_coverage_notes"):
                        st.caption("以下为模型报告的覆盖线索，仅供复核，不能证明穷尽。")
                        for note in coverage["model_coverage_notes"]:
                            category, state = note.get("category", "未分类"), note.get("state", "待核")
                            st.write(f"{group_labels.get(category, category)} · {coverage_labels.get(state, state)}："
                                     f"{note.get('clue', '')}")
                else:
                    st.text(str(coverage))
    show_research_layers(snapshot, documents=documents)
    summary = snapshot.get("research_summary") or research_summary(snapshot)
    counts = summary["evidence_counts"]
    if counts:
        st.info("证据核查：" + "；".join(f"{EVIDENCE_LABELS.get(key, key)} {value}项" for key, value in counts.items())
                + "。处理完成表示流程结束，各项缺口仍单独保留。")
    else:
        st.info("证据核查正在进行，已完成的条目会逐批保留。" if status not in TERMINAL else "本次尚无有效证据评价。")
    paired = sum(bool(f.get("old")) and bool(f.get("new")) for f in snapshot.get("findings", []))
    st.caption(f"原文观点配对 {paired} 项，单侧待配对 {len(snapshot.get('findings', [])) - paired} 项。"
               "同一原格比较被多幅图引用只计一次；已确认包含有原格计算证明的经营变化及研报明示修订。")
    finding_map = {f["id"]: f for f in snapshot.get("findings", [])}

    def show_group(key):
        if not grouped[key]:
            st.info("当前没有满足该分类条件的项目。")
        for entry in grouped[key]:
            if entry["type"] == "finding":
                show_finding(archive, snapshot, finding_map[entry["id"]], documents,
                             expanded=key == "confirmed_change")
            elif entry["type"] == "forecast":
                row = entry["row"]
                with st.expander(f"{entry['classification']['label']} · {row['year']}年正文预测"):
                    st.write(row["conclusion"])
                    st.caption(row["basis"])
                    for side in ("old", "new"):
                        for candidate_index, candidate in enumerate(row.get("candidates", {}).get(side, [])):
                            show_quote(candidate["quote"], documents, key_prefix=f"{selected}-forecast-{entry['id']}-{side}-{candidate_index}")
                    st.caption("下一步：" + row["next_step"])
            elif entry["type"] == "financial":
                row = entry["row"]
                with st.expander("经营财务 · " + row["title"], expanded=True):
                    st.success(row["conclusion"])
                    st.write(row["business_meaning"])
                    st.caption(f"{format_document(row['filing_id'], display_snapshot)} · 同期同比／同披露结构比较 · 截止 {row['cutoff']}")
                    with st.expander("计算依据与原表位置"):
                        for value in row["values"]:
                            st.write(display_term(value.get("side")) + " · " + format_source_value(value, display_snapshot))
                        for calculation in row["calculations"]:
                            st.text(format_calculation(calculation, display_snapshot))
                        for limitation in row["limitations"]:
                            st.caption(limitation)
                    st.caption(row["scope"])
                    show_chart_references(row, display_snapshot)
                    show_conditional_implication(row.get("conditional_implication"))
            elif entry["type"] == "chart_conclusion":
                show_chart_conclusion(entry["row"], entry["classification"], display_snapshot)
            elif entry["type"] == "critical_topic":
                row = entry["row"]
                with st.expander(entry["topic"] + " · 原文列示对照", expanded=True):
                    st.success(row["conclusion"])
                    st.caption(row["scope"])
                    for side in ("old", "new"):
                        show_quote(row[side]["quote"], documents, key_prefix=f"{selected}-theme-{entry['id']}-{side}")
            elif entry["type"] == "chart":
                row = entry["row"]
                with st.expander("图表局部范围 · " + row.get("title", "研报图表")):
                    st.write(entry["classification"]["reason"])
                    st.caption(entry["classification"].get("scope", ""))
                    st.caption("完整系列、估读范围与对应原图见下方‘图表分析’。")

    review = snapshot.get("chart_review", {})
    if review:
        st.markdown("**图表分析：经营含义与核对范围**")
        grounding = review.get("grounding") or {}
        chart_counts = build_chart_coverage(review)["summary"]
        chart_columns = st.columns(4)
        chart_columns[0].metric("已读取图表", chart_counts["charts_read"])
        chart_columns[1].metric("已核读点／已读点", f"{chart_counts['certified_read_points']} / {chart_counts['unique_read_points']}")
        chart_columns[2].metric("仍未核准读点", chart_counts["unresolved_read_points"])
        chart_columns[3].metric("目录未读及预算外图", chart_counts["unreviewed_charts"] + chart_counts["omitted_charts"])
        st.caption("局部原格结论不能认证整图；图点差异仅描述已比较范围，详细状态与分母见上方核验覆盖。关联多个图的同一结论只计一次。")
        for readout in review.get("value_readouts", []):
            if isinstance(readout, dict):
                st.info(f"{readout.get('title', '图表经营解读')}：{readout.get('conclusion', readout.get('business_meaning', ''))}")
                show_conditional_implication(readout.get("conditional_implication"))
            else:
                st.info(str(readout))
        with st.expander("逐图查看：已核对期间、图点差异与原图"):
            for observation in review.get("observations", []):
                show_chart_observation(archive, snapshot, observation, documents)
            st.caption(f"本轮图页 {len(review.get('images', []))} 页；注册图表 {len(review.get('charts', []))} 幅；"
                       f"受预算限制未读取 {len(review.get('omitted', []))} 组。")
            if grounding.get("rejected_sources"):
                for rejected in grounding["rejected_sources"]:
                    st.caption("原格组合未接纳：" + str(rejected.get("reason", rejected)))

    conclusion_category = st.radio("结论分类", ["已确认变化", "可能变化／待核"],
                                   horizontal=True, key=f"conclusion-category-{selected}")
    if conclusion_category == "已确认变化":
        financial = snapshot.get("financial_analysis", {})
        if financial.get("conclusions"):
            st.markdown("**自动财务研判**")
            st.caption("已确认的经营变化与研报预测变化分别列出。财务原值、结构比率和跨指标关系均保留计算依据。")
            for note in financial.get("readout", []):
                st.info(f"{note['title']}：{note['conclusion']}")
        show_group("confirmed_change")
    else:
        show_group("possible_change")
    with st.expander(f"未变化对照（{len(grouped['unchanged'])} 项）"):
        show_group("unchanged")
    if snapshot.get("financial_analysis"):
        with st.expander("财报分析来源与局部缺口"):
            financial = snapshot["financial_analysis"]
            for item in financial.get("reports", []):
                if item.get("side") == "selected":
                    st.write(f"本次所选财报：{format_document(item['filing_id'], display_snapshot)}；分析截止 {item['cutoff']}。")
                    st.caption("原格金额与历史公开日资格分别核验；公开日期依据见财报结果及每篇研报的证据状态。")
                else:
                    st.write(f"{'旧' if item['side'] == 'old' else '新'}研报时点：{format_document(item['filing_id'], display_snapshot)}；"
                             f"截止 {item['cutoff']}，原件身份及历史资格已核验。")
                for metric in item["analysis"]["comparisons"]:
                    if metric["result"]["status"] != "calculated":
                        st.caption(metric["result"]["conclusion"])
            for issue in financial.get("issues", []):
                st.warning(issue)
    if not any(grouped.values()):
        st.info("尚无可展示的观点结果，等待处理或查看上方未完成说明。")
    if status in TERMINAL:
        st.divider()
        if st.button("核验存档完整性", key=f"replay-{selected}"):
            try:
                archive.replay(selected)
                st.session_state["archive-replay-result"] = (selected, True, "快照和来源校验通过，本次核验没有调用模型。")
            except Exception as exc:
                st.session_state["archive-replay-result"] = (selected, False, f"存档完整性核验失败：{exc}")
        replay_result = st.session_state.get("archive-replay-result")
        if replay_result and replay_result[0] == selected:
            (st.success if replay_result[1] else st.error)(replay_result[2])
        if managed_exports:
            return
        from viewpoint_archive.report_center import render_report_center
        render_report_center(archive, snapshot, key_prefix="legacy-result-" + selected)


def main() -> None:
    st.set_page_config(page_title="观点变迁 · 投研工作台", page_icon="📊", layout="wide")
    from viewpoint_archive.workbench_style import apply_workbench_style, render_hero
    apply_workbench_style()
    render_hero()
    try:
        data_root = Path(os.environ.get("VIEWPOINT_ARCHIVE_DIR") or ROOT / "data" / "archive")
        archive = get_archive(str(data_root.resolve()))
        from viewpoint_archive.workflow_page import workflow_page
        workflow_page(archive, {"pair_results": results_page, "show_quote": show_quote,
                                "show_chart_observation": show_chart_observation})
    except Exception as exc:
        st.error(f"档案服务暂时无法打开：{exc}")
    st.caption("变化是否成立与解释是否有证据是两个独立判断。未再提及不等于撤回，证据不足不等于观点错误。")


if __name__ == "__main__":
    main()
