"""Native bank primary statements with explicit group/company column witnesses.

This bounded adapter handles disclosed two-period statements, including adjacent
equity/cash continuations. It does not infer units, audit status, calendar dates,
missing columns, regulatory ratios, or zero values. Existing industrial parsing
and historical proofs are untouched.
"""
from __future__ import annotations

import calendar
import hashlib
import json
import math
import re
from datetime import date
from decimal import Decimal
from pathlib import Path

from ._financial_context import _numeric
from ._financial_words import WordPage, WordRecipe, _compact, _lines, _recipe, _word_id, capture_words
from .financial_applicability import build_financial_profile
from .financial_dimensions_words import _hash, _piece
from .domain import Document, text_digest

VERSION = "bank-primary-word-dimensions-v2"
_TITLE = re.compile(r"^(未经审计)?(合并及本行|合并及公司|合并|公司|本行)(资产负债表|利润表|现金流量表)$")
_YEAR = re.compile(r"^(20\d{2})年(?:度)?$")
_MD = re.compile(r"^(\d{1,2})月(\d{1,2})日$")
_DURATION = re.compile(r"^(?:截至)?(\d{1,2})月(\d{1,2})日止(\d{1,2})个月期间$")
_ANNUAL = re.compile(r"^(20\d{2})年12月31日止年度$")
_UNIT = re.compile(r"^[（(]除特别注明外[，,]货币单位均以人民币(百万元|千元|万元|亿元|元)列示[）)]$")
_BAD = re.compile(r"预测|预计|模拟|备考|示例|调整后|调整前|经重述|经重列|仅包括|仅适用")
_PEER_FRAME = re.compile(r"同(?:业|行)(?:比较|对比|对照|资料|财务报表)|(?:对比|对照)(?:银行|公司)"
                         r"|(?:引用|摘录|摘自)(?:其他|同业|同行|[\u4e00-\u9fff]{2,12}银行)")
_COLUMN_FLAG = re.compile(r"^(?:20\d{2}年)?[（(]?(?:预测(?:值|数据|口径)?|预计(?:值|数据)?|估算(?:值|数据)?"
                          r"|模拟|备考|示例|调整后|调整前|经重述|经重列|未重述|未重列|本行口径|母公司口径)[）)]?$")
_FRAME_DECLARATION = re.compile(r"^(?:本表|该表|以上|以下)(?:数据|金额|比较数)?(?:均|为|系|采用|按照|按){0,3}"
                               r"(?:预测|模拟|备考|调整后|调整前|经重述|经重列)")
_FOREIGN_DECLARATION = re.compile(r"(?:币种[：:]|单位[：:]|货币单位(?:均以|为|[：:])|金额单位(?:为|[：:]))"
                                  r"(?:美元|港元|港币|欧元|USD|HKD|EUR)", re.I)
_FOOTER = "附注为财务报表的组成部分"
_KINDS = {"资产负债表": "balance", "利润表": "income", "现金流量表": "cash_flow"}
_SHIFT = {"元": 0, "千元": 3, "万元": 4, "百万元": 6, "亿元": 8}
_METRICS = {
    "资产合计": "total_assets", "资产总计": "total_assets", "负债合计": "total_liabilities",
    "股东权益合计": "total_equity", "所有者权益合计": "total_equity",
    "归属于本行股东权益合计": "parent_equity", "归属于母公司股东权益合计": "parent_equity",
    "负债及股东权益总计": "liabilities_equity_total", "负债和股东权益总计": "liabilities_equity_total",
    "营业收入合计": "revenue", "营业收入": "revenue", "净利润": "consolidated_net_profit",
    "本行股东的净利润": "parent_profit", "归属于母公司股东的净利润": "parent_profit",
    "归属于本行股东的净利润": "parent_profit", "利润总额": "profit_before_tax",
    "所得税费用": "income_tax_expense", "经营活动产生的现金流量净额": "operating_cash_flow",
    "投资活动产生的现金流量净额": "investing_cash_flow",
    "筹资活动产生的现金流量净额": "financing_cash_flow",
    "汇率变动对现金及现金等价物的影响额": "fx_cash_effect",
    "汇率变动对现金及现金等价物的影响": "fx_cash_effect",
    "现金及现金等价物净增加／（减少）额": "cash_net_change",
    "现金及现金等价物净（减少）/增加额": "cash_net_change",
    "现金及现金等价物净增加额": "cash_net_change",
    "期末现金及现金等价物余额": "cash_equivalents", "年末现金及现金等价物余额": "cash_equivalents",
}
_STATEMENT_METRICS = {
    "balance": {"total_assets", "total_liabilities", "total_equity", "parent_equity", "liabilities_equity_total"},
    "income": {"revenue", "consolidated_net_profit", "parent_profit", "profit_before_tax", "income_tax_expense"},
    "cash_flow": {"operating_cash_flow", "investing_cash_flow", "financing_cash_flow", "fx_cash_effect",
                  "cash_net_change", "cash_equivalents"},
}


