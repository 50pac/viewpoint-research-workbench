"""Step 3 evidence pipeline: pdfplumber primary parsing, page-scoped Docling fallback,
accounting basis auditing, unclear-amount alerts, and clickable table/quote anchors.
"""
from __future__ import annotations

import gzip
import hashlib
import json
import re
import tempfile
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

from .clickable_evidence import (
    AccountingBasisCheck,
    BBox,
    ClickableEvidenceAnchor,
    DoclingFallbackReport,
    DocumentEvidenceBundle,
    OriginalIdentity,
    TableCoordinate,
    TextSpanLocation,
    UnclearAmountAlert,
    make_quote_anchor,
    make_table_anchor,
    original_identity_from_document,
)
from .domain import Document, DocumentMeta, Quote, verify_quote
from .pdf_reading import ReadingReceipt, read_document, verify_packet

_UNIT_CNY_RE = re.compile(
    r"(?:单位[：:]\s*人民币\s*(亿元|百万元|万元|千元|元)(?![/／每])"
    r"|单位[：:]\s*(亿元|百万元|万元|千元|元)\s*[；;，,\s]*币种[：:]\s*(?:人民币|CNY|RMB)"
    r"|币种[：:]\s*(?:人民币|CNY|RMB)[^。\n]{0,24}?(亿元|百万元|万元|千元|元)"
    r"|[（(]人民币\s*(亿元|百万元|万元|千元|元)[）)]"
    r"|(亿元|百万元|万元|千元|元)\s*人民币)",
    re.I,
)
_UNIT_GENERIC_RE = re.compile(r"(?:单位[：:]\s*(亿元|百万元|万元|千元|元)(?![/／每])|[（(](亿元|百万元|万元|千元|元)[）)])")
_FOREIGN_CURRENCY_RE = re.compile(r"(?:币种[：:]\s*|单位[：:]\s*|[（(])(美元|USD|港元|港币|HKD|欧元|EUR)", re.I)
_SEGMENT_TITLE_RE = re.compile(
    r"主营业务分(?:行业|产品|地区|销售模式)|分产品情况|分行业情况|分业务|主营业务构成|"
    r"占公司营业收入或营业利润\s*10%以上的行业"
)
_SEGMENT_SUBTOTAL_LABELS = frozenset({"合计", "总计", "小计", "主营业务合计", "主营业务小计", "合 计", "小 计"})
_SEGMENT_SUBHEADER_RE = re.compile(
    r"^(?:分行业|分产品|分地区|分销售模式|销售模式|分业务|按行业|按产品|按地区|按销售模式|"
    r"主营业务分(?:行业|产品|地区|销售模式)情况)$"
)
_RUNNING_HEADER_PREFIX_RE = re.compile(
    r"^(?:[\u4e00-\u9fffA-Za-z0-9（）()]{4,40}20\d{2}\s*年(?:年度|半年度|第[一三]季度)报告(?:全文|摘要)?\s+|"
    r"分析师登记编号[：:]\s*S\d+\s+|"
    r"总(?:股本|市值)/流通[^ \n]{0,24}\s+)"
)
_MDA_CUE_RE = re.compile(
    r"(?:毛利率|营业收入|归属于上市公司股东的净利润|成本|销量|产能|海外|需求|价格|订单|研发|回款|现金流)"
    r"[^。！？\n]{4,160}(?:主要系|主要是|原因|带动|导致|所致|提升|下降|增长|改善|承压|放量|影响)"
)
_COVER_NOISE_RE = re.compile(r"证券研究报告|公司研究\s*/|流通\s*[ABH]\s*股|相关研究|投资评级|首次覆盖")
_BOILERPLATE_RESTATE_NO_RE = re.compile(
    r"是否[^。\n]{0,30}(?:追溯调整|重述)[^。\n]{0,40}(?:□\s*是\s*[☑✓√■]\s*否|不适用)"
)
_BOILERPLATE_RESTATE_YES_RE = re.compile(
    r"是否[^。\n]{0,30}(?:追溯调整|重述)[^。\n]{0,40}[☑✓√■]\s*是"
)
_GARBLED_RE = re.compile(r"\ufffd|\(cid:\d+\)|[?？]{2,}")
_NUMBER_CLEAN_RE = re.compile(r"^[-+]?(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?%?$")
_YEAR_OR_CODE_RE = re.compile(r"^(?:19|20)\d{2}[EF]?$|^\d{6}(?:\.(?:SH|SZ|BJ))?$")
_MONETARY_AMOUNT_RE = re.compile(r"^[-+]?(?:\d{1,3}(?:,\d{3})+|\d{5,})(?:\.\d+)?$")
_MONETARY_HEADER_RE = re.compile(r"营业收入|营业成本|净利润|利润总额|现金流量|资产|负债|金额|收入|成本|费用|余额|账面|坏账")
_NON_MONETARY_TABLE_RE = re.compile(
    r"姓名|性别|年龄|职务|任职状态|股东总数|普通股股东|前十名股东|持股情况|持股数量|持股比例|股数|股份数|限售股|有限售条件|本次变动前|市场份额|专利|员工数量|在职员工"
)
_SPLIT_NUMBER_RE = re.compile(r"\d[\d,]*\s+\d+(?:\.\d+)?")
_MIXED_ALPHA_NUM_RE = re.compile(r"(?:\d[A-Za-zIlOo?？*#]\d|\d+\.\d+\.\d+)")
_URL_OR_DATE_RE = re.compile(r"(?:https?://|www\.|^\d{4}\.\d{1,2}\.\d{1,2}$|^\d{1,3}(?:\.\d{1,3}){3}(?::\d+)?$)", re.I)
_GOODWILL_NOISE_RE = re.compile(r"可收回金额|减值金额|折现率|商誉")
_SEGMENT_REVENUE_COST_TITLE_RE = re.compile(r"合同分类|商品类型|分产品|分行业|分地区|分部报告|报告分部|主营业务分")
_SENTENCE_SPLIT_RE = re.compile(r"[^。！？!?\n]+[。！？!?]?")
_INLINE_ROW_UNIT_RE = re.compile(r"[（(](?:人民币)?\s*(亿元|百万元|万元|千元|元)[）)]")
_MONETARY_CELL_RE = re.compile(r"^[-+]?(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?$")
_RAW_ACCOUNTING_NUM_RE = re.compile(r"[-+]?\d{1,3}(?:,\d{3})+\.\d{2}")
_QUOTE_BOILERPLATE_RE = re.compile(
    r"计入当期损益的政府补助|非经常性损益项目|主要研发项目名|拟达到的\s*目标|"
    r"初始计量|后续计量|会计政策变更|公允价值计量|减值准备的计提|弃置费用|"
    r"(?:营业收入|净利润)\s+亿元|同比增长\s*[。，,]"
)
_QUARTER_HEADER_RE = re.compile(r"第一季度|第二季度|第三季度|第四季度|1[-—–]3月|4[-—–]6月|7[-—–]9月|10[-—–]12月")
_HEADLINE_METRIC_TITLES: dict[str, str] = {
    "revenue": "营业收入",
    "cost_of_sales": "营业成本",
    "parent_profit": "归属于上市公司股东的净利润",
    "parent_profit_ex_nonrecurring": "扣非归母净利润",
    "operating_cash_flow": "经营活动产生的现金流量净额",
    "capex": "购建长期资产资本开支",
    "parent_equity": "归属于上市公司股东的所有者权益",
    "total_shares": "实收资本（或股本）",
}


def _alert_id(document_id: str, page: int, field_name: str, reason: str) -> str:
    digest = hashlib.sha256(f"{document_id}|{page}|{field_name}|{reason}".encode("utf-8")).hexdigest()[:20]
    return f"unclear-{digest}"


def _clean_cell(value: object) -> str:
    return "".join(str(value or "").splitlines()).strip()


def _compact_cell(value: object) -> str:
    return re.sub(r"\s+", "", str(value or ""))


def _normalize_bbox(raw: Any, default: BBox = (0.0, 0.0, 1.0, 1.0)) -> BBox:
    if isinstance(raw, (list, tuple)) and len(raw) == 4:
        try:
            vals = tuple(float(v) for v in raw)
            if vals[0] <= vals[2] and vals[1] <= vals[3]:
                return vals  # type: ignore[return-value]
        except (TypeError, ValueError):
            pass
    return default


def _load_all_packet_pages(directory: Path, receipt: ReadingReceipt) -> dict[int, dict[str, Any]]:
    """Verify the frozen reading packet ONCE and stream every physical page in O(N)."""
    path = verify_packet(directory, receipt)
    pages: dict[int, dict[str, Any]] = {}
    with gzip.open(path, "rt", encoding="utf-8") as stream:
        for line in stream:
            record = json.loads(line)
            if record.get("kind") == "page":
                pages[int(record["physical_page"])] = record
    return pages


def _document_declares_rmb(document: Document) -> bool:
    """Check whether the filing itself declares RMB as its functional/reporting currency."""
    head = "\n".join(page.text[:1500] for page in document.pages[:6])
    return bool(re.search(r"人民币|币种[：:]\s*人民币|记账本位币为人民币|RMB|CNY", head, re.I))


