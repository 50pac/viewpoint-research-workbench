"""Bind relative-column quarterly statements to original dated report evidence.

The original dated-changes-table proof remains replayable. A separate v2 proof
can use a same-report, explicitly dated consolidated balance sheet for Q1; Q3
flows still require an explicit year-to-date caption. Growth columns never
become amounts and empty cells never become zero.
"""

from __future__ import annotations

import json
import re
from datetime import timedelta
from functools import lru_cache

from ._financial_pdf import Region, Table, _identity, _recipe, _validate_evidence
from ._financial_values import RowLocator
from ._research_financial import _compact, _piece

_TITLE = re.compile(r"^(?:(?:\d+|[一二三四五六七八九十]+)[、.．])?(合并资产负债表|合并利润表|合并现金流量表|合并年初到报告期末利润表|合并年初到报告期末现金流量表)$")
_STATEMENT = {"合并资产负债表": "balance", "合并利润表": "income", "合并现金流量表": "cash_flow",
              # Shenzhen third-quarter reports name the cumulative period in the title itself.
              "合并年初到报告期末利润表": "income", "合并年初到报告期末现金流量表": "cash_flow"}
_YEAR_TO_DATE_TITLE = "年初到报告期末"
_FORBIDDEN = re.compile(r"预测|模拟|备考|特殊口径|美元|港元|欧元|外币报表|记账本位币|功能货币")
_FORBIDDEN_BASIS = re.compile(r"预测|模拟|备考|特殊口径|外币报表|记账本位币|功能货币")
_UNIT = re.compile(r"^单位[：:](元|千元|万元|亿元)(?:币种[：:]人民币)?$")
_CURRENCY_LIMIT = "币种按A股中文季度报告的‘元’披露口径识别；原表未单列币种声明，未据此证明汇率或外币折算。"
_NATIVE_BALANCE_VERSIONS = {"quarter-relative-native-v2", "quarter-relative-native-v3"}
_NATIVE_VERSIONS = {"quarter-relative-native-v1", *_NATIVE_BALANCE_VERSIONS,
                    "half-year-native-v1", "half-year-native-v2"}


def _security_pattern(filing_id):
    return re.compile(r"(?:证券|股票)\s*代码\s*[：:]?\s*" + re.escape(filing_id[:6]) + r"(?!\d)")


def _is_date(text, day):
    """A printed balance date, with or without a zero-padded month and day."""
    match = re.fullmatch(r"(20\d{2})年(\d{1,2})月(\d{1,2})日", _compact(text))
    return bool(match) and (int(match[1]), int(match[2]), int(match[3])) == (day.year, day.month, day.day)


def _cumulative_caption(text, year, month):
    return _compact(text) in {
        f"{year}年1-{month}月", f"{year}年1—{month}月", f"{year}年1至{month}月",
        f"{year}年1月1日至{year}年{month}月30日" if month == 9 else
        f"{year}年1月1日至{year}年{month}月31日",
    }


def _native_periods(proof, sha, filing_id, lines):
    """Replay an explicitly dated consolidated balance header, not a filing date."""
    from .financial_dimensions import _filing

    start, end = _filing(filing_id)
    context = proof["balance_period_context"]
    title, unit, point = (_source_region(context[key], sha) for key in ("title", "unit", "point"))
    table, regions = _read_table(context["first_table"], sha)
    match = _TITLE.fullmatch(_compact(title.exact_text))
    # Two layouts carry the balance date: a caption line between the title and the
    # table, or the table's own column header ("项目 | 2026年9月30日 | 2025年12月31日").
    header_dated = context.get("point_in_header") is True
    if (match is None or match[1] != "合并资产负债表" or not _UNIT.fullmatch(_compact(unit.exact_text))
            or not _is_date(point.exact_text, end)
            or not title.physical_page == unit.physical_page == point.physical_page == table.physical_page
            or not header_dated and not title.bbox[3] <= point.bbox[1] < point.bbox[3] <= table.bbox[1]
            or not title.bbox[3] <= unit.bbox[1] < unit.bbox[3] <= table.bbox[1]):
        raise ValueError("季度原生证明缺少合并资产负债表内的明确期末日期、单位或连续表头")
    grid, _ = _projection(table, regions)
    header = tuple(regions[x] if x else None for x in grid[0])
    if header_dated:
        if (None in header or _compact(header[0].exact_text) != "项目" or header[1].id != point.id
                or not _is_date(header[2].exact_text, start - timedelta(days=1))):
            raise ValueError("季度明示日期未对应本期末与上年末原格列头")
    elif tuple(_compact(x.exact_text) if x else "" for x in header) != ("项目", "期末余额", "期初余额"):
        raise ValueError("季度明示日期未对应期末/期初原格列头")
    between = [_source_region(raw, sha) for raw in context["between"]]
    if not ({unit.id} if header_dated else {point.id, unit.id}) <= {region.id for region in between}:
        raise ValueError("季度日期及单位未包含在完整标题上下文证明中")
    for region in between:
        if (region.physical_page != title.physical_page or region.bbox[1] < title.bbox[3]
                or region.bbox[3] > table.bbox[1]
                or not (region.id in ({unit.id} if header_dated else {point.id, unit.id})
                        or re.fullmatch(r"编制单位[：:].+公司", _compact(region.exact_text)))):
            raise ValueError("季度明确报表日期上下文出现其他主体、日期、单位或未知正文")
    # Q1 has one possible three-month duration once its actual 31 March balance
    # date and cover period agree. Q3's relative flow headers alone cannot tell
    # 7–9 months from 1–9 months, so a local cumulative caption is mandatory.
    statement = _STATEMENT[_TITLE.fullmatch(_compact(lines["title"].exact_text))[1]]
    period = point
    if end.month == 9 and statement != "balance":
        period = _source_region(proof["flow_period"], sha)
        claimed = [*proof.get("title_context", []), *proof.get("leading_context", [])]
        # "合并年初到报告期末…表" states the year-to-date period in the statement title.
        titled = (period.id == lines["title"].id
                  and _YEAR_TO_DATE_TITLE in _compact(lines["title"].exact_text))
        if not titled and (period.id not in {_source_region(raw, sha).id for raw in claimed}
                or period.physical_page != lines["title"].physical_page
                or not _cumulative_caption(period.exact_text, end.year, end.month)):
            raise ValueError("第三季度本期/上期列缺少主表内明确1至9月累计期间，未当成单季或默认累计")
    old = start.replace(year=start.year - 1), end.replace(year=end.year - 1)
    return {"balance": (point, point), "duration": (period, period)}, ((start, end), old)


