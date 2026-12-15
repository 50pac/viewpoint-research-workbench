"""Pydantic-validated clickable evidence anchors bridging PDF originals, tables, and quotes.

Every anchor binds back to an immutable PDF fingerprint (SHA256), verifiable
publication date, file version, physical page, and either table/cell coordinates
or verified character offsets. Unclear amounts always identify their exact page
and field name instead of guessing values.
"""
from __future__ import annotations

import hashlib
import json
import math
import re
from typing import Any, Literal
from urllib.parse import parse_qs, urlsplit

from pydantic import Field, model_validator

from .domain import Document, Record, VerifiedQuote, verify_quote
from .temporal_material_plan import REVISION_PATTERN, filing_period

BBox = tuple[float, float, float, float]
AnchorKind = Literal[
    "table_cell",
    "table_region",
    "quote_sentence",
    "segment_margin_table",
    "management_explanation",
]
ParserEngine = Literal["pdfplumber", "docling_fallback", "existing_proof"]
_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
_RESTATE_RE = re.compile(r"追溯调整|重述|更正后|修订后|更新后")
_CODE_RE = re.compile(r"(?<!\d)(\d{6})(?!\d)")


def _check_bbox(bbox: BBox) -> None:
    if len(bbox) != 4 or not all(math.isfinite(v) for v in bbox) or bbox[0] > bbox[2] or bbox[1] > bbox[3]:
        raise ValueError("PDF 坐标必须为 4 个有限数值且满足 x0<=x1, y0<=y1")


def _stable_id(prefix: str, payload: dict[str, Any]) -> str:
    encoded = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return f"{prefix}-" + hashlib.sha256(encoded.encode("utf-8")).hexdigest()[:24]


class OriginalIdentity(Record):
    """Frozen source identity for an archived PDF original."""

    document_id: str = Field(min_length=1)
    source_sha256: str
    text_sha256: str = ""
    company: str = Field(min_length=1)
    stock_code: str = ""
    title: str = Field(min_length=1)
    kind: Literal["disclosure", "report"]
    report_period: str = ""
    verifiable_published_at: str = ""
    date_note: str = ""
    date_conflict: bool = False
    file_version: Literal["initial", "revised", "restated", "unknown"] = "unknown"
    version_note: str = ""
    source_url: str = ""

    @model_validator(mode="after")
    def _validate_identity(self) -> OriginalIdentity:
        if not _SHA256_RE.fullmatch(self.source_sha256):
            raise ValueError("原件指纹 source_sha256 必须是 64 位小写十六进制 SHA256")
        if self.date_conflict and self.verifiable_published_at:
            raise ValueError("存在日期冲突的原件不得标记为已核实公开日")
        return self


class AccountingBasisCheck(Record):
    """Structured audit of currency/unit, entity scope, period basis, and restatement."""

    currency: Literal["CNY", "USD", "HKD", "EUR", "unknown"] = "unknown"
    unit_scale: Literal["元", "千元", "万元", "百万元", "亿元", "unknown"] = "unknown"
    entity_scope: Literal["consolidated", "parent_company", "segment", "unknown"] = "unknown"
    period_basis: Literal["single_quarter", "cumulative", "annual", "point_in_time", "unknown"] = "unknown"
    restatement_status: Literal["unadjusted", "adjusted", "restated", "not_stated"] = "not_stated"
    verified: bool = False
    issues: tuple[str, ...] = ()

    @model_validator(mode="after")
    def _validate_basis(self) -> AccountingBasisCheck:
        if self.verified and (self.currency != "CNY" or self.unit_scale == "unknown"):
            raise ValueError("已核验口径必须明确人民币币种与金额单位")
        return self


class TableCoordinate(Record):
    """Exact physical-page table and optional cell coordinates inside a PDF."""

    physical_page: int = Field(ge=1)
    table_index: int = Field(ge=0)
    table_id: str = ""
    row: int | None = Field(default=None, ge=0)
    col: int | None = Field(default=None, ge=0)
    bbox: BBox
    row_label: str = ""
    column_header: str = ""

    @model_validator(mode="after")
    def _validate_coord(self) -> TableCoordinate:
        _check_bbox(self.bbox)
        return self


