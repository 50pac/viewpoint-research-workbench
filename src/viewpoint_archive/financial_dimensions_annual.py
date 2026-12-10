"""Replay numbered annual statements using original year, currency and cell proofs.

The existing explicit-caption and four-scope adapters remain unchanged. This path
requires a Chinese A-share annual report, its security code, an explicit RMB
definition, a calendar-year policy, and complete adjacent consolidated statements.
"""
from __future__ import annotations

import json
import re
from datetime import date, timedelta
from functools import lru_cache

from ._financial_pdf import _validate_evidence
from ._financial_values import RowLocator
from ._research_financial import _compact, _piece
from .financial_dimensions_halfyear import _CALENDAR, _calendar_regions, _security_pattern, _validate_calendar
from .financial_dimensions_quarter import (
    _STATEMENT,
    _TITLE,
    _UNIT,
    _assert_grid_context,
    _furniture,
    _is_date,
    _logical_rows,
    _projection,
    _read_table,
    _source_region,
    _table_proof,
)

_VERSION = "annual-native-v1"
_FORBIDDEN = re.compile(r"预测|模拟|备考|特殊口径|美元|港元|欧元|调整前|调整后|经重述|经重列")
_END = {"balance": "liabilities_equity_total", "income": "parent_profit", "cash_flow": "cash_equivalents"}


def annual_context_pages(document, filing_id):
    """Locate independent context in the full reading without rescanning the PDF."""
    predicates = (
        lambda page: _security_pattern(filing_id).search(page.text),
        lambda page: "元指人民币元" in _compact(page.text),
        lambda page: _CALENDAR.search(_compact(page.text)),
    )
    return tuple(sorted({1, *(next((p.number for p in document.pages if predicate(p)), 1)
                              for predicate in predicates)}))


def _headers(statement, year):
    return ("项目", "期末余额", "期初余额") if statement == "balance" else (
        "项目", f"{year}年度", f"{year - 1}年度")