def _is_restatement_question(text):
    """The exchange template's restatement question, with or without a stated cause.

    Some issuers write "公司是否因会计政策变更及会计差错更正等追溯调整或重述以前年度
    会计数据"; the question and its yes/no answer mean the same.
    """
    return bool(re.search(r"公司(?:是否(?:需|因[^，。；？?]{2,30}?等?)|无需|需)追溯调整或重述以前年度会计数据", _compact(text)))


def _restatement_state(text):
    text = _compact(text)
    if re.fullmatch(r"(?:[☑√]是[□☐]否|追溯调整或重述[：:]是|公司需追溯调整或重述以前年度会计数据)(?:追溯调整或重述原因(?:同一控制下企业合并|会计政策变更|会计差错更正|其他原因))?", text):
        return "yes"
    if re.fullmatch(r"(?:[□☐]是[☑√]否|追溯调整或重述[：:]否|公司无需追溯调整或重述以前年度会计数据)[。.]?", text):
        return "no"
    return None


def _same_disclosure(question, answer):
    return question.physical_page == answer.physical_page and (
        question.id == answer.id and _restatement_state(question.exact_text) is not None
        or 0 <= answer.bbox[1] - question.bbox[3] < 30
    )


def _source_region(raw, sha):
    region = Region.model_validate(raw)
    if region.id != _identity("region", sha, _recipe(), region.model_dump(exclude={"id"})):
        raise ValueError("季度证据原文、坐标或原件身份不一致")
    return region


def _read_table(raw, sha):
    table = Table.model_validate(raw["table"])
    if table.id != _identity("table", sha, _recipe(), table.model_dump(include={"physical_page", "bbox"})):
        raise ValueError("季度表格身份不一致")
    regions = {r.id: r for r in (_source_region(x, sha) for x in raw["regions"])}
    ids = {x for row in table.grid for x in row if x}
    if ids != regions.keys() or any(r.table_id != table.id or r.physical_page != table.physical_page
                                    or r.kind != "cell" for r in regions.values()):
        raise ValueError("季度表格格槽或物理页证明不完整")
    return table, regions


def _table_proof(table, regions):
    ids = {x for row in table.grid for x in row if x}
    return {"table": table.model_dump(mode="json"),
            "regions": [regions[x].model_dump(mode="json") for x in sorted(ids)]}


def _projection(table, regions, expected_bounds=None):
    """Interpret original inset boxes as three lanes, without changing cell IDs."""
    from .financial_dimensions import _dimension_numeric

    signatures = []
    for row in table.grid:
        cells = [regions[x] for x in dict.fromkeys(x for x in row if x)
                 if _compact(regions[x].exact_text)]
        numbers = [r for r in cells if _dimension_numeric(r.exact_text)[0] == "numeric"]
        if len(numbers) == 2 and len(cells) == 3:
            numbers.sort(key=lambda r: r.bbox[0])
            a, b = numbers
            if (abs(a.bbox[2] - b.bbox[0]) <= 1 and abs(b.bbox[2] - table.bbox[2]) <= 1
                    and a.bbox[0] > table.bbox[0] + 30):
                signatures.append(((table.bbox[0], a.bbox[0]), a.bbox[::2], b.bbox[::2]))
    bounds = expected_bounds or (signatures[0] if signatures else None)
    if bounds is None and table.grid:
        header = [regions[x] for x in dict.fromkeys(x for x in table.grid[0] if x)
                  if _compact(regions[x].exact_text)]
        if (len(header) == 3 and _compact(header[0].exact_text) == "项目"
                and abs(header[0].bbox[0] - table.bbox[0]) <= 1
                and abs(header[-1].bbox[2] - table.bbox[2]) <= 1
                and all(abs(a.bbox[2] - b.bbox[0]) <= 1 for a, b in zip(header, header[1:]))):
            bounds = tuple(r.bbox[::2] for r in header)
    if bounds is None or any(abs(a - b) > 1 for other in signatures
                             for x, y in zip(bounds, other) for a, b in zip(x, y)):
        raise ValueError("季度主表缺少唯一、稳定的三列原格边界")
    projected = []
    for row in table.grid:
        lanes = [[], [], []]
        for identifier in dict.fromkeys(x for x in row if x):
            region = regions[identifier]
            if not _compact(region.exact_text):
                continue
            matches = [i for i, (left, right) in enumerate(bounds)
                       if region.bbox[0] >= left - 1 and region.bbox[2] <= right + 1]
            if len(matches) != 1:
                raise ValueError("季度主表原格跨列或有无法解释的额外字段")
            lanes[matches[0]].append(identifier)
        if any(len(lane) > 1 for lane in lanes):
            raise ValueError("季度主表同一原格行存在竞争列文本")
        projected.append(tuple(lane[0] if lane else None for lane in lanes))
    return tuple(projected), bounds


def _logical_rows(grid, regions):
    """Join only following label-only fragments; amounts keep their original row."""
    from .financial_dimensions import LABELS, _label

    output = []
    for number, row in enumerate(grid):
        if not row[0]:
            continue
        parts = [regions[row[0]]]
        metric = LABELS.get(_label(parts[0].exact_text))
        if metric is None and any(row[1:]):
            for following in grid[number + 1:number + 4]:
                if not following[0] or any(following[1:]):
                    break
                parts.append(regions[following[0]])
                metric = LABELS.get(_label("".join(r.exact_text for r in parts)))
                if metric:
                    break
        if metric:
            output.append((number, row, tuple(parts), metric))
    return tuple(output)


