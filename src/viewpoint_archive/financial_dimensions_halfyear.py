"""Source-bound calendar half-years with replayable currency and date witnesses.

Legacy v1 proofs retain their original literal checks. V2 also understands an
explicit RMB functional-currency policy and a dated consolidated balance sheet;
neither report titles nor an unspecified ``yuan`` establish those facts.
"""

from __future__ import annotations

import re
from datetime import date

from ._financial_pdf import _validate_evidence
from ._research_financial import _compact
from .financial_dimensions_quarter import (
    _STATEMENT,
    _TITLE,
    _UNIT,
    _assert_grid_context,
    _check,
    _furniture,
    _is_restatement_question,
    _logical_rows,
    _opening_projection,
    _projection,
    _read_table,
    _same_disclosure,
    _source_region,
    _table_proof,
    _validate_leading_context,
    _value_spec,
)
from .financial_dimensions_quarter import (
    _restatement_state as _answer_state,
)

_CALENDAR = re.compile(r"(?:本公司|公司|本集团|集团)?会计年度(?:自|为|采用)公历(?:年度[，,]即每年)?(?:自)?1月1日(?:起)?至12月31日(?:止)?[。.]?")
_CALENDAR_V2 = _CALENDAR
_CURRENCY_V2 = re.compile(r"(?:本公司|公司)(?:采用人民币作为|以人民币为)记账本位币[。.]?")


def _calendar_text(regions):
    for previous, following in zip(regions, regions[1:]):
        if (previous.physical_page != following.physical_page
                or not 0 <= following.bbox[1] - previous.bbox[3] < 25
                or abs(following.bbox[0] - previous.bbox[0]) > 40):
            return False
    text = _compact("".join(r.exact_text for r in regions))
    match = _CALENDAR.search(text)
    return bool(match and match.end() == len(text)
                and (match.start() == 0 or text[match.start() - 1] in "。；;."))


def _calendar_regions(lines):
    ordered = sorted(lines, key=lambda r: (r.physical_page, r.bbox[1], r.bbox[0]))
    for index in range(len(ordered)):
        for size in (1, 2):
            regions = tuple(ordered[index:index + size])
            if _calendar_text(regions):
                return regions
    return ()


def _validate_calendar(proof, sha):
    first = _source_region(proof["calendar_year"], sha)
    raw = proof.get("calendar_context")
    if raw is None:
        valid = _CALENDAR.fullmatch(_compact(first.exact_text))
    else:
        regions = tuple(_source_region(item, sha) for item in raw)
        valid = 1 <= len(regions) <= 2 and regions[0] == first and _calendar_text(regions)
    if not valid:
        raise ValueError("原件缺少明确公历1月1日至12月31日的连续会计年度原文")


def _statement_date_pattern(year):
    return re.compile(rf"{year}年0?6月30日")


def _security_pattern(filing_id):
    return re.compile(r"(?:证券|股票)\s*代码\s*[：:]?\s*" + re.escape(filing_id[:6]) + r"(?!\d)")


def _balance_date_pattern(year):
    return re.compile(rf"截至{year}年0?6月30日[，,]本公司金融负债到期期限如下[：:]?")


def halfyear_context_pages(document, filing_id):
    """Search the complete reading record; capture each required context whole."""
    year = int(filing_id[7:11])
    groups = {key: [] for key in ("security", "currency", "calendar", "date", "disclosure")}
    for page in document.pages:
        text = _compact(page.text)
        if _security_pattern(filing_id).search(page.text):
            groups["security"].append(page.number)
        if "元指人民币元" in text or _CURRENCY_V2.search(text):
            groups["currency"].append(page.number)
        if _CALENDAR.search(text) or _CALENDAR_V2.search(text):
            groups["calendar"].append(page.number)
        if (_balance_date_pattern(year).search(text)
                or "合并资产负债表" in text and _statement_date_pattern(year).search(text)):
            groups["date"].append(page.number)
        if _is_restatement_question(text):
            groups["disclosure"].append(page.number)
    selected = {1}
    for key, pages in groups.items():
        if pages:
            selected.add(pages[0])
            if key == "disclosure" and pages[0] < len(document.pages):
                selected.add(pages[0] + 1)
    return tuple(sorted(selected))


