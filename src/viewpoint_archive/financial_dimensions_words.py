"""Proof-carrying four-column combined/company primary statements.

The adapter discovers pages from frozen text, captures original PDF words, and
requires each page to repeat its title, years/dates, units and four scope headers.
It never inherits a missing column or converts a dash to zero.
"""
from __future__ import annotations

import hashlib
import json
import math
import re
from datetime import date
from pathlib import Path

from ._financial_context import _numeric, _scale
from ._financial_values import EvidencePiece, RowLocator
from ._financial_words import (
    SourceWord,
    WordPage,
    WordRecipe,
    _box,
    _compact,
    _lines,
    _recipe,
    _word_id,
    capture_words,
)
from .domain import Document, Quote, VerifiedQuote, verify_quote

VERSION = "four-column-word-dimensions-v1"
_TITLE = re.compile(r"^(?:(20\d{2})年度)?合并(?:及|和)公司(资产负债表|利润表|现金流量表)(?:[（(]续[）)])?$")
_YEAR = re.compile(r"^(20\d{2})年(?:度)?$")
_MD = re.compile(r"^(\d{1,2})月(\d{1,2})日$")
_NUMBER = re.compile(r"(?:[-−－]?\d{1,3}(?:,\d{3})+(?:\.\d+)?|[-−－]?\d+(?:\.\d+)?|"
    r"\((?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?\))|[-—–－]|不适用")
_KINDS = {"资产负债表": "balance", "利润表": "income", "现金流量表": "cash_flow"}
_UNIT = re.compile(r"^(?:[（(]除特别注明外，金额单位为人民币(元|千元|万元|亿元)[）)]|单位[：:]人民币(元|千元|万元|亿元))$")
_CALENDAR = re.compile(r"会计年度(?:自|为)?公历1月1日(?:起)?(?:至|到|—|-)12月31日(?:止)?")
_BAD = re.compile(r"预测|模拟|备考|示例|仅适用于|本表仅|仅包括")


def rules_digest():
    return hashlib.sha256(Path(__file__).read_bytes()).hexdigest()


def _hash(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), default=str).encode()).hexdigest()


def _line_text(line):
    return _compact("".join(w.text for w in line))


def _metric(text):
    from .financial_dimensions import LABELS, _label
    text = _label(text)
    aliases = {"股东权益合计": "total_equity", "负债和股东权益总计": "liabilities_equity_total",
        "经营活动产生/(使用)的现金流量净额": "operating_cash_flow",
        "经营活动产生/（使用）的现金流量净额": "operating_cash_flow",
        "年末现金及现金等价物余额": "cash_equivalents", "所得税(费用)/贷项": "income_tax_expense"}
    return LABELS.get(text) or aliases.get(text)


def _calendar_quote(document):
    for page in document.pages:
        if page.status != "text":
            continue
        positions = [i for i, c in enumerate(page.text) if not c.isspace()]
        compact = "".join(page.text[i] for i in positions)
        match = _CALENDAR.search(compact)
        if match:
            start, end = positions[match.start()], positions[match.end() - 1] + 1
            return verify_quote(Quote(document_id=document.id, page=page.number, text=page.text[start:end]),
                {document.id: document}).model_dump(mode="json")
    return None


def _piece(words, role):
    words = tuple(words)
    raw = "".join(w.text for w in words)
    identifier = words[0].id if len(words) == 1 else "word-join-" + _hash([w.id for w in words])
    return EvidencePiece(id=identifier, role=role, kind="word", physical_page=words[0].page,
        bbox=_box(words), exact_text=raw).model_dump(mode="json")


def _lane(word, headers):
    options = [i for i, h in enumerate(headers) if abs(word.bbox[2] - h.bbox[2]) <= 6]
    if len(options) != 1:
        raise ValueError("金额或范围词不在唯一年度列右沿")
    return options[0]