def _opening_projection(tables):
    table, regions = tables[0]
    if len(table.grid) == 1 and len(tables) > 1:
        following, following_regions = tables[1]
        labels = [_compact(regions[x].exact_text) for x in table.grid[0] if x and _compact(regions[x].exact_text)]
        if labels and labels[0] == "项目" and following.physical_page == table.physical_page + 1:
            _, bounds = _projection(following, following_regions)
            return _projection(table, regions, bounds)
    return _projection(table, regions)


def _assert_grid_context(grid, regions, expected_header):
    """A context switch inside the first table is as unsafe as one on a seam."""
    boundary = re.compile(
        r"资产负债表|利润表|现金流量表"
        r"|(?:合并|母公司|本公司)(?:(?:及|和)(?:公司|子公司))?"
        r"(?:财务报表|报表|专用|另行|口径|范围)"
        r"|(?:个别|单体)(?:财务)?(?:报表|口径|范围)"
        r"|单位(?:[：:]|为|是)|币种(?:[：:]|为|是)|报表货币|记账本位币|功能货币"
        r"|以(?:美元|港元|欧元)列示|20\d{2}年|调整前|调整后"
    )
    for index, row in enumerate(grid):
        texts = tuple(_compact(regions[identifier].exact_text) if identifier else "" for identifier in row)
        # A repeated, identical header at the start of a continuation is valid;
        # no later row may silently change its scope, units or reporting period.
        if index == 0 and texts == expected_header:
            continue
        if any(boundary.search(text) for text in texts if text):
            raise ValueError("主表原格中出现新的范围、期间、单位或调整列，未继承原头")


def _period_pairs(raw, sha, filing_id):
    from .financial_dimensions import _filing

    table, regions = _read_table(raw, sha)
    start, end = _filing(filing_id)
    beginning = start - timedelta(days=1)
    old_start, old_end = start.replace(year=start.year - 1), end.replace(year=end.year - 1)
    result = {}
    for row in table.grid:
        cells = [regions[x] for x in dict.fromkeys(x for x in row if x)
                 if _compact(regions[x].exact_text)]
        texts = [_compact(r.exact_text) for r in cells]
        if len(cells) != 5 or texts[-2:] != ["变动比例", "变动说明"]:
            continue
        if texts[0] == "资产负债表项目":
            expected = [f"{p.year}年{p.month}月{p.day}日" for p in (end, beginning)]
            if texts[1:3] != expected:
                raise ValueError("季度余额变动表的实际日期与申报期不一致")
            result["balance"] = (cells[1], cells[2])
        elif texts[0] in {"利润表及现金流量表", "利润表及现金流量表项目"}:
            expected = [f"{p.year}年1-{p.month}月" for p in (end, old_end)]
            if texts[1:3] != expected:
                raise ValueError("季度流量变动表的实际累计月份与申报期不一致")
            result["duration"] = (cells[1], cells[2])
    if set(result) != {"balance", "duration"}:
        raise ValueError("季度相对列缺少同份原件的明确余额日期及累计月份双重证明")
    return result, ((start, end), (old_start, old_end))


def _furniture(region):
    text = _compact(region.exact_text)
    return ((region.bbox[1] < 70 and re.fullmatch(r".+20\d{2}年.+报告(?:全文)?(?:20\d{2}年度财务报表附注)?", text))
            or (region.bbox[1] > 700 and re.fullmatch(r"\d+(?:/\d+)?", text)))


def _validate_leading_context(proof, sha, filing_id, unit, first):
    """Verify same-page text between the declared unit and the first grid."""
    from .financial_dimensions import _filing

    _, end = _filing(filing_id)
    captions = {f"{end.year}年{end.month}月{end.day}日", f"{end.year}年1-{end.month}月",
                f"{end.year}年1—{end.month}月", f"{end.year}年1至{end.month}月"}
    for raw in proof.get("leading_context", []):
        region = _source_region(raw, sha)
        if (region.physical_page != unit.physical_page or region.physical_page != first.physical_page
                or region.bbox[1] < unit.bbox[3] or region.bbox[3] > first.bbox[1]):
            raise ValueError("主表单位与首表之间的上下文位置不一致")
        text = _compact(region.exact_text)
        if not (_furniture(region) or text in captions or _is_date(text, end)
                or re.fullmatch(r"编制单位[：:].+公司", text)
                or proof.get("version") in _NATIVE_BALANCE_VERSIONS
                and _cumulative_caption(text, end.year, end.month)):
            raise ValueError("主表单位与首表之间出现未知正文或新的范围、期间、单位")


