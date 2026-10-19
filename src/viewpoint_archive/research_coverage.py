"""Inspectable table/image coverage and bounded, source-replayed financial additions.

Reading tables retain raw strings and empty slots. Images are review targets, never
OCR results. Supplemental amounts have a separate rule identity from frozen v5.
Historical publication eligibility remains the caller's existing responsibility.
"""
from __future__ import annotations

import gzip
import hashlib
import io
import json
import math
import re
from pathlib import Path
from typing import Literal

import pypdfium2

from viewpoint_archive._financial_pdf import MAX_PDF_BYTES, BBox
from viewpoint_archive.domain import Record
from viewpoint_archive.pdf_reading import load_reading_record, verify_packet


def _digest(value) -> str:
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True,
        separators=(",", ":"), allow_nan=False).encode()).hexdigest()


def _source(path: Path, expected: str) -> bytes:
    if not re.fullmatch(r"[0-9a-f]{64}", expected):
        raise ValueError("原件散列格式无效")
    with Path(path).open("rb") as stream:
        data = stream.read(MAX_PDF_BYTES + 1)
    if (len(data) > MAX_PDF_BYTES or not data.startswith(b"%PDF-")
            or hashlib.sha256(data).hexdigest() != expected):
        raise ValueError("原PDF超过上限、格式无效或与阅读来源不符")
    return data


def _bbox(value, width, height, *, allow_bleed=False) -> BBox:
    box = tuple(float(x) for x in value)
    if (len(box) != 4 or not all(math.isfinite(x) for x in box)
            or not box[0] <= box[2] or not box[1] <= box[3]
            or (not allow_bleed and (not 0 <= box[0] <= box[2] <= width + 1
                                    or not 0 <= box[1] <= box[3] <= height + 1))
            or (allow_bleed and (box[2] <= 0 or box[3] <= 0 or box[0] >= width or box[1] >= height))):
        raise ValueError("阅读对象坐标越界或无效")
    return box


class NativeTableCoverage(Record):
    id: str
    physical_page: int
    bbox: BBox
    nearby_title: str
    cells: tuple[tuple[str | None, ...], ...] | None
    cell_bboxes: tuple[tuple[BBox | None, ...], ...]
    numeric_text_cells: int
    data_readability: Literal["native_text_slots", "unread_table"]
    requires_visual_review: Literal[True] = True
    financial_meaning: Literal["not_inferred"] = "not_inferred"


class VisualReviewTarget(Record):
    id: str
    physical_page: int
    bbox: BBox
    nearby_title: str
    nearby_text: str
    reason: str
    origin: Literal["image_warning", "chart_caption", "ocr_page"]
    native_text_in_region: str
    data_readability: Literal["text_present_unmapped", "image_only"]
    requires_visual_review: Literal[True] = True
    extracted_chart_values: tuple = ()
    review_checks: tuple[str, ...] = ("核对标题、坐标轴、图例、单位与期间。",
        "核对图像数值及文字层是否对应；未通过复核前不得当作财务观测。")


class ResearchCoverage(Record):
    schema_version: Literal["research-coverage-v1"] = "research-coverage-v1"
    source_sha256: str
    packet_sha256: str
    document_id: str
    rules_sha256: str
    pages: int
    tables: tuple[NativeTableCoverage, ...]
    visual_targets: tuple[VisualReviewTarget, ...]
    warning_pages: tuple[int, ...]
    project_model_calls: Literal[0] = 0
    scope: str = "覆盖全部阅读包物理页的原生表格及已记录的大图像；不代表图像理解或财务含义确认。"


def _nearby(page, box):
    blocks = page["blocks"]
    before = [b for b in blocks if b["bbox"][1] < box[1] and b["text"].strip()]
    # Keep the closest text as evidence even if it is a caption rather than a semantic title.
    nearby = sorted(before, key=lambda b: (b["bbox"][3], b["bbox"][0]))[-3:]
    return "\n".join(b["text"] for b in nearby)[-700:]


