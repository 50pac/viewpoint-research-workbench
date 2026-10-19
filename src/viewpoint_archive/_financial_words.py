"""Pinned word capture and proof-carrying recovery of annual income rows."""

from __future__ import annotations

import hashlib
import json
import math
import re
from pathlib import Path
from statistics import median
from typing import Literal

import pdfplumber

from viewpoint_archive._financial_pdf import BBox, ParserRecipe, PdfEvidence, Region, Table
from viewpoint_archive.domain import Record
from viewpoint_archive.limits import MAX_FILE_BYTES, MAX_PDF_PAGES, hash_file


class WordRecipe(Record):
    parser: Literal["pdfplumber-0.11.10"] = "pdfplumber-0.11.10"
    settings_json: str
    recipe_sha256: str


class SourceWord(Record):
    id: str
    page: int
    ordinal: int
    text: str
    bbox: BBox
    upright: bool
    direction: str


class WordPage(Record):
    physical_page: int
    width: float
    height: float
    rotation: int
    words: tuple[SourceWord, ...]


class WordCapture(Record):
    pdf_sha256: str
    recipe: WordRecipe
    pages: tuple[WordPage, ...]


class ColumnWitness(Record):
    id: str
    annual_header_word_id: str
    scope_header_word_id: str
    adjustment_word_ids: tuple[str, ...]
    right_anchor: float
    logical_lane: tuple[float, float]


class RowWitness(Record):
    id: str
    label_word_ids: tuple[str, ...]
    value_word_ids: tuple[str | None, ...]
    inspected_word_ids: tuple[str, ...]
    boundary_word_ids: tuple[str, ...]
    row_bbox: BBox


class StatementWitness(Record):
    id: str
    physical_page: int
    title_region_id: str
    header_word_ids: tuple[str, ...]
    columns: tuple[ColumnWitness, ...]
    rows: tuple[RowWitness, ...]
    region_bbox: BBox
    inspected_word_ids: tuple[str, ...]
    excluded_word_ids: tuple[str, ...]
    boundary_word_ids: tuple[str, ...]


class RecoveryRefusal(Record):
    physical_page: int
    code: str
    inspected_word_ids: tuple[str, ...]


class ProjectionOrigin(Record):
    projected_region_id: str
    word_ids: tuple[str, ...]
    operation: str
    witness_id: str


class RecoveryResult(Record):
    statements: tuple[StatementWitness, ...]
    refusals: tuple[RecoveryRefusal, ...]
    origins: tuple[ProjectionOrigin, ...]


def recovery_pages(original: PdfEvidence) -> tuple[int, ...]:
    return tuple(p.physical_page for p in original.pages if not p.tables and any(
        r.kind == "line" and _TITLE.fullmatch(_compact(r.exact_text)) for r in p.regions))


def capture_words(path: Path, *, expected_sha256: str, pages: tuple[int, ...]) -> WordCapture:
    if (not isinstance(pages, tuple) or len(pages) > 16 or len(set(pages)) != len(pages)
            or any(type(p) is not int or p < 1 for p in pages)):
        raise ValueError("词捕获须指定不重复的至多16个正整数物理页")
    if pdfplumber.__version__ != "0.11.10":
        raise ValueError("词解析器版本必须为0.11.10")
    with Path(path).open("rb") as source:
        header = source.read(5)
    if Path(path).stat().st_size > MAX_FILE_BYTES or header != b"%PDF-":
        raise ValueError("词捕获原件须为200MB以内PDF")
    if hash_file(path) != expected_sha256:
        raise ValueError("词捕获原件SHA256不符")
    recipe = _recipe()
    captured = []
    with pdfplumber.open(path) as pdf:
        if not 1 <= len(pdf.pages) <= MAX_PDF_PAGES or (pages and max(pages) > len(pdf.pages)):
            raise ValueError(f"词捕获物理页越界或原件超过{MAX_PDF_PAGES}页")
        for number in sorted(pages):
            page = pdf.pages[number - 1]
            raw = page.extract_words(**_WORD_SETTINGS)
            if len(raw) > 20000:
                raise ValueError("单页词数超过20000上限")
            items = []
            for ordinal, word in enumerate(raw):
                fields = dict(page=number, ordinal=ordinal, text=word["text"],
                              bbox=(word["x0"], word["top"], word["x1"], word["bottom"]),
                              upright=word["upright"], direction=word["direction"])
                items.append(SourceWord(id=_word_id(expected_sha256, recipe, fields), **fields))
            captured.append(WordPage(physical_page=number, width=page.width, height=page.height,
                                     rotation=page.rotation, words=tuple(items)))
    return WordCapture(pdf_sha256=expected_sha256, recipe=recipe, pages=tuple(captured))


