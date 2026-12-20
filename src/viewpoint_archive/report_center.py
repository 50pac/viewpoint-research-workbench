"""One visible, lazy report centre shared by all task result panels."""
from __future__ import annotations

import streamlit as st

from .report_exports import FORMATS, content_digest, export_report, export_report_html, report_filename
from .report_presentation import REPORT_TEMPLATE_VERSION

_CACHE_KEY = "_report_center_files_v6"
_CACHE_MAX_BYTES = 24 * 1024 * 1024
_CACHE_MAX_ITEMS = 4


def _live_valuation_dict(snapshot) -> dict | None:
    """Read session-scoped live valuation data (never mutating the archived snapshot)."""
    run_id = str(snapshot.get("id") or "")
    if not run_id:
        return None
    live = st.session_state.get(f"{run_id}-valuation-live")
    if live is None:
        return None
    if hasattr(live, "model_dump"):
        return live.model_dump(mode="json")
    return live if isinstance(live, dict) else None


def _with_live_valuation(snapshot):
    live = _live_valuation_dict(snapshot)
    if not live or live.get("calculation_version") != "pit-v2":
        return snapshot
    merged = dict(snapshot)
    merged["valuation_context"] = live
    return merged


def _snapshot_digest(snapshot):
    # export_snapshot adds a verified source catalogue; compare the underlying
    # immutable analysis payload (plus any live valuation overlay), not export-only fields.
    effective = _with_live_valuation(snapshot)
    return content_digest({key: value for key, value in effective.items()
                           if key not in {"sources", "export_provenance"}})


def _remember(cache, key, record, *, max_bytes=_CACHE_MAX_BYTES, max_items=_CACHE_MAX_ITEMS):
    """A session-wide FIFO byte cap covers both reports and print previews.

    Oversized files are offered for the current download only, never retained in
    session state. Streamlit still holds the selected file to serve that click.
    """
    cache.pop(key, None)
    size = len(record["data"])
    if size > max_bytes:
        return False
    while cache and (len(cache) >= max_items or sum(len(row["data"]) for row in cache.values()) + size > max_bytes):
        cache.pop(next(iter(cache)))
    cache[key] = record
    return True