def inspect_accounting_basis(
    page_text: str,
    table_headers: Sequence[str] = (),
    *,
    title: str = "",
    report_period: str = "",
    document_declares_rmb: bool = False,
    inherited_basis: AccountingBasisCheck | None = None,
) -> AccountingBasisCheck:
    """Deterministically inspect RMB unit, consolidated/parent scope, period basis, and restatement."""
    headers_text = " ".join(_clean_cell(h) for h in table_headers if h)
    combined = f"{title}\n{headers_text}\n{page_text}"
    issues: list[str] = []

    # 1. Currency & unit scale
    currency: Any = "unknown"
    unit_scale: Any = "unknown"
    foreign = _FOREIGN_CURRENCY_RE.search(f"{headers_text}\n{page_text[:1200]}")
    cny_match = _UNIT_CNY_RE.search(combined)
    if cny_match:
        currency = "CNY"
        unit_scale = next(g for g in cny_match.groups() if g)
    elif foreign:
        token = foreign.group(1).upper()
        currency = "USD" if token in {"美元", "USD"} else "HKD" if token in {"港元", "港币", "HKD"} else "EUR"
        issues.append(f"原表币种为 {currency} 而非人民币，需确认折算口径。")
        generic = _UNIT_GENERIC_RE.search(combined)
        if generic:
            unit_scale = next(g for g in generic.groups() if g)
    else:
        generic = _UNIT_GENERIC_RE.search(combined)
        if generic:
            unit_scale = next(g for g in generic.groups() if g)
            currency = "CNY"
            if not (document_declares_rmb or "人民币" in combined or "CNY" in combined.upper() or "RMB" in combined.upper()):
                issues.append("检测到金额单位但未显式标明“人民币”币种，建议对照表头复核。")
        elif inherited_basis is not None and inherited_basis.unit_scale != "unknown":
            currency = inherited_basis.currency
            unit_scale = inherited_basis.unit_scale
        else:
            issues.append("未在当前页检测到明确的人民币金额单位声明（元/万元/亿元）。")

    # 2. Entity scope: consolidated vs parent company vs segment
    entity_scope: Any = "unknown"
    scope_probe = f"{headers_text}\n{page_text[:1200]}"
    has_consolidated = bool(
        re.search(r"合并(?:利润表|资产负债表|现金流量表|报表|口径)|归属于上市公司股东|归属于母公司所有者", scope_probe)
    )
    has_parent = bool(re.search(r"母公司(?:利润表|资产负债表|现金流量表|报表|口径)", scope_probe))
    has_segment = bool(_SEGMENT_TITLE_RE.search(scope_probe))
    if has_segment and not has_parent:
        entity_scope = "segment"
    elif has_consolidated and not has_parent:
        entity_scope = "consolidated"
    elif has_parent and not has_consolidated:
        entity_scope = "parent_company"
    elif has_consolidated and has_parent:
        entity_scope = "unknown"
        issues.append("同页同时出现合并与母公司口径字样，需按具体表格列头复核。")
    elif inherited_basis is not None and inherited_basis.entity_scope != "unknown":
        entity_scope = inherited_basis.entity_scope
    else:
        issues.append("未明确合并或母公司口径。")

    # 3. Period basis: single_quarter / cumulative / annual / point_in_time
    period_basis: Any = "unknown"
    period_probe = f"{headers_text}\n{title}\n{page_text[:1200]}"
    has_single_q = bool(re.search(r"本报告期|单季度|单季|7[-—–至]9月|4[-—–至]6月|10[-—–至]12月", period_probe))
    has_cum = bool(re.search(r"年初至报告期末|1[-—–至]9月|1[-—–至]6月|前三季度|半年度|累计", period_probe))
    has_annual = bool(re.search(r"年度报告|1[-—–至]12月|全年", period_probe)) or report_period.endswith("FY")
    has_pit = bool(re.search(r"资产负债表|本报告期末|期末余额|年末余额", period_probe))
    if has_single_q and has_cum:
        period_basis = "cumulative" if "年初至报告期末" in headers_text else "single_quarter"
        issues.append("同页并列单季与累计期间列，引用金额时需严格核对列头。")
    elif has_single_q:
        period_basis = "single_quarter"
    elif has_cum:
        period_basis = "cumulative"
    elif has_pit and not has_annual:
        period_basis = "point_in_time"
    elif has_annual:
        period_basis = "annual"
    elif inherited_basis is not None and inherited_basis.period_basis != "unknown":
        period_basis = inherited_basis.period_basis
    else:
        issues.append("未明确单季、累计或全年期间口径。")

    # 4. Restatement status (ignore boilerplate '是否追溯调整或重述 □是 ☑否')
    restatement_status: Any = "not_stated"
    restate_probe = _BOILERPLATE_RESTATE_NO_RE.sub("", combined)
    if _BOILERPLATE_RESTATE_YES_RE.search(combined) or re.search(
        r"追溯调整|重述|更正后|修订后", f"{title}\n{headers_text}"
    ) or re.search(r"(?<!是否因会计政策变更及会计差错更正等)(?:已追溯调整|追溯重述|经重述)", restate_probe):
        restatement_status = "restated"
    elif re.search(r"调整后", f"{title}\n{headers_text}"):
        restatement_status = "adjusted"
    elif re.search(r"调整前|未调整", f"{title}\n{headers_text}"):
        restatement_status = "unadjusted"

    verified = (
        currency == "CNY"
        and unit_scale != "unknown"
        and entity_scope != "unknown"
        and period_basis != "unknown"
        and not issues
    )
    return AccountingBasisCheck(
        currency=currency,
        unit_scale=unit_scale,
        entity_scope=entity_scope,
        period_basis=period_basis,
        restatement_status=restatement_status,
        verified=verified,
        issues=tuple(issues),
    )


def _table_needs_currency_unit(cells: Sequence[Sequence[Any]], headers: Sequence[str]) -> bool:
    """Return True only when a table contains non-percentage monetary amounts (excluding share/roster tables)."""
    header_joined = " ".join(headers)
    if _NON_MONETARY_TABLE_RE.search(header_joined):
        return False
    first_col_joined = " ".join(_clean_cell(row[0]) for row in cells[1:6] if row)
    if _NON_MONETARY_TABLE_RE.search(first_col_joined):
        return False
    monetary_header = bool(_MONETARY_HEADER_RE.search(header_joined))
    monetary_cells = 0
    for row in cells[1:]:
        for raw in row[1:]:
            val = _clean_cell(raw)
            if not val or val.endswith("%") or _YEAR_OR_CODE_RE.fullmatch(val):
                continue
            if _MONETARY_AMOUNT_RE.fullmatch(val):
                monetary_cells += 1
                if monetary_cells >= 2:
                    return True
    return monetary_header and monetary_cells >= 1


def detect_unclear_amounts(
    document_id: str,
    physical_page: int,
    tables: Sequence[dict[str, Any]],
    *,
    page_text: str = "",
    page_warnings: Sequence[dict[str, Any]] = (),
    basis: AccountingBasisCheck | None = None,
) -> list[UnclearAmountAlert]:
    """Identify unreadable, garbled, split, or unitless amounts with exact page & field."""
    alerts: list[UnclearAmountAlert] = []
    warning_codes = {str(w.get("code", "")) for w in page_warnings if isinstance(w, dict)}

    if "needs_ocr" in warning_codes or (not page_text.strip() and not tables):
        reason = "物理页无原生文字层（疑似扫描页），金额与表格需由 Docling/OCR 补识别。"
        alerts.append(UnclearAmountAlert(
            alert_id=_alert_id(document_id, physical_page, "整页扫描区域", reason),
            document_id=document_id,
            physical_page=physical_page,
            field_name="整页扫描区域",
            raw_text="",
            reason=reason,
            needs_docling_fallback=True,
        ))
        return alerts

    if "table_detection_failed" in warning_codes:
        reason = "pdfplumber 表格线框检测失败，需用 Docling 补识别本页复杂表格。"
        alerts.append(UnclearAmountAlert(
            alert_id=_alert_id(document_id, physical_page, "复杂表格区域", reason),
            document_id=document_id,
            physical_page=physical_page,
            field_name="复杂表格区域",
            raw_text=page_text[:120],
            reason=reason,
            needs_docling_fallback=True,
        ))

    for t_idx, table in enumerate(tables):
        table_id = str(table.get("table_id") or f"p{physical_page}-t{t_idx + 1}")
        cells = table.get("cells") or []
        cell_bboxes = table.get("cell_bboxes") or []
        table_bbox = _normalize_bbox(table.get("bbox"))
        if not cells:
            continue
        headers = [_clean_cell(c) for c in cells[0]]

        for r_idx, row in enumerate(cells[1:], start=1):
            row_label = _clean_cell(row[0]) if row else f"第{r_idx + 1}行"
            if not row_label:
                row_label = f"第{r_idx + 1}行"
            for c_idx, raw_val in enumerate(row[1:], start=1):
                val = _clean_cell(raw_val)
                col_header = headers[c_idx] if c_idx < len(headers) and headers[c_idx] else f"第{c_idx + 1}列"
                field_name = f"{row_label} / {col_header}"
                cell_bbox = None
                if r_idx < len(cell_bboxes) and c_idx < len(cell_bboxes[r_idx]) and cell_bboxes[r_idx][c_idx]:
                    cell_bbox = _normalize_bbox(cell_bboxes[r_idx][c_idx], table_bbox)

                if raw_val is None and "table_cells_unread" in warning_codes:
                    reason = "该表格单元格未读出（可能为合并单元格或复杂排版），需对照原页或 Docling 复核。"
                    alerts.append(UnclearAmountAlert(
                        alert_id=_alert_id(document_id, physical_page, field_name, reason),
                        document_id=document_id,
                        physical_page=physical_page,
                        field_name=field_name,
                        raw_text="",
                        reason=reason,
                        table_id=table_id,
                        row=r_idx,
                        col=c_idx,
                        bbox=cell_bbox or table_bbox,
                        needs_docling_fallback=True,
                    ))
                    continue

                if not val or val in {"-", "—", "--", "不适用", "N/A", "/"}:
                    continue

                if _URL_OR_DATE_RE.search(val):
                    continue

                if _NUMBER_CLEAN_RE.fullmatch(val):
                    continue

                if _GARBLED_RE.search(val):
                    reason = "金额或字段单元格含乱码／未映射字符，无法可靠读数。"
                    alerts.append(UnclearAmountAlert(
                        alert_id=_alert_id(document_id, physical_page, field_name, reason),
                        document_id=document_id,
                        physical_page=physical_page,
                        field_name=field_name,
                        raw_text=val,
                        reason=reason,
                        table_id=table_id,
                        row=r_idx,
                        col=c_idx,
                        bbox=cell_bbox or table_bbox,
                        needs_docling_fallback=True,
                    ))
                elif re.search(r"\d", val) and (_SPLIT_NUMBER_RE.search(val) or _MIXED_ALPHA_NUM_RE.search(val)):
                    # Ignore normal Chinese prose / dates / notes containing digits
                    if re.search(r"[\u4e00-\u9fff]{3,}", val) and not _GARBLED_RE.search(val):
                        continue
                    reason = "数字串存在异常空格拆分、字母混入或多重小数点，需核对原页数字边界。"
                    alerts.append(UnclearAmountAlert(
                        alert_id=_alert_id(document_id, physical_page, field_name, reason),
                        document_id=document_id,
                        physical_page=physical_page,
                        field_name=field_name,
                        raw_text=val,
                        reason=reason,
                        table_id=table_id,
                        row=r_idx,
                        col=c_idx,
                        bbox=cell_bbox or table_bbox,
                        needs_docling_fallback=True,
                    ))
                elif re.search(r"\d", val) and "numeric_token_boundary_changed" in warning_codes:
                    if re.search(r"[\u4e00-\u9fff]{3,}", val):
                        continue
                    reason = "本页存在数字边界偏移告警，该字段数值需对照原格复核。"
                    alerts.append(UnclearAmountAlert(
                        alert_id=_alert_id(document_id, physical_page, field_name, reason),
                        document_id=document_id,
                        physical_page=physical_page,
                        field_name=field_name,
                        raw_text=val,
                        reason=reason,
                        table_id=table_id,
                        row=r_idx,
                        col=c_idx,
                        bbox=cell_bbox or table_bbox,
                        needs_docling_fallback=True,
                    ))

        if basis is not None and basis.unit_scale == "unknown" and _table_needs_currency_unit(cells, headers):
            reason = "表格含数值但当页缺少明确人民币金额单位声明，不能直接折算人民币元。"
            alerts.append(UnclearAmountAlert(
                alert_id=_alert_id(document_id, physical_page, f"{table_id} 金额单位", reason),
                document_id=document_id,
                physical_page=physical_page,
                field_name=f"表{t_idx + 1} 金额单位",
                raw_text=" / ".join(h for h in headers if h)[:100],
                reason=reason,
                table_id=table_id,
                bbox=table_bbox,
                needs_docling_fallback=False,
            ))

    return alerts