def validate_words(original: PdfEvidence, words: WordCapture) -> None:
    if words.recipe != _recipe() or words.pdf_sha256 != original.pdf_sha256:
        raise ValueError("词配方或原件指纹不符")
    if tuple(p.physical_page for p in words.pages) != recovery_pages(original):
        raise ValueError("词捕获必须恰好覆盖全部合格整页")
    native = {p.physical_page: p for p in original.pages}
    seen = set()
    for page in words.pages:
        base = native[page.physical_page]
        if (page.width, page.height, page.rotation) != (base.width, base.height, base.rotation):
            raise ValueError("词页面与原捕获几何不符")
        if len(page.words) > 20000:
            raise ValueError("单页词数超过20000上限")
        for ordinal, word in enumerate(page.words):
            x0, top, x1, bottom = word.bbox
            if (word.page != page.physical_page or word.ordinal != ordinal or not word.text
                    or not all(math.isfinite(v) for v in word.bbox)
                    or not 0 <= x0 < x1 <= page.width or not 0 <= top < bottom <= page.height
                    or word.id in seen or word.id != _word_id(words.pdf_sha256, words.recipe,
                                                            word.model_dump(exclude={"id"}))):
                raise ValueError("词身份、顺序或原始坐标无效")
            seen.add(word.id)


def recover_word_rows(original: PdfEvidence, words: WordCapture) -> RecoveryResult:
    validate_words(original, words)
    statements, refusals = [], []
    for page in words.pages:
        base = next(p for p in original.pages if p.physical_page == page.physical_page)
        try:
            statements.append(_recover_page(base, page))
        except _Refuse as error:
            refusals.append(RecoveryRefusal(physical_page=page.physical_page, code=str(error),
                                            inspected_word_ids=tuple(w.id for w in page.words)))
    _, origins = _project(original, words, tuple(statements))
    return RecoveryResult(statements=tuple(statements), refusals=tuple(refusals), origins=origins)


def semantic_view(original: PdfEvidence, words: WordCapture, recovery: RecoveryResult) -> PdfEvidence:
    if recovery != recover_word_rows(original, words):
        raise ValueError("恢复证明与完整词捕获重算不符")
    return _project(original, words, recovery.statements)[0]


_WORD_SETTINGS = {"x_tolerance": 3, "y_tolerance": 3, "keep_blank_chars": False,
                  "use_text_flow": False, "split_at_punctuation": False,
                  "expand_ligatures": False, "return_chars": False,
                  "line_dir": "ttb", "char_dir": "ltr"}
_TITLE = re.compile(r"20\d{2}年度(?:合并及公司|合并和公司|合并|母公司|公司)利润表")
_YEAR = re.compile(r"20\d{2}年度")
_VALUE = re.compile(r"(?:[-−－]?\d{1,3}(?:,\d{3})+(?:\.\d+)?|[-−－]?\d+(?:\.\d+)?|"
                    r"\((?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?\))%?|[-—–－]|不适用")
_ADJUSTMENT = {"(经重列)", "（经重列）", "(经重述)", "（经重述）", "调整后", "调整前"}
_TARGETS = {"营业总收入", "营业收入", "归属于母公司股东的净利润"}
_SCOPE_EQUIVALENCE = {"合并": "consolidated", "公司": "company", "母公司": "company"}
_QUALIFIED_CONTEXT = re.compile(
    r"预测|预计|预算|示例|"
    r"适用于|仅适用|仅包括|仅限|限于|仅针对|只针对|模拟|适用范围|本表适用|本附注适用|"
    r"以下.*(?:适用|数据)|自20\d{2}年")
_CONTEXT_BOUNDARY = re.compile(r"单位[：:]|金额单位|币种|利润表|资产负债表|现金流量表|20\d{2}年度")
_ANCHOR_TOLERANCE = 6.0


def _compact(value):
    return "".join(value.split())


def _json(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)


