"""Capture original PDF geometry without assigning financial meaning."""

from __future__ import annotations

import hashlib
import json
import math
import re
from pathlib import Path
from typing import Literal

import pdfplumber
from pydantic import Field, model_validator

from viewpoint_archive.domain import Record
from viewpoint_archive.limits import MAX_FILE_BYTES, MAX_PDF_PAGES, hash_file

MAX_PDF_BYTES = MAX_FILE_BYTES
MAX_CAPTURE_PAGES = 16
_VERSION = "0.11.10"
_TABLE_SETTINGS = {"vertical_strategy": "lines", "horizontal_strategy": "lines"}
_TEXT_SETTINGS = {
    "cell": {"x_tolerance": 3, "y_tolerance": 3},
    "line": {"x_tolerance": 3, "y_tolerance": 3, "strip": False, "return_chars": False},
}
BBox = tuple[float, float, float, float]


def _encoded(value: object) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)


def _digest(value: object) -> str:
    return hashlib.sha256(_encoded(value).encode("utf-8")).hexdigest()


class ParserRecipe(Record):
    parser: Literal["pdfplumber"] = "pdfplumber"
    version: Literal["0.11.10"] = "0.11.10"
    table_settings_json: str
    text_settings_json: str
    geometry_tolerance_pt: float = Field(ge=0, allow_inf_nan=False)
    recipe_sha256: str


class Region(Record):
    id: str
    physical_page: int = Field(ge=1, strict=True)
    bbox: BBox
    table_id: str | None
    kind: Literal["cell", "line"]
    exact_text: str

    @model_validator(mode="after")
    def _check_location(self) -> Region:
        _check_bbox(self.bbox)
        if (self.kind == "cell") != (self.table_id is not None):
            raise ValueError("单元格必须关联表格，页内原文行不得关联表格")
        return self


class Table(Record):
    id: str
    physical_page: int = Field(ge=1, strict=True)
    bbox: BBox
    grid: tuple[tuple[str | None, ...], ...]

    @model_validator(mode="after")
    def _check_grid(self) -> Table:
        _check_bbox(self.bbox)
        if not self.grid or not self.grid[0] or len({len(row) for row in self.grid}) != 1:
            raise ValueError("表格必须保留非空矩形格槽")
        return self


class CapturedPage(Record):
    physical_page: int = Field(ge=1, strict=True)
    width: float = Field(gt=0, allow_inf_nan=False)
    height: float = Field(gt=0, allow_inf_nan=False)
    rotation: int = Field(strict=True)
    state: Literal["text", "needs_ocr"]
    tables: tuple[Table, ...]
    regions: tuple[Region, ...]


class PdfEvidence(Record):
    pdf_sha256: str
    recipe: ParserRecipe
    pages: tuple[CapturedPage, ...]


def _check_bbox(bbox: BBox) -> None:
    if not all(math.isfinite(v) for v in bbox) or bbox[0] > bbox[2] or bbox[1] > bbox[3]:
        raise ValueError("PDF 坐标必须有限且按 x0/top/x1/bottom 排列")


def _recipe() -> ParserRecipe:
    fields = {
        "parser": "pdfplumber", "version": _VERSION,
        "table_settings_json": _encoded(_TABLE_SETTINGS),
        "text_settings_json": _encoded(_TEXT_SETTINGS), "geometry_tolerance_pt": 0.5,
    }
    return ParserRecipe(**fields, recipe_sha256=_digest(fields))


def _identity(kind: str, digest: str, recipe: ParserRecipe, fields: dict) -> str:
    return f"{kind}-" + _digest({"pdf_sha256": digest, "recipe_sha256": recipe.recipe_sha256, **fields})


def _region(digest: str, recipe: ParserRecipe, **fields) -> Region:
    return Region(id=_identity("region", digest, recipe, fields), **fields)


def _selected_pages(pages: tuple[int, ...]) -> tuple[int, ...]:
    if not isinstance(pages, tuple) or not 1 <= len(pages) <= MAX_CAPTURE_PAGES:
        raise ValueError(f"须指定 1 至 {MAX_CAPTURE_PAGES} 个物理页")
    if any(type(p) is not int or p < 1 for p in pages) or len(set(pages)) != len(pages):
        raise ValueError("物理页须为正整数且不得重复")
    return tuple(sorted(pages))


