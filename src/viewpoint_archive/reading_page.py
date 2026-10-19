"""Full physical-page reading and quality checks; no model calls or financial inference."""

from __future__ import annotations

import hashlib
import io
from pathlib import Path

import pypdfium2
import streamlit as st

from viewpoint_archive.pdf_reading import (
    financial_materials,
    load_reading_record,
    packet_page,
    prepare_material,
    recipe_identity,
    verify_packet,
)

_WARNINGS = {
    "needs_ocr": "没有可读取文字层，需要OCR",
    "image_region_needs_review": "图片或图表区域仍需复核",
    "unmapped_characters": "存在未映射字符",
    "numeric_token_boundary_changed": "数字串边界发生变化，需要核原页",
    "table_detection_failed": "表格检测失败，逐字文字仍已保留",
    "table_cells_unread": "表格格槽需复核，逐字文字仍已保留",
}


def reading_page(config: Path) -> None:
    st.subheader("财报全文阅读")
    st.caption("逐物理页保留文字、坐标和表格格槽；不调用模型。阅读完成不代表财务口径或历史资格已确认。")
    try:
        materials = financial_materials(config)
        companies = list(dict.fromkeys(m.metadata.company for m in materials))
        company = st.selectbox("阅读公司", companies, key="reading-company")
        choices = {m.id: m for m in materials if m.metadata.company == company}
        selected = st.selectbox("阅读财报", list(choices), key=f"reading-file-{company}",
                                format_func=lambda key: choices[key].metadata.title)
        material = choices[selected]
        directory = Path(config).resolve().parent / "outputs/pdf-reading-v2" / selected
        if st.button("完整读取并检查", type="primary", key="reading-start"):
            status = st.empty()

            def progress(number):
                if number == 1 or number % 10 == 0:
                    status.caption(f"正在保留第 {number} 个物理页的文字与坐标…")

            with st.spinner("正在读取完整原件，请稍候…"):
                prepare_material(material, directory, progress=progress)
            status.empty()
        if not (directory / "latest.json").exists():
            st.info("点击完整读取后可逐页复核。空白、图片、未决字符都会单独列出。")
            return
        document, receipt = load_reading_record(directory)
        if hashlib.sha256(material.path.read_bytes()).hexdigest() != receipt.source_sha256:
            raise ValueError("当前原件已变化，旧阅读结果已撤下")
        if f"recipe/{recipe_identity()};" not in document.parser:
            st.warning("阅读规则已更新，请重新点击完整读取。旧记录保留，不展示为当前结果。")
            return
        if receipt.source_sha256 != material.sha256 or document.meta != material.metadata:
            raise ValueError("当前材料与阅读记录不一致，旧阅读结果已撤下")
        cols = st.columns(4)
        cols[0].metric("已保留物理页", receipt.pages)
        cols[1].metric("文字层字符遗漏", receipt.unassigned_glyphs)
        cols[2].metric("待复核页", len(receipt.review_pages))
        cols[3].metric("已调整分栏顺序的页", len(receipt.column_pages))
        st.success(f"文字层字符保留检查通过：{receipt.assigned_glyphs:,} 个非空白字符均已定位，未重复分配。")
        if receipt.review_pages:
            st.warning("部分页仍需复核；字符守恒不代表扫描图像、图表含义或金融数值已全部识别。")
            st.write("待复核物理页：" + "、".join(map(str, receipt.review_pages)))
        number = st.number_input("查看物理页", min_value=1, max_value=receipt.pages, value=1,
                                 step=1, key=f"reading-page-{selected}")
        page = packet_page(directory, receipt, int(number))
        for warning in page["warnings"]:
            st.warning(_WARNINGS.get(warning["code"], warning["code"]))
        left, right = st.columns(2)
        with left:
            st.markdown("**按阅读顺序整理**")
            st.text("\n".join(block["text"] for block in page["blocks"]))
        with right:
            st.markdown("**原始行提取（用于对照）**")
            st.text(page["raw_text"] or "没有可提取文字层，原页待OCR。")
        with st.expander("查看本页原表格与空白格槽"):
            if not page["tables"]:
                st.caption("没有检测到完整线框表；所有文字与坐标仍保留，不能据此判断原页无表格。")
            for i, table in enumerate(page["tables"], start=1):
                st.caption(f"表格 {i} · 坐标 {table['bbox']}；None为缺失槽，空串为空白，未补零。")
                st.json(table["cells"])
        if st.checkbox("显示原页图", key=f"reading-image-{selected}"):
            with pypdfium2.PdfDocument(str(material.path)) as pdf:
                original = pdf[int(number) - 1]
                bitmap = original.render(scale=1.3)
                try:
                    stream = io.BytesIO()
                    bitmap.to_pil().save(stream, format="PNG")
                    st.image(stream.getvalue(), caption=f"PDF物理第{int(number)}页", width="stretch")
                finally:
                    bitmap.close()
                    original.close()
        st.download_button("下载完整阅读记录（含坐标和格槽）", verify_packet(directory, receipt).read_bytes(),
                           file_name=f"{selected}-完整阅读.jsonl.gz", mime="application/gzip")
        st.download_button("下载全文文字", "\n\f\n".join(p.text for p in document.pages).encode(),
                           file_name=f"{selected}-全文.txt", mime="text/plain")
    except Exception as exc:
        st.error(f"本次全文阅读不能确认完成：{exc}")