def _hash(value):
    return hashlib.sha256(_json(value).encode("utf-8")).hexdigest()


def _recipe():
    settings = _json({"words": _WORD_SETTINGS, "geometry": "annual-income-word-rows-v4",
                      "right_anchor_tolerance_pt": _ANCHOR_TOLERANCE, "line_tolerance_pt": 3,
                      "max_words_per_page": 20000})
    return WordRecipe(settings_json=settings, recipe_sha256=_hash(settings))


def _word_id(digest, recipe, fields):
    return "word-v4-" + _hash({"pdf_sha256": digest, "recipe_sha256": recipe.recipe_sha256, **fields})


def _derived(kind, fields):
    return "derived-v4-" + kind + "-" + _hash(fields)


class _Refuse(ValueError):
    pass


def _box(words):
    return (min(w.bbox[0] for w in words), min(w.bbox[1] for w in words),
            max(w.bbox[2] for w in words), max(w.bbox[3] for w in words))


def _lines(words):
    groups = []
    for word in sorted(words, key=lambda w: (w.bbox[1], w.bbox[0], w.ordinal)):
        if not groups or word.bbox[1] - min(w.bbox[1] for w in groups[-1]) > 3:
            groups.append([])
        groups[-1].append(word)
    return [tuple(sorted(g, key=lambda w: (w.bbox[0], w.ordinal))) for g in groups]


def _anchor(word, headers):
    matches = [i for i, h in enumerate(headers) if abs(word.bbox[2] - h.bbox[2]) <= _ANCHOR_TOLERANCE]
    if len(matches) != 1:
        raise _Refuse("unassigned_or_competing_value_lane")
    return matches[0]


def _target(words):
    text = _compact("".join(w.text for w in words))
    text = re.sub(r"^(?:[一二三四五六七八九十]+、|\d+[.、])", "", text)
    if text.startswith("其中："):
        text = text[3:]
    return text if text in _TARGETS else None


