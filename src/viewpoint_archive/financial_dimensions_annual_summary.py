"""Bind annual recurring profit from a seven-column adjusted summary, never a rate.

Six individually replayed annual statement amounts must match the summary's
current and explicitly adjusted prior columns. Earlier years and unadjusted
columns remain in the proof and are never substituted for the chosen period.
"""
from __future__ import annotations

import json
import re
from functools import lru_cache

from ._financial_values import RowLocator
from ._research_financial import _compact, _piece
from .financial_dimensions_quarter import (
    _UNIT,
    _is_restatement_question,
    _read_table,
    _restatement_state,
    _same_disclosure,
    _source_region,
    _table_proof,
)

VERSION = "annual-summary-native-v1"
_ANCHORS = {"revenue", "parent_profit", "operating_cash_flow"}
_TARGET = "parent_profit_ex_nonrecurring"


def _context(proof, sha, filing_id):
    from .financial_dimensions import LABELS, DimensionValue, _dimension_numeric, _filing, _label

    if proof.get("version") != VERSION or not filing_id.endswith("FY"):
        raise ValueError("年度扣非摘要证明版本或申报期间不一致")
    start, end = _filing(filing_id)
    table, regions = _read_table(proof, sha)
    if len(table.grid) < 6 or any(len(row) != 7 for row in table.grid):
        raise ValueError("年度摘要必须完整保留七列原格")
    def text(row):
        return tuple(_compact(regions[x].exact_text) if x else "" for x in row)
    if (text(table.grid[0]) != ("", f"{end.year}年", f"{end.year - 1}年", "", "本年比上年增减", f"{end.year - 2}年", "")
            or text(table.grid[1]) != ("", "", "调整前", "调整后", "调整后", "调整前", "调整后")):
        raise ValueError("年度摘要年度、调整前后或增幅列头不明确")
    question, answer, unit = (_source_region(proof[key], sha) for key in
                              ("restatement_question", "restatement_answer", "unit"))
    match = _UNIT.fullmatch(_compact(unit.exact_text))
    if (match is None or question.physical_page != table.physical_page
            or answer.physical_page != table.physical_page or unit.physical_page != table.physical_page
            or not _is_restatement_question(question.exact_text)
            or _restatement_state(answer.exact_text) != "yes"
            or not _same_disclosure(question, answer)
            or not answer.bbox[3] <= unit.bbox[1] < table.bbox[1]
            or table.bbox[1] - unit.bbox[3] > 45
            or proof.get("restatement") != proof["restatement_answer"]):
        raise ValueError("年度摘要缺少同页明确重述声明和邻近单位")
    for raw in proof["leading_context"]:
        region = _source_region(raw, sha)
        if (region.physical_page != table.physical_page
                or not question.bbox[1] <= region.bbox[1] < table.bbox[1]):
            raise ValueError("年度摘要前置上下文位置不一致")
        if (region not in (question, answer, unit)
                and _compact(region.exact_text) not in {"追溯调整或重述原因", "同一控制下企业合并",
                                                        "会计政策变更", "会计差错更正", "其他原因"}):
            raise ValueError("年度摘要与重述声明之间有未知正文或范围变化")
    if len(proof.get("anchors", ())) != 6:
        raise ValueError("年度摘要缺少三项两期的六个合并主表锚点")
    anchors, keys = [], set()
    for raw in proof["anchors"]:
        value = DimensionValue.model_validate(raw)
        if (not value.relative_proof or value.relative_proof.get("version") != "annual-native-v1"
                or value.filing_id != filing_id or value.pdf_sha256 != sha
                or value.metric not in _ANCHORS or value.scope != "consolidated"
                or value.currency != "CNY" or value.scale != match[1]
                or value.temporal != "duration" or value.adjustment != "not_stated"):
            raise ValueError("年度摘要锚点不是同原件同单位的年度合并主表原格")
        side = 0 if (value.start, value.end) == (start, end) else 1 if (
            value.start == start.replace(year=start.year - 1) and value.end == end.replace(year=end.year - 1)) else None
        if side is None or (value.metric, side) in keys:
            raise ValueError("年度摘要锚点期间或指标重复")
        keys.add((value.metric, side))
        anchors.append((value, side))
    if keys != {(metric, side) for metric in _ANCHORS for side in (0, 1)}:
        raise ValueError("年度摘要未逐指标覆盖两期主表锚点")
    rows = {}
    for number, row in enumerate(table.grid[2:], 2):
        if text(row) == ("", f"{end.year}年末", f"{end.year - 1}年末", "", "本年末比上年末增减", f"{end.year - 2}年末", ""):
            break  # An explicitly different instant-balance block starts here.
        if not row[0]:
            raise ValueError("年度摘要缺少项目原格")
        label = _compact(regions[row[0]].exact_text)
        metric = LABELS.get(_label(label.removesuffix("（元）").removesuffix("(元)")))
        if metric is None and re.search(r"母公司|单体|个别|单位[：:]|币种[：:]|20\d{2}年|调整前|调整后|经重述|预测|备考|美元|港元|欧元", "".join(text(row))):
            raise ValueError("年度摘要流量区间出现新的范围、期间、单位或预测正文")
        if metric not in _ANCHORS | {_TARGET}:
            continue
        if metric in rows or any(x is None for x in row):
            raise ValueError("年度摘要目标项目重复或格槽不完整")
        states = [_dimension_numeric(regions[row[col]].exact_text) for col in (1, 3)]
        if any(state != "numeric" for state, _ in states):
            raise ValueError("年度摘要本期或调整后上期金额为空，未补零")
        # Complete numeric body rows establish seven stable lanes; merged year
        # headers must span their own annual lanes and never an adjacent year.
        bounds = tuple(regions[x].bbox[::2] for x in row)
        if not (all(abs(a[1] - b[0]) <= 1 for a, b in zip(bounds, bounds[1:]))
                and regions[row[1]].bbox[0] >= regions[table.grid[0][1]].bbox[0] - 1
                and abs(regions[row[1]].bbox[2] - regions[table.grid[0][1]].bbox[2]) <= 1
                and abs(bounds[2][0] - regions[table.grid[0][2]].bbox[0]) <= 1
                and abs(bounds[3][1] - regions[table.grid[0][2]].bbox[2]) <= 1):
            raise ValueError("年度摘要金额列没有对应明确年度格槽")
        for col in (2, 3, 4, 5, 6):
            subheader = regions[table.grid[1][col]]
            if any(abs(a - b) > 1 for a, b in zip(subheader.bbox[::2], bounds[col])):
                raise ValueError("年度摘要调整前后子表头没有对应金额列")
        for col, left, right in ((4, bounds[4][0], bounds[4][1]), (5, bounds[5][0], bounds[6][1])):
            year_header = regions[table.grid[0][col]]
            if any(abs(a - b) > 1 for a, b in zip(year_header.bbox[::2], (left, right))):
                raise ValueError("年度摘要增幅或更早年度列边界不明确")
        if rows and any(abs(a - b) > 1 for x, y in zip(bounds, next(iter(rows.values()))[3]) for a, b in zip(x, y)):
            raise ValueError("年度摘要目标行列边界不一致")
        rows[metric] = number, row, tuple(amount for _, amount in states), bounds
    if not _ANCHORS | {_TARGET} <= rows.keys():
        raise ValueError("年度摘要缺少扣非行或收入、归母、经营现金三项锚点")
    for value, side in anchors:
        if value.original_decimal != rows[value.metric][2][side]:
            raise ValueError("年度摘要本期或调整后上期列与合并主表金额不一致")
    return table, regions, unit, rows, anchors


