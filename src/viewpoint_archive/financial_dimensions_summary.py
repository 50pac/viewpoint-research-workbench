"""Bind key-accounting rows only after six native consolidated amounts reconcile.

Relative labels such as 本报告期 do not establish a period or consolidation scope
alone. Three independent main-statement rows, in both comparison columns, provide
that proof; the growth-rate column is never read as an amount.
"""

from __future__ import annotations

from ._financial_pdf import Region, Table, _identity, _recipe
from ._financial_values import RowLocator
from ._research_financial import _UNIT, _compact, _piece

_ANCHORS = {"revenue", "profit_before_tax", "operating_cash_flow"}
_ADDITIONS = {"parent_profit", "parent_profit_ex_nonrecurring"}


def _table_context(table, regions, anchors, filing_id, pdf_sha256):
    from .financial_dimensions import LABELS, DimensionValue, _dimension_numeric, _filing, _label

    recipe = _recipe()
    if table.id != _identity("table", pdf_sha256, recipe, table.model_dump(include={"physical_page", "bbox"})):
        raise ValueError("主要会计数据表身份与原件不一致")
    referenced = {x for row in table.grid for x in row if x}
    if not referenced <= regions.keys():
        raise ValueError("主要会计数据原格证明不完整")
    for identifier in referenced:
        region = regions[identifier]
        if (region.kind != "cell" or region.table_id != table.id
                or region.physical_page != table.physical_page
                or region.id != _identity("region", pdf_sha256, recipe, region.model_dump(exclude={"id"}))):
            raise ValueError("主要会计数据原格身份、坐标或内容不一致")
    if len(table.grid[0]) != 4 or any(x is None for x in table.grid[0]):
        raise ValueError("主要会计数据须有项目、两期间和增幅四个明确原格")
    first = tuple(_compact(regions[x].exact_text) for x in table.grid[0])
    if first[:3] != ("主要会计数据", "本报告期", "上年同期") or first[3] != "本报告期比上年同期增减(%)":
        raise ValueError("主要会计数据期间列或增幅列未明确")
    if any(marker in r.exact_text for r in regions.values()
           for marker in ("调整前", "调整后", "经重述", "母公司", "预测", "备考")):
        raise ValueError("主要会计数据存在尚未支持的调整、范围或预测标记")
    rows = {}
    for number, row in enumerate(table.grid[1:], 1):
        if not row[0]:
            raise ValueError("主要会计数据项目原格缺失")
        label = regions[row[0]]
        if _compact(label.exact_text) == "":
            break  # A later instant-balance header is outside this flow block.
        metric = LABELS.get(_label(label.exact_text))
        if metric not in _ANCHORS | _ADDITIONS:
            continue
        if metric in rows or any(x is None for x in row):
            raise ValueError("主要会计数据目标项目重复或格槽不完整")
        amounts = tuple(_dimension_numeric(regions[x].exact_text) for x in row[1:3])
        if any(state != "numeric" for state, _ in amounts):
            raise ValueError("主要会计数据目标金额不是明确数值，未补零")
        bounds = tuple(regions[x].bbox[::2] for x in table.grid[0])
        if any(abs(a - b) > 1 for col, x in enumerate(row)
               for a, b in zip(regions[x].bbox[::2], bounds[col])):
            raise ValueError("主要会计数据原格没有对应唯一期间列")
        rows[metric] = (number, row, tuple(amount for _, amount in amounts))
    if not _ANCHORS <= rows.keys():
        raise ValueError("主要会计数据缺少收入、税前利润及经营现金三项勾稽锚点")
    checked = [DimensionValue.model_validate(v.model_dump() if isinstance(v, DimensionValue) else v)
               for v in anchors]
    if len(checked) != 6:
        raise ValueError("主要会计数据须保留三项目两期间的六个主表锚点")
    start, end = _filing(filing_id)
    sides = {}
    for anchor in checked:
        if (anchor.statement not in {"income", "cash_flow"} or anchor.scope != "consolidated"
                or anchor.adjustment != "not_stated" or anchor.filing_id != filing_id
                or anchor.pdf_sha256 != pdf_sha256 or anchor.metric not in _ANCHORS
                or anchor.temporal != "duration"):
            raise ValueError("主要会计数据锚点不是同一原件明确合并流量原格")
        side = 0 if (anchor.start, anchor.end) == (start, end) else 1 if (
            anchor.start.month == start.month and anchor.start.day == start.day
            and anchor.end.month == end.month and anchor.end.day == end.day
            and anchor.start.year == start.year - 1 and anchor.end.year == end.year - 1
        ) else None
        key = anchor.metric, side
        if side is None or key in sides or anchor.original_decimal != rows[anchor.metric][2][side]:
            raise ValueError("主要会计数据与合并主表的期间或金额未逐列勾稽")
        sides[key] = anchor
    if set(sides) != {(metric, side) for metric in _ANCHORS for side in (0, 1)}:
        raise ValueError("主要会计数据主表锚点未覆盖全部项目和期间")
    if len({a.scale for a in checked}) != 1:
        raise ValueError("主要会计数据主表锚点币种单位不一致")
    return rows, sides