def _recover_page(base, page):
    page_text = _compact("".join(w.text for line in _lines(page.words) for w in line))
    if _QUALIFIED_CONTEXT.search(page_text):
        raise _Refuse("statement_context_qualified")
    titles = [r for r in base.regions if r.kind == "line" and _TITLE.fullmatch(_compact(r.exact_text))]
    if len(titles) != 1 or page.rotation != 0 or any(not w.upright or w.direction != "ltr" for w in page.words):
        raise _Refuse("unsupported_title_or_orientation")
    title = titles[0]
    after = [w for w in page.words if w.bbox[1] >= title.bbox[3]]
    header_lines = [line for line in _lines(after) if any(_YEAR.fullmatch(_compact(w.text)) for w in line)]
    if not header_lines:
        raise _Refuse("annual_header_missing")
    head_line = header_lines[0]
    headers = tuple(w for w in head_line if _YEAR.fullmatch(_compact(w.text)))
    if not 2 <= len(headers) <= 8 or any(_compact(w.text) not in {"项目", "附注"}
                                           and w not in headers for w in head_line):
        raise _Refuse("unknown_annual_header")
    height = median(w.bbox[3] - w.bbox[1] for w in headers)
    header_top = min(w.bbox[1] for w in headers)
    following = [line for line in _lines(after) if min(w.bbox[1] for w in line) > header_top + 3]
    if not following:
        raise _Refuse("scope_header_missing")
    scopes = following[0]
    if len(scopes) != len(headers) or any(_compact(w.text) not in {"合并", "公司", "母公司"} for w in scopes):
        raise _Refuse("scope_header_missing_or_unknown")
    by_column = {}
    for scope in scopes:
        column = _anchor(scope, headers)
        if column in by_column:
            raise _Refuse("competing_scope_headers")
        by_column[column] = scope
    if len({(_compact(h.text), _SCOPE_EQUIVALENCE[_compact(by_column[i].text)])
            for i, h in enumerate(headers)}) != len(headers):
        raise _Refuse("duplicate_year_scope")
    header_words = list(head_line) + list(scopes)
    adjustments = [[] for _ in headers]
    body_start = max(w.bbox[3] for w in scopes)
    if len(following) > 1 and all(_compact(w.text) in _ADJUSTMENT for w in following[1]):
        for word in following[1]:
            adjustments[_anchor(word, headers)].append(word)
        header_words.extend(following[1])
        body_start = max(w.bbox[3] for w in following[1])
    note_headers = [w for w in head_line if _compact(w.text) == "附注"]
    if len(note_headers) > 1:
        raise _Refuse("competing_note_headers")
    note_band = (note_headers[0].bbox[0] - height, note_headers[0].bbox[2] + height) if note_headers else None
    label_right = note_band[0] if note_band else min(w.bbox[0] for w in headers) - 12
    body = [w for w in after if w.bbox[1] >= body_start]
    body_lines = _lines(body)
    boundary = []
    if body_lines:
        last = body_lines[-1]
        footer = _compact("".join(w.text for w in last))
        if (re.fullmatch(r"-?\d+-?", footer) and min(w.bbox[1] for w in last) > page.height * .9
                and abs((_box(last)[0] + _box(last)[2]) / 2 - page.width / 2) < page.width * .1):
            if (len(body_lines) > 1 and min(w.bbox[1] for w in last)
                    - max(w.bbox[3] for w in body_lines[-2]) < 2 * height):
                raise _Refuse("ambiguous_footer_boundary")
            boundary = list(last)
            body_lines = body_lines[:-1]
    if not body_lines:
        raise _Refuse("statement_body_missing")
    assigned, labels, excluded = [], [], list(boundary)
    lane_words = [[h, by_column[i], *adjustments[i]] for i, h in enumerate(headers)]
    for line in body_lines:
        if _CONTEXT_BOUNDARY.search(_compact("".join(w.text for w in line))):
            raise _Refuse("body_context_boundary")
        slots = [None] * len(headers)
        label = []
        for word in line:
            if word.bbox[2] <= label_right:
                if _VALUE.fullmatch(_compact(word.text)):
                    raise _Refuse("numeric_token_in_label_band")
                label.append(word)
                continue
            if (note_band and note_band[0] <= word.bbox[0] and word.bbox[2] <= note_band[1]
                    and re.fullmatch(r"[一二三四五六七八九十百\d]+[（(][\d一二三四五六七八九十]+[）)],?", _compact(word.text))):
                excluded.append(word)
                continue
            if not _VALUE.fullmatch(_compact(word.text)):
                raise _Refuse("unknown_or_split_data_token")
            index = _anchor(word, headers)
            if slots[index] is not None:
                raise _Refuse("multiple_values_in_row_lane")
            slots[index] = word
            lane_words[index].append(word)
        if any(slots) and not label:
            raise _Refuse("unpaired_numeric_row")
        assigned.append(slots)
        labels.append(label)
    lanes = [(min(w.bbox[0] for w in ws), max(w.bbox[2] for w in ws)) for ws in lane_words]
    if any(left[1] >= right[0] for left, right in zip(lanes, lanes[1:])) or label_right >= lanes[0][0]:
        raise _Refuse("overlapping_column_lanes")
    if any(w.bbox[2] >= lanes[0][0] for w in excluded if w not in boundary):
        raise _Refuse("note_overlaps_value_lane")
    rows = []
    used = set()
    for i, line in enumerate(body_lines):
        label = labels[i]
        start = i
        if not _target(label) and label and _compact("".join(w.text for w in label)) == "净利润" and i:
            previous = labels[i - 1]
            gap = min(w.bbox[1] for w in label) - max(w.bbox[3] for w in previous) if previous else math.inf
            if (previous and _compact("".join(w.text for w in previous)) == "归属于母公司股东的"
                    and not any(assigned[i - 1]) and 0 <= gap <= height
                    and max(w.bbox[0] for w in label) < max(w.bbox[2] for w in previous)):
                label = previous + label
                start = i - 1
        target = _target(label)
        if target is None:
            continue
        if target in used:
            raise _Refuse("duplicate_target_row")
        used.add(target)
        inspected = tuple(w.id for words_in_line in body_lines[start:i + 1] for w in words_in_line)
        neighbours = tuple(w.id for j in (start - 1, i + 1) if 0 <= j < len(body_lines) for w in body_lines[j])
        fields = dict(label_word_ids=tuple(w.id for w in label),
                      value_word_ids=tuple(w.id if w else None for w in assigned[i]),
                      inspected_word_ids=inspected, boundary_word_ids=neighbours,
                      row_bbox=_box([w for g in body_lines[start:i + 1] for w in g]))
        rows.append(RowWitness(id=_derived("row", fields), **fields))
    if not rows:
        raise _Refuse("supported_rows_missing")
    joined_ids = {identifier for row in rows for identifier in row.label_word_ids}
    if any("归属于母公司股东" in _compact(w.text) and w.id not in joined_ids
           for label in labels for w in label):
        raise _Refuse("ambiguous_wrapped_target_label")
    columns = []
    for i, header in enumerate(headers):
        fields = dict(annual_header_word_id=header.id, scope_header_word_id=by_column[i].id,
                      adjustment_word_ids=tuple(w.id for w in adjustments[i]), right_anchor=header.bbox[2],
                      logical_lane=lanes[i])
        columns.append(ColumnWitness(id=_derived("column", fields), **fields))
    fields = dict(physical_page=page.physical_page, title_region_id=title.id,
                  header_word_ids=tuple(w.id for w in header_words), columns=tuple(columns), rows=tuple(rows),
                  region_bbox=_box([*header_words, *(w for line in body_lines for w in line)]),
                  inspected_word_ids=tuple(w.id for w in page.words),
                  excluded_word_ids=tuple(w.id for w in excluded), boundary_word_ids=tuple(w.id for w in boundary))
    identity_fields = {**fields, "columns": [c.model_dump() for c in columns], "rows": [r.model_dump() for r in rows]}
    return StatementWitness(id=_derived("table", identity_fields), **fields)


