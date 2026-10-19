"""Coordinate-based reading order, with every source glyph accounted for exactly once.

This layer assigns no financial meaning, never removes headers or repeated glyphs,
and never borrows units or values from a neighbouring table/page.
"""

from __future__ import annotations

import math
import re
from collections import Counter
from dataclasses import dataclass
from statistics import median

from viewpoint_archive.domain import canonical_text

READING_VERSION = "coordinate-reading-v2"
_NUMBER = re.compile(r"(?<![\d.,])[-+−]?(?:\d[\d,，]*)(?:\.\d+)?[%％]?")
_HAN = re.compile(r"[\u3400-\u9fff]")
_CELL_VALUE = re.compile(r"[()（）+\-−\d.,，%％年月日年度]+|[A-Z]{1,6}\d{5,}")


@dataclass
class _Item:
    indices: list[int]
    bbox: tuple[float, float, float, float]
    text: str
    kind: str = "text"
    cells: list[list[str | None]] | None = None


def _bbox(indices: list[int], glyphs: list[list]) -> tuple[float, float, float, float]:
    return (min(glyphs[i][1] for i in indices), min(glyphs[i][2] for i in indices),
            max(glyphs[i][3] for i in indices), max(glyphs[i][4] for i in indices))


def _rows(indices: list[int], glyphs: list[list]) -> list[list[int]]:
    rows: list[list[int]] = []
    for i in sorted(indices, key=lambda j: (glyphs[j][2], glyphs[j][1], j)):
        height = max(1.0, glyphs[i][4] - glyphs[i][2])
        found = next((r for r in reversed(rows[-8:])
                      if abs(glyphs[r[0]][2] - glyphs[i][2]) <= min(3.0, height * 0.28)), None)
        if found is None:
            rows.append([i])
        else:
            found.append(i)
    return [sorted(row, key=lambda j: (glyphs[j][1], j)) for row in rows]


def _line_text(indices: list[int], glyphs: list[list]) -> str:
    parts = []
    previous = None
    for i in indices:
        text, x0, top, x1, bottom = glyphs[i]
        if previous is not None:
            gap = x0 - glyphs[previous][3]
            height = max(1.0, bottom - top)
            if gap > max(1.5, height * 0.24):
                parts.append(" ")
        parts.append(text)
        previous = i
    return "".join(parts)


def _runs(row: list[int], glyphs: list[list]) -> list[list[int]]:
    result: list[list[int]] = []
    for i in row:
        if result:
            previous = result[-1][-1]
            size = median(glyphs[j][4] - glyphs[j][2] for j in (previous, i))
            if glyphs[i][1] - glyphs[previous][3] <= max(8.0, size * 0.8):
                result[-1].append(i)
                continue
        result.append([i])
    return result


def _column_cut(rows: list[list[int]], glyphs: list[list], width: float) -> float | None:
    runs = [_runs(row, glyphs) for row in rows]
    candidates = sorted({round((glyphs[a[-1]][3] + glyphs[b[0]][1]) / 2, 1)
                         for row in runs for a, b in zip(row, row[1:])
                         if width * 0.22 < glyphs[a[-1]][3] < width * 0.82})
    best = None
    for cut in candidates:
        support, crossings = 0, 0
        left, right = [], []
        long_lines = [0, 0]
        for row in runs:
            crosses = any(glyphs[r[0]][1] < cut < glyphs[r[-1]][3] for r in row)
            if crosses:
                crossings += 1
                continue
            a = [i for r in row for i in r if glyphs[i][3] <= cut]
            b = [i for r in row for i in r if glyphs[i][1] >= cut]
            text_sides = ["".join(glyphs[i][0] for i in side) for side in (a, b)]
            if a and b:
                support += 1
                left.extend(a)
                right.extend(b)
                for side, text in enumerate(text_sides):
                    if len(text) >= 8 and sum(c.isalpha() for c in text) / len(text) >= 0.6:
                        long_lines[side] += 1
        # Numeric columns are a table, not two prose columns. Keep their rows intact.
        prose = all(len(side) >= 35 and len(set("".join(glyphs[i][0] for i in side))) >= 18
                    and sum(any(c.isalpha() for c in glyphs[i][0]) for i in side) / len(side) >= 0.45
                    for side in (left, right))
        score = support - crossings * 2
        if (support >= 4 and support >= len(rows) * 0.12 and score >= 3 and prose
                and min(long_lines) >= 2):
            rank = (score, support, -abs(cut - width * 0.62))
            if best is None or rank > best[0]:
                best = (rank, cut)
    return best[1] if best else None