class TextSpanLocation(Record):
    """Exact character span (and optional bounding box) inside a PDF physical page."""

    physical_page: int = Field(ge=1)
    start: int = Field(ge=0)
    end: int = Field(gt=0)
    bbox: BBox | None = None

    @model_validator(mode="after")
    def _validate_span(self) -> TextSpanLocation:
        if self.start >= self.end:
            raise ValueError("原文引句起止偏移必须满足 start < end")
        if self.bbox is not None:
            _check_bbox(self.bbox)
        return self


class UnclearAmountAlert(Record):
    """Explicit alert identifying exact page & field when an amount cannot be reliably read."""

    alert_id: str = Field(min_length=1)
    document_id: str = Field(min_length=1)
    physical_page: int = Field(ge=1)
    field_name: str = Field(min_length=1)
    raw_text: str = ""
    reason: str = Field(min_length=1)
    table_id: str = ""
    row: int | None = Field(default=None, ge=0)
    col: int | None = Field(default=None, ge=0)
    bbox: BBox | None = None
    needs_docling_fallback: bool = False

    @model_validator(mode="after")
    def _validate_alert(self) -> UnclearAmountAlert:
        if self.bbox is not None:
            _check_bbox(self.bbox)
        return self


class ClickableEvidenceAnchor(Record):
    """Single clickable evidence link pointing to an exact table cell/region or quote sentence."""

    anchor_id: str = Field(min_length=1)
    label: str = Field(min_length=1)
    anchor_kind: AnchorKind
    original: OriginalIdentity
    physical_page: int = Field(ge=1)
    table_coord: TableCoordinate | None = None
    text_span: TextSpanLocation | None = None
    exact_text: str = Field(min_length=1)
    basis: AccountingBasisCheck | None = None
    parser_engine: ParserEngine = "pdfplumber"
    click_target: str = Field(min_length=1)

    @model_validator(mode="after")
    def _validate_anchor(self) -> ClickableEvidenceAnchor:
        table_kinds = {"table_cell", "table_region", "segment_margin_table"}
        quote_kinds = {"quote_sentence", "management_explanation"}
        if self.anchor_kind in table_kinds:
            if self.table_coord is None:
                raise ValueError("表格类证据锚点必须包含 table_coord 坐标")
            if self.table_coord.physical_page != self.physical_page:
                raise ValueError("表格坐标页码与证据锚点页码不一致")
        if self.anchor_kind in quote_kinds:
            if self.text_span is None:
                raise ValueError("引句类证据锚点必须包含 text_span 原文位置")
            if self.text_span.physical_page != self.physical_page:
                raise ValueError("引句位置页码与证据锚点页码不一致")
        expected_prefix = f"evidence://{self.original.document_id}#page={self.physical_page}"
        if not self.click_target.startswith(expected_prefix):
            raise ValueError("click_target 必须指向同一文档与物理页")
        return self


class DoclingFallbackReport(Record):
    """Status summary of page-scoped Docling fallback on difficult pages."""

    available: bool
    attempted_pages: tuple[int, ...] = ()
    recovered_pages: tuple[int, ...] = ()
    pending_pages: tuple[int, ...] = ()
    detail: str = ""


class DocumentEvidenceBundle(Record):
    """Validated bundle of clickable anchors, basis checks, unclear-amount alerts, and review."""

    schema_version: Literal["clickable-evidence-v1"] = "clickable-evidence-v1"
    original: OriginalIdentity
    anchors: tuple[ClickableEvidenceAnchor, ...] = ()
    unclear_amounts: tuple[UnclearAmountAlert, ...] = ()
    basis_checks: tuple[AccountingBasisCheck, ...] = ()
    difficult_pages: tuple[int, ...] = ()
    docling_report: DoclingFallbackReport
    review: dict[str, Any] | None = None


