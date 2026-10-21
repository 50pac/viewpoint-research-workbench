"""Ordinary accounting summaries require six independently replayed main cells."""

from __future__ import annotations

import re

from ._financial_values import RowLocator
from ._research_financial import _compact, _piece
from .financial_dimensions_quarter import _UNIT, _furniture, _read_table, _source_region, _table_proof

VERSION = "reconciled-summary-native-v2"
ANCHORS = {"revenue", "parent_profit", "operating_cash_flow"}
TARGET = "parent_profit_ex_nonrecurring"


def _context(proof, sha, filing_id):
    from .financial_dimensions import DimensionValue, LABELS, _dimension_numeric, _filing, _label

    if proof.get("version") != VERSION or filing_id.endswith("Q3"):
        raise ValueError("普通摘要证明版本不符或单季与累计期间尚未分列")
    tables = [_read_table(raw, sha) for raw in proof["tables"]]
    if not 1 <= len(tables) <= 2:
        raise ValueError("普通摘要只允许同页或相邻两页完整原格")
    first, rs = tables[0]
    header = tuple(_compact(rs[x].exact_text) if x else "" for x in first.grid[0])
    start, end = _filing(filing_id)
    if filing_id.endswith("FY"):
        valid = (
            len(header) == 5
            and header[:3] == ("主要会计数据", f"{end.year}年", f"{end.year - 1}年")
            and "增减" in header[3]
            and header[4] == f"{end.year - 2}年"
        )
    else:
        current = "本报告期" if filing_id.endswith("Q1") else "本报告期（1－6月）"
        valid = (
            len(header) == 4
            and header[0] in {"项目", "主要会计数据"}
            and header[1].replace("-", "－").replace("—", "－") == current
            and header[2] == "上年同期"
            and "增减" in header[3]
            and "%" in header[3]
        )
    if not valid:
        raise ValueError("普通摘要期间、增幅或历史年度列不明确")
    bounds = [rs[x].bbox[::2] for x in first.grid[0]]
    rows = {}
    for index, (table, regions) in enumerate(tables):
        if index and table.physical_page != first.physical_page + 1:
            raise ValueError("普通摘要不是相邻物理页")
        for number, row in enumerate(table.grid):
            if len(row) != len(header):
                raise ValueError("普通摘要续页列数变化")
            text = "".join(_compact(regions[x].exact_text) for x in row if x)
            if re.search(r"调整前|调整后|经重述|预测|备考|母公司(?:报表|专用|口径)", text):
                raise ValueError("普通摘要存在未支持的调整、预测或新范围")
            if not row[0]:
                continue
            metric = LABELS.get(
                _label(regions[row[0]].exact_text).removesuffix("（元）").removesuffix("(元)")
            )
            if metric not in ANCHORS | {TARGET}:
                continue
            if metric in rows or not row[1] or not row[2]:
                raise ValueError("普通摘要指标重复或金额格缺失")
            amounts = tuple(_dimension_numeric(regions[row[col]].exact_text) for col in (1, 2))
            if any(state != "numeric" for state, amount in amounts):
                raise ValueError("普通摘要金额非明确数值，不补零")
            for col in (1, 2):
                if any(abs(a - b) > 1 for a, b in zip(regions[row[col]].bbox[::2], bounds[col])):
                    raise ValueError("普通摘要金额跨越原年度列")
            rows[metric] = table, regions, number, row, tuple(amount for _, amount in amounts)
    if not ANCHORS | {TARGET} <= rows.keys():
        raise ValueError("普通摘要缺少三项完整勾稽项目或扣非原格")
    if any(not _furniture(_source_region(raw, sha)) for raw in proof.get("seams", [])):
        raise ValueError("普通摘要页缝含新期间、范围或未知正文")
    raw_anchors = proof.get("anchors") or []
    if len(raw_anchors) != 6:
        raise ValueError("普通摘要须由三项两期六个原生主表金额勾稽")
    pairs = {}
    for raw in raw_anchors:
        value = DimensionValue.model_validate(raw)
        if (
            value.statement not in {"income", "cash_flow"}
            or value.scope != "consolidated"
            or value.filing_id != filing_id
            or value.pdf_sha256 != sha
            or value.currency != "CNY"
            or value.metric not in ANCHORS
            or value.adjustment != "not_stated"
            or value.temporal != "duration"
            or value.row.kind != "native_grid"
            or value.word_proof is not None
            or value.summary_proof is not None
        ):
            raise ValueError("普通摘要锚点非同原件已绑定合并主表金额")
        side = (
            0
            if (value.start, value.end) == (start, end)
            else 1
            if (
                value.start == start.replace(year=start.year - 1)
                and value.end == end.replace(year=end.year - 1)
            )
            else None
        )
        if (
            side is None
            or (value.metric, side) in pairs
            or value.original_decimal != rows[value.metric][-1][side]
            or value.original_decimal == 0
        ):
            raise ValueError("普通摘要六个非零原格未按指标与期间逐一匹配")
        pairs[value.metric, side] = value
    if len({v.scale for v in pairs.values()}) != 1:
        raise ValueError("普通摘要勾稽单位不一致")
    for raw in proof.get("leading_context", []):
        region = _source_region(raw, sha)
        if region.physical_page != first.physical_page or not 0 <= first.bbox[1] - region.bbox[3] <= 60:
            raise ValueError("普通摘要前置单位上下文位置不符")
        text = _compact(region.exact_text)
        if re.search(r"美元|港元|欧元|预测|备考|母公司(?:报表|专用|口径)", text):
            raise ValueError("普通摘要前置上下文存在不同币种或范围")
        if "单位" in text or "币种" in text:
            match = _UNIT.fullmatch(text)
            if match is None or match[1] != next(iter(pairs.values())).scale:
                raise ValueError("普通摘要明示单位与主表金额勾稽单位不一致")
    return tables, rows, pairs