def _disclosure(proof, sha):
    question = _source_region(proof["restatement_question"], sha)
    answer = _source_region(proof["restatement_answer"], sha)
    if not _is_restatement_question(question.exact_text):
        raise ValueError("半年度重述问题原文不明确")
    state = _answer_state(answer.exact_text)
    if state is None:
        raise ValueError("半年度重述是/否原文不明确，不将未知视作未调整")
    if question.physical_page == answer.physical_page:
        if not _same_disclosure(question, answer):
            raise ValueError("半年度重述问题和答案不是相邻原文")
    elif answer.physical_page == question.physical_page + 1:
        seams = [_source_region(raw, sha) for raw in proof["disclosure_seams"]]
        if (question.bbox[1] < 650 or answer.bbox[1] > 130
                or not seams or any(not _furniture(region) for region in seams)):
            raise ValueError("半年度重述声明跨页页缝存在其他正文或未完整证明")
    else:
        raise ValueError("半年度重述问题和答案跨越非相邻页")
    expected = answer.model_dump(mode="json") if state == "yes" else None
    if proof.get("restatement") != expected:
        raise ValueError("半年度重述标记与是/否原文不一致")
    return answer if state == "yes" else None


def _balance_caption_context(proof, sha, year):
    """Replay a date attached to the consolidated balance sheet, not a note."""
    title = _source_region(proof["balance_date_title"], sha)
    unit = _source_region(proof["balance_date_unit"], sha)
    point = _source_region(proof["financial_balance_date"], sha)
    table, regions = _read_table(proof["balance_date_table"], sha)
    title_match = _TITLE.fullmatch(_compact(title.exact_text))
    if title_match is None or title_match[1] != "合并资产负债表" or not _UNIT.fullmatch(_compact(unit.exact_text)):
        raise ValueError("半年度报表日缺少合并资产负债表标题或明确单位")
    if not _statement_date_pattern(year).fullmatch(_compact(point.exact_text)):
        raise ValueError("半年度主表报表日不是申报年度六月末")
    if not (title.physical_page == unit.physical_page == point.physical_page == table.physical_page
            and title.bbox[3] <= point.bbox[1] < point.bbox[3] <= table.bbox[1]
            and title.bbox[3] <= unit.bbox[1] < unit.bbox[3] <= table.bbox[1]):
        raise ValueError("半年度报表日未位于同页合并资产负债表标题与首表之间")
    context = [_source_region(raw, sha) for raw in proof["balance_date_context"]]
    if point.id not in {r.id for r in context} or unit.id not in {r.id for r in context}:
        raise ValueError("半年度报表日与单位缺少完整主表前文证明")
    for region in context:
        if (region.physical_page != title.physical_page or region.bbox[1] < title.bbox[3]
                or region.bbox[3] > table.bbox[1]):
            raise ValueError("半年度报表日上下文位置不一致")
        text = _compact(region.exact_text)
        if not (region.id in {point.id, unit.id} or re.fullmatch(r"编制单位[：:].+公司", text)):
            raise ValueError("半年度报表日前文出现新的主体、期间或单位")
    grid, _ = _projection(table, regions)
    header = tuple(_compact(regions[x].exact_text) if x else "" for x in grid[0])
    if header != ("项目", "期末余额", "期初余额"):
        raise ValueError("半年度报表日未对应明确期末余额、期初余额主表")
    _assert_grid_context(grid, regions, header)
    return point