def _context(raw, sha, filing_id):
    from .financial_dimensions import _filing

    if raw.get("version") != _VERSION or not filing_id.endswith("FY"):
        raise ValueError("年度原格证明版本或申报期间不一致")
    start, end = _filing(filing_id)
    lines = {key: _source_region(raw[key], sha) for key in
             ("report", "security", "currency_definition", "calendar_year", "title", "unit")}
    if (not re.fullmatch(r".*" + str(end.year) + r"年年度报告(?:全文)?", _compact(lines["report"].exact_text))
            or not _security_pattern(filing_id).search(lines["security"].exact_text)):
        raise ValueError("年报名称、年度或证券代码不匹配")
    if _compact(lines["currency_definition"].exact_text) != "元指人民币元":
        raise ValueError("年报缺少原文人民币释义或公历会计年度证明")
    _validate_calendar(raw, sha)
    title = _TITLE.fullmatch(_compact(lines["title"].exact_text))
    unit = _UNIT.fullmatch(_compact(lines["unit"].exact_text))
    if title is None or unit is None or _FORBIDDEN.search(lines["title"].exact_text + lines["unit"].exact_text):
        raise ValueError("年度合并主表标题、单位或调整状态不明确")
    statement = _STATEMENT[title[1]]
    tables = [_read_table(item, sha) for item in raw["tables"]]
    if not 1 <= len(tables) <= 4:
        raise ValueError("年度主表续页超过四页窗口或没有格槽")
    first, regions = tables[0]
    title, unit = lines["title"], lines["unit"]
    if not (title.physical_page == unit.physical_page == first.physical_page
            and title.bbox[3] <= unit.bbox[1] and unit.bbox[3] <= first.bbox[1]):
        raise ValueError("年度主表标题、单位和首表不在同页连续排列")
    caption = _source_region(raw["caption"], sha) if raw.get("caption") else None
    if statement == "balance":
        if caption is None:
            if raw.get("period_basis") != "printed-column-date":
                raise ValueError("年度相对余额列缺少同页明确年末日期")
        elif (_compact(caption.exact_text) != f"{end.year}年12月31日"
                or caption.physical_page != first.physical_page
                or not title.bbox[3] <= caption.bbox[1] < first.bbox[1]):
            raise ValueError("年度资产负债表日期与年末不一致")
    for item in raw["leading_context"]:
        region = _source_region(item, sha)
        if (region.physical_page != first.physical_page
                or not title.bbox[3] <= region.bbox[1] < first.bbox[1]):
            raise ValueError("年度主表前置上下文位置不一致")
        if (region != unit and region != caption
                and not re.fullmatch(r"编制单位[：:].+公司", _compact(region.exact_text))):
            raise ValueError("年度主表标题与格槽之间出现未解释正文")
    logical, expected, bounds = [], _headers(statement, end.year), None
    for index, (table, rs) in enumerate(tables):
        if index and table.physical_page != tables[index - 1][0].physical_page + 1:
            raise ValueError("年度主表不是相邻物理页")
        grid, bounds = _projection(table, rs, bounds)
        if index == 0 and statement == "balance":
            printed = tuple(_compact(rs[x].exact_text) if x else "" for x in grid[0])
            if (len(printed) == 3 and printed[0] == "项目" and _is_date(printed[1], end)
                    and any(_is_date(printed[2], point) for point in (start, start - timedelta(days=1)))):
                expected = printed
        if index == 0 and tuple(_compact(rs[x].exact_text) if x else "" for x in grid[0]) != expected:
            raise ValueError("年度主表表头不对应期末/期初或本年度/上年度")
        _assert_grid_context(grid, rs, expected)
        logical.extend((table, rs, *row) for row in _logical_rows(grid, rs))
    if not any(row[-1] == _END[statement] for row in logical):
        raise ValueError("年度主表缺少完整结束原格")
    if statement == "balance":
        labels = [_compact(rs[row[0]].exact_text) for table, rs in tables
                  for row in _projection(table, rs, bounds)[0] if row[0]]
        names = ("流动资产：", "非流动资产：", "流动负债：", "非流动负债：")
        positions = [next((i for i, text in enumerate(labels) if text == name), -1) for name in names]
        if min(positions) < 0 or positions != sorted(positions):
            raise ValueError("年度资产负债表缺少完整有序分段")
    for item in raw["seams"]:
        if not _furniture(_source_region(item, sha)):
            raise ValueError("年度续表页缝含新的范围、单位或未解释正文")
    return lines, statement, unit, caption, tables, logical


@lru_cache(maxsize=24)
def _checked(encoded, sha, filing_id):
    return _context(json.loads(encoded), sha, filing_id)