def _project(original, words, statements):
    index = {w.id: w for p in words.pages for w in p.words}
    origins, pages = [], []
    for page in original.pages:
        regions, tables = list(page.regions), list(page.tables)
        for statement in (s for s in statements if s.physical_page == page.physical_page):
            origins.append(ProjectionOrigin(projected_region_id=statement.id,
                                            word_ids=statement.inspected_word_ids, operation="statement-envelope",
                                            witness_id=statement.id))

            def cell(ids, bbox, witness, operation):
                fields = dict(physical_page=page.physical_page, bbox=bbox, table_id=statement.id,
                              kind="cell", exact_text="\n".join(index[i].text for i in ids))
                identifier = _derived("region", {**fields, "word_ids": ids, "operation": operation})
                regions.append(Region(id=identifier, **fields))
                origins.append(ProjectionOrigin(projected_region_id=identifier, word_ids=ids,
                                                operation=operation, witness_id=witness))
                return identifier

            grid = []
            for attribute in ("annual_header_word_id", "scope_header_word_id", "adjustment_word_ids"):
                slots = [None]
                for column in statement.columns:
                    raw = getattr(column, attribute)
                    ids = (raw,) if isinstance(raw, str) else raw
                    if not ids:
                        slots.append(None)
                        continue
                    box = _box([index[i] for i in ids])
                    lane = column.logical_lane
                    slots.append(cell(ids, (lane[0], box[1], lane[1], box[3]), column.id, "column-header"))
                if any(slots):
                    grid.append(tuple(slots))
            label_right = min(c.logical_lane[0] for c in statement.columns) - 1
            for row in statement.rows:
                top, bottom = row.row_bbox[1], row.row_bbox[3]
                left = min(index[i].bbox[0] for i in row.label_word_ids)
                slots = [cell(row.label_word_ids, (left, top, label_right, bottom), row.id, "label-row-join")]
                for column, value in zip(statement.columns, row.value_word_ids, strict=True):
                    slots.append(None if value is None else cell((value,),
                                 (column.logical_lane[0], top, column.logical_lane[1], bottom), row.id, "value-lane"))
                grid.append(tuple(slots))
            tables.append(Table(id=statement.id, physical_page=page.physical_page,
                                bbox=statement.region_bbox, grid=tuple(grid)))
        pages.append(page.model_copy(update={"tables": tuple(tables), "regions": tuple(regions)}))
    fields = dict(parser="pdfplumber", version="0.11.10",
                  table_settings_json=_json({"adapter": "source-word-rows-v4", "word_recipe": words.recipe.recipe_sha256}),
                  text_settings_json=words.recipe.settings_json, geometry_tolerance_pt=0.5)
    recipe = ParserRecipe(**fields, recipe_sha256=_hash(fields))
    return PdfEvidence(pdf_sha256=original.pdf_sha256, recipe=recipe, pages=tuple(pages)), tuple(origins)