def halfyear_context(proof, sha, filing_id):
    from .financial_dimensions import _filing

    version = proof.get("version")
    if version not in {"half-year-native-v1", "half-year-native-v2"} or not filing_id.endswith("H1"):
        raise ValueError("半年度原格版本或申报期不一致")
    start, end = _filing(filing_id)
    lines = {key: _source_region(proof[key], sha) for key in ("report", "security", "title", "unit")}
    if not re.fullmatch(r".*" + str(end.year) + r"年半年度报告(?:全文)?", _compact(lines["report"].exact_text)):
        raise ValueError("半年度报告原文年度与申报期不一致")
    if not _security_pattern(filing_id).search(_compact(lines["security"].exact_text)):
        raise ValueError("半年度证券代码未在本份原件得到支持")
    title_match = _TITLE.fullmatch(_compact(lines["title"].exact_text))
    unit_match = _UNIT.fullmatch(_compact(lines["unit"].exact_text))
    if title_match is None or unit_match is None:
        raise ValueError("半年度合并主表标题或人民币金额单位不明确")
    statement = _STATEMENT[title_match[1]]
    currency = _source_region(proof["currency_definition"], sha)
    point = _source_region(proof["financial_balance_date"], sha)
    if version == "half-year-native-v1":
        if (proof.get("currency_basis") != "explicit-report-cny-definition"
                or _compact(currency.exact_text) != "元指人民币元"):
            raise ValueError("半年度原文没有明确‘元指人民币元’，未推定币种")
        _validate_calendar(proof, sha)
        if not _balance_date_pattern(end.year).fullmatch(_compact(point.exact_text)):
            raise ValueError("半年度金融负债报表日原文与六月末不一致")
    else:
        if (proof.get("currency_basis") != "explicit-report-cny-definition"
                or not (_compact(currency.exact_text) == "元指人民币元"
                        or _CURRENCY_V2.fullmatch(_compact(currency.exact_text)))):
            raise ValueError("半年度原文缺少明确人民币定义或本公司人民币记账本位币政策")
        _validate_calendar(proof, sha)
        point = _balance_caption_context(proof, sha, end.year)
    restatement = _disclosure(proof, sha)
    tables = [_read_table(raw, sha) for raw in proof["tables"]]
    if not 1 <= len(tables) <= 4:
        raise ValueError("半年度主表续页范围不成立")
    first, first_regions = tables[0]
    title, unit = lines["title"], lines["unit"]
    if not (title.physical_page == unit.physical_page <= first.physical_page <= title.physical_page + 1
            and title.bbox[3] <= unit.bbox[1]
            and (first.physical_page > unit.physical_page or unit.bbox[3] <= first.bbox[1])):
        raise ValueError("半年度主表标题、单位、表头物理位置不连续")
    projected, bounds = _opening_projection(tables)
    headers = tuple(_compact(first_regions[x].exact_text) if x else "" for x in projected[0])
    expected = ("项目", "期末余额", "期初余额") if statement == "balance" else (
        "项目", f"{end.year}年半年度", f"{end.year - 1}年半年度")
    if headers != expected:
        raise ValueError("半年度主表列头不是明确本期末/期初或两年半年度，不将半年冒充全年/单季")
    _validate_leading_context(proof, sha, filing_id, unit, first)
    logical = []
    for index, (table, regions) in enumerate(tables):
        if index and table.physical_page != tables[index - 1][0].physical_page + 1:
            raise ValueError("半年度主表续页不是相邻物理页")
        grid, _ = _projection(table, regions, bounds)
        _assert_grid_context(grid, regions, expected)
        logical.extend((table, regions, *row) for row in _logical_rows(grid, regions))
    ending = {"balance": "liabilities_equity_total", "income": "parent_profit", "cash_flow": "cash_equivalents"}[statement]
    if not any(row[-1] == ending for row in logical):
        raise ValueError("半年度主表缺少完整结束原格")
    if statement == "balance":
        labels = [_compact(regions[row[0]].exact_text) for table, regions in tables
                  for row in _projection(table, regions, bounds)[0] if row[0]]
        names = ("流动资产：", "非流动资产：", "流动负债：", "非流动负债：")
        places = [next((i for i, text in enumerate(labels) if text == name), -1) for name in names]
        if min(places) < 0 or places != sorted(places):
            raise ValueError("半年度资产负债表完整有序分段未得到证明")
    for raw in proof["seams"]:
        if not _furniture(_source_region(raw, sha)):
            raise ValueError("半年度主表续页页缝含无法解释的正文")
    if statement == "balance":
        dates = {"balance": (point, point)}
    else:
        dates = {"duration": tuple(first_regions[x] for x in projected[0][1:])}
    intervals = ((start, end), (date(start.year - 1, 1, 1), date(end.year - 1, 6, 30)))
    return lines, statement, unit_match[1], dates, intervals, tables, logical, restatement