def build_click_target(
    document_id: str,
    physical_page: int,
    *,
    table_coord: TableCoordinate | None = None,
    text_span: TextSpanLocation | None = None,
) -> str:
    """Build a deterministic URI fragment usable by UI viewers and PDF jump links."""
    parts = [f"page={physical_page}"]
    if table_coord is not None:
        parts.append(f"table={table_coord.table_index}")
        if table_coord.row is not None:
            parts.append(f"row={table_coord.row}")
        if table_coord.col is not None:
            parts.append(f"col={table_coord.col}")
        bbox = ",".join(f"{v:.1f}" for v in table_coord.bbox)
        parts.append(f"bbox={bbox}")
    elif text_span is not None:
        parts.append(f"span={text_span.start}-{text_span.end}")
        if text_span.bbox is not None:
            bbox = ",".join(f"{v:.1f}" for v in text_span.bbox)
            parts.append(f"bbox={bbox}")
    return f"evidence://{document_id}#" + "&".join(parts)


def parse_click_target(uri: str) -> dict[str, Any]:
    """Decode a clickable evidence URI back into document id, page, and coordinates."""
    parsed = urlsplit(str(uri or "").strip())
    if parsed.scheme != "evidence" or not parsed.netloc:
        raise ValueError("无效的证据跳转链接")
    qs = parse_qs(parsed.fragment, strict_parsing=False)
    if "page" not in qs:
        raise ValueError("证据跳转链接缺少物理页码")
    result: dict[str, Any] = {
        "document_id": parsed.netloc,
        "physical_page": int(qs["page"][0]),
    }
    for key in ("table", "row", "col"):
        if key in qs:
            result[key] = int(qs[key][0])
    if "span" in qs and "-" in qs["span"][0]:
        start_s, end_s = qs["span"][0].split("-", 1)
        result["start"], result["end"] = int(start_s), int(end_s)
    if "bbox" in qs:
        coords = tuple(float(part) for part in qs["bbox"][0].split(","))
        if len(coords) == 4:
            result["bbox"] = coords
    return result


def infer_file_version(title: str, page_text: str = "") -> tuple[Literal["initial", "revised", "restated", "unknown"], str]:
    """Classify filing version (initial vs revised/restated) from title and opening text."""
    title_text = str(title or "")
    combined = title_text + "\n" + str(page_text or "")[:1500]
    if "追溯调整" in combined or "重述" in title_text:
        return "restated", "原文包含重述或追溯调整标识"
    if REVISION_PATTERN.search(title_text) or _RESTATE_RE.search(title_text):
        return "revised", "标题含修订／更新／更正标识"
    if title_text.strip():
        return "initial", "按正本初版归档"
    return "unknown", "未识别文件版本"


def original_identity_from_document(document: Document, *, stock_code: str = "") -> OriginalIdentity:
    """Project an archived Document into a Pydantic-validated OriginalIdentity."""
    meta = document.meta
    first_page = document.pages[0].text if document.pages else ""
    period = filing_period(meta.title, "") or filing_period(first_page[:600], "")
    if isinstance(period, tuple) and len(period) == 2:
        period_str = f"{period[0]}{period[1]}"
    else:
        m_code = re.search(r"(20\d{2})(FY|H1|Q1|Q3)", meta.title, re.I)
        period_str = f"{m_code.group(1)}{m_code.group(2).upper()}" if m_code else ""
    code = stock_code.strip()
    if not code:
        for text in (meta.source_url, meta.title, first_page[:1200]):
            match = _CODE_RE.search(str(text or ""))
            if match:
                code = match.group(1)
                break
    version, version_note = infer_file_version(meta.title, first_page)
    verifiable_date = "" if meta.date_conflict or meta.published_at is None else meta.published_at.isoformat()
    return OriginalIdentity(
        document_id=document.id,
        source_sha256=document.sha256,
        text_sha256=document.text_sha256,
        company=meta.company,
        stock_code=code,
        title=meta.title,
        kind=meta.kind,
        report_period=period_str,
        verifiable_published_at=verifiable_date,
        date_note=meta.date_note,
        date_conflict=meta.date_conflict,
        file_version=version,
        version_note=version_note,
        source_url=meta.source_url,
    )