def render_report_center(archive, snapshot, *, key_prefix):
    st.subheader("完整深度研究报告 · PDF 导出与打印")
    st.caption("精炼版按现有资料展示单季变化、估值依据和可核验的机构预测。详细分类与长原文保留在审计底稿。")
    if snapshot.get("status") not in {"complete", "completed"}:
        st.warning("本次分析尚未完整完成，下载及打印的是已保存的阶段结果，未完成事项会一并标明。")
    base_identity = f"{key_prefix}-{snapshot['id']}-v{snapshot.get('result_version', 1)}-{REPORT_TEMPLATE_VERSION}"
    cache = st.session_state.get(_CACHE_KEY, {})

    # Primary one-click Buy-Side Deep Research PDF bar (high-density 12-25 page structured report with TOC, charts & IR Q&A)
    deep_pdf_requested = st.button(
        "一键生成完整深度研究报告 PDF（买方高密度版 · 含目录、图表、同行对标与调研Q&A）",
        key=base_identity + "-deep-pdf-generate",
        type="primary",
        width="stretch",
    )

    selection, generate, printing = st.columns([2, 1, 1])
    with selection:
        label = st.selectbox("选择报告格式", list(FORMATS), key=base_identity + "-format")
        profile_label = st.selectbox(
            "报告篇幅",
            [
                "买方深度研究报告（含目录、图表与调研Q&A · 推荐）",
                "买方精炼简报版（4-9页速览）",
                "阅读版（核心结论与重要缺口）",
                "全量审计底稿版（含全部附注与长原文）",
            ],
            key=base_identity + "-profile",
            help="上方一键按钮默认输出 12-25 页买方高密度深度研究报告 PDF（含阅读导航、第1-5章及精简原件目录）；如需查看全量 400+ 项机械附注与长原文，请切换至“全量审计底稿版”。",
        )
    profile = (
        "research" if profile_label.startswith("买方深度研究报告")
        else ("deep" if profile_label.startswith("买方精炼简报版")
              else ("reading" if profile_label.startswith("阅读版") else "full"))
    )
    controls = base_identity + "-" + profile
    extension, mime = FORMATS[label]
    with generate:
        requested = st.button("生成下载文件", key=controls + "-generate", type="secondary", width="stretch")
    with printing:
        print_requested = st.button("打开打印预览", key=controls + "-print", width="stretch")

    # Most page switches never request a report. Sorting and serializing the
    # full financial snapshot here used to block each of those switches.
    # Cached files still require a fresh content digest before being offered;
    # task ID/version alone is never accepted as proof of unchanged content.
    suffixes = ("-" + profile + "-generated-" + extension, "-" + profile + "-print-preview", "-oneclick-generated-pdf")
    has_candidate = any(key.startswith(base_identity + "-") and key.endswith(suffixes) for key in cache)
    digest = _snapshot_digest(snapshot) if deep_pdf_requested or requested or print_requested or has_candidate else None
    identity = base_identity + "-" + (digest or "unprepared") + "-" + profile
    cache_key = identity + "-generated-" + extension
    deep_pdf_key = base_identity + "-" + (digest or "unprepared") + "-oneclick-generated-pdf"
    print_key = identity + "-print-preview"
    prepared = cache.get(cache_key)
    deep_pdf_prepared = cache.get(deep_pdf_key)
    preview = cache.get(print_key)

    if deep_pdf_requested or requested or print_requested:
        try:
            with st.spinner("正在核验原件并排版完整深度研究报告…"):
                verified = _with_live_valuation(archive.export_snapshot(snapshot["id"]))
                if _snapshot_digest(verified) != digest:
                    # Never attach a later stage/version to the older result
                    # currently rendered above the report centre.
                    for stale in list(cache):
                        if stale.startswith(base_identity + "-"):
                            cache.pop(stale)
                    st.session_state[_CACHE_KEY] = cache
                    st.warning("分析结果刚刚更新，本次未生成文件。请刷新本次结果后重新生成，以确保页面与报告一致。")
                    return
                if deep_pdf_requested:
                    deep_pdf_prepared = {
                        "data": export_report(verified, "pdf", profile="research"),
                        "filename": report_filename(verified, "pdf", profile="research"),
                        "digest": content_digest(verified),
                    }
                    if not _remember(cache, deep_pdf_key, deep_pdf_prepared):
                        st.caption("完整深度研究 PDF 文件较大，已准备本次下载；切换页面后需要重新生成。")
                if requested:
                    prepared = {
                        "data": export_report(verified, extension, profile=profile),
                        "filename": report_filename(verified, extension, profile=profile),
                        "digest": content_digest(verified),
                    }
                    if not _remember(cache, cache_key, prepared):
                        st.caption("完整证据文件较大，已准备本次下载；切换页面后需要重新生成。")
                if print_requested:
                    preview = {"data": export_report_html(verified, profile=profile)}
                    _remember(cache, print_key, preview)
                st.session_state[_CACHE_KEY] = cache
        except Exception as exc:
            st.error(f"报告生成未完成：{exc}")
            st.caption("来源核验失败时不会用旧文件替代本次结果。可先查看证据缺口，修复后重新生成。")
            for stale in list(cache):
                if stale.startswith(base_identity + "-"):
                    cache.pop(stale)
            prepared = None
            deep_pdf_prepared = None
            preview = None
            st.session_state[_CACHE_KEY] = cache

    if deep_pdf_prepared:
        st.download_button(
            "下载完整深度研究报告 PDF",
            deep_pdf_prepared["data"],
            file_name=deep_pdf_prepared["filename"],
            mime="application/pdf",
            key=deep_pdf_key + "-download",
            type="primary",
            width="stretch",
            on_click="ignore",
        )
    if prepared and (not deep_pdf_prepared or cache_key != deep_pdf_key):
        st.download_button(
            "下载 " + label,
            prepared["data"],
            file_name=prepared["filename"],
            mime=mime,
            key=identity + "-download-" + extension,
            type="primary",
            width="stretch",
            on_click="ignore",
        )
    elif not deep_pdf_prepared:
        st.caption("点击上方「一键生成完整深度研究报告 PDF」即可导出包含全部财务、研报、估值图表与附录的完整研究 PDF。")
    if preview:
        st.caption("请点击预览中的“打印报告 或另存为 PDF”。浏览器会打开打印窗口；若当前内嵌浏览器限制打印，可下载 HTML 后用普通浏览器打开，或直接下载 PDF。")
        st.iframe(preview["data"].decode("utf-8"), height=600, alt="本次分析报告打印预览")