def _text(line):
    return _compact("".join(w.text for w in line))


def _metric(label):
    return _METRICS.get(re.sub(r"^(?:[一二三四五六七八九十]+[、.]|加[：:]|减[：:])", "", _text(label)))


def _check_frame(frame):
    """Inspect only this statement page, including below-header qualifiers.

    Standalone flags do not match genuine account labels such as 预计负债.
    Every inspected word is retained in the proof, including non-target rows.
    """
    for line in _lines(frame):
        text = _text(line)
        if _PEER_FRAME.search(text):
            raise ValueError("本页主表范围明示同行/同业取材，不能认证为发行人原表")
        if _FOREIGN_DECLARATION.search(text):
            raise ValueError("本页主表存在竞争外币计量声明，未推定为人民币")
        if (_FRAME_DECLARATION.search(text) or _COLUMN_FLAG.fullmatch(text)
                or any(_COLUMN_FLAG.fullmatch(_compact(w.text)) for w in line)):
            raise ValueError("本页主表含预测、调整或特殊范围列限定，未当作实际未调整原值")


def _scaled(number, scale):
    sign, digits, exponent = number.as_tuple()
    return Decimal((sign, digits, exponent + _SHIFT[scale]))


def _filing(filing_id):
    match = re.fullmatch(r"\d{6}-(20\d{2})(FY|H1|Q1|Q3)", filing_id)
    if not match:
        raise ValueError("银行原格需要明确代码、年度和累计报告期")
    return int(match[1]), {"FY": 12, "H1": 6, "Q1": 3, "Q3": 9}[match[2]]