def _proof(evidence, title, report, security, currency, calendar, point, question, answer, all_pages,
           *, balance_context=None):
    from .financial_dimensions_quarter import _FORBIDDEN

    page = all_pages[title.physical_page]
    units = [r for r in page.regions if r.kind == "line" and r.bbox[1] >= title.bbox[3]
             and _UNIT.fullmatch(_compact(r.exact_text))]
    if not units:
        raise ValueError("半年度主表没有同页明确单位")
    unit = min(units, key=lambda r: r.bbox[1])
    between = [r for r in page.regions if r.kind == "line" and title.bbox[3] <= r.bbox[1] < unit.bbox[1]]
    if any(not (re.fullmatch(r"编制单位[：:].+公司", _compact(r.exact_text))
                or balance_context and r.id == point.id) for r in between):
        raise ValueError("半年度主表标题与单位之间出现未知正文或另一个范围")
    if _FORBIDDEN.search(title.exact_text + unit.exact_text):
        raise ValueError("半年度主表标题或单位出现特殊口径或外币")
    candidates = [table for table in page.tables if table.bbox[1] >= unit.bbox[3]]
    first_page = page
    if not candidates:
        first_page = all_pages.get(page.physical_page + 1)
        candidates = list(first_page.tables) if first_page else []
    if not candidates:
        raise ValueError("半年度标题后一页内没有主表原格")
    table = min(candidates, key=lambda candidate: candidate.bbox[1])
    tables, seams, leading, bounds = [], [], [], None
    if first_page.physical_page == page.physical_page:
        leading.extend(r for r in page.regions if r.kind == "line"
                       and r.bbox[1] >= unit.bbox[3] and r.bbox[3] <= table.bbox[1])
    if first_page.physical_page != page.physical_page:
        seams.extend(r for r in page.regions if r.kind == "line" and r.bbox[1] > unit.bbox[3])
        seams.extend(r for r in first_page.regions if r.kind == "line" and r.bbox[3] < table.bbox[1])
    ending = {"合并资产负债表": "liabilities_equity_total", "合并利润表": "parent_profit",
              "合并现金流量表": "cash_equivalents"}[_TITLE.fullmatch(_compact(title.exact_text))[1]]
    for _ in range(4):
        regions = {r.id: r for r in first_page.regions}
        if bounds is None and len(table.grid) == 1:
            following = all_pages.get(first_page.physical_page + 1)
            if following and following.tables:
                next_table = min(following.tables, key=lambda candidate: candidate.bbox[1])
                _, bounds = _opening_projection([(table, regions), (next_table, {r.id: r for r in following.regions})])
        grid, bounds = _projection(table, regions, bounds)
        tables.append(_table_proof(table, regions))
        if any(row[-1] == ending for row in _logical_rows(grid, regions)):
            break
        following = all_pages.get(first_page.physical_page + 1)
        if not following or not following.tables:
            raise ValueError("半年度主表续页未捕获或无结束锚点")
        target = min(following.tables, key=lambda candidate: candidate.bbox[1])
        seams.extend(r for r in first_page.regions if r.kind == "line" and r.bbox[1] > table.bbox[3])
        seams.extend(r for r in following.regions if r.kind == "line" and r.bbox[3] < target.bbox[1])
        first_page, table = following, target
    disclosure_seams = []
    if answer.physical_page != question.physical_page:
        disclosure_seams.extend(r for r in all_pages[question.physical_page].regions
                                if r.kind == "line" and r.bbox[1] > question.bbox[3])
        disclosure_seams.extend(r for r in all_pages[answer.physical_page].regions
                                if r.kind == "line" and r.bbox[3] < answer.bbox[1])
    result = {"version": "half-year-native-v1", "currency_basis": "explicit-report-cny-definition",
              "tables": tables, "seams": [r.model_dump(mode="json") for r in seams],
              "leading_context": [r.model_dump(mode="json") for r in leading],
              "disclosure_seams": [r.model_dump(mode="json") for r in disclosure_seams]}
    if balance_context is not None:
        result.update(version="half-year-native-v2", **balance_context)
    for key, region in (("report", report), ("security", security), ("title", title), ("unit", unit),
                        ("currency_definition", currency), ("calendar_year", calendar),
                        ("financial_balance_date", point), ("restatement_question", question),
                        ("restatement_answer", answer)):
        result[key] = region.model_dump(mode="json")
    result["restatement"] = answer.model_dump(mode="json") if _answer_state(answer.exact_text) == "yes" else None
    return result