def _ordered(items: list[_Item], cut: float | None) -> list[_Item]:
    if cut is None:
        return sorted(items, key=lambda b: (b.bbox[1], b.bbox[0]))
    spans = sorted([b for b in items if b.bbox[0] < cut < b.bbox[2]], key=lambda b: b.bbox[1])
    remaining = [b for b in items if not b.bbox[0] < cut < b.bbox[2]]
    result = []
    for span in spans:
        before = [b for b in remaining if (b.bbox[1] + b.bbox[3]) / 2 < span.bbox[1]]
        result.extend(sorted(before, key=lambda b: (b.bbox[0] >= cut, b.bbox[1], b.bbox[0])))
        result.append(span)
        used = {id(b) for b in before}
        remaining = [b for b in remaining if id(b) not in used]
    result.extend(sorted(remaining, key=lambda b: (b.bbox[0] >= cut, b.bbox[1], b.bbox[0])))
    return result


def _render(items: list[_Item]) -> str:
    parts = []
    previous = None
    for item in items:
        separator = "\n"
        if (previous is not None and previous.text and item.text
                and previous.kind == item.kind == "text"):
            a, b = previous.bbox, item.bbox
            overlap = min(a[2], b[2]) - max(a[0], b[0])
            same_lane = overlap > 0 and overlap >= min(a[2] - a[0], b[2] - b[0]) * 0.55
            close = -1 <= b[1] - a[3] <= max(a[3] - a[1], b[3] - b[1])
            if same_lane and close and _HAN.fullmatch(previous.text[-1]) and _HAN.fullmatch(item.text[0]):
                # A Chinese word may wrap at a physical line; original line boundaries remain in blocks.
                separator = ""
        if parts:
            parts.append(separator)
        parts.append(item.text)
        previous = item
    return "".join(parts)


