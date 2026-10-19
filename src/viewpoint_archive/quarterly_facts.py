"""Native quarterly highlight tables, with bounded source and continuation proofs."""
from __future__ import annotations

import hashlib
import re
from decimal import Decimal
from pathlib import Path

from ._financial_context import _numeric, _scale
from ._financial_pdf import _validate_evidence, capture_pdf
from ._research_financial import _FORBIDDEN, _UNIT, _compact, _furniture, _piece

_TITLE = re.compile(r"(?:[一二三四五六七八九十]+、)?(20\d{2})年分季度主要财务数据")
_ROWS = (
    ("营业收入", "revenue"),
    ("归属于上市公司股东的净利润", "parent_profit"),
    ("归属于上市公司股东的扣除非经常性损益后的净利润", "parent_profit_ex_nonrecurring"),
    ("经营活动产生的现金流量净额", "operating_cash_flow"),
)
_HEADERS = ("第一季度（1-3月份）", "第二季度（4-6月份）", "第三季度（7-9月份）", "第四季度（10-12月份）")
_COLUMN_TOLERANCE_PT = 2.0  # Adjacent pages may typeset the same five lanes ~1.8 pt differently.


def _header(text):
    return _compact(text).replace("(", "（").replace(")", "）").replace("月）", "月份）")


def _next_table(page, table, regions, following, boundary_row=None):
    if following is None or not following.tables:
        raise ValueError("季度表续页未在捕获范围内")
    target = following.tables[0]
    next_regions = {r.id: r for r in following.regions}
    if len(target.grid[0]) != 5:
        raise ValueError("季度表续页不是标签及四季金额列")
    if (any(not _furniture(r, page) for r in page.regions if r.kind == "line" and r.bbox[1] > table.bbox[3])
            or any(not _furniture(r, following) for r in following.regions
                   if r.kind == "line" and r.bbox[3] < target.bbox[1])):
        raise ValueError("季度表页缝存在其他说明或表格上下文")
    for row in target.grid:
        for col, key in enumerate(row):
            if key is None or not next_regions[key].exact_text.strip():
                continue
            source = regions[(boundary_row or table.grid[0])[col]].bbox
            actual = next_regions[key].bbox
            if any(abs(source[i] - actual[i]) > _COLUMN_TOLERANCE_PT for i in (0, 2)):
                raise ValueError("季度续页列边界不一致，禁止平移金额槽")
    return target, next_regions


