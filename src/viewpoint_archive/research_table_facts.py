"""Strict annual A/E/F research-table values bound to contiguous frozen text.

This is a statement-of-what-the-report-lists reader, not an accounting audit or
an independent forecast. It refuses ambiguous headers, missing units/columns,
wrapped rows and cross-page guesses instead of shifting cells left or right.
"""
from __future__ import annotations

import re

from .domain import Quote, verify_quote

TABLE_FACTS_VERSION = "research-annual-table-1.2"
_YEAR = re.compile(r"(?<!\d)(20\d{2})\s*([AEF])(?![A-Za-z])", re.I)
_NUMBER = r"[-+]?\d+(?:,\d{3})*(?:\.\d+)?"
_TABLE_UNIT = re.compile(r"(?:单位\s*[:：]\s*)?[（(]?\s*(人民币\s*百万元|百万\s*人民币)\s*[）)]?\s*$")
_METRICS = {
    "营业收入": ("营业收入", "amount"), "营业总收入": ("营业总收入", "amount"),
    "归属母公司净利润": ("归母净利润", "amount"), "归属于母公司股东的净利润": ("归母净利润", "amount"),
    "归属于上市公司股东的净利润": ("归母净利润", "amount"), "归母净利润": ("归母净利润", "amount"),
    "每股收益EPS": ("每股收益", "amount"), "每股收益": ("每股收益", "amount"),
    "摊薄每股收益": ("摊薄每股收益", "amount"), "基本每股收益": ("基本每股收益", "amount"),
}
_ROW = re.compile(r"^\s*(?P<label>" + "|".join(sorted(map(re.escape, _METRICS), key=len, reverse=True)) +
                  r")\s*(?:[（(]\s*(?P<unit>[^）)]+)\s*[）)])?\s*(?P<body>.*)$", re.I)
_FLAT_ROW = re.compile(r"(?<![\u3400-\u9fffA-Za-z])(?P<label>" +
    "|".join(sorted(map(re.escape, _METRICS), key=len, reverse=True)) +
    r")\s*(?:[（(]\s*(?P<unit>[^）)]+)\s*[）)])?", re.I)


def _flat_headers(text):
    """Canonical Page.text intentionally collapses line breaks to spaces.

    A header is still a contiguous sequence of A/E/F years. Separate sequences
    remain separate headers; unrelated text cannot stitch them into one table.
    """
    groups = []
    for match in _YEAR.finditer(text):
        if groups and not text[groups[-1][-1].end():match.start()].strip():
            groups[-1].append(match)
        else:
            groups.append([match])
    return [group for group in groups if len(group) >= 2]