class DoclingPageFallback:
    """Page-scoped Docling adapter invoked ONLY on scanned or difficult PDF pages."""

    def __init__(self, converter_factory: Callable[[], Any] | None = None):
        self._converter_factory = converter_factory

    def _build_converter(self) -> Any | None:
        if self._converter_factory is not None:
            return self._converter_factory()
        try:
            from docling.document_converter import DocumentConverter  # type: ignore[import-not-found]
        except ImportError:
            return None
        return DocumentConverter()

    def recover_pages(
        self,
        pdf_path: Path,
        difficult_pages: Sequence[int],
    ) -> tuple[dict[int, dict[str, Any]], DoclingFallbackReport]:
        pages = tuple(sorted({int(p) for p in difficult_pages if int(p) >= 1}))
        if not pages:
            return {}, DoclingFallbackReport(
                available=self._converter_factory is not None or self._docling_installed(),
                attempted_pages=(),
                recovered_pages=(),
                pending_pages=(),
                detail="所有物理页均由原生 pdfplumber 完整解析，无需触发 Docling 补识别。",
            )

        converter = self._build_converter()
        if converter is None:
            return {}, DoclingFallbackReport(
                available=False,
                attempted_pages=(),
                recovered_pages=(),
                pending_pages=pages,
                detail="当前环境未安装 docling，扫描页及复杂表格页已标记待补识别（安装 pip install -e \".[ocr]\" 可启用）。",
            )

        recovered: dict[int, dict[str, Any]] = {}
        pending: list[int] = []
        for page_no in pages:
            try:
                conv = converter.convert(str(pdf_path), page_range=(page_no, page_no))
                doc_obj = getattr(conv, "document", conv)
                text = ""
                if hasattr(doc_obj, "export_to_markdown"):
                    text = str(doc_obj.export_to_markdown() or "").strip()
                elif hasattr(doc_obj, "text"):
                    text = str(doc_obj.text or "").strip()
                tables_out: list[dict[str, Any]] = []
                for idx, tbl in enumerate(getattr(doc_obj, "tables", None) or []):
                    grid = self._extract_docling_grid(tbl)
                    if not grid:
                        continue
                    bbox = self._extract_docling_bbox(tbl)
                    tables_out.append({
                        "table_id": f"docling-p{page_no}-t{idx + 1}",
                        "bbox": list(bbox),
                        "cells": grid,
                        "cell_bboxes": [],
                        "parser_engine": "docling_fallback",
                    })
                if text or tables_out:
                    recovered[page_no] = {"text": text, "tables": tables_out}
                else:
                    pending.append(page_no)
            except Exception:
                pending.append(page_no)

        return recovered, DoclingFallbackReport(
            available=True,
            attempted_pages=pages,
            recovered_pages=tuple(sorted(recovered)),
            pending_pages=tuple(sorted(pending)),
            detail=(
                f"Docling 已按页补识别 {len(recovered)}/{len(pages)} 个困难页。"
                if not pending else
                f"Docling 已补识别 {len(recovered)}/{len(pages)} 页，另有 {len(pending)} 页待人工复核。"
            ),
        )

    @staticmethod
    def _docling_installed() -> bool:
        import importlib.util

        return importlib.util.find_spec("docling") is not None

    @staticmethod
    def _extract_docling_grid(table_obj: Any) -> list[list[str]]:
        if isinstance(table_obj, dict) and isinstance(table_obj.get("cells"), list):
            return [[_clean_cell(c) for c in row] for row in table_obj["cells"]]
        if hasattr(table_obj, "export_to_dataframe"):
            df = table_obj.export_to_dataframe()
            headers = [_clean_cell(c) for c in df.columns]
            rows = [[_clean_cell(v) for v in row] for row in df.values.tolist()]
            return [headers, *rows] if headers else rows
        data = getattr(table_obj, "data", None)
        grid = getattr(data, "grid", None)
        if grid:
            return [[_clean_cell(getattr(cell, "text", cell)) for cell in row] for row in grid]
        return []

    @staticmethod
    def _extract_docling_bbox(table_obj: Any) -> BBox:
        if isinstance(table_obj, dict) and "bbox" in table_obj:
            return _normalize_bbox(table_obj["bbox"])
        prov = getattr(table_obj, "prov", None) or []
        if prov:
            bbox_obj = getattr(prov[0], "bbox", None)
            if bbox_obj is not None:
                vals = (
                    getattr(bbox_obj, "l", 0.0),
                    getattr(bbox_obj, "t", 0.0),
                    getattr(bbox_obj, "r", 1.0),
                    getattr(bbox_obj, "b", 1.0),
                )
                x0, x1 = sorted((float(vals[0]), float(vals[2])))
                y0, y1 = sorted((float(vals[1]), float(vals[3])))
                return (x0, y0, x1, y1)
        return (0.0, 0.0, 1.0, 1.0)


def _find_header_and_margin_col(cells: Sequence[Sequence[Any]]) -> tuple[int, list[str], int | None]:
    """Find the header row (row 0 or 1) and the primary '毛利率' column (not YoY change or prose)."""
    top_text = " ".join(_compact_cell(c) for row in cells[:2] for c in row)
    if _GOODWILL_NOISE_RE.search(top_text):
        return 0, [_compact_cell(c) for c in cells[0]], None
    for header_idx in range(min(2, len(cells))):
        headers = [_compact_cell(c) for c in cells[header_idx]]
        exact = next(
            (
                i for i, h in enumerate(headers)
                if "毛利率" in h and len(h) <= 18
                and not any(k in h for k in ("增减", "变动", "同比", "差", "折现率", "增长率"))
            ),
            None,
        )
        if exact is not None:
            return header_idx, headers, exact
    return 0, [_compact_cell(c) for c in cells[0]], None


def _find_rev_cost_segment_cols(cells: Sequence[Sequence[Any]]) -> tuple[int, list[str], int, int] | None:
    """Detect Note/H1 segment revenue+cost tables (e.g. 合同分类/商品类型 with 营业收入 & 营业成本)."""
    for header_idx in range(min(2, len(cells))):
        headers = [_compact_cell(c) for c in cells[header_idx]]
        rev_col = next((i for i, h in enumerate(headers) if h in {"营业收入", "主营业务收入", "收入"} or (len(h) <= 10 and "营业收入" in h and "比" not in h)), None)
        cost_col = next((i for i, h in enumerate(headers) if h in {"营业成本", "主营业务成本", "成本"} or (len(h) <= 10 and "营业成本" in h and "比" not in h)), None)
        if rev_col is not None and cost_col is not None:
            # Verify it is a product/segment breakdown table (not a generic 2-row summary)
            col0_vals = [_compact_cell(row[0]) for row in cells if row]
            if any(_SEGMENT_REVENUE_COST_TITLE_RE.search(v) for v in col0_vals):
                return header_idx, headers, rev_col, cost_col
    return None


def _find_segment_matrix(cells: Sequence[Sequence[Any]]) -> tuple[list[str], int, int] | None:
    """Detect transposed segment report matrix: columns=segments, rows include 主营业务收入 & 主营业务成本."""
    if len(cells) < 3 or len(cells[0]) < 3:
        return None
    headers = [_compact_cell(c) for c in cells[0]]
    if headers[0] not in {"项目", "分部项目", ""}:
        return None
    rev_row = next((r for r, row in enumerate(cells[1:], start=1) if row and _compact_cell(row[0]) in {"主营业务收入", "营业收入", "对外交易收入"}), None)
    cost_row = next((r for r, row in enumerate(cells[1:], start=1) if row and _compact_cell(row[0]) in {"主营业务成本", "营业成本", "对外交易成本"}), None)
    if rev_row is None or cost_row is None:
        return None
    if any(k in "".join(headers[1:]) for k in ("抵销", "合计")) or len(headers) >= 4:
        return headers, rev_row, cost_row
    return None


def _normalize_segment_group(raw: str) -> str:
    compact = _compact_cell(raw)
    for canonical in ("分行业", "分产品", "分地区", "分销售模式", "分业务"):
        if canonical in compact:
            return canonical
    if "销售模式" in compact:
        return "分销售模式"
    if "按行业" in compact:
        return "分行业"
    if "按产品" in compact:
        return "分产品"
    if "按地区" in compact:
        return "分地区"
    return compact


def _first_row_label(row: Sequence[Any]) -> str:
    """Return the first non-empty non-numeric label cell within the leading 2 columns."""
    for raw in row[:2]:
        val = _clean_cell(raw)
        if val and not _NUMBER_CLEAN_RE.fullmatch(val):
            return val
    return ""