def _context(proof, sha, filing_id):
    from .financial_dimensions import _filing

    if proof.get("version") not in {"quarter-relative-native-v1", *_NATIVE_BALANCE_VERSIONS}:
        raise ValueError("季度相对列证明版本不受支持")
    if proof.get("currency_basis") != "cn-a-share-quarter-yuan-presentation-cas19-15":
        raise ValueError("季度币种披露识别依据缺失")
    start, end = _filing(filing_id)
    if end.month not in {3, 9}:
        raise ValueError("相对列适配仅支持有明确累计期间的第一/第三季度报告")
    lines = {key: _source_region(proof[key], sha) for key in ("report", "security", "title", "unit")}
    expected = f"{end.year}年{'第一' if end.month == 3 else '第三'}季度报告"
    if not _compact(lines["report"].exact_text).endswith(expected):
        raise ValueError("季度报告原文年度和期别不一致")
    if not _security_pattern(filing_id).search(lines["security"].exact_text):
        raise ValueError("季度原文证券代码与申报主体不一致")
    title_match = _TITLE.fullmatch(_compact(lines["title"].exact_text))
    unit_match = _UNIT.fullmatch(_compact(lines["unit"].exact_text))
    if not title_match or not unit_match:
        raise ValueError("季度合并主表标题或披露单位不明确")
    if any(_FORBIDDEN.search(r.exact_text) for r in lines.values()):
        raise ValueError("季度主表含外币、预测或特殊口径，未自动识别")
    statement = _STATEMENT[title_match[1]]
    if proof["version"] == "quarter-relative-native-v1":
        dates, intervals = _period_pairs(proof["dated_table"], sha, filing_id)
    else:
        dates, intervals = _native_periods(proof, sha, filing_id, lines)
    question = _source_region(proof["restatement_question"], sha)
    answer = _source_region(proof["restatement_answer"], sha)
    state = _restatement_state(answer.exact_text)
    if (not _is_restatement_question(question.exact_text)
            or state is None or not _same_disclosure(question, answer)):
        raise ValueError("季度重述声明缺少相邻问题与明确是/否原文")
    adjustment = answer if state == "yes" else None
    if proof["version"] == "quarter-relative-native-v2" and state != "no":
        raise ValueError("季度原生相对列新证明仅处理明确未重述的主表，调整口径需专门证明")
    if proof["version"] == "quarter-relative-native-v3" and state != "yes":
        raise ValueError("季度重述主表证明缺少同份原文明确的调整声明")
    if proof.get("restatement") != (answer.model_dump(mode="json") if adjustment else None):
        raise ValueError("季度重述标记与原文是/否声明不一致")
    tables = [_read_table(raw, sha) for raw in proof["tables"]]
    if not tables or len(tables) > 4:
        raise ValueError("季度主表续页范围无效")
    first, regions = tables[0]
    title, unit = lines["title"], lines["unit"]
    if not (title.physical_page <= unit.physical_page <= first.physical_page <= title.physical_page + 1
            and title.physical_page == unit.physical_page
            and title.bbox[3] <= unit.bbox[1]
            and (first.physical_page > unit.physical_page or unit.bbox[3] <= first.bbox[1])):
        raise ValueError("季度主表标题、单位及跨页表头的顺序不成立")
    grid, bounds = _opening_projection(tables)
    header = tuple(_compact(regions[x].exact_text) if x else "" for x in grid[0])
    expected_header = ("项目", "期末余额", "期初余额") if statement == "balance" else (
        "项目", "本期发生额", "上期发生额")
    if header != expected_header:
        # The balance sheet may print its two dates in the header instead of
        # "期末余额／期初余额". Accept exactly this period end and the prior year end.
        if not (statement == "balance" and proof["version"] in _NATIVE_BALANCE_VERSIONS
                and len(header) == 3 and header[0] == "项目" and _is_date(header[1], end)
                and _is_date(header[2], start - timedelta(days=1))):
            raise ValueError("季度主表相对期间列或项目列不明确")
        expected_header = header
    if proof["version"] in _NATIVE_BALANCE_VERSIONS:
        for raw in proof["title_context"]:
            region = _source_region(raw, sha)
            if (region.physical_page != title.physical_page or region.bbox[1] < title.bbox[3]
                    or region.bbox[3] > unit.bbox[1]
                    or not (re.fullmatch(r"编制单位[：:].+公司", _compact(region.exact_text))
                            or _is_date(region.exact_text, end)
                            or _cumulative_caption(region.exact_text, end.year, end.month))):
                raise ValueError("季度主表标题至单位上下文存在新的主体、期间或单位")
    _validate_leading_context(proof, sha, filing_id, unit, first)
    logical = []
    for index, (table, rs) in enumerate(tables):
        if index and table.physical_page != tables[index - 1][0].physical_page + 1:
            raise ValueError("季度主表续页不是连续物理页")
        projected, _ = _projection(table, rs, bounds)
        _assert_grid_context(projected, rs, expected_header)
        logical.extend((table, rs, *item) for item in _logical_rows(projected, rs))
    ending = {"balance": "liabilities_equity_total", "income": "parent_profit", "cash_flow": "cash_equivalents"}[statement]
    if not any(item[-1] == ending for item in logical):
        raise ValueError("季度主表缺少完整结束锚点，未绑定跨页金额")
    if statement == "balance":
        labels = [_compact(rs[row[0]].exact_text) for table, rs in tables
                  for row in _projection(table, rs, bounds)[0] if row[0]]
        names = ("流动资产：", "非流动资产：", "流动负债：", "非流动负债：")
        places = [next((i for i, label in enumerate(labels) if label == name), -1) for name in names]
        if min(places) < 0 or places != sorted(places):
            raise ValueError("季度资产负债主表缺少有序完整分段")
    # These original seam lines include everything between table fragments. New
    # statements, notes and body text cannot be silently skipped at page seams.
    for raw in proof["seams"]:
        region = _source_region(raw, sha)
        if not _furniture(region):
            raise ValueError("季度主表页缝存在无法解释的正文或新范围")
    return lines, statement, unit_match[1], dates, intervals, tables, logical, adjustment


@lru_cache(maxsize=24)
def _checked_context(encoded, sha, filing_id):
    proof = json.loads(encoded)
    if proof.get("version") in {"half-year-native-v1", "half-year-native-v2"}:
        from .financial_dimensions_halfyear import halfyear_context

        return halfyear_context(proof, sha, filing_id)
    return _context(proof, sha, filing_id)


def _check(proof, sha, filing_id):
    return _checked_context(json.dumps(proof, ensure_ascii=False, sort_keys=True), sha, filing_id)