def _headers(page, kind, filing_id, inherited_periods=None):
    lines = _lines(page.words)
    choices = [(i, tuple(w for w in line if _YEAR.fullmatch(_compact(w.text))))
               for i, line in enumerate(lines) if any(_compact(w.text) == "项目" for w in line)
               or any(_YEAR.fullmatch(_compact(w.text)) for w in line)]
    choices = [(i, words) for i, words in choices if len(words) in (2, 4)]
    if len(choices) != 1:
        raise ValueError("银行主表没有唯一完整的两期/四列年度表头")
    index, headers = choices[0]
    if list(headers) != sorted(headers, key=lambda w: w.bbox[2]):
        raise ValueError("银行年度列顺序不明确")
    notes = [(i, w) for i, line in enumerate(lines[max(0, index - 1):index + 3], max(0, index - 1))
             for w in line if _compact(w.text) == "附注"]
    if len(notes) != 1 or notes[0][1].bbox[2] >= headers[0].bbox[0]:
        raise ValueError("银行主表项目与附注列边界不明确")
    bottom = max(index, notes[0][0])
    year, month = _filing(filing_id)
    years = [int(_YEAR.fullmatch(_compact(w.text))[1]) for w in headers]
    expected = (year, year - 1) * (len(headers) // 2)
    if tuple(years) != expected:
        raise ValueError("银行年度列不对应所选本期与上年期间")
    periods = []
    if kind == "balance":
        dates = [w for line in lines[index:bottom + 2] for w in line if _MD.fullmatch(_compact(w.text))]
        if len(dates) != len(headers):
            raise ValueError("银行资产负债表每列必须明确月日")
        assigned = {}
        for word in dates:
            slots = [i for i, h in enumerate(headers) if abs(word.bbox[2] - h.bbox[2]) <= 1]
            if len(slots) != 1 or slots[0] in assigned:
                raise ValueError("银行月日没有唯一对应年度列")
            assigned[slots[0]] = word
        for i, y in enumerate(years):
            md = _MD.fullmatch(_compact(assigned[i].text))
            instant = date(y, int(md[1]), int(md[2]))
            end_month = month if y == year else 12
            if instant != date(y, end_month, calendar.monthrange(y, end_month)[1]):
                raise ValueError("银行时点列不是明确的本期末/上年末")
            periods.append((instant, instant, "instant", (headers[i], assigned[i])))
        bottom = max(bottom, max(i for i, line in enumerate(lines) if any(w in dates for w in line)))
    else:
        captions = [(i, line) for i, line in enumerate(lines[:index + 1])
                    if _DURATION.fullmatch(_text(line)) or _ANNUAL.fullmatch(_text(line))]
        if not captions and month == 12 and inherited_periods is not None:
            # Annual continuation pages repeat only the year columns. The
            # immediately preceding titled page remains in the frozen proof.
            return lines, headers, bottom, notes[0][1], inherited_periods
        if len(captions) != 1:
            raise ValueError("银行流量表缺少明确日历起止期间")
        caption = captions[0][1]
        duration = _DURATION.fullmatch(_text(caption))
        annual = _ANNUAL.fullmatch(_text(caption))
        if duration:
            m, day, count = map(int, duration.groups())
            if m != month or count != month or day != calendar.monthrange(year, month)[1]:
                raise ValueError("银行流量表并非本次1月起的累计期间")
        elif month != 12 or int(annual[1]) != year:
            raise ValueError("银行年度流量标题与所选年度不一致")
        periods = [(date(y, 1, 1), date(y, month, calendar.monthrange(y, month)[1]), "duration",
                    (h, *caption)) for y, h in zip(years, headers, strict=True)]
    return lines, headers, bottom, notes[0][1], periods


def _scope_columns(title_match, lines, headers, bottom):
    title_scope = title_match[2]
    if len(headers) == 2:
        if title_scope not in {"合并", "公司", "本行"}:
            raise ValueError("合并/本行混合标题不能当作单一范围两列")
        return tuple("consolidated" if title_scope == "合并" else "parent" for _ in headers), None
    if title_scope not in {"合并及本行", "合并及公司"}:
        raise ValueError("四列主表缺少合并及本行明确混合标题")
    groups = [w for line in lines[:bottom + 1] for w in line if _compact(w.text) in {"本集团", "本行", "合并", "公司"}]
    if len(groups) != 2 or {_compact(w.text) for w in groups} not in ({"本集团", "本行"}, {"合并", "公司"}):
        raise ValueError("四列银行主表缺少本集团与本行的唯一范围列头")
    groups.sort(key=lambda w: w.bbox[0])
    result = []
    for group, pair in zip(groups, (headers[:2], headers[2:]), strict=True):
        center = (group.bbox[0] + group.bbox[2]) / 2
        if not pair[0].bbox[0] <= center <= pair[1].bbox[2]:
            raise ValueError("银行范围列头没有落在对应两年列组内")
        result.extend(["consolidated" if _compact(group.text) in {"本集团", "合并"} else "parent"] * 2)
    return tuple(result), tuple(groups)


def _page_rows(page, headers, bottom, note):
    lines = _lines(page.words)
    footers = [i for i, line in enumerate(lines) if _text(line) == _FOOTER]
    if len(footers) != 1 or footers[0] <= bottom:
        raise ValueError("银行主表缺少明确的财务报表附注页尾边界")
    prefix = tuple(w for line in lines[:bottom + 1] for w in line)
    footer = tuple(lines[footers[0]])
    result, refused = [], []
    for line in lines[bottom + 1:footers[0]]:
        label = tuple(w for w in line if w.bbox[2] < note.bbox[0] - 2)
        metric = _metric(label) if label else None
        if not metric:
            continue
        slots, bad = [None] * len(headers), []
        for word in line:
            if word.bbox[0] <= note.bbox[2] + 8:
                continue
            matching = [i for i, header in enumerate(headers) if abs(word.bbox[2] - header.bbox[2]) <= 4]
            if len(matching) != 1 or slots[matching[0]] is not None:
                bad.append(word)
            else:
                slots[matching[0]] = word
        if not any(slots) and not bad:
            continue  # e.g. the section heading "营业收入" has no amounts.
        if bad or any(word is None for word in slots):
            refused.append(f"物理页{page.physical_page}/{metric}金额列缺失或竞争，整行未绑定")
            continue
        result.append((metric, label, tuple(line), tuple(slots)))
    frame = tuple(w for line in lines[:footers[0] + 1] for w in line)
    return prefix, footer, result, refused, frame


def _derive_statement(pages, recipe, pdf_sha256, filing_id, profile, start_number):
    first = pages[start_number]
    if first.rotation or any(not w.upright or w.direction != "ltr" for w in first.words):
        raise ValueError("银行主表不支持旋转或反向词")
    titles = [(line, _TITLE.fullmatch(_text(line))) for line in _lines(first.words) if _TITLE.fullmatch(_text(line))]
    if len(titles) != 1:
        raise ValueError("银行主表缺少唯一明确范围标题")
    title, title_match = titles[0]
    kind = _KINDS[title_match[3]]
    lines, headers, bottom, note, periods = _headers(first, kind, filing_id)
    scopes, scope_words = _scope_columns(title_match, lines, headers, bottom)
    prefix, footer, rows, refused, first_frame = _page_rows(first, headers, bottom, note)
    units = [line for line in lines[:bottom] if _UNIT.fullmatch(_text(line))]
    if len(units) != 1 or _BAD.search(_text(prefix)):
        raise ValueError("银行主表缺少唯一人民币单位或带预测/调整限定")
    _check_frame(first_frame)
    unit, scale = units[0], _UNIT.fullmatch(_text(units[0]))[1]
    sources = [(first, prefix, footer, rows, headers, first_frame)]
    # Income's second page repeats net profit as an OCI opening balance. Core
    # income rows are read from its explicitly titled primary page only.
    following = pages.get(start_number + 1) if kind != "income" else None
    if following is not None and not any(_TITLE.fullmatch(_text(line)) for line in _lines(following.words)):
        try:
            flines, fheaders, fbottom, fnote, fperiods = _headers(following, kind, filing_id, periods)
            body_first = _text(flines[fbottom + 1])
            continuation = body_first in {"股东权益", "所有者权益"} if kind == "balance" else bool(
                re.fullmatch(r"三[、.]筹资活动产生的现金流量", body_first))
            if not continuation or tuple(p[:3] for p in periods) != tuple(p[:3] for p in fperiods):
                raise ValueError("下一页不是同主表明确的权益/筹资续页")
            if any(abs(a.bbox[2] - b.bbox[2]) > 1 for a, b in zip(headers, fheaders, strict=True)):
                raise ValueError("续页年度金额列右沿改变")
            fprefix, ffooter, frows, frejected, following_frame = _page_rows(following, fheaders, fbottom, fnote)
            if following.rotation or any(not w.upright or w.direction != "ltr" for w in following.words) or _BAD.search(_text(fprefix)):
                raise ValueError("续页方向或限定口径不支持")
            _check_frame(following_frame)
            # Retain the explicit continuation section even when validating
            # a minimal proof for a later row on that page.
            sources.append((following, (*fprefix, *flines[fbottom + 1]), ffooter, frows, fheaders, following_frame))
            refused.extend(frejected)
        except (ValueError, IndexError, KeyError) as exc:
            refused.append(f"物理页{following.physical_page}未作为银行续页绑定：{exc}")
    result, seen = [], set()
    for page, page_prefix, page_footer, page_rows, page_headers, page_frame in sources:
        selected = {w.id: w for w in first_frame}
        selected.update({w.id: w for w in page_frame})
        # Serialize one complete, immutable source frame per target page;
        # individual values share it in memory without repeated word dumping.
        grouped = []
        for number_page in sorted({w.page for w in selected.values()}):
            base_page = pages[number_page]
            grouped.append({"physical_page": number_page, "width": base_page.width, "height": base_page.height,
                "rotation": base_page.rotation, "words": [w.model_dump(mode="json") for w in sorted(
                    (w for w in selected.values() if w.page == number_page), key=lambda w: w.ordinal)]})
        for metric, label, row, slots in page_rows:
            if metric not in _STATEMENT_METRICS[kind]:
                continue
            if metric in seen:
                raise ValueError("同一银行主表存在竞争指标行")
            seen.add(metric)
            for lane, word in enumerate(slots):
                state, number = _numeric(word.text)
                if state != "numeric":
                    refused.append(f"物理页{page.physical_page}/{metric}/第{lane + 1}列非数值，未猜零")
                    continue
                start, end, temporal, period_words = periods[lane]
                label_piece, value_piece = _piece(label, "label"), _piece((word,), "value")
                table_id = "bank-table-" + _hash([pdf_sha256, start_number, [h.id for h in headers]])
                row_id = "bank-row-" + _hash([table_id, [w.id for w in row]])
                interval_piece = _piece(period_words, "period")
                pieces = [value_piece, label_piece, _piece((page_headers[lane],), "header"), _piece(unit, "unit"),
                    interval_piece, _piece(title if scope_words is None else (scope_words[lane // 2],), "scope"),
                    _piece(title, "continuation")]
                proof = {"schema_version": VERSION, "word_recipe": recipe.model_dump(mode="json"),
                    "pages": grouped, "statement_start_page": start_number, "target_page": page.physical_page,
                    "analysis_profile": profile, "source_presentation": "original_signed",
                    "audit_status": "unaudited" if title_match[1] else "not_inferred"}
                result.append({"filing_id": filing_id, "observation_id": "bank-value-" + _hash([row_id, lane, word.id]),
                    "pdf_sha256": pdf_sha256, "metric": metric, "raw_value": word.text,
                    "original_decimal": str(number), "amount_cny": str(_scaled(number, scale)), "scale": scale,
                    "currency": "CNY", "scope": scopes[lane], "statement": "word_statement", "adjustment": "not_stated",
                    "start": start.isoformat(), "end": end.isoformat(), "temporal": temporal,
                    "row": {"kind": "word_witness", "table_id": table_id, "row_id": row_id, "slot": lane,
                            "value_id": value_piece["id"], "label_ids": [label_piece["id"]], "segment_id": None, "seeds": []},
                    "evidence": pieces, "word_proof": proof})
    return result, refused


def prepare_bank_dimensions(pdf_path, document, filing_id, expected_sha256):
    if not isinstance(document, Document):
        # The optional adapter only accepts a complete frozen reading Document;
        # legacy callers with lightweight planning projections keep their path.
        return [], [], ()
    if document.sha256 != expected_sha256:
        raise ValueError("银行主表原件与阅读文档指纹不一致")
    if text_digest(document.pages) != document.text_sha256:
        raise ValueError("银行主表阅读文字与冻结指纹不一致")
    profile = build_financial_profile(document)
    if profile.get("kind") != "bank":
        return [], [], ()
    # Frozen reading records may serialize physical lines as spaces. This is
    # only candidate discovery; exact isolated titles are required from words.
    title_candidate = re.compile(_TITLE.pattern.removeprefix("^").removesuffix("$")
        + r"(?:20\d{2}年\d{1,2}月\d{1,2}日(?:止年度)?)?"
        + _UNIT.pattern.removeprefix("^").removesuffix("$"))
    starts = [p.number for p in document.pages if p.status == "text"
              and title_candidate.search(_compact(p.text[:700]))]
    if not starts:
        return [], ["银行原件没有适配器支持的明确范围主表标题"], ()
    available = {p.number for p in document.pages}
    selected = sorted({n for start in starts for n in (start, start + 1) if n in available})
    if len(selected) > 16:
        return [], ["银行主表候选超过16页，未静默截断"], tuple(selected)
    capture = capture_words(Path(pdf_path), expected_sha256=expected_sha256, pages=tuple(selected))
    pages = {p.physical_page: p for p in capture.pages}
    values, refused = [], []
    for start in starts:
        try:
            items, rejected = _derive_statement(pages, capture.recipe, expected_sha256, filing_id, profile, start)
            values.extend(items)
            refused.extend(rejected)
        except (ValueError, IndexError, KeyError) as exc:
            refused.append(f"物理页{start}银行主表未绑定：{exc}")
    return values, refused, tuple(selected)


def validate_bank_value(value):
    data = value.model_dump(mode="json") if hasattr(value, "model_dump") else dict(value)
    data = {k: v for k, v in data.items() if v is not None or k not in {"summary_proof", "relative_proof"}}
    proof = data.get("word_proof") or {}
    if proof.get("schema_version") != VERSION:
        raise ValueError("银行主表缺少对应原词证明")
    recipe = WordRecipe.model_validate(proof["word_recipe"])
    if recipe != _recipe():
        raise ValueError("银行词捕获配方不一致")
    profile = proof["analysis_profile"]
    payload = {k: v for k, v in profile.items() if k != "profile_sha256"}
    profile_hash = hashlib.sha256(json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    if (profile.get("kind") != "bank" or profile.get("source_sha256") != data["pdf_sha256"]
            or profile.get("profile_sha256") != profile_hash):
        raise ValueError("银行适用性证明未绑定同份原件")
    pages, seen = {}, set()
    for raw in proof["pages"]:
        page = WordPage.model_validate(raw)
        if page.physical_page in pages:
            raise ValueError("银行原词证明页面重复")
        if [word.ordinal for word in page.words] != list(range(len(page.words))):
            raise ValueError("银行主表完整原词frame存在遗漏或顺序改动")
        for word in page.words:
            if (word.id in seen or word.page != page.physical_page
                    or word.id != _word_id(data["pdf_sha256"], recipe, word.model_dump(exclude={"id"}))
                    or not all(math.isfinite(n) for n in word.bbox)
                    or not 0 <= word.bbox[0] < word.bbox[2] <= page.width
                    or not 0 <= word.bbox[1] < word.bbox[3] <= page.height):
                raise ValueError("银行原词身份或坐标不一致")
            seen.add(word.id)
        pages[page.physical_page] = page
    expected_pages = {proof["statement_start_page"], proof["target_page"]}
    if set(pages) != expected_pages or not 0 <= proof["target_page"] - proof["statement_start_page"] <= 1:
        raise ValueError("银行原词证明缺少相邻主表范围锚点")
    rebuilt, _ = _derive_statement(pages, recipe, data["pdf_sha256"], data["filing_id"], profile, proof["statement_start_page"])
    matched = [v for v in rebuilt if v["observation_id"] == data["observation_id"]]
    if len(matched) != 1 or matched[0] != data:
        raise ValueError("银行原格金额、范围、期间或证明与重算不一致")


def verify_bank_dimensions(pdf_path, document, filing_id, expected_sha256, values):
    rebuilt, _, _ = prepare_bank_dimensions(pdf_path, document, filing_id, expected_sha256)
    actual = [v.model_dump(mode="json") if hasattr(v, "model_dump") else v for v in values]
    actual = [{k: v for k, v in row.items() if v is not None or k not in {"summary_proof", "relative_proof"}} for row in actual]
    if rebuilt != actual:
        raise ValueError("银行主表维度与原PDF重新捕获不一致")