def _parse_continuation_segment_row(
    row: Sequence[Any],
) -> tuple[str, int, str, str, str] | None:
    """Parse a continuation-page segment row [name, rev, cost, margin%] verified by (rev-cost)/rev ~= margin."""
    from decimal import Decimal, InvalidOperation

    row_label = _first_row_label(row)
    if not row_label or row_label in {"合计", "总计"}:
        return None
    label_col = 0 if _clean_cell(row[0]) == row_label else 1

    nums: list[tuple[int, str]] = []
    for c_idx in range(label_col + 1, len(row)):
        val = _clean_cell(row[c_idx])
        if val and _NUMBER_CLEAN_RE.fullmatch(val):
            nums.append((c_idx, val))
    if len(nums) < 3:
        return None

    rev_text = nums[0][1]
    cost_text = nums[1][1]
    margin_col, margin_text = nums[2]
    if rev_text.endswith("%") or cost_text.endswith("%") or not margin_text.endswith("%"):
        return None
    try:
        rev_d = Decimal(rev_text.replace(",", ""))
        cost_d = Decimal(cost_text.replace(",", ""))
        margin_d = Decimal(margin_text.replace("%", "").replace(",", ""))
    except InvalidOperation:
        return None
    if rev_d <= 0 or cost_d < 0:
        return None
    calc_pct = (rev_d - cost_d) / rev_d * Decimal(100)
    if abs(calc_pct - margin_d) > Decimal("1.5"):
        return None
    return row_label, margin_col, margin_text, rev_text, cost_text


def locate_segment_margin_tables(
    identity: OriginalIdentity,
    pages_data: dict[int, dict[str, Any]],
    *,
    document_declares_rmb: bool = False,
) -> tuple[list[ClickableEvidenceAnchor], list[AccountingBasisCheck]]:
    """Locate '看分业务毛利' original tables (direct margin column, continuation pages, rev/cost breakdown, or segment matrix)."""
    anchors: list[ClickableEvidenceAnchor] = []
    basis_list: list[AccountingBasisCheck] = []
    last_layout_a_page: int | None = None
    last_layout_a_basis: AccountingBasisCheck | None = None
    last_layout_a_group: str = ""

    for page_no in sorted(pages_data):
        pdata = pages_data[page_no]
        page_text = str(pdata.get("text") or "")
        tables = pdata.get("tables") or []
        for t_idx, table in enumerate(tables):
            cells = table.get("cells") or []
            if len(cells) < 2:
                continue
            engine: Any = table.get("parser_engine") or "pdfplumber"
            table_id = str(table.get("table_id") or f"p{page_no}-t{t_idx + 1}")
            table_bbox = _normalize_bbox(table.get("bbox"))
            cell_bboxes = table.get("cell_bboxes") or []

            # Layout A: Explicit 毛利率 column (annual report MD&A standard)
            header_idx, headers, margin_col = _find_header_and_margin_col(cells)
            if margin_col is not None:
                header_line = " ".join(headers)
                has_rev_or_cost = any(k in header_line for k in ("营业收入", "主营业务收入", "营业成本", "收入"))
                has_subheaders = any(
                    _SEGMENT_SUBHEADER_RE.fullmatch(_compact_cell(_first_row_label(row)))
                    for row in cells[header_idx + 1:]
                    if row
                )
                is_segment = bool(_SEGMENT_TITLE_RE.search(page_text)) or has_subheaders or any(
                    k in header_line for k in ("分行业", "分产品", "分地区", "业务", "产品")
                )
                if not (has_rev_or_cost or is_segment):
                    continue
                basis = inspect_accounting_basis(
                    page_text, headers, title=identity.title,
                    report_period=identity.report_period, document_declares_rmb=document_declares_rmb,
                )
                basis_list.append(basis)
                summary_text = " | ".join(h for h in headers if h)
                anchors.append(make_table_anchor(
                    identity,
                    label="看分业务毛利",
                    table_coord=TableCoordinate(
                        physical_page=page_no, table_index=t_idx, table_id=table_id,
                        row=None, col=None, bbox=table_bbox,
                        row_label="分业务毛利原表", column_header=summary_text[:80],
                    ),
                    exact_text=summary_text or "分业务毛利原表",
                    anchor_kind="segment_margin_table",
                    basis=basis, parser_engine=engine,
                ))
                active_group = ""
                if headers and _SEGMENT_SUBHEADER_RE.fullmatch(headers[0]):
                    active_group = _normalize_segment_group(headers[0])
                elif header_idx > 0 and cells[0]:
                    top_lbl = _compact_cell(_first_row_label(cells[0]))
                    if _SEGMENT_SUBHEADER_RE.fullmatch(top_lbl):
                        active_group = _normalize_segment_group(top_lbl)
                rev_col = next(
                    (i for i, h in enumerate(headers) if h in {"营业收入", "主营业务收入"} or ("营业收入" in h and "比" not in h and len(h) <= 10)),
                    None,
                )
                cost_col = next(
                    (i for i, h in enumerate(headers) if h in {"营业成本", "主营业务成本"} or ("营业成本" in h and "比" not in h and len(h) <= 10)),
                    None,
                )
                for r_idx, row in enumerate(cells[header_idx + 1:], start=header_idx + 1):
                    if not row:
                        continue
                    row_label = _first_row_label(row)
                    compact_label = _compact_cell(row_label)
                    if _SEGMENT_SUBHEADER_RE.fullmatch(compact_label):
                        active_group = _normalize_segment_group(compact_label)
                        continue
                    if margin_col >= len(row):
                        continue
                    val = _clean_cell(row[margin_col])
                    if not row_label or not val or row_label in _SEGMENT_SUBTOTAL_LABELS or compact_label in _SEGMENT_SUBTOTAL_LABELS:
                        continue
                    cell_bbox = table_bbox
                    if r_idx < len(cell_bboxes) and margin_col < len(cell_bboxes[r_idx]) and cell_bboxes[r_idx][margin_col]:
                        cell_bbox = _normalize_bbox(cell_bboxes[r_idx][margin_col], table_bbox)
                    display_row = f"{active_group} / {row_label}" if active_group else row_label
                    rev_text = _clean_cell(row[rev_col]) if rev_col is not None and rev_col < len(row) else ""
                    cost_text = _clean_cell(row[cost_col]) if cost_col is not None and cost_col < len(row) else ""
                    extra_parts = [f"{display_row} {headers[margin_col]}：{val}"]
                    if rev_text and _NUMBER_CLEAN_RE.fullmatch(rev_text):
                        extra_parts.append(f"营业收入：{rev_text}")
                    if cost_text and _NUMBER_CLEAN_RE.fullmatch(cost_text):
                        extra_parts.append(f"营业成本：{cost_text}")
                    anchors.append(make_table_anchor(
                        identity,
                        label=f"看分业务毛利 · {display_row}",
                        table_coord=TableCoordinate(
                            physical_page=page_no, table_index=t_idx, table_id=table_id,
                            row=r_idx, col=margin_col, bbox=cell_bbox,
                            row_label=display_row, column_header=headers[margin_col],
                        ),
                        exact_text="；".join(extra_parts),
                        anchor_kind="table_cell",
                        basis=basis, parser_engine=engine,
                    ))
                last_layout_a_page = page_no
                last_layout_a_basis = basis
                last_layout_a_group = active_group
                continue

            # Layout A-Continuation: Next-page continuation of Layout A segment table without repeated header
            if (
                t_idx == 0
                and last_layout_a_page is not None
                and page_no == last_layout_a_page + 1
                and last_layout_a_basis is not None
            ):
                first_lbl = _compact_cell(_first_row_label(cells[0]))
                starts_with_sub = bool(_SEGMENT_SUBHEADER_RE.fullmatch(first_lbl))
                cont_rows: list[tuple[int, str, str, int, str, str, str]] = []
                active_group = last_layout_a_group
                for r_idx, row in enumerate(cells):
                    if not row:
                        continue
                    row_lbl = _first_row_label(row)
                    compact_lbl = _compact_cell(row_lbl)
                    if _SEGMENT_SUBHEADER_RE.fullmatch(compact_lbl):
                        active_group = compact_lbl
                        continue
                    parsed_row = _parse_continuation_segment_row(row)
                    if parsed_row is not None:
                        r_name, m_col, m_val, r_val, c_val = parsed_row
                        cont_rows.append((r_idx, active_group, r_name, m_col, m_val, r_val, c_val))
                if cont_rows and (starts_with_sub or len(cont_rows) >= 2):
                    cont_basis = inspect_accounting_basis(
                        page_text, [], title=identity.title,
                        report_period=identity.report_period,
                        document_declares_rmb=document_declares_rmb,
                        inherited_basis=last_layout_a_basis,
                    )
                    basis_list.append(cont_basis)
                    for r_idx, grp, r_name, m_col, m_val, r_val, c_val in cont_rows:
                        cell_bbox = table_bbox
                        if r_idx < len(cell_bboxes) and m_col < len(cell_bboxes[r_idx]) and cell_bboxes[r_idx][m_col]:
                            cell_bbox = _normalize_bbox(cell_bboxes[r_idx][m_col], table_bbox)
                        display_row = f"{grp} / {r_name}" if grp else r_name
                        anchors.append(make_table_anchor(
                            identity,
                            label=f"看分业务毛利 · {display_row}",
                            table_coord=TableCoordinate(
                                physical_page=page_no, table_index=t_idx, table_id=table_id,
                                row=r_idx, col=m_col, bbox=cell_bbox,
                                row_label=display_row, column_header="毛利率",
                            ),
                            exact_text=f"{display_row} 毛利率：{m_val}；营业收入：{r_val}；营业成本：{c_val}",
                            anchor_kind="table_cell",
                            basis=cont_basis, parser_engine=engine,
                        ))
                    last_layout_a_page = page_no
                    last_layout_a_basis = cont_basis
                    last_layout_a_group = active_group
                    continue

            # Layout B: Revenue + Cost breakdown table (e.g., 合同分类 / 商品类型 in SSE H1 notes)
            rev_cost = _find_rev_cost_segment_cols(cells)
            if rev_cost is not None:
                h_idx, rc_headers, rev_col, cost_col = rev_cost
                basis = inspect_accounting_basis(
                    page_text, rc_headers, title=identity.title,
                    report_period=identity.report_period, document_declares_rmb=document_declares_rmb,
                )
                basis_list.append(basis)
                anchors.append(make_table_anchor(
                    identity,
                    label="看分业务毛利（收入成本原表）",
                    table_coord=TableCoordinate(
                        physical_page=page_no, table_index=t_idx, table_id=table_id,
                        row=None, col=None, bbox=table_bbox,
                        row_label="分业务收入成本原表",
                        column_header=" | ".join(h for h in rc_headers if h)[:80],
                    ),
                    exact_text=" | ".join(h for h in rc_headers if h) or "分业务收入成本原表",
                    anchor_kind="segment_margin_table",
                    basis=basis, parser_engine=engine,
                ))
                for r_idx, row in enumerate(cells[h_idx + 1:], start=h_idx + 1):
                    if not row or max(rev_col, cost_col) >= len(row):
                        continue
                    row_label = _clean_cell(row[0])
                    rev_val, cost_val = _clean_cell(row[rev_col]), _clean_cell(row[cost_col])
                    if not row_label or not rev_val or not cost_val or row_label in {"合计", "总计", "商品类型", "合同分类"}:
                        continue
                    if not (_NUMBER_CLEAN_RE.fullmatch(rev_val) and _NUMBER_CLEAN_RE.fullmatch(cost_val)):
                        continue
                    cell_bbox = table_bbox
                    if r_idx < len(cell_bboxes) and rev_col < len(cell_bboxes[r_idx]) and cell_bboxes[r_idx][rev_col]:
                        cell_bbox = _normalize_bbox(cell_bboxes[r_idx][rev_col], table_bbox)
                    anchors.append(make_table_anchor(
                        identity,
                        label=f"看分业务毛利 · {row_label}",
                        table_coord=TableCoordinate(
                            physical_page=page_no, table_index=t_idx, table_id=table_id,
                            row=r_idx, col=rev_col, bbox=cell_bbox,
                            row_label=row_label, column_header=f"{rc_headers[rev_col]}／{rc_headers[cost_col]}",
                        ),
                        exact_text=f"{row_label} 营业收入：{rev_val}；营业成本：{cost_val}",
                        anchor_kind="table_cell",
                        basis=basis, parser_engine=engine,
                    ))
                continue

            # Layout C: Transposed Segment Report Matrix (columns=segments, rows=主营业务收入 & 主营业务成本)
            matrix = _find_segment_matrix(cells)
            if matrix is not None:
                m_headers, rev_row, cost_row = matrix
                basis = inspect_accounting_basis(
                    page_text, m_headers, title=identity.title,
                    report_period=identity.report_period, document_declares_rmb=document_declares_rmb,
                )
                basis_list.append(basis)
                anchors.append(make_table_anchor(
                    identity,
                    label="看分业务毛利（分部报告原表）",
                    table_coord=TableCoordinate(
                        physical_page=page_no, table_index=t_idx, table_id=table_id,
                        row=None, col=None, bbox=table_bbox,
                        row_label="分部报告原表",
                        column_header=" | ".join(h for h in m_headers if h)[:80],
                    ),
                    exact_text=" | ".join(h for h in m_headers if h),
                    anchor_kind="segment_margin_table",
                    basis=basis, parser_engine=engine,
                ))
                for c_idx, seg_name in enumerate(m_headers[1:], start=1):
                    if not seg_name or any(skip in seg_name for skip in ("抵销", "合计", "总计")):
                        continue
                    rev_val = _clean_cell(cells[rev_row][c_idx]) if c_idx < len(cells[rev_row]) else ""
                    cost_val = _clean_cell(cells[cost_row][c_idx]) if c_idx < len(cells[cost_row]) else ""
                    if not (_NUMBER_CLEAN_RE.fullmatch(rev_val) and _NUMBER_CLEAN_RE.fullmatch(cost_val)):
                        continue
                    cell_bbox = table_bbox
                    if rev_row < len(cell_bboxes) and c_idx < len(cell_bboxes[rev_row]) and cell_bboxes[rev_row][c_idx]:
                        cell_bbox = _normalize_bbox(cell_bboxes[rev_row][c_idx], table_bbox)
                    anchors.append(make_table_anchor(
                        identity,
                        label=f"看分业务毛利 · 分部 / {seg_name}",
                        table_coord=TableCoordinate(
                            physical_page=page_no, table_index=t_idx, table_id=table_id,
                            row=rev_row, col=c_idx, bbox=cell_bbox,
                            row_label=_clean_cell(cells[rev_row][0]), column_header=seg_name,
                        ),
                        exact_text=f"{seg_name} 主营业务收入：{rev_val}；主营业务成本：{cost_val}",
                        anchor_kind="table_cell",
                        basis=basis, parser_engine=engine,
                    ))

    return anchors, basis_list