def _value_spec(proof, sha, filing_id, table_id, row_number):
    from .financial_dimensions import _dimension_numeric, _filing

    lines, statement, unit, caption, tables, logical = _checked(
        json.dumps({key: value for key, value in proof.items() if key != "side"}, ensure_ascii=False, sort_keys=True),
        sha, filing_id)
    side = proof.get("side")
    if type(side) is not int or side not in (0, 1):
        raise ValueError("年度金额列不是明确当前/比较列")
    found = [item for item in logical if item[0].id == table_id and item[2] == row_number]
    if len(found) != 1:
        raise ValueError("年度金额原格行不唯一")
    table, regions, _, row, labels, metric = found[0]
    cell = regions[row[side + 1]] if row[side + 1] else None
    state, amount = _dimension_numeric(cell.exact_text) if cell else ("blank", None)
    if state != "numeric":
        raise ValueError("年度金额原格为空或非明确数值，未补零")
    start, end = _filing(filing_id)
    if statement == "balance":
        point = end if side == 0 else start - timedelta(days=1)
        first, first_regions = tables[0]
        first_header = first_regions[_projection(first, first_regions)[0][0][side + 1]]
        if side == 1 and _is_date(first_header.exact_text, start):
            point = start
        interval, temporal = (point, point), "instant"
    else:
        year = start.year - side
        interval, temporal = (date(year, 1, 1), date(year, 12, 31)), "duration"
    first, first_regions = tables[0]
    header = first_regions[_projection(first, first_regions)[0][0][side + 1]]
    period = caption if statement == "balance" else header
    if proof.get("period_basis") == "printed-column-date":
        if statement != "balance" or not _is_date(header.exact_text, interval[1]):
            raise ValueError("年度金额期间缺少对应列的原始日期表头")
        period = header
    pieces = (_piece(cell, "value"), *(_piece(label, "label") for label in labels),
              _piece(header, "header"), _piece(lines["title"], "scope"),
              _piece(unit, "unit"), _piece(period, "period"),
              *(_piece(lines[key], "continuation") for key in
                ("report", "security", "currency_definition", "calendar_year")))
    pieces += tuple(_piece(_source_region(raw, sha), "continuation") for raw in proof.get("calendar_context", [])[1:])
    row_ref = RowLocator(kind="native_grid", table_id=table.id, row_id=f"{table.id}:row:{row_number}",
                         slot=table.grid[row_number].index(cell.id), value_id=cell.id,
                         label_ids=tuple(label.id for label in labels))
    return metric, cell, amount, _UNIT.fullmatch(_compact(unit.exact_text))[1], statement, interval, temporal, row_ref, pieces


def validate_annual_value(value):
    from .financial_dimensions import _scale

    metric, cell, amount, scale, statement, interval, temporal, row, pieces = _value_spec(
        value.relative_proof, value.pdf_sha256, value.filing_id, value.row.table_id,
        int(value.row.row_id.rsplit(":", 1)[-1]))
    if (value.metric != metric or value.raw_value != cell.exact_text or value.original_decimal != amount
            or value.amount_cny != _scale(amount, scale) or value.scale != scale or value.currency != "CNY"
            or value.scope != "consolidated" or value.statement != statement or value.adjustment != "not_stated"
            or (value.start, value.end) != interval or value.temporal != temporal
            or value.row != row or value.evidence != pieces):
        raise ValueError("年度金额、证据、范围、期间或列示状态与原格不一致")


def _proof(title, page, all_pages, witnesses, filing_id):
    from .financial_dimensions import _filing

    _, end = _filing(filing_id)
    candidates = [table for table in page.tables if table.bbox[1] >= title.bbox[3]]
    if not candidates:
        raise ValueError("年度主表没有同页原生格槽")
    table = min(candidates, key=lambda item: item.bbox[1])
    leading = [r for r in page.regions if r.kind == "line" and title.bbox[3] <= r.bbox[1] < table.bbox[1]]
    units = [r for r in leading if _UNIT.fullmatch(_compact(r.exact_text))]
    if len(units) != 1:
        raise ValueError("年度主表没有唯一明确单位")
    statement = _STATEMENT[_TITLE.fullmatch(_compact(title.exact_text))[1]]
    captions = [r for r in leading if _compact(r.exact_text) == f"{end.year}年12月31日"]
    if statement == "balance" and len(captions) > 1:
        raise ValueError("年度资产负债表年末日期不唯一")
    tables, seams, bounds, printed_dates = [], [], None, False
    for _ in range(4):
        rs = {r.id: r for r in page.regions}
        grid, bounds = _projection(table, rs, bounds)
        if not tables and statement == "balance":
            printed_dates = bool(grid[0][1] and _is_date(rs[grid[0][1]].exact_text, end))
        tables.append(_table_proof(table, rs))
        if any(row[-1] == _END[statement] for row in _logical_rows(grid, rs)):
            break
        following = all_pages.get(page.physical_page + 1)
        if not following or not following.tables:
            raise ValueError("年度主表续页或完整结束锚点未捕获")
        target = min(following.tables, key=lambda item: item.bbox[1])
        seams.extend(r for r in page.regions if r.kind == "line" and r.bbox[1] > table.bbox[3])
        seams.extend(r for r in following.regions if r.kind == "line" and r.bbox[3] < target.bbox[1])
        page, table = following, target
    return {"version": _VERSION, "tables": tables,
            **({"period_basis": "printed-column-date"} if printed_dates else {}),
            "seams": [r.model_dump(mode="json") for r in seams],
            "leading_context": [r.model_dump(mode="json") for r in leading],
            "title": title.model_dump(mode="json"), "unit": units[0].model_dump(mode="json"),
            "caption": captions[0].model_dump(mode="json") if captions else None,
            **{key: region.model_dump(mode="json") for key, region in witnesses.items()}}