def capture_pdf(path: Path, *, expected_sha256: str, pages: tuple[int, ...]) -> PdfEvidence:
    """Capture selected physical pages in displayed-page x0/top/x1/bottom points."""
    selected = _selected_pages(pages)
    if pdfplumber.__version__ != _VERSION:
        raise ValueError(f"PDF 解析器版本必须为 {_VERSION}")
    if not isinstance(expected_sha256, str) or not re.fullmatch(r"[0-9a-f]{64}", expected_sha256):
        raise ValueError("原件 SHA256 格式无效")
    with Path(path).open("rb") as source:
        header = source.read(5)
    if Path(path).stat().st_size > MAX_PDF_BYTES:
        raise ValueError("PDF 超过 200 MB 上限")
    if header != b"%PDF-":
        raise ValueError("文件缺少 PDF 文件头")
    digest = hash_file(path)
    if digest != expected_sha256:
        raise ValueError("原件 SHA256 不符")
    recipe = _recipe()
    captured = []
    try:
        with pdfplumber.open(path) as pdf:
            if not 1 <= len(pdf.pages) <= MAX_PDF_PAGES:
                raise ValueError(f"PDF 页数须在 1 至 {MAX_PDF_PAGES} 之间")
            if selected[-1] > len(pdf.pages):
                raise ValueError("所选物理页越界")
            for number in selected:
                page = pdf.pages[number - 1]
                regions: dict[str, Region] = {}
                tables = []
                for table in sorted(page.find_tables(_TABLE_SETTINGS), key=lambda t: (t.bbox[1], t.bbox[0])):
                    table_fields = {"physical_page": number, "bbox": tuple(table.bbox)}
                    table_id = _identity("table", digest, recipe, table_fields)
                    values = table.extract(**_TEXT_SETTINGS["cell"])
                    grid = []
                    for row, texts in zip(table.rows, values, strict=True):
                        slots = []
                        for bbox, text in zip(row.cells, texts, strict=True):
                            if bbox is None:
                                if text is not None:
                                    raise ValueError("不存在的格槽带有提取文本")
                                slots.append(None)
                                continue
                            if not isinstance(text, str):
                                raise ValueError("真实单元格缺少原始提取字符串")
                            cell = _region(digest, recipe, physical_page=number, bbox=tuple(bbox),
                                           table_id=table_id, kind="cell", exact_text=text)
                            regions[cell.id] = cell
                            slots.append(cell.id)
                        grid.append(tuple(slots))
                    tables.append(Table(id=table_id, **table_fields, grid=tuple(grid)))
                for line in page.extract_text_lines(**_TEXT_SETTINGS["line"]):
                    region = _region(digest, recipe, physical_page=number,
                                     bbox=tuple(line[k] for k in ("x0", "top", "x1", "bottom")),
                                     table_id=None, kind="line", exact_text=line["text"])
                    regions[region.id] = region
                captured.append(CapturedPage(
                    physical_page=number, width=page.width, height=page.height, rotation=page.rotation,
                    state="text" if any(char.get("text", "").strip() for char in page.chars) else "needs_ocr",
                    tables=tuple(sorted(tables, key=lambda t: (t.bbox[1], t.bbox[0], t.bbox, t.id))),
                    regions=tuple(sorted(regions.values(), key=lambda r: (r.bbox[1], r.bbox[0], r.kind, r.id))),
                ))
                page.close()
    except ValueError:
        raise
    except Exception as exc:
        raise ValueError(f"无法捕获 PDF: {type(exc).__name__}: {exc}") from exc
    evidence = PdfEvidence(pdf_sha256=digest, recipe=recipe, pages=tuple(captured))
    _validate_evidence(evidence)
    return evidence


def _validate_evidence(evidence: PdfEvidence) -> None:
    if evidence.recipe != _recipe():
        raise ValueError("解析 recipe 与固定设置不符")
    numbers = tuple(page.physical_page for page in evidence.pages)
    if _selected_pages(numbers) != numbers:
        raise ValueError("证据页顺序不符")
    all_ids: set[str] = set()
    for page in evidence.pages:
        by_id = {region.id: region for region in page.regions}
        for region in page.regions:
            if region.id in all_ids:
                raise ValueError("证据编号重复")
            all_ids.add(region.id)
            fields = region.model_dump(exclude={"id"})
            expected_id = _identity("region", evidence.pdf_sha256, evidence.recipe, fields)
            if region.id != expected_id or region.physical_page != page.physical_page:
                raise ValueError("证据编号或页码不符")
        cell_ids = set()
        for table in page.tables:
            fields = table.model_dump(include={"physical_page", "bbox"})
            if table.id in all_ids:
                raise ValueError("表格编号重复")
            all_ids.add(table.id)
            if (table.id != _identity("table", evidence.pdf_sha256, evidence.recipe, fields)
                    or table.physical_page != page.physical_page):
                raise ValueError("表格编号或页码不符")
            for row in table.grid:
                for identifier in row:
                    if identifier is None:
                        continue
                    cell = by_id.get(identifier)
                    if cell is None or cell.kind != "cell" or cell.table_id != table.id:
                        raise ValueError("表格格槽未引用所属真实单元格")
                    cell_ids.add(identifier)
        if cell_ids != {r.id for r in page.regions if r.kind == "cell"}:
            raise ValueError("单元格与表格格槽不一致")


def replay_pdf_region(path: Path, evidence: PdfEvidence, *, evidence_id: str) -> tuple[bool, str]:
    """Reparse the target page and compare its complete geometry and raw strings."""
    try:
        evidence = PdfEvidence.model_validate(evidence.model_dump())
        _validate_evidence(evidence)
        matches = [page for page in evidence.pages if any(r.id == evidence_id for r in page.regions)]
        if len(matches) != 1:
            raise ValueError("目标证据编号不存在或不唯一")
        expected_page = matches[0]
        replayed = capture_pdf(path, expected_sha256=evidence.pdf_sha256,
                               pages=(expected_page.physical_page,))
        if replayed.pages[0] != expected_page:
            raise ValueError("重新解析的原文或页面几何与证据不符")
    except (ValueError, OSError) as exc:
        return False, str(exc)
    return True, "原件散列、固定解析设置、目标物理页几何和原字符串一致；不代表财务含义已确认"