def build_research_coverage(pdf_path: Path, reading_directory: Path, *,
                            expected_sha256: str | None = None) -> ResearchCoverage:
    """Verify the source and complete packet, then index every native table/image warning."""
    document, receipt = load_reading_record(reading_directory)
    if expected_sha256 is not None and expected_sha256 != receipt.source_sha256:
        raise ValueError("阅读包与所选财报来源不符")
    _source(pdf_path, receipt.source_sha256)
    packet = verify_packet(reading_directory, receipt)
    tables, visuals, warning_pages = [], [], []
    count, header, summary = 0, None, None
    with gzip.open(packet, "rt", encoding="utf-8") as stream:
        for line in stream:
            page = json.loads(line)
            kind = page.get("kind")
            if kind == "header" and count == 0 and header is None:
                header = page
                if page.get("source_sha256") != receipt.source_sha256:
                    raise ValueError("阅读包头的原件标识不符")
                continue
            if kind == "summary" and summary is None:
                summary = page
                continue
            if kind != "page" or header is None or summary is not None:
                raise ValueError("阅读包记录顺序无效")
            count += 1
            if (page["physical_page"] != count or count > receipt.pages
                    or page["text"] != document.pages[count - 1].text):
                raise ValueError("阅读包物理页或全文不符")
            if page["warnings"]:
                warning_pages.append(count)
            for index, table in enumerate(page["tables"]):
                box = _bbox(table["bbox"], page["width"], page["height"])
                cells = table["cells"]
                geometries = tuple(tuple(None if b is None else _bbox(b, page["width"], page["height"])
                                         for b in row) for row in table["cell_bboxes"])
                if cells is not None:
                    if (len(cells) != len(geometries)
                            or any(len(a) != len(b) for a, b in zip(cells, geometries, strict=True))
                            or any(c is not None and not isinstance(c, str) for row in cells for c in row)):
                        raise ValueError("表格原串与格槽形状不符")
                identity = {"source": receipt.source_sha256, "packet": receipt.packet_sha256,
                            "page": count, "table": index, "bbox": box}
                tables.append(NativeTableCoverage(id="reading-table-" + _digest(identity),
                    physical_page=count, bbox=box, nearby_title=_nearby(page, box), cells=cells,
                    cell_bboxes=geometries, numeric_text_cells=sum(bool(re.search(r"\d", c or ""))
                        for row in cells or () for c in row),
                    data_readability="native_text_slots" if cells is not None else "unread_table"))
            for index, warning in enumerate(page["warnings"]):
                if warning["code"] not in {"image_region_needs_review", "needs_ocr"}:
                    continue
                box = _bbox(warning.get("bbox", (0, 0, page["width"], page["height"])),
                            page["width"], page["height"], allow_bleed=True)
                inside = [b["text"] for b in page["blocks"]
                          if box[0] <= (b["bbox"][0] + b["bbox"][2]) / 2 <= box[2]
                          and box[1] <= (b["bbox"][1] + b["bbox"][3]) / 2 <= box[3]]
                text = "\n".join(inside)
                visuals.append(VisualReviewTarget(id="reading-visual-" + _digest({
                    "source": receipt.source_sha256, "packet": receipt.packet_sha256,
                    "page": count, "warning": index, "bbox": box}), physical_page=count, bbox=box,
                    nearby_title=_nearby(page, box), nearby_text=page["text"][:1200],
                    reason=warning["detail"], origin="image_warning" if warning["code"] ==
                        "image_region_needs_review" else "ocr_page", native_text_in_region=text,
                    data_readability="text_present_unmapped" if text.strip() else "image_only"))
            # Vector charts can have a readable caption and no large raster image warning.
            # The known geometry is the caption; the whole physical page is the review extent.
            for index, block in enumerate(page["blocks"]):
                if not re.match(r"^图(?:表)?\s*\d+\s*[：:、.]", block["text"].strip()):
                    continue
                box = (0.0, 0.0, float(page["width"]), float(page["height"]))
                visuals.append(VisualReviewTarget(id="reading-visual-" + _digest({
                    "source": receipt.source_sha256, "packet": receipt.packet_sha256,
                    "page": count, "caption_block": index}), physical_page=count, bbox=box,
                    nearby_title=block["text"], nearby_text=page["text"][:1200],
                    reason="原生图表标题线索；整页作为待核范围，未识别图形数值。", origin="chart_caption",
                    native_text_in_region=page["text"], data_readability="text_present_unmapped"))
    if (count != receipt.pages or summary is None or summary["counts"]["pages"] != count
            or summary["text_sha256"] != receipt.text_sha256):
        raise ValueError("完整阅读包页数或全文摘要不符")
    _source(pdf_path, receipt.source_sha256)
    return ResearchCoverage(source_sha256=receipt.source_sha256, packet_sha256=receipt.packet_sha256,
        document_id=document.id, rules_sha256=hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
        pages=count, tables=tuple(tables), visual_targets=tuple(visuals),
        warning_pages=tuple(warning_pages))


def search_native_tables(coverage: ResearchCoverage, query: str, *, limit: int = 20
                         ) -> tuple[NativeTableCoverage, ...]:
    """Bounded deterministic retrieval; query matches raw cell strings and nearby text."""
    if not 1 <= limit <= 50 or not query.strip():
        raise ValueError("检索须有关键词且结果上限为1至50")
    terms = tuple(re.sub(r"\s+", "", q) for q in query.split() if q)
    ranked = []
    for table in coverage.tables:
        text = re.sub(r"\s+", "", table.nearby_title + "\n" + "\n".join(
            "\t".join(c or "" for c in row) for row in table.cells or ()))
        score = sum(term in text for term in terms)
        if score:
            ranked.append((-score, table.physical_page, table.bbox[1], table.id, table))
    return tuple(row[-1] for row in sorted(ranked, key=lambda row: row[:-1])[:limit])


def preview_coverage_item(pdf_path: Path, coverage: ResearchCoverage, item_id: str) -> bytes:
    """Render the item's complete physical page after fresh original-byte verification."""
    candidates = [x for x in (*coverage.tables, *coverage.visual_targets) if x.id == item_id]
    if len(candidates) != 1:
        raise ValueError("覆盖对象不存在或不唯一")
    data = _source(pdf_path, coverage.source_sha256)
    with pypdfium2.PdfDocument(data) as pdf:
        if len(pdf) != coverage.pages:
            raise ValueError("原PDF物理页数与覆盖记录不符")
        page = pdf[candidates[0].physical_page - 1]
        bitmap = page.render(scale=1.2)
        try:
            output = io.BytesIO()
            bitmap.to_pil().save(output, format="PNG")
            return output.getvalue()
        finally:
            bitmap.close()
            page.close()


# Imported here to keep raw reading coverage usable independently of financial interpretation.
from viewpoint_archive._research_financial import supplemental_financial_values  # noqa: E402,F401