def _classify_statement_heading(text: str) -> str | None:
    """Identify statement section transitions from a heading line or block."""
    compact = _compact_cell(text)
    if not compact or len(compact) > 60:
        return None
    if "分季度主要财务指标" in compact or "非经常性损益项目" in compact:
        return "other"
    if "主要会计数据和财务指标" in compact or "主要会计数据及财务指标" in compact:
        return "summary"
    if "母公司利润表" in compact:
        return "parent_income"
    if "合并利润表" in compact:
        return "consolidated_income"
    if "母公司现金流量表" in compact:
        return "parent_cashflow"
    if "合并现金流量表" in compact:
        return "consolidated_cashflow"
    if "合并资产负债表" in compact:
        return "consolidated_balance"
    if any(
        kw in compact
        for kw in (
            "母公司资产负债表",
            "合并所有者权益变动表",
            "母公司所有者权益变动表",
            "财务报表附注",
            "公司基本情况",
            "合并股东权益变动表",
            "母公司股东权益变动表",
        )
    ):
        return "other"
    return None


def _match_headline_metric_key(raw_label: str, section: str) -> tuple[str, int] | None:
    """Map a statutory financial statement row label to a canonical metric key & priority."""
    compact = _compact_cell(raw_label)
    if not compact or "每股" in compact or "加权" in compact or "比率" in compact or "增长" in compact:
        return None
    normalized = _INLINE_ROW_UNIT_RE.sub("", compact)
    normalized = re.sub(r"^[一二三四五六七八九十\d]+[、.．]\s*", "", normalized)
    if normalized in {"营业收入", "其中：营业收入", "其中:营业收入"} and section in {"summary", "consolidated_income"}:
        return ("revenue", 3 if section == "summary" else 2)
    if normalized == "营业总收入" and section in {"summary", "consolidated_income"}:
        return ("revenue", 1)
    if normalized in {"营业成本", "其中：营业成本", "其中:营业成本"} and section == "consolidated_income":
        return ("cost_of_sales", 3)
    if "扣除非经常性损益" in normalized and ("归属于上市公司股东" in normalized or "归属于母公司所有者" in normalized):
        if section in {"summary", "consolidated_income"}:
            return ("parent_profit_ex_nonrecurring", 3 if section == "summary" else 2)
    if ("归属于上市公司股东的净利润" in normalized or "归属于母公司所有者的净利润" in normalized or "归属于母公司股东的净利润" in normalized) and "扣除" not in normalized:
        if section in {"summary", "consolidated_income"}:
            return ("parent_profit", 3 if section == "summary" else 2)
    if "经营活动产生的现金流量净额" in normalized and section in {"summary", "consolidated_cashflow"}:
        return ("operating_cash_flow", 3 if section == "summary" else 2)
    if "购建固定资产" in normalized and ("支付的现金" in normalized or "无形资产和其他长" in normalized) and section == "consolidated_cashflow":
        return ("capex", 3)
    if (
        "归属于上市公司股东的所有者权益" in normalized
        or "归属于上市公司股东的净资产" in normalized
        or "归属于母公司所有者权益合计" in normalized
        or "归属于母公司股东权益合计" in normalized
        or "归属于母公司所有者权益（或股东权益）合计" in normalized
    ) and section in {"summary", "consolidated_balance"}:
        return ("parent_equity", 3 if section == "summary" else 2)
    if (
        normalized in {"股本", "实收资本", "实收资本（或股本）", "实收资本(或股本)"}
        and section == "consolidated_balance"
    ):
        return ("total_shares", 3)
    if "公司总股本" in normalized and section == "summary":
        return ("total_shares", 2)
    return None


def _pick_current_period_cell(
    row: Sequence[Any],
    headers: Sequence[str],
    *,
    report_period: str = "",
    is_stock: bool = False,
) -> tuple[int, str] | None:
    """Pick the current-period numeric cell, safely handling sparse/merged spacer columns & Q3 cumulative columns."""
    label_col = -1
    for c_idx in range(min(3, len(row))):
        val = _clean_cell(row[c_idx])
        if val and not _MONETARY_CELL_RE.fullmatch(val):
            label_col = c_idx
            break
    if label_col < 0:
        return None

    note_col = next((i for i, h in enumerate(headers) if "附注" in h), None)
    cum_col = next((i for i, h in enumerate(headers) if "年初至报告期末" in h), None)
    period_cols = [
        i for i, h in enumerate(headers)
        if i > label_col and h and "附注" not in h and not any(k in h for k in ("增减", "变动", "同比", "比上年", "比例"))
        and any(k in h for k in ("20", "本年", "本期", "本报告期", "期末", "年初至", "上期", "上年"))
    ]

    numeric_cells: list[tuple[int, str]] = []
    for c_idx in range(label_col + 1, len(row)):
        val = _clean_cell(row[c_idx])
        if not val or val.endswith("%") or val.endswith("％"):
            continue
        if not _MONETARY_CELL_RE.fullmatch(val):
            continue
        if note_col is not None and abs(c_idx - note_col) == 0 and "." not in val and "," not in val and len(val) <= 3:
            continue
        numeric_cells.append((c_idx, val))
    if not numeric_cells:
        return None

    # Balance-sheet stock items (equity, share capital) always sit in the first closing-balance column
    if is_stock:
        return numeric_cells[0]

    # For Q3 / dual-column summary tables, explicitly prefer cumulative '年初至报告期末' column
    if cum_col is not None and (report_period.endswith("Q3") or any("本报告期" in h for h in headers)):
        best = min(numeric_cells, key=lambda pair: abs(pair[0] - cum_col))
        if abs(best[0] - cum_col) <= 2:
            return best
        return None

    # Guard against blank current-period cell shifting into prior-period column
    if len(period_cols) >= 2:
        prior_col = period_cols[1]
        in_current = [pair for pair in numeric_cells if pair[0] < prior_col]
        if not in_current:
            return None
        return in_current[0]

    return numeric_cells[0]