def make_table_anchor(
    original: OriginalIdentity,
    *,
    label: str,
    table_coord: TableCoordinate,
    exact_text: str,
    anchor_kind: Literal["table_cell", "table_region", "segment_margin_table"] = "table_cell",
    basis: AccountingBasisCheck | None = None,
    parser_engine: ParserEngine = "pdfplumber",
) -> ClickableEvidenceAnchor:
    """Create a validated clickable anchor pointing to a PDF table or table cell."""
    target = build_click_target(original.document_id, table_coord.physical_page, table_coord=table_coord)
    anchor_id = _stable_id("anchor", {
        "doc": original.document_id,
        "sha": original.source_sha256,
        "kind": anchor_kind,
        "target": target,
        "text": exact_text[:120],
    })
    return ClickableEvidenceAnchor(
        anchor_id=anchor_id,
        label=label,
        anchor_kind=anchor_kind,
        original=original,
        physical_page=table_coord.physical_page,
        table_coord=table_coord,
        text_span=None,
        exact_text=exact_text,
        basis=basis,
        parser_engine=parser_engine,
        click_target=target,
    )


def make_quote_anchor(
    original: OriginalIdentity,
    *,
    label: str,
    text_span: TextSpanLocation,
    exact_text: str,
    anchor_kind: Literal["quote_sentence", "management_explanation"] = "quote_sentence",
    basis: AccountingBasisCheck | None = None,
    parser_engine: ParserEngine = "pdfplumber",
) -> ClickableEvidenceAnchor:
    """Create a validated clickable anchor pointing to an exact verified sentence/quote."""
    target = build_click_target(original.document_id, text_span.physical_page, text_span=text_span)
    anchor_id = _stable_id("anchor", {
        "doc": original.document_id,
        "sha": original.source_sha256,
        "kind": anchor_kind,
        "target": target,
        "text": exact_text[:120],
    })
    return ClickableEvidenceAnchor(
        anchor_id=anchor_id,
        label=label,
        anchor_kind=anchor_kind,
        original=original,
        physical_page=text_span.physical_page,
        table_coord=None,
        text_span=text_span,
        exact_text=exact_text,
        basis=basis,
        parser_engine=parser_engine,
        click_target=target,
    )


def anchor_from_verified_quote(
    verified: VerifiedQuote,
    document: Document,
    *,
    label: str = "看研报原句",
    anchor_kind: Literal["quote_sentence", "management_explanation"] = "quote_sentence",
    bbox: BBox | None = None,
    stock_code: str = "",
) -> ClickableEvidenceAnchor:
    """Bridge an existing VerifiedQuote record into a ClickableEvidenceAnchor."""
    if verified.document_id != document.id or verified.source_sha256 != document.sha256:
        raise ValueError("引文记录与当前原件指纹不符")
    identity = original_identity_from_document(document, stock_code=stock_code)
    span = TextSpanLocation(
        physical_page=verified.page,
        start=verified.start,
        end=verified.end,
        bbox=bbox,
    )
    return make_quote_anchor(
        identity,
        label=label,
        text_span=span,
        exact_text=verified.text,
        anchor_kind=anchor_kind,
        parser_engine="existing_proof",
    )


def anchor_from_financial_region(
    region: Any,
    document: Document,
    *,
    label: str,
    table_index: int = 0,
    row: int | None = None,
    col: int | None = None,
    row_label: str = "",
    column_header: str = "",
    basis: AccountingBasisCheck | None = None,
    stock_code: str = "",
) -> ClickableEvidenceAnchor:
    """Bridge an existing _financial_pdf.Region (cell) into a ClickableEvidenceAnchor."""
    identity = original_identity_from_document(document, stock_code=stock_code)
    coord = TableCoordinate(
        physical_page=int(region.physical_page),
        table_index=table_index,
        table_id=str(region.table_id or region.id),
        row=row,
        col=col,
        bbox=tuple(float(v) for v in region.bbox),
        row_label=row_label,
        column_header=column_header,
    )
    return make_table_anchor(
        identity,
        label=label,
        table_coord=coord,
        exact_text=str(region.exact_text),
        anchor_kind="table_cell",
        basis=basis,
        parser_engine="existing_proof",
    )