def derive_quarterly(evidence, filing_id):
    """Require an explicit year, four interval headers, currency and ordered rows."""
    _validate_evidence(evidence)
    match = re.fullmatch(r"\d{6}-(20\d{2})FY", filing_id)
    if match is None:
        raise ValueError("季度摘要只接明确年度报告编号")
    year = int(match[1])
    values, refusals = [], []
    pages = {p.physical_page: p for p in evidence.pages}
    for page in evidence.pages:
        regions = {r.id: r for r in page.regions}
        for title in [r for r in page.regions if r.kind == "line" and _TITLE.fullmatch(_compact(r.exact_text))]:
            try:
                if int(_TITLE.fullmatch(_compact(title.exact_text))[1]) != year:
                    raise ValueError("季度摘要年度与财报编号不一致")
                tables = [t for t in page.tables if t.bbox[1] > title.bbox[3]]
                if not tables:
                    raise ValueError("季度标题后未定位到原生表格")
                table = min(tables, key=lambda t: t.bbox[1])
                grid = table.grid
                header_parts = []
                boundary_row = None
                data_offset = 1
                if len(grid[0]) == 13 and len(grid) >= 3:
                    # Some native PDF tables split their quarter names and month
                    # intervals into two rows and decorative narrow subcolumns.
                    slots, heads = (0, 1, 4, 7, 10), (2, 5, 8, 11)
                    if any(regions[k].exact_text.strip() for i, k in enumerate(grid[0]) if k and i not in heads):
                        raise ValueError("季度复合表头出现额外文本")
                    if any(k for i, k in enumerate(grid[1]) if i not in heads):
                        raise ValueError("季度月份表头存在跨槽内容")
                    header_parts = [[regions[grid[0][i]], regions[grid[1][i]]] for i in heads]
                    projected = []
                    for row in grid[2:]:
                        if any(k for i, k in enumerate(row) if i not in slots):
                            raise ValueError("季度金额行不在固定五个原生槽")
                        projected.append([row[i] for i in slots])
                    if not projected or any(k is None for k in projected[0]):
                        raise ValueError("季度金额边界缺失")
                    boundary_row = projected[0]
                    data_offset = 2
                    for col, parts in enumerate(header_parts, 1):
                        lane = regions[boundary_row[col]].bbox
                        if any(not lane[0] <= (h.bbox[0] + h.bbox[2]) / 2 <= lane[2] for h in parts):
                            raise ValueError("季度复合表头未落在对应金额列")
                    grid = [[grid[0][0], *(parts[0].id for parts in header_parts)], *projected]
                else:
                    if len(grid[0]) != 5 or any(x is None for x in grid[0]):
                        raise ValueError("季度表缺少明确四季列槽")
                    header_parts = [[regions[x]] for x in grid[0][1:]]
                if tuple(_header("".join(h.exact_text for h in parts)) for parts in header_parts) != _HEADERS:
                    raise ValueError("季度列头或月份区间不完整、乱序或包含累计期")
                context = [r for r in page.regions if r.kind == "line"
                           and title.bbox[3] <= r.bbox[1] < table.bbox[1]]
                units = [r for r in context if _UNIT.fullmatch(_compact(r.exact_text))]
                if len(units) != 1 or any(r not in units for r in context):
                    raise ValueError("季度表单位币种未唯一明确，或标题下有其他限定")
                scale = _UNIT.fullmatch(_compact(units[0].exact_text))[1]
                rows = [(page.physical_page, table, regions, i, row) for i, row in enumerate(grid[1:], data_offset)]
                labels = [_compact(reg[row[0]].exact_text) if row[0] else "" for _, _, reg, _, row in rows]
                extra_labels = {}
                if labels and labels[-1] == "经营活动产生的" and len(labels) == 4:
                    target, next_regions = _next_table(page, table, regions, pages.get(page.physical_page + 1), boundary_row)
                    continuation = target.grid[0]
                    if (len(target.grid) != 1 or any(next_regions[k].exact_text.strip() for k in continuation[1:] if k)
                            or _compact(next_regions[continuation[0]].exact_text) != "现金流量净额"):
                        raise ValueError("现金流行跨页标签未完整对应且存在其他金额")
                    labels[-1] += _compact(next_regions[continuation[0]].exact_text)
                    extra_labels["operating_cash_flow"] = next_regions[continuation[0]]
                if labels != [x[0] for x in _ROWS[:len(labels)]]:
                    raise ValueError("季度摘要行序不明确或出现其他指标")
                if len(labels) < len(_ROWS):
                    target, next_regions = _next_table(page, table, regions, pages.get(page.physical_page + 1), boundary_row)
                    rows += [(page.physical_page + 1, target, next_regions, i, row)
                             for i, row in enumerate(target.grid)]
                    labels = [_compact(reg[row[0]].exact_text) if row[0] else "" for _, _, reg, _, row in rows]
                if labels != [x[0] for x in _ROWS]:
                    raise ValueError("季度表未完整形成收入、归母、扣非及现金四行的原序列")
                if any(_FORBIDDEN.search(reg[x].exact_text) for _, _, reg, _, row in rows for x in row if x):
                    raise ValueError("季度格内有情景、预测或特殊口径限定")
                if boundary_row:
                    for _, _, reg, _, row in rows:
                        for col, key in enumerate(row):
                            if key and any(abs(reg[key].bbox[i] - regions[boundary_row[col]].bbox[i]) > _COLUMN_TOLERANCE_PT
                                           for i in (0, 2)):
                                raise ValueError("季度复合表金额格的原生边界发生移动")
                for (_, target, reg, index, row), (_, metric) in zip(rows, _ROWS, strict=True):
                    label = reg[row[0]]
                    for quarter, parts in enumerate(header_parts, 1):
                        cell = reg[row[quarter]] if row[quarter] else None
                        state, number = _numeric(cell.exact_text) if cell else ("blank", None)
                        if state != "numeric":
                            refusals.append({"metric": metric, "period": f"{year}Q{quarter}",
                                "reason": f"原格为{state}，没有替换为零"})
                            continue
                        pieces = [_piece(cell, "value"), _piece(label, "label"), *[_piece(h, "header") for h in parts],
                                  _piece(units[0], "unit"), _piece(title, "period"), _piece(title, "scope")]
                        if metric in extra_labels:
                            pieces.append(_piece(extra_labels[metric], "label"))
                        values.append({"id": cell.id, "observation_id": cell.id, "metric": metric,
                            "period": f"{year}Q{quarter}", "year": year, "quarter": quarter,
                            "raw_value": cell.exact_text, "amount_cny": str(_scale(number, scale)),
                            "unit": "元", "scale": scale, "currency": "CNY",
                            "scope": "issuer_reported_quarterly", "filing_id": filing_id,
                            "pdf_sha256": evidence.pdf_sha256, "adjustment": "as_reported_in_this_filing",
                            "row": {"table_id": target.id, "row_id": f"{target.id}:row:{index}",
                                    "slot": quarter, "value_id": cell.id, "label_ids": [label.id] +
                                    ([extra_labels[metric].id] if metric in extra_labels else [])},
                            "evidence": [p.model_dump(mode="json") for p in pieces]})
            except (ValueError, IndexError, KeyError) as error:
                refusals.append({"physical_page": page.physical_page, "reason": str(error)})
    return {"schema_version": "native-quarterly-v1", "filing_id": filing_id,
        "pdf_sha256": evidence.pdf_sha256, "values": values, "refusals": refusals,
        "source_pages": sorted(pages), "rules_sha256": hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
        "scope": "本份年度报告明确列示的四季财务摘要。单季比较保留季节性；不擅自跨呈报版本作同比。"}


def build_quarterly_facts(path, document, filing_id):
    found = [p.number for p in document.pages if _TITLE.search(_compact(p.text))]
    pages = sorted({n for p in found for n in (p, p + 1) if n <= len(document.pages)})
    if not pages:
        return None
    if len(pages) > 8:
        raise ValueError("季度表候选超过八页，不能自动选择")
    evidence = capture_pdf(Path(path), expected_sha256=document.sha256, pages=tuple(pages))
    return derive_quarterly(evidence, filing_id), evidence


def tieout_quarters(entry, annual_analysis):
    result = {}
    for c in annual_analysis.get("comparisons", []):
        current = c.get("current")
        items = [v for v in entry["values"] if v["metric"] == c["metric"]]
        if current is None or len(items) != 4:
            continue
        total = sum((Decimal(v["amount_cny"]) for v in items), Decimal(0))
        value = Decimal(current["amount_cny"])
        result[c["metric"]] = {"quarter_sum": str(total), "annual_value": str(value),
            "status": "matches" if total == value else "mismatch"}
    return result