_FORECAST_COL_RE = re.compile(r"^(20\d{2})\s*[EeFf]$")
_YEAR_COL_TOKEN_RE = re.compile(r"\b(20\d{2})([AaEeFf]?)\b")
_LINE_NUM_TOKEN_RE = re.compile(r"[-+]?(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?%?")
_FORECAST_HEADER_SEQ_RE = re.compile(r"(?<!\d)((?:20\d{2}[AaEeFf]?(?:\s+|$)){2,7})")
_INLINE_FORECAST_ROW_RE = re.compile(
    r"(营业总收入|营业收入|主营业务收入|归属母公司净利润|归属于母公司所有者的净利润|"
    r"归属于上市公司股东的净利润|归母净利润|归母净利|综合毛利率|销售毛利率|毛利率)"
    r"\s*(?:[（(](?:人民币)?\s*(亿元|百万元|万元|千元|元|%)[）)])?"
    r"((?:\s+[-+]?(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?%?){2,7})"
)


def _match_broker_forecast_metric(raw_label: str) -> tuple[str, str, str] | None:
    """Match a broker forecast table row to (metric_key, metric_title, kind: 'amount'|'pct')."""
    compact = _compact_cell(raw_label)
    if not compact or any(bad in compact for bad in ("每股", "增长", "同比", "YoY", "YOY", "市盈", "市净", "PE", "PB", "EV", "ROE", "ROA", "EPS")):
        return None
    normalized = _INLINE_ROW_UNIT_RE.sub("", compact)
    normalized = re.sub(r"[（(]%[）)]", "", normalized)
    if normalized in {"营业收入", "营业总收入", "主营业务收入"}:
        return ("revenue", "营业收入", "amount")
    if normalized in {"归母净利润", "归属母公司净利润", "归属于母公司所有者的净利润", "归属于上市公司股东的净利润", "归母净利"}:
        return ("parent_profit", "归母净利润", "amount")
    if normalized in {"毛利率", "综合毛利率", "销售毛利率"}:
        return ("gross_margin", "综合毛利率", "pct")
    if "经营活动" in normalized and "现金流" in normalized:
        return ("operating_cash_flow", "经营现金流", "amount")
    return None


def locate_broker_forecast_tables(
    identity: OriginalIdentity,
    pages_data: dict[int, dict[str, Any]],
    *,
    document: Document | None = None,
    document_declares_rmb: bool = False,
) -> tuple[list[ClickableEvidenceAnchor], list[AccountingBasisCheck]]:
    """Locate clickable forecast cells (2025E/2026E/...) inside broker reports (gridded AND borderless 3-line tables)."""
    if identity.kind != "report":
        return [], []

    anchors: list[ClickableEvidenceAnchor] = []
    bases: list[AccountingBasisCheck] = []
    seen_keys: set[tuple[str, str]] = set()
    docs_map = {document.id: document} if document is not None else {}

    for page_no in sorted(pages_data):
        pdata = pages_data[page_no]
        page_text = str(pdata.get("text") or "")
        tables = pdata.get("tables") or []
        blocks = pdata.get("blocks") or []

        # Pass 1: Gridded tables extracted by pdfplumber
        for t_idx, table in enumerate(tables):
            cells = table.get("cells") or []
            if len(cells) < 2:
                continue
            headers = [_compact_cell(c) for c in cells[0]]
            forecast_cols: list[tuple[int, str]] = []
            for c_idx, h in enumerate(headers):
                m = _FORECAST_COL_RE.fullmatch(h)
                if m:
                    forecast_cols.append((c_idx, f"{m.group(1)}FY"))
            if not forecast_cols:
                continue

            table_basis = inspect_accounting_basis(
                page_text,
                headers,
                title=identity.title,
                report_period=identity.report_period,
                document_declares_rmb=document_declares_rmb,
            )
            table_id = str(table.get("table_id") or f"p{page_no}-t{t_idx + 1}")
            table_bbox = _normalize_bbox(table.get("bbox"))
            cell_bboxes = table.get("cell_bboxes") or []
            engine: Any = table.get("parser_engine") or "pdfplumber"

            for r_idx, row in enumerate(cells[1:], start=1):
                if not row:
                    continue
                row_label = _first_row_label(row)
                if not row_label:
                    continue
                matched = _match_broker_forecast_metric(row_label)
                if matched is None:
                    continue
                metric_key, metric_title, m_kind = matched
                inline_unit = _INLINE_ROW_UNIT_RE.search(_compact_cell(row_label))

                if m_kind == "amount":
                    u_scale: Any = inline_unit.group(1) if inline_unit else table_basis.unit_scale
                    if u_scale == "unknown":
                        continue
                    row_basis = table_basis.model_copy(update={
                        "currency": "CNY",
                        "unit_scale": u_scale,
                        "entity_scope": "consolidated",
                        "period_basis": "annual",
                        "issues": (),
                        "verified": True,
                    })
                else:
                    row_basis = table_basis.model_copy(update={
                        "entity_scope": "consolidated",
                        "period_basis": "annual",
                    })

                for c_idx, period in forecast_cols:
                    if c_idx >= len(row) or (period, metric_key) in seen_keys:
                        continue
                    raw_val = _clean_cell(row[c_idx])
                    if not raw_val or not _NUMBER_CLEAN_RE.fullmatch(raw_val):
                        continue
                    seen_keys.add((period, metric_key))
                    cell_bbox = table_bbox
                    if r_idx < len(cell_bboxes) and c_idx < len(cell_bboxes[r_idx]) and cell_bboxes[r_idx][c_idx]:
                        cell_bbox = _normalize_bbox(cell_bboxes[r_idx][c_idx], table_bbox)
                    unit_suffix = "%" if m_kind == "pct" and not raw_val.endswith("%") else (
                        f"（单位：{row_basis.unit_scale}）" if m_kind == "amount" else ""
                    )
                    anchors.append(make_table_anchor(
                        identity,
                        label=f"看研报预测 · {period} {metric_title}",
                        table_coord=TableCoordinate(
                            physical_page=page_no,
                            table_index=t_idx,
                            table_id=table_id,
                            row=r_idx,
                            col=c_idx,
                            bbox=cell_bbox,
                            row_label=metric_title,
                            column_header=headers[c_idx],
                        ),
                        exact_text=f"{period} {metric_title}预测：{raw_val}{unit_suffix}",
                        anchor_kind="table_cell",
                        basis=row_basis,
                        parser_engine=engine,
                    ))
                    bases.append(row_basis)

        # Pass 2: Borderless 3-line broker forecast tables in page_text (works on BOTH newline & space-joined text!)
        if not page_text.strip():
            continue
        page_basis = inspect_accounting_basis(
            page_text,
            [],
            title=identity.title,
            report_period=identity.report_period,
            document_declares_rmb=document_declares_rmb,
        )
        for hdr_m in _FORECAST_HEADER_SEQ_RE.finditer(page_text):
            year_matches = _YEAR_COL_TOKEN_RE.findall(hdr_m.group(1))
            if len(year_matches) < 2 or not any(sfx.upper() in {"E", "F"} for _, sfx in year_matches):
                continue
            active_year_cols = [(yr, sfx.upper() in {"E", "F"}) for yr, sfx in year_matches]
            tail_start = hdr_m.end()
            tail = page_text[tail_start : tail_start + 900]
            for row_m in _INLINE_FORECAST_ROW_RE.finditer(tail):
                raw_metric = row_m.group(1)
                inline_u = row_m.group(2) or ""
                nums_chunk = row_m.group(3)
                matched = _match_broker_forecast_metric(raw_metric)
                if matched is None:
                    continue
                metric_key, metric_title, m_kind = matched
                num_matches = list(_LINE_NUM_TOKEN_RE.finditer(nums_chunk))
                if len(num_matches) != len(active_year_cols):
                    continue
                if m_kind == "amount":
                    u_scale_txt: Any = inline_u if inline_u in {"亿元", "百万元", "万元", "千元", "元"} else page_basis.unit_scale
                    if u_scale_txt == "unknown":
                        continue
                    row_basis_txt = page_basis.model_copy(update={
                        "currency": "CNY",
                        "unit_scale": u_scale_txt,
                        "entity_scope": "consolidated",
                        "period_basis": "annual",
                        "issues": (),
                        "verified": True,
                    })
                else:
                    row_basis_txt = page_basis.model_copy(update={
                        "entity_scope": "consolidated",
                        "period_basis": "annual",
                    })

                row_abs_start = tail_start + row_m.start()
                nums_abs_start = tail_start + row_m.start(3)
                line_bbox = _match_block_bbox(row_m.group(0), blocks)
                for (yr, is_forecast), nm in zip(active_year_cols, num_matches):
                    if not is_forecast:
                        continue
                    period = f"{yr}FY"
                    if (period, metric_key) in seen_keys:
                        continue
                    raw_val = nm.group(0)
                    snippet = page_text[row_abs_start : nums_abs_start + nm.end()]
                    if docs_map:
                        try:
                            verified = verify_quote(Quote(document_id=identity.document_id, page=page_no, text=snippet), docs_map)
                            span_start, span_end, exact_txt = verified.start, verified.end, verified.text
                        except ValueError:
                            continue
                    else:
                        span_start, span_end, exact_txt = row_abs_start, nums_abs_start + nm.end(), snippet
                    seen_keys.add((period, metric_key))
                    unit_suffix = "%" if m_kind == "pct" and not raw_val.endswith("%") else (
                        f"（单位：{row_basis_txt.unit_scale}）" if m_kind == "amount" else ""
                    )
                    anchors.append(make_quote_anchor(
                        identity,
                        label=f"看研报预测 · {period} {metric_title}：{raw_val}{unit_suffix}",
                        text_span=TextSpanLocation(
                            physical_page=page_no,
                            start=span_start,
                            end=span_end,
                            bbox=line_bbox,
                        ),
                        exact_text=exact_txt,
                        anchor_kind="quote_sentence",
                        basis=row_basis_txt,
                        parser_engine="pdfplumber",
                    ))
                    bases.append(row_basis_txt)

    return anchors, bases


