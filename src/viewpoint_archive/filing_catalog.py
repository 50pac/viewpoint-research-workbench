"""Locate review candidates in financial filings without declaring facts verified."""

from __future__ import annotations

import re

from viewpoint_archive.domain import Document, text_digest

PERIOD_LABELS = {
    "2024Q3": "2024年第三季度报告", "2024FY": "2024年年度报告",
    "2025Q1": "2025年第一季度报告", "2025H1": "2025年半年度报告",
    "2025Q3": "2025年第三季度报告", "2025FY": "2025年年度报告",
    "2026Q1": "2026年第一季度报告", "2026H1": "2026年半年度报告",
}
SECTION_TERMS = {
    "主要财务指标": ("主要会计数据", "主要财务指标"),
    "资产负债表": ("合并资产负债表", "合并及公司资产负债表"),
    "利润表": ("合并利润表", "合并及公司利润表"),
    "现金流量表": ("合并现金流量表", "合并及公司现金流量表"),
    "经营讨论": ("管理层讨论与分析", "经营情况讨论与分析"),
    "收入候选": ("营业收入", "营业总收入"),
    "归母利润候选": ("归属于上市公司股东的净利润", "归属于母公司所有者的净利润"),
    "扣非候选": ("扣除非经常性损益",),
    "海外业务候选": ("海外", "境外"),
    "调整与重述候选": ("追溯调整", "重述", "同一控制下企业合并"),
}


def filing_observations(document: Document, *, code: str, company: str, period: str) -> dict:
    """Return source locations, never guessed table values, period totals or support claims."""
    if period not in PERIOD_LABELS:
        raise ValueError("报告期不在已确认的八个节点中")
    if document.meta.kind != "disclosure" or document.meta.company != company:
        raise ValueError("财报文档类型或公司元数据不符")
    if text_digest(document.pages) != document.text_sha256:
        raise ValueError("财报冻结文本散列不符")
    if not document.pages or [p.number for p in document.pages] != list(range(1, len(document.pages) + 1)):
        raise ValueError("财报物理页编号不连续")
    front_text = "\n".join(p.text for p in document.pages[:3])
    front = re.sub(r"\s+", "", front_text)
    label = PERIOD_LABELS[period]
    aliases = [label]
    if period.endswith("FY"):
        aliases.append(label.replace("年年度", "年度"))
    if period.endswith("Q1"):
        aliases.append(label.replace("第一季度", "一季度"))
    if period.endswith("Q3"):
        aliases.append(label.replace("第三季度", "三季度"))
    markers = {"company": company in front,
               "security_code": bool(re.search(rf"(?<!\d){code}(?!\d)", front_text)),
               "report_period_and_type": any(alias in front for alias in aliases),
               "not_summary": "报告摘要" not in front and "报告的摘要" not in front}
    index = {}
    for section, terms in SECTION_TERMS.items():
        hits = []
        for page in document.pages:
            matches = [term for term in terms if term in re.sub(r"\s+", "", page.text)]
            if matches:
                hits.append({"physical_page": page.number, "matched_terms": matches})
        index[section] = hits
    return {"page_count": len(document.pages), "text_sha256": document.text_sha256,
            "parser": document.parser, "front_markers": markers,
            "identity_status": "markers_observed" if all(markers.values()) else "needs_review",
            "empty_text_pages": [p.number for p in document.pages if not p.text.strip()],
            "section_candidates": index, "financial_values": "not_extracted_or_reviewed",
            "content_quality": "not_assessed", "human_confirmation": "pending",
            "note": "前3页字符与章节关键词只是定位候选；不证明全文完整、期间口径、单位、财务数字或解释正确。"}