def _value_spec(proof, sha, filing_id, table_id, row_number, side):
    from .financial_dimensions import _dimension_numeric, _filing

    lines, statement, scale, dates, intervals, tables, logical, restatement = _check(proof, sha, filing_id)
    found = [item for item in logical if item[0].id == table_id and item[2] == row_number]
    if len(found) != 1 or side not in (0, 1):
        raise ValueError("季度原格行或期间列不唯一")
    table, regions, _, row, labels, metric = found[0]
    if row[side + 1] is None:
        raise ValueError("财务金额原格为空，未补零")
    cell = regions[row[side + 1]]
    state, amount = _dimension_numeric(cell.exact_text)
    if state != "numeric":
        raise ValueError("季度金额不是明确原格数值，未补零")
    start, end = _filing(filing_id)
    if statement == "balance":
        point = end if side == 0 else start - timedelta(days=1)
        interval = point, point
    else:
        interval = intervals[side]
    first, first_regions = tables[0]
    header_id = _opening_projection(tables)[0][0][side + 1]
    header = first_regions[header_id]
    period = dates["balance" if statement == "balance" else "duration"][side]
    pieces = (_piece(cell, "value"), *(_piece(label, "label") for label in labels),
              _piece(header, "header"), _piece(lines["title"], "scope"),
              _piece(lines["unit"], "unit"), _piece(period, "period"),
              _piece(lines["report"], "continuation"), _piece(lines["security"], "continuation"))
    if restatement is not None:
        pieces += (_piece(restatement, "adjustment"),)
    if proof.get("version") in {"half-year-native-v1", "half-year-native-v2"}:
        pieces += tuple(_piece(_source_region(proof[key], sha), "continuation")
                        for key in ("currency_definition", "calendar_year"))
        pieces += tuple(_piece(_source_region(raw, sha), "continuation") for raw in proof.get("calendar_context", [])[1:])
    if proof.get("version") in _NATIVE_BALANCE_VERSIONS:
        context = proof["balance_period_context"]
        pieces += tuple(_piece(_source_region(context[key], sha), "continuation")
                        for key in ("title", "unit"))
        pieces += tuple(_piece(_source_region(proof[key], sha), "continuation")
                        for key in ("restatement_question", "restatement_answer"))
    adjustment = "restated" if restatement is not None and side == 1 and (
        statement != "balance" or proof.get("version") == "quarter-relative-native-v3"
    ) else "not_stated"
    row_ref = RowLocator(kind="native_grid", table_id=table.id,
                         row_id=f"{table.id}:row:{row_number}",
                         slot=table.grid[row_number].index(cell.id), value_id=cell.id,
                         label_ids=tuple(label.id for label in labels))
    return metric, cell, amount, scale, statement, adjustment, interval, row_ref, pieces


def validate_quarter_value(value):
    from .financial_dimensions import _scale

    proof = value.relative_proof
    if proof.get("version") in {"quarter-summary-native-v1", "quarter-summary-native-v2"}:
        _validate_quarter_summary(value)
        return
    metric, cell, amount, scale, statement, adjustment, interval, row, pieces = _value_spec(
        proof, value.pdf_sha256, value.filing_id, value.row.table_id,
        int(value.row.row_id.rsplit(":", 1)[-1]), proof["side"])
    if (value.metric != metric or value.raw_value != cell.exact_text or value.original_decimal != amount
            or value.amount_cny != _scale(amount, scale) or value.scale != scale or value.currency != "CNY"
            or value.scope != "consolidated" or value.statement != statement or value.adjustment != adjustment
            or (value.start, value.end) != interval or value.temporal != ("instant" if statement == "balance" else "duration")
            or value.row != row or value.evidence != pieces):
        raise ValueError("季度金额、证据、范围、期间或重述标记与原格不一致")


def _build_proof(evidence, filing_id, title, report, security, dated_table, disclosure,
                 native_context=None):
    pages = {p.physical_page: p for p in evidence.pages}
    page = pages[title.physical_page]
    units = [r for r in page.regions if r.kind == "line" and r.bbox[1] > title.bbox[3]
             and _UNIT.fullmatch(_compact(r.exact_text))]
    if not units:
        raise ValueError("季度合并主表没有同页披露单位")
    unit = min(units, key=lambda r: r.bbox[1])
    candidates = [t for t in page.tables if t.bbox[1] >= unit.bbox[3]]
    first_page = page
    if not candidates:
        first_page = pages.get(page.physical_page + 1)
        candidates = list(first_page.tables) if first_page else []
    if not candidates:
        raise ValueError("季度标题后一页内无原生主表格槽")
    first = min(candidates, key=lambda t: t.bbox[1])
    tables, seams, leading = [], [], []
    if first_page.physical_page == page.physical_page:
        leading.extend(r for r in page.regions if r.kind == "line"
                       and r.bbox[1] >= unit.bbox[3] and r.bbox[3] <= first.bbox[1])
    if first_page.physical_page != page.physical_page:
        seams.extend(r for r in page.regions if r.kind == "line" and r.bbox[1] > unit.bbox[3])
        seams.extend(r for r in first_page.regions if r.kind == "line" and r.bbox[3] < first.bbox[1])
    statement = _STATEMENT[_TITLE.fullmatch(_compact(title.exact_text))[1]]
    ending = {"balance": "liabilities_equity_total", "income": "parent_profit", "cash_flow": "cash_equivalents"}[statement]
    current_page, table, bounds = first_page, first, None
    for index in range(4):
        regions = {r.id: r for r in current_page.regions}
        projected, bounds = _projection(table, regions, bounds)
        tables.append(_table_proof(table, regions))
        logical = _logical_rows(projected, regions)
        if any(item[-1] == ending for item in logical):
            break
        following = pages.get(current_page.physical_page + 1)
        if following is None or not following.tables:
            raise ValueError("季度主表续页未捕获或无完整结束锚点")
        target = min(following.tables, key=lambda t: t.bbox[1])
        seams.extend(r for r in current_page.regions if r.kind == "line" and r.bbox[1] > table.bbox[3])
        seams.extend(r for r in following.regions if r.kind == "line" and r.bbox[3] < target.bbox[1])
        current_page, table = following, target
    # A foreign functional currency or special basis anywhere in the report blocks
    # the statement. A bare currency name does so only on the statement's own
    # pages: issuers with overseas listings or dollar bonds mention 美元／港元 in
    # the opening narrative while still reporting in yuan.
    statement_pages = range(page.physical_page, current_page.physical_page + 1)
    for captured in evidence.pages:
        text = "\n".join(r.exact_text for r in captured.regions if r.kind == "line")
        if (_FORBIDDEN_BASIS if captured.physical_page not in statement_pages else _FORBIDDEN).search(text):
            raise ValueError("季度原件存在外币或特殊口径说明，需专门绑定")
    # Prove the full title-to-unit area, allowing only issuer/date context.
    between = [r for r in page.regions if r.kind == "line" and title.bbox[3] <= r.bbox[1] < unit.bbox[1]]
    for region in between:
        text = _compact(region.exact_text)
        if not (re.fullmatch(r"编制单位[：:].+公司", text)
                or re.fullmatch(r"20\d{2}年\d{1,2}月\d{1,2}日", text)
                or native_context is not None and _cumulative_caption(
                    text, int(filing_id[7:11]), 3 if filing_id.endswith("Q1") else 9)):
            raise ValueError("季度主表标题和单位之间有无法解释的正文")
    question, answer = disclosure
    restatement = answer if _restatement_state(answer.exact_text) == "yes" else None
    result = {"version": "quarter-relative-native-v1", "report": report.model_dump(mode="json"),
            "currency_basis": "cn-a-share-quarter-yuan-presentation-cas19-15",
            "security": security.model_dump(mode="json"), "title": title.model_dump(mode="json"),
            "unit": unit.model_dump(mode="json"), "dated_table": dated_table,
            "restatement": restatement.model_dump(mode="json") if restatement else None,
            "restatement_question": question.model_dump(mode="json"),
            "restatement_answer": answer.model_dump(mode="json"),
            "tables": tables, "seams": [r.model_dump(mode="json") for r in seams],
            "leading_context": [r.model_dump(mode="json") for r in leading]}
    if native_context is not None:
        result.update(version="quarter-relative-native-v3" if restatement else "quarter-relative-native-v2", balance_period_context=native_context,
                      title_context=[r.model_dump(mode="json") for r in between])
        result.pop("dated_table")
        from .financial_dimensions import _filing

        _, end = _filing(filing_id)
        captions = [r for r in (*between, *leading)
                    if _cumulative_caption(r.exact_text, end.year, end.month)]
        if len(captions) == 1:
            result["flow_period"] = captions[0].model_dump(mode="json")
        elif not captions and end.month == 9 and _YEAR_TO_DATE_TITLE in _compact(title.exact_text):
            result["flow_period"] = title.model_dump(mode="json")
    return result