def locate_headline_financial_metrics(
    identity: OriginalIdentity,
    pages_data: dict[int, dict[str, Any]],
    *,
    document_declares_rmb: bool = False,
) -> tuple[list[ClickableEvidenceAnchor], list[AccountingBasisCheck]]:
    """Locate clickable cells for core consolidated metrics (revenue, cost, profit, OCF, capex)."""
    if identity.kind != "disclosure":
        return [], []

    best_by_metric: dict[str, tuple[int, ClickableEvidenceAnchor, AccountingBasisCheck]] = {}
    active_section = "other"
    section_basis: AccountingBasisCheck | None = None

    for page_no in sorted(pages_data):
        pdata = pages_data[page_no]
        page_text = str(pdata.get("text") or "")
        compact_head = _compact_cell(page_text[:120])
        if page_text.count("......") >= 3 or page_text.count("……") >= 3 or "目录" in compact_head[:30]:
            continue

        blocks = pdata.get("blocks") or []
        heading_events: list[tuple[float, str]] = []
        for blk in blocks:
            btext = str(blk.get("text") or "")
            for line in btext.splitlines():
                sec = _classify_statement_heading(line)
                if sec is not None:
                    y0 = float(blk["bbox"][1]) if isinstance(blk.get("bbox"), (list, tuple)) and len(blk["bbox"]) == 4 else 0.0
                    heading_events.append((y0, sec))
        if not heading_events:
            for line in page_text.splitlines():
                sec = _classify_statement_heading(line)
                if sec is not None:
                    heading_events.append((0.0, sec))
        heading_events.sort(key=lambda item: item[0])

        tables = pdata.get("tables") or []
        indexed_tables = sorted(
            enumerate(tables),
            key=lambda item: _normalize_bbox(item[1].get("bbox"))[1],
        )

        event_cursor = 0
        for t_idx, table in indexed_tables:
            table_bbox = _normalize_bbox(table.get("bbox"))
            t_y0 = table_bbox[1]
            while event_cursor < len(heading_events) and heading_events[event_cursor][0] <= t_y0 + 10.0:
                new_sec = heading_events[event_cursor][1]
                if new_sec != active_section:
                    active_section = new_sec
                    section_basis = None
                event_cursor += 1

            cells = table.get("cells") or []
            if len(cells) < 2:
                continue
            headers = [_compact_cell(c) for c in cells[0]]
            header_joined = " ".join(headers)
            if _QUARTER_HEADER_RE.search(header_joined):
                continue

            # Heuristic recognition for standalone tables without preceding heading blocks (e.g., compact test fixtures)
            effective_section = active_section
            if effective_section == "other":
                if any("归属于上市公司股东的净利润" in _compact_cell(r[0]) for r in cells[1:8] if r) and any(
                    k in header_joined for k in ("20", "本报告期", "年初至", "主要会计数据")
                ):
                    effective_section = "summary"

            if effective_section not in {"summary", "consolidated_income", "consolidated_cashflow", "consolidated_balance"}:
                continue

            table_basis = inspect_accounting_basis(
                page_text,
                headers,
                title=identity.title,
                report_period=identity.report_period,
                document_declares_rmb=document_declares_rmb,
                inherited_basis=section_basis,
            )
            if table_basis.unit_scale != "unknown":
                section_basis = table_basis

            # Determine if row 0 is a header or already data (continuation page table)
            row0_is_header = any(
                k in header_joined for k in ("项目", "主要会计数据", "20", "年度", "本报告期", "本期", "年初至")
            )
            start_row = 1 if row0_is_header else 0
            eff_headers = headers if row0_is_header else []
            cell_bboxes = table.get("cell_bboxes") or []
            table_id = str(table.get("table_id") or f"p{page_no}-t{t_idx + 1}")
            engine: Any = table.get("parser_engine") or "pdfplumber"

            for r_idx, row in enumerate(cells[start_row:], start=start_row):
                if not row:
                    continue
                row_label = next((_clean_cell(c) for c in row[:3] if _clean_cell(c) and not _MONETARY_CELL_RE.fullmatch(_clean_cell(c))), "")
                if not row_label:
                    continue
                # Combine multi-row wrapped row labels (e.g. CATL '归属于上市公司股东' + '的扣除非经常性损益' + '的净利润')
                combined_label = row_label
                for look in (1, 2):
                    nxt_idx = r_idx + look
                    if nxt_idx >= len(cells) or not cells[nxt_idx]:
                        break
                    nxt_row = cells[nxt_idx]
                    if any(_MONETARY_CELL_RE.fullmatch(_clean_cell(c)) for c in nxt_row[1:] if _clean_cell(c)):
                        break
                    nxt_lbl = next((_clean_cell(c) for c in nxt_row[:3] if _clean_cell(c)), "")
                    if not nxt_lbl or len(nxt_lbl) > 24:
                        break
                    combined_label += nxt_lbl
                matched = _match_headline_metric_key(combined_label, effective_section) or _match_headline_metric_key(row_label, effective_section)
                if matched is None:
                    continue
                metric_key, priority = matched
                if metric_key in best_by_metric and best_by_metric[metric_key][0] >= priority:
                    continue

                picked = _pick_current_period_cell(
                    row,
                    eff_headers,
                    report_period=identity.report_period,
                    is_stock=metric_key in {"parent_equity", "total_shares"},
                )
                if picked is None:
                    continue
                c_idx, raw_val = picked

                # Resolve unit scale: inline row unit takes precedence over table/inherited basis
                row_basis = table_basis
                inline_unit = _INLINE_ROW_UNIT_RE.search(_compact_cell(row_label))
                if inline_unit:
                    u_scale: Any = inline_unit.group(1)
                    cleaned_issues = tuple(
                        iss for iss in table_basis.issues
                        if "金额单位" not in iss and "合并与母公司" not in iss and "合并或母公司" not in iss
                    )
                    row_basis = table_basis.model_copy(update={
                        "currency": "CNY",
                        "unit_scale": u_scale,
                        "entity_scope": "consolidated",
                        "issues": cleaned_issues,
                        "verified": table_basis.period_basis != "unknown" and not cleaned_issues,
                    })
                elif row_basis.entity_scope != "consolidated":
                    cleaned_issues = tuple(
                        iss for iss in row_basis.issues
                        if "合并与母公司" not in iss and "合并或母公司" not in iss
                    )
                    row_basis = row_basis.model_copy(update={
                        "entity_scope": "consolidated",
                        "issues": cleaned_issues,
                        "verified": (
                            row_basis.currency == "CNY"
                            and row_basis.unit_scale != "unknown"
                            and row_basis.period_basis != "unknown"
                            and not cleaned_issues
                        ),
                    })

                cell_bbox = table_bbox
                if r_idx < len(cell_bboxes) and c_idx < len(cell_bboxes[r_idx]) and cell_bboxes[r_idx][c_idx]:
                    cell_bbox = _normalize_bbox(cell_bboxes[r_idx][c_idx], table_bbox)

                metric_title = _HEADLINE_METRIC_TITLES[metric_key]
                col_hdr = eff_headers[c_idx] if c_idx < len(eff_headers) and eff_headers[c_idx] else (
                    identity.report_period or "本期"
                )
                unit_suffix = f"（单位：{row_basis.unit_scale}）" if row_basis.unit_scale != "unknown" else ""
                anchor = make_table_anchor(
                    identity,
                    label=f"看核心财务指标 · {metric_title}",
                    table_coord=TableCoordinate(
                        physical_page=page_no,
                        table_index=t_idx,
                        table_id=table_id,
                        row=r_idx,
                        col=c_idx,
                        bbox=cell_bbox,
                        row_label=metric_title,
                        column_header=col_hdr,
                    ),
                    exact_text=f"{metric_title}：{raw_val}{unit_suffix}",
                    anchor_kind="table_cell",
                    basis=row_basis,
                    parser_engine=engine,
                )
                best_by_metric[metric_key] = (priority, anchor, row_basis)

        # Apply any trailing heading events at bottom of page (heading before page-break table!)
        while event_cursor < len(heading_events):
            new_sec = heading_events[event_cursor][1]
            if new_sec != active_section:
                active_section = new_sec
                section_basis = None
            event_cursor += 1

    ordered_keys = (
        "revenue",
        "cost_of_sales",
        "parent_profit",
        "parent_profit_ex_nonrecurring",
        "operating_cash_flow",
        "capex",
        "parent_equity",
        "total_shares",
    )
    anchors = [best_by_metric[k][1] for k in ordered_keys if k in best_by_metric]
    bases = [best_by_metric[k][2] for k in ordered_keys if k in best_by_metric]
    return anchors, bases


def _match_block_bbox(snippet: str, blocks: Sequence[dict[str, Any]]) -> BBox | None:
    compact_snippet = "".join(snippet.split())[:30]
    if not compact_snippet:
        return None
    for block in blocks:
        btext = "".join(str(block.get("text") or "").split())
        if compact_snippet in btext or (len(btext) >= 10 and btext[:20] in compact_snippet):
            if block.get("bbox"):
                return _normalize_bbox(block["bbox"])
    return None


def _bbox_inside_any_table(bbox: BBox | None, tables: Sequence[dict[str, Any]]) -> bool:
    if bbox is None or not tables:
        return False
    cx = (bbox[0] + bbox[2]) / 2.0
    cy = (bbox[1] + bbox[3]) / 2.0
    for tbl in tables:
        tb = _normalize_bbox(tbl.get("bbox"))
        if tb == (0.0, 0.0, 1.0, 1.0):
            continue
        if tb[0] - 2.0 <= cx <= tb[2] + 2.0 and tb[1] - 2.0 <= cy <= tb[3] + 2.0:
            return True
    return False