def annual_table_observations(document) -> dict:
    """Return numeric observations and explicit rejection gaps for each page."""
    output = {"version": TABLE_FACTS_VERSION, "observations": [], "gaps": []}

    def gap(page, reason):
        entry = {"document_id": document.id, "page": page, "reason": reason}
        if entry not in output["gaps"]:
            output["gaps"].append(entry)

    for page in document.pages:
        if page.status != "text":
            continue
        lines = list(re.finditer(r"[^\r\n]+", page.text))
        headers = []
        flat = len(lines) == 1
        for index, line in enumerate(lines):
            years = list(_YEAR.finditer(line[0]))
            if len(years) >= 2:
                headers.append((index, line, years))
        if flat:
            headers = [(0, lines[0], group) for group in _flat_headers(page.text)]
        if not headers:
            if any(_ROW.match(line[0]) for line in lines) or (flat and _FLAT_ROW.search(page.text)):
                gap(page.number, "发现候选财务行，但本物理页没有唯一明确的年度A/E/F列头；未跨页猜测列序。")
            continue
        if len(headers) != 1:
            gap(page.number, "本物理页存在多个年度A/E/F表头，表格归属有歧义，未自动绑定。")
            continue
        header_index, header_line, year_matches = headers[0]
        years = [int(match[1]) for match in year_matches]
        if (not 2 <= len(years) <= 6 or len(set(years)) != len(years)
                or years != sorted(years) or any(b-a != 1 for a, b in zip(years, years[1:]))):
            gap(page.number, "年度列头重复、次序或年距不明确，未自动分配数值。")
            continue
        header_start = header_line.start() + year_matches[0].start()
        # The same table may state its amount unit immediately before the
        # year header. It cannot supply a per-share unit or another table's
        # unit; the complete header+unit stays in every resulting quote.
        unit_prefix_start = max(0, header_start - 100)
        table_unit = _TABLE_UNIT.search(page.text[unit_prefix_start:header_start])
        table_unit_start = unit_prefix_start + table_unit.start() if table_unit else header_start
        row_entries = []
        if flat:
            header_end = year_matches[-1].end()
            candidates = list(_FLAT_ROW.finditer(page.text, header_end, min(len(page.text), header_end+2500)))
            for index, row in enumerate(candidates):
                end = candidates[index+1].start() if index+1 < len(candidates) else min(len(page.text), header_end+2500)
                row_entries.append((0, row["label"], row["unit"] or "", page.text[row.end():end], row.end()))
        else:
            for row_index, line in enumerate(lines[header_index+1:header_index+17], header_index+1):
                row = _ROW.match(line[0])
                if row is not None:
                    row_entries.append((row_index, row["label"], row["unit"] or "", row["body"],
                                        line.start()+row.start("body")))
        for row_index, label, raw_unit, body, body_start in row_entries:
            raw_unit = raw_unit.strip()
            unit = re.sub(r"\s+", "", raw_unit)
            inherited_unit = not unit and table_unit and _METRICS[label][0] != "每股收益"
            if inherited_unit:
                raw_unit, unit = table_unit[0].strip(), "百万元"
            if unit not in {"亿元", "百万元", "万元", "元", "元/股", "元／股"}:
                gap(page.number, f"{label}未明确列示受支持的金额／每股单位，未借用邻行单位。")
                continue
            cursor, values = 0, []
            for _ in years:
                number = re.match(r"\s*(" + _NUMBER + r")(?=\s|$)", body[cursor:])
                if number is None:
                    break
                values.append(number[1])
                cursor += number.end()
            if len(values) != len(years):
                gap(page.number, f"{label}数值列不足或存在缺失格，未补零、移列或拼接下一行。")
                continue
            # Chinese prose from an adjacent PDF column may follow the exact
            # cells. Another number/dash as the next cell is ambiguous.
            tail = body[cursor:].lstrip()
            if tail and re.match(r"[-+\d—–~]|\([\d-]", tail):
                gap(page.number, f"{label}数值列多于年度列头或有未识别数值，停止自动绑定。")
                continue
            # The literal row and literal header are in a single physical-page
            # quote, including any intervening unrelated column text unchanged.
            row_end = body_start + cursor
            quote = verify_quote(Quote(document_id=document.id, page=page.number,
                text=page.text[table_unit_start:row_end]), {document.id: document}).model_dump(mode="json")
            metric, measure = _METRICS[label]
            for column, (match, value) in enumerate(zip(year_matches, values, strict=True), 1):
                nature = "actual" if match[2].upper() == "A" else "forecast"
                output["observations"].append({"document_id": document.id, "page": page.number,
                    "metric": metric, "raw_metric": label, "period": match[1], "nature": nature,
                    "period_type": "annual", "measure": measure, "value": value.replace(",", ""),
                    "raw_value": value, "unit": "元/股" if metric.endswith("每股收益") or metric == "每股收益" else unit,
                    "raw_unit": raw_unit, "relation": "point", "quote": quote,
                    "binding": {"method": TABLE_FACTS_VERSION, "column": column, "header": match[0],
                                "header_line": header_index+1, "row_line": row_index+1,
                                "row_label": label, "row_values": values,
                                "unit_binding": "same-table-explicit-CNY-header" if inherited_unit else "explicit-row-unit",
                                "unit_text": raw_unit,
                                "canonical_flat_text": flat, "body_start": body_start},
                    "scope": "仅确认研报明确年度列头下的列示值；A为报告列示历史数，E/F为机构预测，不证明实际值已审计或预测会实现。"})
    return output