def _native_balance_context(evidence, filing_id):
    from .financial_dimensions import _filing

    start, end = _filing(filing_id)
    candidates = []
    for page in evidence.pages:
        lines = [r for r in page.regions if r.kind == "line"]
        for title in lines:
            match = _TITLE.fullmatch(_compact(title.exact_text))
            if match is None or match[1] != "合并资产负债表":
                continue
            units = [r for r in lines if r.bbox[1] >= title.bbox[3]
                     and _UNIT.fullmatch(_compact(r.exact_text))]
            if not units:
                continue
            unit = min(units, key=lambda r: r.bbox[1])
            tables = [t for t in page.tables if t.bbox[1] >= unit.bbox[3]]
            if not tables:
                continue
            first = min(tables, key=lambda t: t.bbox[1])
            between = [r for r in lines if title.bbox[3] <= r.bbox[1] and r.bbox[3] <= first.bbox[1]]
            points = [r for r in between if _is_date(r.exact_text, end)]
            regions = {r.id: r for r in page.regions}
            if not points:
                # No caption line: the date may be printed in the column header itself.
                try:
                    grid, _ = _projection(first, regions)
                except ValueError:
                    continue
                head = [regions[x] if x else None for x in grid[0]]
                if (None not in head and _compact(head[0].exact_text) == "项目"
                        and _is_date(head[1].exact_text, end)
                        and _is_date(head[2].exact_text, start - timedelta(days=1))):
                    candidates.append({"title": title.model_dump(mode="json"),
                                       "unit": unit.model_dump(mode="json"),
                                       "point": head[1].model_dump(mode="json"), "point_in_header": True,
                                       "between": [r.model_dump(mode="json") for r in between],
                                       "first_table": _table_proof(first, regions)})
                continue
            if len(points) == 1:
                candidates.append({"title": title.model_dump(mode="json"),
                                   "unit": unit.model_dump(mode="json"),
                                   "point": points[0].model_dump(mode="json"),
                                   "between": [r.model_dump(mode="json") for r in between],
                                   "first_table": _table_proof(first, regions)})
    if len(candidates) != 1:
        raise ValueError("季度相对列缺少唯一明确日期的合并资产负债表原头，未推断期间")
    return candidates[0]


def derive_quarter_values(evidence, filing_id):
    from .financial_dimensions import DimensionValue, _digest, _filing, _scale

    _validate_evidence(evidence)
    _, end = _filing(filing_id)
    if end.month not in {3, 9}:
        return (), ()
    lines = [r for p in evidence.pages for r in p.regions if r.kind == "line"]
    expected = f"{end.year}年{'第一' if end.month == 3 else '第三'}季度报告"
    reports = [r for r in lines if _compact(r.exact_text).endswith(expected)]
    securities = [r for r in lines if _security_pattern(filing_id).search(r.exact_text)]
    titles = [r for r in lines if _TITLE.fullmatch(_compact(r.exact_text))]
    if not reports or not securities or not titles:
        return (), ()
    report = min(reports, key=lambda r: (r.physical_page, r.bbox[1]))
    security = min(securities, key=lambda r: (r.physical_page, r.bbox[1]))
    dated, dated_candidates = [], 0
    for page in evidence.pages:
        regions = {r.id: r for r in page.regions}
        for table in page.tables:
            if any([_compact(regions[x].exact_text) for x in dict.fromkeys(x for x in row if x)][-2:]
                   == ["变动比例", "变动说明"] for row in table.grid):
                dated_candidates += 1
            try:
                proof = _table_proof(table, regions)
                _period_pairs(proof, evidence.pdf_sha256, filing_id)
                dated.append(proof)
            except (ValueError, KeyError, IndexError):
                continue
    native_context = None
    if len(dated) != 1:
        # An existing but conflicting dated table must not be bypassed by a
        # fallback. Only its genuine absence opens the new native-header proof.
        if dated_candidates:
            return (), ("季度相对列的明确日期财务变动对照表存在冲突或不唯一，未绕过日期冲突。",)
        try:
            native_context = _native_balance_context(evidence, filing_id)
        except ValueError as error:
            return (), (str(error),)
    disclosures = [(question, answer) for question in lines
                   if _is_restatement_question(question.exact_text)
                   for answer in lines if _restatement_state(answer.exact_text) is not None
                    and _same_disclosure(question, answer)]
    if len(disclosures) != 1:
        return (), ("季度追溯调整/重述是否发生尚未取得唯一明确原文，未把未知视为未调整。",)
    values, refusals = [], []
    for title in titles:
        try:
            proof = _build_proof(evidence, filing_id, title, report, security,
                                 dated[0] if dated else None, disclosures[0], native_context)
            _, _, _, _, _, _, logical, _ = _check(proof, evidence.pdf_sha256, filing_id)
            for table, _, row_number, _, _, _ in logical:
                for side in (0, 1):
                    side_proof = {**proof, "side": side}
                    try:
                        metric, cell, amount, scale, statement, adjustment, interval, row, pieces = _value_spec(
                            side_proof, evidence.pdf_sha256, filing_id, table.id, row_number, side)
                        values.append(DimensionValue(filing_id=filing_id,
                            observation_id=("quarter-v2-" if native_context else "quarter-") + _digest({"pdf": evidence.pdf_sha256, "value": cell.id,
                                                               "header": next(p.id for p in pieces if p.role == "header")}),
                            pdf_sha256=evidence.pdf_sha256, metric=metric, raw_value=cell.exact_text,
                            original_decimal=amount, amount_cny=_scale(amount, scale), scale=scale,
                            scope="consolidated", statement=statement, adjustment=adjustment,
                            start=interval[0], end=interval[1], temporal="instant" if statement == "balance" else "duration",
                            row=row, evidence=pieces, relative_proof=side_proof))
                    except ValueError as error:
                        refusals.append(f"第{table.physical_page}页季度金额未绑定：{error}")
        except (ValueError, KeyError, IndexError) as error:
            refusals.append(f"第{title.physical_page}页{title.exact_text}：{error}")
    if values and any("币种" not in _compact(next(p.exact_text for p in v.evidence if p.role == "unit")) for v in values):
        refusals.append(_CURRENCY_LIMIT)
    return tuple(values), tuple(dict.fromkeys(refusals))