def _page_values(page, recipe, pdf_sha256, filing_id, calendar_quote):
    lines = _lines(page.words)
    if page.rotation or any(not w.upright or w.direction != "ltr" for w in page.words):
        raise ValueError("不支持旋转或反向词页面")
    if re.search(r"经重述|经重列|调整后|调整前", _line_text(page.words)):
        raise ValueError("调整列尚未支持，未将其当作未调整原值")
    title_matches = [(i, line, _TITLE.fullmatch(_line_text(line))) for i, line in enumerate(lines)
        if _TITLE.fullmatch(_line_text(line))]
    if len(title_matches) != 1:
        raise ValueError("本页没有唯一的合并及公司主表标题")
    title_index, title, title_match = title_matches[0]
    kind = _KINDS[title_match[2]]
    header_matches = [(i, tuple(w for w in line if _YEAR.fullmatch(_compact(w.text))))
        for i, line in enumerate(lines) if i > title_index]
    header_matches = [(i, h) for i, h in header_matches if len(h) == 4]
    if len(header_matches) != 1:
        raise ValueError("本页缺少唯一四年度表头")
    header_index, headers = header_matches[0]
    if tuple(h.bbox[2] for h in headers) != tuple(sorted(h.bbox[2] for h in headers)):
        raise ValueError("年度列顺序不明确")
    scopes = None
    scope_index = None
    for i in range(header_index + 1, min(header_index + 4, len(lines))):
        words = tuple(w for w in lines[i] if _compact(w.text) in {"合并", "公司", "母公司"})
        if len(words) == 4:
            if scopes is not None:
                raise ValueError("存在竞争范围表头")
            assigned = {}
            for word in words:
                lane = _lane(word, headers)
                if lane in assigned:
                    raise ValueError("同一年度列有两个范围词")
                assigned[lane] = word
            scopes = tuple(assigned[i] for i in range(4))
            scope_index = i
    if scopes is None:
        raise ValueError("未逐列明示合并和公司范围")
    years = tuple(int(_YEAR.fullmatch(_compact(h.text))[1]) for h in headers)
    year = max(years)
    if not filing_id.endswith(f"-{year}FY") or title_match[1] and int(title_match[1]) != year:
        raise ValueError("标题、年度列与所选披露期间不一致")
    signatures = {(y, "consolidated" if _compact(s.text) == "合并" else "parent") for y, s in zip(years, scopes, strict=True)}
    if signatures != {(year, "consolidated"), (year - 1, "consolidated"), (year, "parent"), (year - 1, "parent")}:
        raise ValueError("四列没有分别覆盖两年合并及公司范围")
    prefix = tuple(w for line in lines[:scope_index + 1] for w in line)
    if _BAD.search(_line_text(prefix)):
        raise ValueError("主表表头存在预测或特殊范围限定")
    unit_lines = [line for line in lines[title_index + 1:header_index] if _UNIT.fullmatch(_line_text(line))]
    if len(unit_lines) != 1:
        raise ValueError("本页没有唯一人民币金额单位")
    unit = _UNIT.fullmatch(_line_text(unit_lines[0]))
    scale = unit[1] or unit[2]
    if kind == "balance":
        dates = []
        for i in range(header_index + 1, scope_index):
            row = tuple(w for w in lines[i] if _MD.fullmatch(_compact(w.text)))
            if row:
                dates.extend(row)
        if len(dates) != 4:
            raise ValueError("资产负债表每列缺少明确月日")
        by_column = {_lane(w, headers): w for w in dates}
        if len(by_column) != 4:
            raise ValueError("资产负债表月日列竞争")
        captions = [line for line in lines[title_index + 1:header_index]
            if re.fullmatch(r"20\d{2}年\d{1,2}月\d{1,2}日", _line_text(line))]
        if len(captions) != 1 or not _line_text(captions[0]).startswith(str(year) + "年"):
            raise ValueError("资产负债表缺少当前时点标题")
        intervals = []
        for lane, y in enumerate(years):
            match = _MD.fullmatch(_compact(by_column[lane].text))
            instant = date(y, int(match[1]), int(match[2]))
            if (instant.month, instant.day) != (12, 31):
                raise ValueError("FY主表日期不是年末")
            intervals.append((instant, instant, "instant", (headers[lane], by_column[lane])))
    else:
        if not title_match[1] or not calendar_quote or not _CALENDAR.search(_compact(calendar_quote["text"])):
            raise ValueError("年度流量缺少明确标题和公历会计年度依据")
        checked_calendar = VerifiedQuote.model_validate(calendar_quote)
        if (checked_calendar.source_sha256 != pdf_sha256 or checked_calendar.start < 0
                or checked_calendar.end - checked_calendar.start != len(checked_calendar.text)):
            raise ValueError("会计年度证明不属于同一原件")
        intervals = [(date(y, 1, 1), date(y, 12, 31), "duration", (headers[i],)) for i, y in enumerate(years)]
    note_words = [w for line in lines[header_index:scope_index + 1] for w in line if _compact(w.text) == "附注"]
    if len(note_words) != 1:
        raise ValueError("附注与项目列边界不明确")
    label_right = note_words[0].bbox[0] - 2
    body = []
    for line in lines[scope_index + 1:]:
        text = _line_text(line)
        if text.startswith(("后附财务报表附注", "法定代表人", "会计机构负责人")):
            break
        if re.fullmatch(r"\d+", text) and min(w.bbox[1] for w in line) > page.height * .9:
            break
        if re.search(r"单位[：:]|金额单位|资产负债表|利润表|现金流量表", text):
            raise ValueError("表体中出现新的单位或报表边界")
        label = tuple(w for w in line if w.bbox[2] <= label_right)
        slots = [None] * 4
        bad = []
        for word in line:
            if word in label:
                continue
            # Note references may be wider than the heading; numeric facts need
            # their own uniquely matching year-column right edge.
            if not _NUMBER.fullmatch(_compact(word.text)):
                if word.bbox[0] >= min(h.bbox[0] for h in headers) - 8:
                    bad.append(word)
                continue
            try:
                lane = _lane(word, headers)
            except ValueError:
                bad.append(word)
                continue
            if slots[lane] is not None:
                bad.append(word)
            slots[lane] = word
        body.append({"line": line, "label": label, "slots": slots, "bad": bad})
    result, refusals = [], []
    seen = set()
    for index, row in enumerate(body):
        label = row["label"]
        metric = _metric(_line_text(label)) if label else None
        included = [row]
        if index and label:
            previous = body[index - 1]
            if previous["label"] and not any(previous["slots"]):
                gap = min(w.bbox[1] for w in label) - max(w.bbox[3] for w in previous["label"])
                merged = previous["label"] + label
                combined_metric = _metric(_line_text(merged))
                if combined_metric and 0 <= gap <= 14:
                    label, metric, included = merged, combined_metric, [previous, row]
        if not metric:
            continue
        if metric in seen:
            raise ValueError(f"同页存在重复目标行：{metric}")
        seen.add(metric)
        if row["bad"]:
            refusals.append(f"物理页{page.physical_page}/{metric}：原行存在未分配或竞争词，未绑定")
            continue
        selected = {w.id: w for w in prefix}
        for part in included:
            selected.update({w.id: w for w in part["line"]})
        proof_words = sorted(selected.values(), key=lambda w: w.ordinal)
        row_words = [w for part in included for w in part["line"]]
        table_id = "dimension-word-table-" + _hash([pdf_sha256, page.physical_page, [h.id for h in headers]])
        row_id = "dimension-word-row-" + _hash([table_id, [w.id for w in label], [w.id for w in row_words]])
        label_piece = _piece(label, "label")
        for lane, value in enumerate(row["slots"]):
            if value is None or _numeric(value.text)[0] != "numeric":
                refusals.append(f"物理页{page.physical_page}/{metric}/第{lane + 1}列：空白、横杠或非金额，未猜零")
                continue
            number = _numeric(value.text)[1]
            start, end, temporal, period_words = intervals[lane]
            pieces = [_piece((value,), "value"), label_piece, _piece((headers[lane],), "header"),
                _piece(unit_lines[0], "unit"), _piece(period_words, "period"), _piece((scopes[lane],), "scope"),
                _piece(title, "continuation")]
            scope = "consolidated" if _compact(scopes[lane].text) == "合并" else "parent"
            proof = {"schema_version": VERSION, "statement_kind": kind, "word_recipe": recipe.model_dump(mode="json"),
                "page": {"physical_page": page.physical_page, "width": page.width, "height": page.height, "rotation": page.rotation},
                "words": [w.model_dump(mode="json") for w in proof_words], "row_word_ids": [w.id for w in row_words],
                "label_word_ids": [w.id for w in label], "column_index": lane,
                "calendar_quote": calendar_quote if kind != "balance" else None,
                "source_presentation": "deduction_negative" if number < 0 and (
                    metric == "cost_of_sales" and _line_text(label).startswith("减：")
                    or metric == "cash_capex" and "支付" in _line_text(label)) else "original_signed"}
            result.append({"filing_id": filing_id, "observation_id": "dimension-word-value-" + _hash([row_id, lane, value.id]),
                "pdf_sha256": pdf_sha256, "metric": metric, "raw_value": value.text,
                "original_decimal": str(number), "amount_cny": str(_scale(number, scale)), "scale": scale,
                "currency": "CNY", "scope": scope, "statement": "word_statement", "adjustment": "not_stated",
                "start": start.isoformat(), "end": end.isoformat(), "temporal": temporal,
                "row": RowLocator(kind="word_witness", table_id=table_id, row_id=row_id, slot=lane,
                    value_id=value.id, label_ids=(label_piece["id"],)).model_dump(mode="json"),
                "evidence": pieces, "word_proof": proof})
    return result, refusals