def _looks_like_flattened_table_prose(sent: str) -> bool:
    """Detect flattened multi-column table rows masquerading as prose."""
    if _QUOTE_BOILERPLATE_RE.search(sent):
        return True
    if len(_RAW_ACCOUNTING_NUM_RE.findall(sent)) >= 2:
        return True
    tokens = sent.split()
    if len(tokens) >= 10 and (sum(len(t) for t in tokens) / len(tokens)) < 10.0:
        return True
    return False


def locate_management_explanations(
    document: Document,
    *,
    query: str = "",
    pages_data: dict[int, dict[str, Any]] | None = None,
    stock_code: str = "",
    max_hits: int = 5,
) -> list[ClickableEvidenceAnchor]:
    """Locate verified explanation sentences ('看管理层解释' for disclosures, '看研报原句' for reports)."""
    identity = original_identity_from_document(document, stock_code=stock_code)
    is_report = identity.kind == "report"
    anchor_label = "看研报原句" if is_report else "看管理层解释"
    anchor_kind: Any = "quote_sentence" if is_report else "management_explanation"

    keywords = [token for token in re.split(r"[\s,，、；;]+", query.strip()) if token]
    docs_map = {document.id: document}
    scored: list[tuple[int, int, str, BBox | None]] = []

    for page in document.pages:
        if not page.text.strip():
            continue
        page_rec = (pages_data or {}).get(page.number, {})
        blocks = page_rec.get("blocks") or []
        tables = page_rec.get("tables") or []
        for raw_sent in _SENTENCE_SPLIT_RE.findall(page.text):
            sent = _RUNNING_HEADER_PREFIX_RE.sub("", raw_sent.strip()).strip()
            if len(sent) < 12 or len(sent) > 360:
                continue
            if _COVER_NOISE_RE.search(sent):
                continue
            # Skip numeric-dense or flattened multi-column table rows
            if sum(ch.isdigit() for ch in sent) / len(sent) > 0.25:
                continue
            if _looks_like_flattened_table_prose(sent):
                continue
            bbox = _match_block_bbox(sent, blocks)
            if _bbox_inside_any_table(bbox, tables):
                continue
            score = 0
            if keywords:
                hits = sum(1 for kw in keywords if kw in sent)
                if hits == 0:
                    continue
                score += hits * 10
            if _MDA_CUE_RE.search(sent):
                score += 6
            if re.search(r"主要系|主要是|变动原因|原因如下|管理层|报告期内|预计|有望", sent):
                score += 4
            if score > 0:
                # Prefer Section-3 MD&A pages over deep financial-statement footnotes in long annual reports
                if not is_report and len(document.pages) >= 60 and page.number <= max(45, len(document.pages) // 3):
                    score += 3
                scored.append((score, page.number, sent, bbox))

    scored.sort(key=lambda item: (-item[0], item[1]))
    anchors: list[ClickableEvidenceAnchor] = []
    seen_spans: set[tuple[int, int, int]] = set()
    for _, page_no, sent, bbox in scored:
        if len(anchors) >= max_hits:
            break
        try:
            verified = verify_quote(Quote(document_id=document.id, page=page_no, text=sent), docs_map)
        except ValueError:
            continue
        span_key = (verified.page, verified.start, verified.end)
        if span_key in seen_spans:
            continue
        seen_spans.add(span_key)
        anchors.append(make_quote_anchor(
            identity,
            label=anchor_label,
            text_span=TextSpanLocation(
                physical_page=verified.page,
                start=verified.start,
                end=verified.end,
                bbox=bbox,
            ),
            exact_text=verified.text,
            anchor_kind=anchor_kind,
            parser_engine="pdfplumber",
        ))
    return anchors


def build_evidence_bundle_from_reading(
    document: Document,
    receipt: ReadingReceipt,
    reading_dir: Path,
    *,
    pdf_path: Path | None = None,
    stock_code: str = "",
    explanation_query: str = "",
    use_docling: bool = True,
    docling_fallback: DoclingPageFallback | None = None,
    auto_review: bool = True,
    use_review_subagent: bool = True,
    review_provider: Any = None,
    review_subagent: Any = None,
    review_calls_dir: Path | None = None,
) -> DocumentEvidenceBundle:
    """Build a Pydantic-validated DocumentEvidenceBundle from an already-frozen reading packet (O(N)).

    When ``auto_review=True`` (the default), automatically runs Stage-1 deterministic
    verification followed by the post-PDF review sub-agent (``PdfReviewSubagent``).
    """
    identity = original_identity_from_document(document, stock_code=stock_code)
    declares_rmb = _document_declares_rmb(document)
    packet_pages = _load_all_packet_pages(Path(reading_dir), receipt)

    pages_data: dict[int, dict[str, Any]] = {}
    difficult_pages: set[int] = set(receipt.ocr_pages) | set(receipt.review_pages) | set(receipt.numeric_boundary_pages)
    unclear_alerts: list[UnclearAmountAlert] = []
    basis_checks: list[AccountingBasisCheck] = []
    prev_table_basis: AccountingBasisCheck | None = None

    for page in document.pages:
        rec = packet_pages.get(page.number, {})
        tables = [
            {**tbl, "table_id": f"p{page.number}-t{i + 1}", "parser_engine": "pdfplumber"}
            for i, tbl in enumerate(rec.get("tables") or [])
        ]
        pages_data[page.number] = {
            "text": page.text,
            "tables": tables,
            "blocks": rec.get("blocks") or [],
            "warnings": rec.get("warnings") or [],
        }
        page_basis = None
        if tables:
            first_headers = [_clean_cell(c) for c in (tables[0].get("cells") or [[]])[0]]
            page_basis = inspect_accounting_basis(
                page.text,
                first_headers,
                title=identity.title,
                report_period=identity.report_period,
                document_declares_rmb=declares_rmb,
                inherited_basis=prev_table_basis,
            )
            basis_checks.append(page_basis)
            prev_table_basis = page_basis if page_basis.unit_scale != "unknown" else prev_table_basis
        else:
            prev_table_basis = None

        page_alerts = detect_unclear_amounts(
            document.id,
            page.number,
            tables,
            page_text=page.text,
            page_warnings=rec.get("warnings") or [],
            basis=page_basis,
        )
        for alert in page_alerts:
            unclear_alerts.append(alert)
            if alert.needs_docling_fallback:
                difficult_pages.add(page.number)

    sorted_difficult = tuple(sorted(difficult_pages))
    if use_docling and pdf_path is not None:
        fallback = docling_fallback or DoclingPageFallback()
        recovered, docling_report = fallback.recover_pages(Path(pdf_path), sorted_difficult)
        for page_no, rdata in recovered.items():
            existing = pages_data.setdefault(page_no, {"text": "", "tables": [], "blocks": [], "warnings": []})
            if rdata.get("text") and not existing["text"].strip():
                existing["text"] = rdata["text"]
            if rdata.get("tables"):
                existing["tables"] = [*existing["tables"], *rdata["tables"]]
    else:
        docling_report = DoclingFallbackReport(
            available=False,
            pending_pages=sorted_difficult,
            detail="本次未启用 Docling 补识别，困难页已保留标记。",
        )

    headline_anchors, headline_basis = locate_headline_financial_metrics(
        identity, pages_data, document_declares_rmb=declares_rmb
    )
    forecast_anchors, forecast_basis = locate_broker_forecast_tables(
        identity, pages_data, document=document, document_declares_rmb=declares_rmb
    )
    segment_anchors, seg_basis = locate_segment_margin_tables(
        identity, pages_data, document_declares_rmb=declares_rmb
    )
    explanation_anchors = locate_management_explanations(
        document,
        query=explanation_query,
        pages_data=pages_data,
        stock_code=stock_code,
    )
    all_anchors = tuple([*headline_anchors, *forecast_anchors, *segment_anchors, *explanation_anchors])
    all_basis = tuple([*basis_checks, *headline_basis, *forecast_basis, *seg_basis])

    bundle = DocumentEvidenceBundle(
        original=identity,
        anchors=all_anchors,
        unclear_amounts=tuple(unclear_alerts),
        basis_checks=all_basis,
        difficult_pages=sorted_difficult,
        docling_report=docling_report,
    )
    if auto_review:
        from .evidence_review import run_post_pdf_review

        calls_target = review_calls_dir or (Path(reading_dir) / "review-subagent-calls")
        review = run_post_pdf_review(
            bundle,
            document,
            reading_dir=Path(reading_dir),
            receipt=receipt,
            packet_pages=packet_pages,
            use_subagent=use_review_subagent,
            review_provider=review_provider,
            review_subagent=review_subagent,
            calls_dir=calls_target,
        )
        bundle = bundle.model_copy(update={"review": review.model_dump(mode="json")})
    return bundle


def build_document_evidence_bundle(
    pdf_path: Path,
    metadata: DocumentMeta,
    *,
    reading_dir: Path | None = None,
    stock_code: str = "",
    explanation_query: str = "",
    use_docling: bool = True,
    docling_fallback: DoclingPageFallback | None = None,
    auto_review: bool = True,
    use_review_subagent: bool = True,
    review_provider: Any = None,
    review_subagent: Any = None,
    review_calls_dir: Path | None = None,
) -> tuple[Document, ReadingReceipt, DocumentEvidenceBundle]:
    """End-to-end Step 3 indexer: pdfplumber -> Docling on difficult pages -> auto sub-agent review."""
    pdf_path = Path(pdf_path)
    cleanup_dir: tempfile.TemporaryDirectory[str] | None = None
    if reading_dir is None:
        cleanup_dir = tempfile.TemporaryDirectory(prefix="vp-reading-")
        target_dir = Path(cleanup_dir.name)
    else:
        target_dir = Path(reading_dir)

    try:
        document, receipt = read_document(pdf_path, metadata, target_dir)
        bundle = build_evidence_bundle_from_reading(
            document,
            receipt,
            target_dir,
            pdf_path=pdf_path,
            stock_code=stock_code,
            explanation_query=explanation_query,
            use_docling=use_docling,
            docling_fallback=docling_fallback,
            auto_review=auto_review,
            use_review_subagent=use_review_subagent,
            review_provider=review_provider,
            review_subagent=review_subagent,
            review_calls_dir=review_calls_dir,
        )
        return document, receipt, bundle
    finally:
        if cleanup_dir is not None:
            cleanup_dir.cleanup()