def _spec(proof, sha, filing_id, side):
    tables, rows, pairs = _context(proof, sha, filing_id)
    table, regions, number, row, amounts = rows[TARGET]
    anchor = pairs["revenue", side]
    cell, label = regions[row[side + 1]], regions[row[0]]
    header = tables[0][1][tables[0][0].grid[0][side + 1]]
    # Six exact, nonzero raw-amount equalities establish the summary's shared
    # scale without inventing a unit line absent from a quarterly cover page.
    pieces = (
        _piece(cell, "value"),
        _piece(label, "label"),
        _piece(header, "header"),
        *(next(p for p in anchor.evidence if p.role == role) for role in ("unit", "scope", "period")),
        *(
            p.model_copy(update={"role": "continuation"})
            for v in pairs.values()
            for p in v.evidence
            if p.role == "value"
        ),
    )
    locator = RowLocator(
        kind="native_grid",
        table_id=table.id,
        row_id=f"{table.id}:row:{number}",
        slot=side + 1,
        value_id=cell.id,
        label_ids=(label.id,),
    )
    return anchor, cell, amounts[side], locator, pieces


def validate_value(value):
    from .financial_dimensions import _scale

    side = value.summary_proof.get("side")
    if type(side) is not int or side not in (0, 1):
        raise ValueError("普通摘要金额列无效")
    anchor, cell, amount, row, pieces = _spec(value.summary_proof, value.pdf_sha256, value.filing_id, side)
    if (
        value.metric != TARGET
        or value.raw_value != cell.exact_text
        or value.original_decimal != amount
        or value.amount_cny != _scale(amount, anchor.scale)
        or value.scale != anchor.scale
        or value.currency != "CNY"
        or value.scope != "consolidated"
        or value.adjustment != "not_stated"
        or value.temporal != "duration"
        or (value.start, value.end) != (anchor.start, anchor.end)
        or value.row != row
        or value.evidence != pieces
    ):
        raise ValueError("普通摘要金额、期间或完整原格证明不一致")


def derive_values(evidence, filing_id, native_values, context=None):
    from .financial_dimensions import LABELS, DimensionValue, _digest, _filing, _label, _scale

    if filing_id.endswith("Q3"):
        return (), ()
    start, end = _filing(filing_id)
    anchors = []
    for metric in sorted(ANCHORS):
        for a, b in ((start, end), (start.replace(year=start.year - 1), end.replace(year=end.year - 1))):
            candidates = [
                v
                for v in native_values
                if v.metric == metric
                and v.scope == "consolidated"
                and v.statement in {"income", "cash_flow"}
                and (v.start, v.end) == (a, b)
                and v.adjustment == "not_stated"
            ]
            if not candidates or len({v.amount_cny for v in candidates}) != 1:
                return (), ()
            anchors.append(sorted(candidates, key=lambda v: v.observation_id)[0])
    pages = {p.physical_page: p for p in (*evidence.pages, *(context.pages if context else ()))}
    values, refusals = [], []
    for number, page in sorted(pages.items()):
        regions = {r.id: r for r in page.regions}
        for table in page.tables:
            if not table.grid[0][0] or _compact(regions[table.grid[0][0]].exact_text) not in {
                "主要会计数据",
                "项目",
            }:
                continue
            chosen = [(table, regions)]
            present = {
                LABELS.get(_label(regions[row[0]].exact_text).removesuffix("（元）").removesuffix("(元)"))
                for row in table.grid
                if row[0]
            }
            needs_continuation = not (ANCHORS | {TARGET}).issubset(present)
            if filing_id.endswith("Q1") and needs_continuation and number + 1 in pages:
                nextpage = pages[number + 1]
                if nextpage.tables:
                    chosen.append(
                        (min(nextpage.tables, key=lambda t: t.bbox[1]), {r.id: r for r in nextpage.regions})
                    )
            seams = []
            if len(chosen) == 2:
                seams.extend(r for r in page.regions if r.kind == "line" and r.bbox[1] > table.bbox[3])
                seams.extend(
                    r for r in nextpage.regions if r.kind == "line" and r.bbox[3] < chosen[1][0].bbox[1]
                )
            proof = {
                "version": VERSION,
                "tables": [_table_proof(t, rs) for t, rs in chosen],
                "seams": [r.model_dump(mode="json") for r in seams],
                "anchors": [v.model_dump(mode="json") for v in anchors],
                "leading_context": [
                    r.model_dump(mode="json")
                    for r in page.regions
                    if r.kind == "line" and 0 <= table.bbox[1] - r.bbox[3] <= 60
                ],
            }
            try:
                for side in (0, 1):
                    pinned = {**proof, "side": side}
                    anchor, cell, amount, row, pieces = _spec(pinned, evidence.pdf_sha256, filing_id, side)
                    values.append(
                        DimensionValue(
                            filing_id=filing_id,
                            observation_id="summary-v2-" + _digest({"cell": cell.id}),
                            pdf_sha256=evidence.pdf_sha256,
                            metric=TARGET,
                            raw_value=cell.exact_text,
                            original_decimal=amount,
                            amount_cny=_scale(amount, anchor.scale),
                            scale=anchor.scale,
                            scope="consolidated",
                            statement="key_accounting",
                            adjustment="not_stated",
                            start=anchor.start,
                            end=anchor.end,
                            temporal="duration",
                            row=row,
                            evidence=pieces,
                            summary_proof=pinned,
                        )
                    )
            except ValueError as error:
                if any("扣除非经常性损益" in r.exact_text for r in regions.values()):
                    refusals.append(f"第{number}页普通扣非摘要：{error}")
    return tuple(values), tuple(refusals)