def _summary_context(proof, sha, filing_id):
    from .financial_dimensions import DimensionValue, _dimension_numeric, _filing

    table, regions = _read_table(proof["summary"], sha)
    rows = []
    for number, row in enumerate(table.grid):
        present = [regions[x] for x in dict.fromkeys(x for x in row if x)
                   if _compact(regions[x].exact_text)]
        rows.append((number, row, present))
    header_count = next((i for i, (_, _, cells) in enumerate(rows)
                         if any(_dimension_numeric(r.exact_text)[0] == "numeric" for r in cells)), len(rows))
    if not 1 <= header_count <= 4:
        raise ValueError("季度主要数据表头与金额行边界不明确")
    texts = [_compact(r.exact_text) for _, _, cells in rows[:header_count] for r in cells]
    if not {"本报告期", "上年同期"} <= set(texts):
        raise ValueError("季度主要数据期间表头未明确")
    adjusted = "调整前" in texts or "调整后" in texts
    if adjusted and not {"调整前", "调整后"} <= set(texts):
        raise ValueError("季度主要数据调整前后列不完整")
    amount_count = 3 if adjusted else 2
    from .financial_proof_codec import decode_relative_proof

    raw_anchors = proof.get("anchors")
    if not isinstance(raw_anchors, (list, tuple)) or len(raw_anchors) != 6:
        raise ValueError("季度主要数据缺少同份原件的六个原格勾稽锚点")
    # Reject recursive summary proofs before constructing any anchor models.
    # A compressed stream is bounded individually; summaries must never build
    # an unbounded tree of more compressed summaries during validation.
    for raw in raw_anchors:
        native = decode_relative_proof(raw.get("relative_proof")) if isinstance(raw, dict) else None
        if not isinstance(native, dict) or native.get("version") not in _NATIVE_VERSIONS:
            raise ValueError("季度主要数据的六个原格锚点必须来自原生主表，不能嵌套摘要")
    anchors = [DimensionValue.model_validate(raw) for raw in raw_anchors]
    if filing_id.endswith("Q3") and any(a.relative_proof["version"] in _NATIVE_BALANCE_VERSIONS for a in anchors):
        raise ValueError("第三季度摘要的本报告期与年初至报告期末须分列证明，未将单季扣非拼入累计主表")
    wanted = {"revenue", "parent_profit", "operating_cash_flow"}
    if len(anchors) != 6 or any(a.metric not in wanted or a.scope != "consolidated"
                              or a.filing_id != filing_id or a.pdf_sha256 != sha
                              or a.statement not in {"income", "cash_flow"}
                              or not a.relative_proof or a.relative_proof.get("version") not in _NATIVE_VERSIONS
                              for a in anchors):
        raise ValueError("季度主要数据缺少同份原件三指标两期间的六个原格勾稽锚点")
    if adjusted != any(a.adjustment == "restated" for a in anchors):
        raise ValueError("季度主要数据调整列与主表重述声明不一致")
    parsed = {}
    names = {"营业收入（元）": "revenue", "归属于上市公司股东的净利润（元）": "parent_profit",
             "经营活动产生的现金流量净额（元）": "operating_cash_flow",
             "归属于上市公司股东的扣除非经常性损益的净利润（元）": "parent_profit_ex_nonrecurring"}
    for index, (number, row, cells) in enumerate(rows[header_count:], header_count):
        if not cells:
            continue
        numbers = [r for r in cells if _dimension_numeric(r.exact_text)[0] == "numeric"]
        if len(numbers) != amount_count:
            continue
        labels = [r for r in cells if r.bbox[2] <= numbers[0].bbox[0] + 1]
        if len(labels) != 1:
            raise ValueError("季度主要数据标签与金额列未明确分开")
        label_parts = list(labels)
        text = _compact(labels[0].exact_text)
        for _, _, following in rows[index + 1:index + 4]:
            if text in names or not following or any(_dimension_numeric(r.exact_text)[0] == "numeric" for r in following):
                break
            if len(following) != 1 or following[0].bbox[2] > numbers[0].bbox[0] + 1:
                break
            label_parts.extend(following)
            text += _compact(following[0].exact_text)
        metric = names.get(text)
        if metric is None:
            continue
        if metric in parsed:
            raise ValueError("季度主要数据有竞争指标行")
        selected = (numbers[0], numbers[2] if adjusted else numbers[1])
        column_headers = []
        for side, number_cell in enumerate(selected):
            header_name = "本报告期" if side == 0 else "调整后" if adjusted else "上年同期"
            headers = [r for _, _, cells in rows[:header_count] for r in cells
                       if _compact(r.exact_text) == header_name
                       and number_cell.bbox[0] - 1 <= (r.bbox[0] + r.bbox[2]) / 2 <= number_cell.bbox[2] + 1]
            if len(headers) != 1:
                raise ValueError("季度主要数据金额列未唯一对应期间/调整后表头")
            column_headers.append(headers[0])
        parsed[metric] = number, row, tuple(label_parts), selected, tuple(column_headers)
    if not wanted | {"parent_profit_ex_nonrecurring"} <= parsed.keys():
        raise ValueError("季度主要数据缺少完整原格锚点或扣非行")
    start, end = _filing(filing_id)
    pairs = {}
    for anchor in anchors:
        side = 0 if (anchor.start, anchor.end) == (start, end) else 1 if (
            anchor.start.year == start.year - 1 and anchor.start.month == 1 and anchor.start.day == 1
            and (anchor.end.month, anchor.end.day) == (end.month, end.day)) else None
        if side is None or (anchor.metric, side) in pairs or anchor.scale != "元":
            raise ValueError("季度主要数据锚点期间、金额单位或唯一性不成立")
        cell = parsed[anchor.metric][3][side]
        if _dimension_numeric(cell.exact_text)[1] != anchor.original_decimal:
            raise ValueError("季度主要数据与主表金额未逐项逐列勾稽")
        pairs[anchor.metric, side] = anchor
    return table, regions, parsed, pairs