def prepare_word_dimensions(pdf_path, document: Document, filing_id, expected_sha256):
    if document.sha256 != expected_sha256:
        raise ValueError("财务维度文档与原件摘要不一致")
    pages = []
    for page in document.pages:
        if page.status == "text" and re.search(r"合并(?:及|和)公司(?:资产负债表|利润表|现金流量表)", _compact(page.text[:700])):
            pages.append(page.number)
    if not pages:
        return [], ["未发现逐页有合并及公司标题的四列主表"], ()
    if len(pages) > 16:
        return [], ["候选主表超过16页安全范围，未任意截取"], tuple(pages)
    capture = capture_words(Path(pdf_path), expected_sha256=expected_sha256, pages=tuple(pages))
    calendar_quote = _calendar_quote(document)
    values, refusals = [], []
    for page in capture.pages:
        try:
            result, rejected = _page_values(page, capture.recipe, capture.pdf_sha256, filing_id, calendar_quote)
            values.extend(result)
            refusals.extend(rejected)
        except (ValueError, IndexError, KeyError) as error:
            refusals.append(f"物理页{page.physical_page}未绑定：{error}")
    return values, refusals, tuple(pages)


def validate_word_dimension_value(value):
    data = value.model_dump(mode="json") if hasattr(value, "model_dump") else value
    data = dict(data)
    if data.get("summary_proof") is None:
        data.pop("summary_proof", None)
    proof = data.get("word_proof") or {}
    if proof.get("schema_version") != VERSION:
        raise ValueError("缺少四列主表原词证明")
    recipe = WordRecipe.model_validate(proof["word_recipe"])
    if recipe != _recipe():
        raise ValueError("主表词捕获配方不一致")
    words = tuple(SourceWord.model_validate(w) for w in proof["words"])
    geometry = proof["page"]
    seen = set()
    for word in words:
        if (word.id in seen or word.page != geometry["physical_page"]
                or word.id != _word_id(data["pdf_sha256"], recipe, word.model_dump(exclude={"id"}))
                or not all(math.isfinite(n) for n in word.bbox)
                or not 0 <= word.bbox[0] < word.bbox[2] <= geometry["width"]
                or not 0 <= word.bbox[1] < word.bbox[3] <= geometry["height"]):
            raise ValueError("主表原词身份或坐标不一致")
        seen.add(word.id)
    page = WordPage(**geometry, words=words)
    outputs, _ = _page_values(page, recipe, data["pdf_sha256"], data["filing_id"], proof.get("calendar_quote"))
    matched = [v for v in outputs if v["observation_id"] == data["observation_id"]]
    if len(matched) != 1 or matched[0] != data:
        raise ValueError("维度数值与四列原词证明重算不一致")


def verify_word_dimensions(pdf_path, document, filing_id, expected_sha256, values):
    rebuilt, _, _ = prepare_word_dimensions(pdf_path, document, filing_id, expected_sha256)
    encoded = [v.model_dump(mode="json") if hasattr(v, "model_dump") else v for v in values]
    encoded = [{k: v for k, v in row.items() if k != "summary_proof" or v is not None} for row in encoded]
    if rebuilt != encoded:
        raise ValueError("四列主表维度与原PDF重新捕获结果不一致")