@lru_cache(maxsize=16)
def _checked(encoded, sha, filing_id):
    return _context(json.loads(encoded), sha, filing_id)


def _spec(proof, sha, filing_id):
    from .financial_dimensions import _filing

    table, regions, unit, rows, anchors = _checked(
        json.dumps({key: value for key, value in proof.items() if key != "side"}, ensure_ascii=False, sort_keys=True),
        sha, filing_id)
    side = proof.get("side")
    if type(side) is not int or side not in (0, 1):
        raise ValueError("年度摘要列不是本期或明确调整后上期")
    number, row, amounts, _ = rows[_TARGET]
    col = 1 if side == 0 else 3
    header = regions[table.grid[0][1 if side == 0 else 2]]
    adjustment = regions[table.grid[1][3]]
    cell, label = regions[row[col]], regions[row[0]]
    source = next(value for value, s in anchors if value.metric == "revenue" and s == side)
    pieces = (_piece(cell, "value"), _piece(label, "label"), _piece(header, "header"),
              _piece(unit, "unit"), next(p for p in source.evidence if p.role == "scope"),
              _piece(header, "period"), _piece(adjustment, "adjustment"),
              *(_piece(_source_region(proof[key], sha), "continuation")
                for key in ("restatement_question", "restatement_answer")))
    locator = RowLocator(kind="native_grid", table_id=table.id, row_id=f"{table.id}:row:{number}",
                         slot=col, value_id=cell.id, label_ids=(label.id,))
    start, end = _filing(filing_id)
    interval = (start.replace(year=start.year-side), end.replace(year=end.year-side))
    return cell, amounts[side], source.scale, interval, locator, pieces