def _balance_witness(pages, year):
    """Find an explicit date only inside the consolidated balance-sheet preamble."""
    for page in sorted(pages.values(), key=lambda item: item.physical_page):
        for title in page.regions:
            match = _TITLE.fullmatch(_compact(title.exact_text)) if title.kind == "line" else None
            if match is None or match[1] != "合并资产负债表":
                continue
            units = [r for r in page.regions if r.kind == "line" and r.bbox[1] >= title.bbox[3]
                     and _UNIT.fullmatch(_compact(r.exact_text))]
            if not units:
                continue
            unit = min(units, key=lambda r: r.bbox[1])
            tables = [table for table in page.tables if table.bbox[1] >= unit.bbox[3]]
            if not tables:
                continue
            table = min(tables, key=lambda item: item.bbox[1])
            context = [r for r in page.regions if r.kind == "line" and r.bbox[1] >= title.bbox[3]
                       and r.bbox[3] <= table.bbox[1]]
            points = [r for r in context if _statement_date_pattern(year).fullmatch(_compact(r.exact_text))]
            if len(points) != 1:
                continue
            regions = {r.id: r for r in page.regions}
            point = points[0]
            proof = {"balance_date_title": title.model_dump(mode="json"),
                     "balance_date_unit": unit.model_dump(mode="json"),
                     "balance_date_table": _table_proof(table, regions),
                     "balance_date_context": [r.model_dump(mode="json") for r in context]}
            return point, proof
    return None