def format_clickable_anchor(anchor: ClickableEvidenceAnchor) -> str:
    """Render a compact Chinese citation label suitable for UI chips and reports."""
    period = anchor.original.report_period or anchor.original.title
    loc = f"P{anchor.physical_page}"
    if anchor.table_coord is not None:
        if anchor.table_coord.row is not None and anchor.table_coord.col is not None:
            loc += f" 表{anchor.table_coord.table_index + 1} R{anchor.table_coord.row + 1}C{anchor.table_coord.col + 1}"
        else:
            loc += f" 表{anchor.table_coord.table_index + 1}"
    return f"{anchor.label}（{period} {loc}）"


def resolve_clickable_anchor(
    anchor_or_uri: ClickableEvidenceAnchor | str,
    document: Document,
    *,
    reading_dir: Any = None,
    receipt: Any = None,
    context_chars: int = 120,
) -> dict[str, Any]:
    """Resolve a clickable anchor or evidence:// URI back to original table cells or quote context."""
    from pathlib import Path

    from .domain import Quote
    from .pdf_reading import packet_page

    if isinstance(anchor_or_uri, ClickableEvidenceAnchor):
        uri = anchor_or_uri.click_target
        if anchor_or_uri.original.source_sha256 != document.sha256:
            raise ValueError("证据锚点原件指纹与当前文档不一致，拒绝解析")
        expected_text = anchor_or_uri.exact_text
        label = anchor_or_uri.label
    else:
        uri = str(anchor_or_uri)
        expected_text = ""
        label = ""

    parsed = parse_click_target(uri)
    if parsed["document_id"] != document.id:
        raise ValueError("证据链接指向的文档编号与当前文档不符")
    page_no = parsed["physical_page"]
    page_obj = next((p for p in document.pages if p.number == page_no), None)
    if page_obj is None:
        raise ValueError(f"文档中不存在物理页 {page_no}")

    result: dict[str, Any] = {
        "document_id": document.id,
        "source_sha256": document.sha256,
        "title": document.meta.title,
        "physical_page": page_no,
        "label": label,
        "click_target": uri,
        "bbox": parsed.get("bbox"),
    }

    if "table" in parsed:
        table_idx = parsed["table"]
        result["kind"] = "table"
        result["table_index"] = table_idx
        result["row"] = parsed.get("row")
        result["col"] = parsed.get("col")
        if reading_dir is not None and receipt is not None:
            rec = packet_page(Path(reading_dir), receipt, page_no)
            tables = rec.get("tables") or []
            if 0 <= table_idx < len(tables):
                tbl = tables[table_idx]
                result["table_cells"] = tbl.get("cells") or []
                result["table_bbox"] = tbl.get("bbox")
                r, c = parsed.get("row"), parsed.get("col")
                if r is not None and c is not None and r < len(result["table_cells"]) and c < len(result["table_cells"][r]):
                    result["cell_value"] = result["table_cells"][r][c]
        if expected_text:
            result["exact_text"] = expected_text
        return result

    result["kind"] = "quote"
    text = page_obj.text
    if "start" in parsed and "end" in parsed:
        start, end = parsed["start"], parsed["end"]
        if not (0 <= start < end <= len(text)):
            raise ValueError("引句字符偏移超出当前物理页文本范围")
        matched = text[start:end]
        result["start"] = start
        result["end"] = end
        result["matched_text"] = matched
        result["context_before"] = text[max(0, start - context_chars):start]
        result["context_after"] = text[end:min(len(text), end + context_chars)]
        if expected_text:
            verify_quote(Quote(document_id=document.id, page=page_no, text=expected_text), {document.id: document})
    return result