def derive_summary_values(evidence, filing_id, native_values):
    from .financial_dimensions import DimensionValue, _digest, _scale

    values, refusals = [], []
    for page in evidence.pages:
        regions = {r.id: r for r in page.regions}
        for table in page.tables:
            if not table.grid[0][0] or _compact(regions[table.grid[0][0]].exact_text) != "主要会计数据":
                continue
            try:
                units = [r for r in page.regions if r.kind == "line" and r.bbox[3] <= table.bbox[1]
                         and table.bbox[1] - r.bbox[3] <= 45 and _UNIT.fullmatch(_compact(r.exact_text))]
                if len(units) != 1:
                    raise ValueError("主要会计数据缺少邻近唯一明确人民币单位")
                anchors = []
                for metric in sorted(_ANCHORS):
                    candidates = [v for v in native_values if v.metric == metric
                                  and v.scope == "consolidated" and v.statement in {"income", "cash_flow"}]
                    by_period = {}
                    for value in candidates:
                        by_period.setdefault((value.start, value.end), []).append(value)
                    if len(by_period) != 2 or any(len({v.amount_cny for v in group}) != 1
                                                 for group in by_period.values()):
                        raise ValueError("主要会计数据主表锚点缺失或冲突")
                    anchors.extend(sorted(group, key=lambda v: v.observation_id)[0]
                                   for _, group in sorted(by_period.items(), reverse=True))
                rows, sides = _table_context(table, regions, anchors, filing_id, evidence.pdf_sha256)
                scale = _UNIT.fullmatch(_compact(units[0].exact_text))[1]
                if scale != anchors[0].scale:
                    raise ValueError("主要会计数据单位与勾稽主表不一致")
                table_regions = {x: regions[x] for row in table.grid for x in row if x}
                proof = {"table": table.model_dump(mode="json"),
                         "regions": [r.model_dump(mode="json") for r in table_regions.values()],
                         "anchors": [v.model_dump(mode="json") for v in anchors]}
                for metric in sorted(_ADDITIONS & rows.keys()):
                    row_number, row, amounts = rows[metric]
                    for side, col in enumerate((1, 2)):
                        anchor = sides["revenue", side]
                        cell, label, header = (regions[row[col]], regions[row[0]], regions[table.grid[0][col]])
                        pieces = (_piece(cell, "value"), _piece(label, "label"), _piece(header, "header"),
                                  _piece(units[0], "unit"),
                                  next(p for p in anchor.evidence if p.role == "scope"),
                                  next(p for p in anchor.evidence if p.role == "period"),
                                  _piece(regions[table.grid[0][0]], "continuation"),
                                  *(p.model_copy(update={"role": "continuation"})
                                    for v in anchors for p in v.evidence if p.role == "value"))
                        values.append(DimensionValue(
                            filing_id=filing_id, observation_id="summary-" + _digest(
                                {"pdf": evidence.pdf_sha256, "cell": cell.id, "header": header.id}),
                            pdf_sha256=evidence.pdf_sha256, metric=metric, raw_value=cell.exact_text,
                            original_decimal=amounts[side], amount_cny=_scale(amounts[side], scale),
                            scale=scale, scope="consolidated", statement="key_accounting",
                            adjustment="not_stated", start=anchor.start, end=anchor.end, temporal="duration",
                            row=RowLocator(kind="native_grid", table_id=table.id,
                                           row_id=f"{table.id}:row:{row_number}", slot=col,
                                           value_id=cell.id, label_ids=(label.id,)),
                            evidence=pieces, summary_proof=proof,
                        ))
            except (ValueError, KeyError, IndexError) as exc:
                refusals.append(f"第{page.physical_page}页主要会计数据：{exc}")
    return tuple(values), tuple(refusals)


def validate_summary_value(value):
    from .financial_dimensions import LABELS, _label

    proof = value.summary_proof
    table = Table.model_validate(proof["table"])
    regions = {r.id: r for r in map(Region.model_validate, proof["regions"])}
    rows, sides = _table_context(table, regions, proof["anchors"], value.filing_id, value.pdf_sha256)
    if value.metric not in _ADDITIONS or value.row.table_id != table.id or value.scope != "consolidated":
        raise ValueError("主要会计数据指标或行来源不一致")
    row_number, row, amounts = rows[value.metric]
    side = value.row.slot - 1
    if side not in (0, 1):
        raise ValueError("增幅列不可作为主要会计数据金额")
    anchor = sides["revenue", side]
    if (value.row.row_id != f"{table.id}:row:{row_number}" or value.row.value_id != row[side + 1]
            or value.row.label_ids != (row[0],) or value.original_decimal != amounts[side]
            or value.scale != anchor.scale or value.adjustment != "not_stated"
            or (value.start, value.end, value.temporal) != (anchor.start, anchor.end, "duration")):
        raise ValueError("主要会计数据的原格、期间或单位与主表勾稽不一致")
    pieces = {p.role: p for p in value.evidence if p.role != "continuation"}
    if any(pieces[role].exact_text != regions[identifier].exact_text
           or pieces[role].bbox != regions[identifier].bbox or pieces[role].id != identifier
           for role, identifier in (("value", row[side + 1]), ("label", row[0]),
                                    ("header", table.grid[0][side + 1]))):
        raise ValueError("主要会计数据证据未对应原格")
    if (LABELS.get(_label(pieces["label"].exact_text)) != value.metric
            or _UNIT.fullmatch(_compact(pieces["unit"].exact_text)) is None
            or _UNIT.fullmatch(_compact(pieces["unit"].exact_text))[1] != value.scale):
        raise ValueError("主要会计数据标签或人民币单位证明不一致")
    for role in ("scope", "period"):
        if pieces[role] != next(p for p in anchor.evidence if p.role == role):
            raise ValueError("主要会计数据没有保留合并主表期间范围证明")