def derive_annual_values(evidence, filing_id, context_evidence=None):
    from .financial_dimensions import DimensionValue, _digest, _filing, _scale

    if not filing_id.endswith("FY"):
        return (), ()
    _validate_evidence(evidence)
    if context_evidence is not None:
        _validate_evidence(context_evidence)
        if context_evidence.pdf_sha256 != evidence.pdf_sha256:
            raise ValueError("年度主表与全文上下文不是同份原件")
    _, end = _filing(filing_id)
    pages = {p.physical_page: p for p in (*evidence.pages, *(context_evidence.pages if context_evidence else ())) }
    lines = [r for page in pages.values() for r in page.regions if r.kind == "line"]
    titles = [r for r in lines if _TITLE.fullmatch(_compact(r.exact_text))]
    if not titles:
        return (), ()
    calendar = _calendar_regions(lines)
    predicates = {
        "report": lambda r: re.fullmatch(r".*" + str(end.year) + r"年年度报告(?:全文)?", _compact(r.exact_text)),
        "security": lambda r: _security_pattern(filing_id).search(r.exact_text),
        "currency_definition": lambda r: _compact(r.exact_text) == "元指人民币元",
        "calendar_year": lambda r: bool(calendar) and r == calendar[0],
    }
    witnesses = {}
    for key, predicate in predicates.items():
        found = [r for r in lines if predicate(r)]
        if not found:
            label = {"report": "报告名称与年度", "security": "证券代码",
                     "currency_definition": "人民币单位释义", "calendar_year": "公历会计年度"}[key]
            return (), (f"年度主表缺少同原件的{label}明确证明，未猜测主体、币种或会计年度。",)
        witnesses[key] = min(found, key=lambda r: (r.physical_page, r.bbox[1]))
    values, refusals = [], []
    for title in titles:
        try:
            proof = _proof(title, pages[title.physical_page], pages, witnesses, filing_id)
            proof["calendar_context"] = [r.model_dump(mode="json") for r in calendar]
            _, _, _, _, _, logical = _context(proof, evidence.pdf_sha256, filing_id)
            for table, _, row_number, _, _, _ in logical:
                for side in (0, 1):
                    source = {**proof, "side": side}
                    try:
                        metric, cell, amount, scale, statement, interval, temporal, row, pieces = _value_spec(
                            source, evidence.pdf_sha256, filing_id, table.id, row_number)
                        values.append(DimensionValue(filing_id=filing_id,
                            observation_id="annual-" + _digest({"pdf": evidence.pdf_sha256, "cell": cell.id, "title": title.id}),
                            pdf_sha256=evidence.pdf_sha256, metric=metric, raw_value=cell.exact_text,
                            original_decimal=amount, amount_cny=_scale(amount, scale), scale=scale,
                            scope="consolidated", statement=statement, adjustment="not_stated",
                            start=interval[0], end=interval[1], temporal=temporal,
                            row=row, evidence=pieces, relative_proof=source))
                    except ValueError as error:
                        refusals.append(f"第{table.physical_page}页年度原格未绑定：{error}")
        except (ValueError, KeyError, IndexError) as error:
            refusals.append(f"第{title.physical_page}页{title.exact_text}：{error}")
    return tuple(values), tuple(dict.fromkeys(refusals))