def _summary_spec(proof, sha, filing_id, side):
    from .financial_dimensions import _dimension_numeric

    table, regions, rows, anchors = _summary_context(proof, sha, filing_id)
    row_number, row, labels, cells, headers = rows["parent_profit_ex_nonrecurring"]
    if side not in (0, 1):
        raise ValueError("季度扣非不能选取增幅或调整前列")
    cell = cells[side]
    anchor = anchors["parent_profit", side]
    pieces = (_piece(cell, "value"), *(_piece(label, "label") for label in labels),
              _piece(headers[side], "header"),
              *(next(p for p in anchor.evidence if p.role == role) for role in ("unit", "period", "scope")),
              *(p.model_copy(update={"role": "continuation"}) for a in anchors.values()
                for p in a.evidence if p.role == "value"))
    row_ref = RowLocator(kind="native_grid", table_id=table.id, row_id=f"{table.id}:row:{row_number}",
                         slot=table.grid[row_number].index(cell.id), value_id=cell.id,
                         label_ids=tuple(label.id for label in labels))
    return anchor, cell, _dimension_numeric(cell.exact_text)[1], row_ref, pieces


def _validate_quarter_summary(value):
    anchor, cell, amount, row, pieces = _summary_spec(value.relative_proof, value.pdf_sha256,
                                                    value.filing_id, value.relative_proof["side"])
    if (value.metric != "parent_profit_ex_nonrecurring" or value.raw_value != cell.exact_text
            or value.original_decimal != amount or value.amount_cny != amount or value.scale != "元"
            or value.currency != "CNY" or value.scope != "consolidated" or value.statement != "key_accounting"
            or value.adjustment != anchor.adjustment or (value.start, value.end) != (anchor.start, anchor.end)
            or value.temporal != "duration" or value.row != row or value.evidence != pieces):
        raise ValueError("季度扣非原格、期间或重述状态与主表勾稽不一致")


def derive_quarter_summary_values(evidence, filing_id, native_values, relative_context=None):
    from .financial_dimensions import DimensionValue, _digest

    if not any(v.relative_proof for v in native_values):
        return (), ()
    anchors = [v for v in native_values if v.metric in {"revenue", "parent_profit", "operating_cash_flow"}
               and v.relative_proof and v.relative_proof.get("version") in _NATIVE_VERSIONS]
    values, refusals = [], []
    pages = {page.physical_page: page for page in (*evidence.pages, *(relative_context.pages if relative_context else ()))}
    for number, page in sorted(pages.items()):
        context = (page, pages[number - 1]) if number - 1 in pages else (page,)
        if not any(r.kind == "line" and "主要会计数据和财务指标" in _compact(r.exact_text)
                   for candidate in context for r in candidate.regions):
            continue
        regions = {r.id: r for r in page.regions}
        for table in page.tables:
            first = [_compact(regions[x].exact_text) for row in table.grid[:4] for x in row if x]
            if not {"本报告期", "上年同期"} <= set(first):
                continue
            proof = {"version": "quarter-summary-native-v2" if any(
                         a.relative_proof["version"].endswith(("v2", "v3")) for a in anchors) else "quarter-summary-native-v1",
                     "summary": _table_proof(table, regions),
                     "anchors": [a.model_dump(mode="json") for a in anchors]}
            if filing_id.endswith("H1"):
                proof["currency_basis"] = "explicit-report-cny-definition"
            try:
                for side in (0, 1):
                    side_proof = {**proof, "side": side}
                    anchor, cell, amount, row, pieces = _summary_spec(side_proof, evidence.pdf_sha256, filing_id, side)
                    values.append(DimensionValue(filing_id=filing_id,
                        observation_id="quarter-summary-" + _digest({"pdf": evidence.pdf_sha256, "cell": cell.id}),
                        pdf_sha256=evidence.pdf_sha256, metric="parent_profit_ex_nonrecurring",
                        raw_value=cell.exact_text, original_decimal=amount, amount_cny=amount, scale="元",
                        scope="consolidated", statement="key_accounting", adjustment=anchor.adjustment,
                        start=anchor.start, end=anchor.end, temporal="duration", row=row, evidence=pieces,
                        relative_proof=side_proof))
            except (ValueError, KeyError, IndexError) as error:
                refusals.append(f"第{page.physical_page}页季度扣非摘要：{error}")
    return tuple(values), tuple(refusals)