def read_page(page, *, raw_text: str) -> dict:
    """Preserve original character strings and geometry; propose conservative reading order."""
    glyphs = [[str(c.get("text", "")), float(c["x0"]), float(c["top"]),
               float(c["x1"]), float(c["bottom"])] for c in page.chars]
    if any(not all(math.isfinite(v) for v in g[1:]) for g in glyphs):
        raise ValueError("PDF字符坐标存在非有限值")
    visible = [i for i, g in enumerate(glyphs) if g[0].strip()]
    items = []
    warnings = []
    tables = []
    table_records = []
    in_table = set()
    try:
        tables = sorted(page.find_tables(), key=lambda t: (t.bbox[1], t.bbox[0]))
    except Exception as exc:
        warnings.append({"code": "table_detection_failed", "detail": type(exc).__name__})
    for table in tables:
        x0, top, x1, bottom = table.bbox
        indices = [i for i in visible
                   if x0 <= (glyphs[i][1] + glyphs[i][3]) / 2 <= x1
                   and top <= (glyphs[i][2] + glyphs[i][4]) / 2 <= bottom]
        if not indices:
            continue
        try:
            cells = table.extract()
        except Exception as exc:
            cells = None
            warnings.append({"code": "table_cells_unread", "detail": type(exc).__name__})
        table_records.append({"bbox": table.bbox, "cells": cells,
                              "cell_bboxes": [row.cells for row in table.rows],
                              "glyph_indices": indices})
        in_table.update(indices)
    rows = _rows(visible, glyphs)
    # A boxed fragment may contain just numbers, with its labels outside the box.
    # Keep those labels and values on their physical row; table capture never replaces page text.
    prose_rows = _rows([i for i in visible if i not in in_table], glyphs)
    cut = _column_cut(prose_rows, glyphs, page.width)
    for row in rows:
        runs = _runs(row, glyphs)
        numeric_cells = sum(bool(_CELL_VALUE.fullmatch(_line_text(r, glyphs).replace(" ", ""))) for r in runs)
        table_row = numeric_cells >= 2 or any(
            table["bbox"][0] <= min(glyphs[i][1] for i in row)
            and table["bbox"][2] >= max(glyphs[i][3] for i in row)
            and table["bbox"][1] <= median(glyphs[i][2] for i in row) <= table["bbox"][3]
            for table in table_records)
        if table_row or cut is None or any(glyphs[i][1] < cut < glyphs[i][3] for i in row):
            parts = [row]
        else:
            if any(glyphs[r[0]][1] < cut < glyphs[r[-1]][3] for r in runs):
                parts = [row]
            else:
                parts = [[i for i in row if glyphs[i][3] <= cut],
                         [i for i in row if glyphs[i][1] >= cut]]
        for part in parts:
            if part:
                items.append(_Item(part, _bbox(part, glyphs), _line_text(part, glyphs),
                                   kind="table_row" if table_row else "text"))
    items = _ordered(items, cut)
    consumed = [i for block in items for i in block.indices]
    if Counter(consumed) != Counter(visible):
        raise ValueError("PDF字符分配未守恒，拒绝发布不完整阅读结果")
    ordered_text = _render(items)
    before = Counter(c for i in visible for c in glyphs[i][0] if not c.isspace())
    after = Counter(c for c in ordered_text if not c.isspace())
    if before != after:
        raise ValueError("PDF输出文字未守恒，拒绝发布缺字或重复文字")
    # Check numeric strings against the same row geometry before reordering blocks.
    numeric_before = Counter(_NUMBER.findall("\n".join(_line_text(r, glyphs) for r in _rows(visible, glyphs))))
    numeric_after = Counter(_NUMBER.findall(ordered_text))
    if numeric_before != numeric_after:
        warnings.append({"code": "numeric_token_boundary_changed",
                         "detail": "字符完整保留，但数字串边界变化，须结合原页复核",
                         "before_only": dict(numeric_before - numeric_after),
                         "after_only": dict(numeric_after - numeric_before)})
    for image in page.images:
        bbox = (float(image["x0"]), float(image["top"]), float(image["x1"]), float(image["bottom"]))
        area = max(0, bbox[2] - bbox[0]) * max(0, bbox[3] - bbox[1])
        if area >= page.width * page.height * 0.08:
            warnings.append({"code": "image_region_needs_review", "bbox": bbox,
                             "detail": "图片区域未作OCR或图表理解，不能视作已读取"})
    if not visible:
        warnings.append({"code": "needs_ocr", "detail": "没有可读取的文字层，保留原页等待OCR"})
    unknown = sum(g[0].count("\ufffd") + len(re.findall(r"\(cid:\d+\)", g[0])) for g in glyphs)
    if unknown:
        warnings.append({"code": "unmapped_characters", "count": unknown})
    return {
        "physical_page": page.page_number, "width": page.width, "height": page.height,
        "rotation": page.rotation, "raw_text": raw_text, "text": canonical_text(ordered_text),
        "glyph_fields": ["text", "x0", "top", "x1", "bottom"], "glyphs": glyphs,
        "blocks": [{"kind": b.kind, "bbox": b.bbox, "glyph_indices": b.indices,
                    "text": b.text, "cells": b.cells} for b in items],
        "tables": table_records,
        "column_cut": cut, "warnings": warnings,
        "quality": {"source_glyphs": len(glyphs), "visible_glyphs": len(visible),
                    "assigned_glyphs": len(consumed), "unassigned_glyphs": 0,
                    "duplicate_assignments": 0, "characters_conserved": True,
                    "numeric_tokens_conserved": numeric_before == numeric_after,
                    "reading_complete": not warnings},
    }