def derive_halfyear_values(evidence, filing_id, context_evidence=None):
    from .financial_dimensions import DimensionValue, _digest, _filing, _scale

    _, end = _filing(filing_id)
    if not filing_id.endswith("H1"):
        return (), ()
    _validate_evidence(evidence)
    if context_evidence is not None:
        _validate_evidence(context_evidence)
        if context_evidence.pdf_sha256 != evidence.pdf_sha256:
            raise ValueError("半年度主表与全文上下文不是同份原件")
    pages = {p.physical_page: p for p in (*evidence.pages, *(context_evidence.pages if context_evidence else ()))}
    lines = [r for page in pages.values() for r in page.regions if r.kind == "line"]
    criteria = {
        "report": lambda r: re.fullmatch(r".*" + str(end.year) + r"年半年度报告(?:全文)?", _compact(r.exact_text)),
        "security": lambda r: _security_pattern(filing_id).search(_compact(r.exact_text)),
        "question": lambda r: _is_restatement_question(r.exact_text),
    }
    witnesses = {}
    for key, predicate in criteria.items():
        found = [r for r in lines if predicate(r)]
        if not found:
            return (), (f"半年度主表缺少完整原件的{key}明确证明，未猜测日期、币种或重述状态。",)
        witnesses[key] = min(found, key=lambda r: (r.physical_page, r.bbox[1]))
    legacy = {
        "currency": [r for r in lines if _compact(r.exact_text) == "元指人民币元"],
        "calendar": _calendar_regions(lines),
        "date": [r for r in lines if _balance_date_pattern(end.year).fullmatch(_compact(r.exact_text))],
    }
    balance_context = None
    if all(legacy.values()):
        witnesses.update({key: min(found, key=lambda r: (r.physical_page, r.bbox[1]))
                          for key, found in legacy.items()})
    else:
        currencies = [r for r in lines if _compact(r.exact_text) == "元指人民币元"
                      or _CURRENCY_V2.fullmatch(_compact(r.exact_text))]
        calendars = _calendar_regions(lines)
        balance = _balance_witness(pages, end.year)
        if not currencies or not calendars or balance is None:
            missing = "、".join(key for key, present in (
                ("人民币政策", bool(currencies)), ("公历会计年度", bool(calendars)),
                ("同页合并资产负债表报表日", balance is not None)) if not present)
            return (), (f"半年度主表缺少完整原件的{missing}明确证明，未猜测日期、币种或重述状态。",)
        witnesses["currency"] = min(currencies, key=lambda r: (r.physical_page, r.bbox[1]))
        witnesses["calendar"] = calendars[0]
        witnesses["date"], balance_context = balance
    question = witnesses["question"]
    answers = [r for r in lines if _answer_state(r.exact_text) is not None
               and (_same_disclosure(question, r)
                    or r.physical_page == question.physical_page + 1 and question.bbox[1] >= 650 and r.bbox[1] <= 130)]
    if len(answers) != 1:
        return (), ("半年度重述问题后的唯一是/否原文缺失，未把未知视为未调整。",)
    values, refusals = [], []
    for title in [r for r in lines if _TITLE.fullmatch(_compact(r.exact_text))]:
        try:
            proof = _proof(evidence, title, witnesses["report"], witnesses["security"], witnesses["currency"],
                           witnesses["calendar"], witnesses["date"], question, answers[0], pages,
                           balance_context=balance_context)
            proof["calendar_context"] = [r.model_dump(mode="json") for r in _calendar_regions(lines)]
            _, _, _, _, _, _, logical, _ = _check(proof, evidence.pdf_sha256, filing_id)
            for table, _, row_number, _, _, _ in logical:
                for side in (0, 1):
                    side_proof = {**proof, "side": side}
                    try:
                        metric, cell, amount, scale, statement, adjustment, interval, row, pieces = _value_spec(
                            side_proof, evidence.pdf_sha256, filing_id, table.id, row_number, side)
                        # Retain the explicit calendar, RMB and statement-date
                        # witnesses beside the ordinary value/header locations.
                        values.append(DimensionValue(filing_id=filing_id,
                            observation_id="halfyear-" + _digest({"pdf": evidence.pdf_sha256, "cell": cell.id,
                                                                "scope": title.id}),
                            pdf_sha256=evidence.pdf_sha256, metric=metric, raw_value=cell.exact_text,
                            original_decimal=amount, amount_cny=_scale(amount, scale), scale=scale,
                            scope="consolidated", statement=statement, adjustment=adjustment,
                            start=interval[0], end=interval[1], temporal="instant" if statement == "balance" else "duration",
                            row=row, evidence=pieces, relative_proof=side_proof))
                    except ValueError as error:
                        refusals.append(f"第{table.physical_page}页半年度原格未绑定：{error}")
        except (ValueError, KeyError, IndexError) as error:
            refusals.append(f"第{title.physical_page}页{title.exact_text}：{error}")
    return tuple(values), tuple(dict.fromkeys(refusals))