def validate_annual_summary_value(value):
    from .financial_dimensions import _scale

    cell, amount, scale, interval, row, pieces = _spec(value.relative_proof, value.pdf_sha256, value.filing_id)
    if (value.metric != _TARGET or value.raw_value != cell.exact_text or value.original_decimal != amount
            or value.amount_cny != _scale(amount, scale) or value.scale != scale or value.currency != "CNY"
            or value.scope != "consolidated" or value.statement != "key_accounting"
            or value.adjustment != ("not_stated" if value.relative_proof["side"] == 0 else "restated")
            or (value.start, value.end) != interval or value.temporal != "duration"
            or value.row != row or value.evidence != pieces):
        raise ValueError("年度扣非金额、期间、调整列或证据与原格不一致")


def derive_annual_summary_values(evidence, filing_id, native_values):
    from .financial_dimensions import DimensionValue, _digest, _scale

    if not filing_id.endswith("FY"):
        return (), ()
    values, refusals = [], []
    for page in evidence.pages:
        regions = {r.id: r for r in page.regions}
        for table in page.tables:
            first = table.grid[0]
            if len(first) != 7 or not first[1] or not _compact(regions[first[1]].exact_text).endswith("年"):
                continue
            try:
                lines = [r for r in page.regions if r.kind == "line" and r.bbox[3] <= table.bbox[1]]
                questions = [r for r in lines if _is_restatement_question(r.exact_text)]
                units = [r for r in lines if _UNIT.fullmatch(_compact(r.exact_text)) and table.bbox[1] - r.bbox[3] <= 45]
                if len(questions) != 1 or len(units) != 1:
                    raise ValueError("年度摘要缺少唯一同页重述问题或单位")
                answers = [r for r in lines if _restatement_state(r.exact_text) == "yes"
                            and _same_disclosure(questions[0], r)]
                if len(answers) != 1:
                    raise ValueError("年度摘要重述问题后没有唯一明确是/否声明")
                anchors = [v for v in native_values if v.metric in _ANCHORS and v.relative_proof
                           and v.relative_proof.get("version") == "annual-native-v1"]
                proof = {"version": VERSION, **_table_proof(table, regions),
                         "unit": units[0].model_dump(mode="json"),
                         "restatement_question": questions[0].model_dump(mode="json"),
                         "restatement_answer": answers[0].model_dump(mode="json"),
                         "restatement": answers[0].model_dump(mode="json"),
                         "leading_context": [r.model_dump(mode="json") for r in lines
                                             if r.bbox[1] >= questions[0].bbox[1]],
                         "anchors": [v.model_dump(mode="json") for v in anchors]}
                for side in (0, 1):
                    source = {**proof, "side": side}
                    cell, amount, scale, interval, row, pieces = _spec(source, evidence.pdf_sha256, filing_id)
                    values.append(DimensionValue(filing_id=filing_id,
                        observation_id="annual-summary-" + _digest({"pdf": evidence.pdf_sha256, "cell": cell.id}),
                        pdf_sha256=evidence.pdf_sha256, metric=_TARGET, raw_value=cell.exact_text,
                        original_decimal=amount, amount_cny=_scale(amount, scale), scale=scale,
                        scope="consolidated", statement="key_accounting",
                        adjustment="not_stated" if side == 0 else "restated",
                        start=interval[0], end=interval[1], temporal="duration", row=row,
                        evidence=pieces, relative_proof=source))
            except (ValueError, KeyError, IndexError) as error:
                refusals.append(f"第{page.physical_page}页年度扣非摘要：{error}")
    return tuple(values), tuple(dict.fromkeys(refusals))
