"""Independent, replayable native rows for explicit non-interest net income.

This layer never changes the frozen primary-statement metric vocabulary. A
management discussion can establish table scope, but its prose amounts cannot
replace a two-period native row. All candidate pages are inspected in batches.
"""
from __future__ import annotations

import calendar
import copy
import hashlib
import json
import math
import re
from datetime import date
from decimal import Decimal, localcontext
from pathlib import Path

from ._financial_words import WordCapture, _box, _compact, _lines, _recipe, _word_id, capture_words
from .domain import DocumentMeta, Quote, VerifiedQuote, text_digest, verify_quote

VERSION = "income-components-native-v1"
METRIC = "noninterest_net_income"
LABELS = {"非利息净收入", "非利息净收入总额"}
_NUMBER = re.compile(r"[-+]?(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?$")
_PERIOD = re.compile(r"(20\d{2})年1[-—–至](3|6|9|12)月$")
_UNIT = re.compile(r"[（(]人民币(百万元|亿元|万元|千元|元)(?:[，,]百分比除外)?[）)]$")
_SCALES = {"元": Decimal(1), "千元": Decimal(1000), "万元": Decimal(10000),
           "百万元": Decimal(1000000), "亿元": Decimal(100000000)}
_SCOPE = re.compile(r"(?:报告期[，,]?)?本集团(?:实现)?非利息净收入[^。；]{0,100}[。；]?构成如下[：:]|"
                    r"下表(?:列出|列示|列示了)所示期间本集团非利息净收入的主要构成[。：:]?")
_SECTION = re.compile(r"^\d+(?:\.\d+){1,3}[\u4e00-\u9fff、（）()]{2,30}$")


def _digest(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True,
        separators=(",", ":")).encode()).hexdigest()


def _piece(words, role):
    words = tuple(words)
    return {"id": "income-piece-" + _digest([w.id for w in words]), "role": role,
            "kind": "word", "physical_page": words[0].page, "bbox": list(_box(words)),
            "exact_text": "".join(w.text for w in words)}


def _span_words(words, start, end):
    selected, offset = [], 0
    for word in words:
        following = offset + len(_compact(word.text))
        if following > start and offset < end:
            selected.append(word)
        offset = following
    return tuple(selected)


def _scope_words(pages, page, header_top):
    # Same-page introductions must precede the header. A previous-page
    # introduction also needs its explicit section title and no intervening
    # section before this table. A corporate name never proves group scope.
    candidates = []
    for number in (page.physical_page, page.physical_page - 1):
        source = pages.get(number)
        if source is None:
            continue
        words = tuple(w for line in _lines(source.words) for w in line
                      if number != page.physical_page or w.bbox[1] < header_top - 3)
        text = _compact("".join(w.text for w in words))
        for match in _SCOPE.finditer(text):
            before = text[:match.start()]
            scoped = _span_words(words, match.start(), match.end())
            tail_lines = [line for line in _lines(words) if line[0].bbox[1] > scoped[-1].bbox[1] + 3]
            if any(_SECTION.fullmatch(_compact("".join(w.text for w in line))) for line in tail_lines):
                continue
            if number != page.physical_page:
                titles = list(re.finditer(r"\d+(?:\.\d+){1,3}非利息净收入", before))
                if not titles:
                    continue
                if any(_SECTION.fullmatch(_compact("".join(w.text for w in line)))
                       for line in _lines(page.words) if line[0].bbox[1] < header_top - 3):
                    continue
            context = text[max(0, match.start() - 12):match.end()]
            if re.search(r"母公司|本行|预测|预计|假设|模拟|仅包括|仅适用", context):
                continue
            candidates.append(scoped)
    unique = {tuple(w.id for w in words): words for words in candidates}
    if len(unique) != 1:
        raise ValueError("非息构成表缺少唯一且连续的本集团原文范围见证")
    return next(iter(unique.values()))


def _derive(capture, filing_id, attempted_pages):
    match = re.fullmatch(r"\d{6}-(20\d{2})(FY|H1|Q1|Q3)", filing_id)
    if not match:
        raise ValueError("非息原格需要明确证券代码、年度与累计期间")
    expected = (int(match[1]), {"FY": 12, "H1": 6, "Q1": 3, "Q3": 9}[match[2]])
    pages = {page.physical_page: page for page in capture.pages}
    values, comparisons, refusals, witnesses = [], [], [], {}
    for number in attempted_pages:
        page = pages[number]
        lines = _lines(page.words)
        for line_index, row in enumerate(lines):
            numbers = [w for w in row if _NUMBER.fullmatch(_compact(w.text))]
            label = tuple(w for w in row if not _NUMBER.fullmatch(_compact(w.text)))
            if _compact("".join(w.text for w in label)) not in LABELS:
                continue
            try:
                if page.rotation or any(not w.upright or w.direction != "ltr" for w in page.words):
                    raise ValueError("非息表格不支持旋转或反向原词")
                if len(numbers) not in (2, 3) or any(w.bbox[0] <= _box(label)[2] for w in numbers):
                    raise ValueError("非息总额行须恰有两期金额，可附一列同比")
                headers = [(i, tuple(w for w in line if _PERIOD.fullmatch(_compact(w.text))))
                    for i, line in enumerate(lines[:line_index])]
                headers = [(i, words) for i, words in headers if len(words) == 2]
                if not headers:
                    raise ValueError("非息表格缺少两期完整日历区间列头")
                header_index, header = headers[-1]
                periods = [tuple(map(int, _PERIOD.fullmatch(_compact(w.text)).groups())) for w in header]
                if periods != [expected, (expected[0] - 1, expected[1])]:
                    raise ValueError("非息两列不是本次报告期与去年同长度累计期间")
                if any(abs(w.bbox[2] - h.bbox[2]) > 4 for w, h in zip(numbers[:2], header, strict=True)):
                    raise ValueError("非息金额未落在各期间列唯一右沿")
                unit_words = [w for line in lines[max(0, header_index - 1):header_index + 2]
                              for w in line if _UNIT.fullmatch(_compact(w.text))]
                if len(unit_words) != 1:
                    raise ValueError("非息表格缺少唯一人民币计量单位")
                unit = unit_words[0]
                scale = _UNIT.fullmatch(_compact(unit.text))[1]
                scoped = _scope_words(pages, page, min(w.bbox[1] for w in header))
                region_text = _compact("".join(w.text for line in lines[header_index:line_index + 1] for w in line))
                if re.search(r"预测|预计|模拟|假设|备考|母公司|本行口径|调整后|调整前|重述", region_text):
                    raise ValueError("非息原格含预测、母公司或尚未适配的调整列")
                if len(numbers) == 3:
                    change_header = [w for line in lines[max(0, header_index - 1):header_index + 1]
                        for w in line if re.search(r"同期增减[（(]%[）)]", _compact(w.text))]
                    if len(change_header) != 1 or abs(numbers[2].bbox[2] - change_header[0].bbox[2]) > 4:
                        raise ValueError("第三数字未绑定唯一同比列，不能当作变化率")
                row_key = "row-" + _digest([w.id for w in row])
                scope_key = "scope-" + _digest([w.id for w in scoped])
                witnesses[row_key] = _compact("".join(w.text for w in row))
                witnesses[scope_key] = _compact("".join(w.text for w in scoped))
                pair = []
                for slot, word in enumerate(numbers[:2]):
                    year, month = periods[slot]
                    raw = _compact(word.text)
                    amount = Decimal(raw.replace(",", ""))
                    piece = _piece((word,), "value")
                    label_piece = _piece(label, "label")
                    period_piece = _piece((header[slot],), "period")
                    row_locator = {"kind": "word_witness", "table_id": "income-table-" + _digest([w.id for w in header]),
                        "row_id": row_key, "slot": slot, "value_id": piece["id"], "label_ids": [label_piece["id"]]}
                    item = {"filing_id": filing_id, "observation_id": "income-value-" + _digest([row_key, slot]),
                        "pdf_sha256": capture.pdf_sha256, "metric": METRIC, "raw_value": raw,
                        "original_decimal": str(amount), "amount_cny": str(amount * _SCALES[scale]),
                        "scale": scale, "currency": "CNY", "scope": "consolidated", "adjustment": "not_stated",
                        "interval": {"start": date(year, 1, 1).isoformat(),
                            "end": date(year, month, calendar.monthrange(year, month)[1]).isoformat()},
                        "row": row_locator, "evidence": [piece, label_piece, period_piece,
                            _piece((header[slot],), "header"), _piece((unit,), "unit"), _piece(scoped, "scope")],
                        "rounding_step_cny": str(Decimal(1).scaleb(amount.as_tuple().exponent) * _SCALES[scale]),
                        "row_quote_key": row_key, "scope_quote_key": scope_key}
                    pair.append(item)
                current, prior = (Decimal(item["original_decimal"]) for item in pair)
                comparison = {"metric": METRIC, "observation_ids": [item["observation_id"] for item in pair],
                    "physical_page": number, "source_reported_growth": numbers[2].text if len(numbers) == 3 else None,
                    "row_quote_key": row_key}
                if prior > 0:
                    with localcontext() as context:
                        context.prec = 50
                        growth = (current - prior) / prior * 100
                    comparison["computed_growth_percent"] = str(growth)
                values.extend(pair)
                comparisons.append(comparison)
            except (ValueError, ArithmeticError) as error:
                refusals.append({"physical_page": number, "row_label": _compact("".join(w.text for w in label)),
                                 "reason": str(error)})
    return values, comparisons, refusals, witnesses


def _bound_quote(document, number, compact):
    page = next(p for p in document.pages if p.number == number)
    positions = [i for i, char in enumerate(page.text) if not char.isspace()]
    text = "".join(page.text[i] for i in positions)
    starts = [match.start() for match in re.finditer(re.escape(compact), text)]
    if len(starts) != 1:
        raise ValueError("非息原词与不可变全文未唯一对应")
    left, right = positions[starts[0]], positions[starts[0] + len(compact) - 1] + 1
    return verify_quote(Quote(document_id=document.id, page=number, text=page.text[left:right]),
                        {document.id: document}).model_dump(mode="json")


def prepare_income_components(pdf_path, document, filing_id, expected_sha256):
    from .financial_applicability import build_financial_profile, is_bank_profile

    if document.sha256 != expected_sha256:
        raise ValueError("非息原格与全文原件指纹不一致")
    candidates = tuple(page.number for page in document.pages if getattr(page, "status", "text") == "text" and
        re.search(r"非利息净收入(?:总额)?\s+[-+]?\d[\d,.]*\s+[-+]?\d", page.text))
    if not candidates:
        return None
    profile = build_financial_profile(document)
    if not is_bank_profile(profile) or not any(row.get("role") == "bank_issuer"
        and row.get("physical_page", 9999) <= 4 for row in profile.get("evidence", [])):
        return None
    selected = sorted({number for candidate in candidates for number in (candidate - 1, candidate) if number >= 1})
    pages, recipe = [], None
    for offset in range(0, len(selected), 16):
        capture = capture_words(Path(pdf_path), expected_sha256=expected_sha256, pages=tuple(selected[offset:offset + 16]))
        if recipe is not None and recipe != capture.recipe:
            raise ValueError("非息分批原词配方不一致")
        recipe = capture.recipe
        pages.extend(capture.pages)
    capture = WordCapture(pdf_sha256=expected_sha256, recipe=recipe, pages=tuple(pages))
    values, comparisons, refusals, witnesses = _derive(capture, filing_id, candidates)
    quotes = {}
    for value in values:
        for key, role in ((value["row_quote_key"], "value"), (value["scope_quote_key"], "scope")):
            number = next(piece["physical_page"] for piece in value["evidence"] if piece["role"] == role)
            quotes[key] = _bound_quote(document, number, witnesses[key])
    payload = {"schema_version": VERSION, "filing_id": filing_id, "pdf_sha256": expected_sha256,
        "document_id": document.id, "metadata": document.meta.model_dump(mode="json"), "analysis_profile": profile,
        "capture": capture.model_dump(mode="json"), "attempted_pages": list(candidates), "values": values,
        "comparisons": comparisons, "refusals": refusals, "source_quotes": quotes}
    validate_income_components(payload, document)
    return payload


def validate_income_components(payload, document=None):
    from .financial_applicability import build_financial_profile, is_bank_profile, resolve_financial_profile

    if payload.get("schema_version") != VERSION:
        raise ValueError("非息原格证明版本无法回放")
    metadata = DocumentMeta.model_validate(payload["metadata"])
    if document is not None and metadata != document.meta:
        raise ValueError("非息原格与冻结原件元数据不一致")
    capture = WordCapture.model_validate(payload["capture"])
    if capture.pdf_sha256 != payload["pdf_sha256"] or capture.recipe != _recipe():
        raise ValueError("非息原格配方或原件指纹不符")
    profile = resolve_financial_profile({**payload, "source_sha256": payload["pdf_sha256"]})
    if (not is_bank_profile(profile) or not any(row.get("role") == "bank_issuer"
            and row.get("physical_page", 9999) <= 4 for row in profile.get("evidence", []))
            or document is not None and profile != build_financial_profile(document)):
        raise ValueError("非息原格缺少本份发行人原文的银行业务证明")
    seen, numbers = set(), set()
    for page in capture.pages:
        if page.physical_page in numbers or len(page.words) > 20000:
            raise ValueError("非息原词页重复")
        numbers.add(page.physical_page)
        for word in page.words:
            if (word.id in seen or word.page != page.physical_page or
                word.id != _word_id(capture.pdf_sha256, capture.recipe, word.model_dump(exclude={"id"})) or
                not all(math.isfinite(n) for n in word.bbox) or
                not 0 <= word.bbox[0] < word.bbox[2] <= page.width or
                not 0 <= word.bbox[1] < word.bbox[3] <= page.height):
                raise ValueError("非息原词身份或坐标不一致")
            seen.add(word.id)
    attempted = payload["attempted_pages"]
    if len(set(attempted)) != len(attempted) or any(number not in numbers for number in attempted):
        raise ValueError("非息候选页缺失或重复")
    values, comparisons, refusals, witnesses = _derive(capture, payload["filing_id"], attempted)
    if (values, comparisons, refusals) != (payload["values"], payload["comparisons"], payload["refusals"]):
        raise ValueError("非息金额或同比与原格回放不一致")
    if set(witnesses) != set(payload["source_quotes"]):
        raise ValueError("非息原格缺少原文引文")
    for key, quote in payload["source_quotes"].items():
        if _compact(quote.get("text", "")) != witnesses[key] or quote.get("source_sha256") != capture.pdf_sha256:
            raise ValueError("非息引文不是同原件的原格与范围文字")
        if document is not None:
            if document.sha256 != capture.pdf_sha256 or verify_quote(VerifiedQuote.model_validate(quote),
                {document.id: document}).model_dump(mode="json") != quote:
                raise ValueError("非息原格引文与冻结全文不一致")
    return values


def rebind_income_components(payload, document):
    """Project a verified reading-document identity onto its archive original.

    The frozen PDF reader uses the byte SHA prefix; the archive additionally
    incorporates metadata into its identity. No arbitrary document identifier
    or company-name substring is accepted as an alias of either original.
    The caller must first match the exact fixed preparation containing payload.
    """
    old_id = payload.get("document_id")
    if (old_id != payload.get("pdf_sha256", "")[:24] or document.sha256 != payload.get("pdf_sha256")
            or text_digest(document.pages) != document.text_sha256
            or any(quote.get("text_sha256") != document.text_sha256
                   for quote in payload.get("source_quotes", {}).values())):
        raise ValueError("非息准备文档与本次原件的全文或读包身份不一致")
    metadata = DocumentMeta.model_validate(payload["metadata"])
    if metadata.model_dump(exclude={"company"}) != document.meta.model_dump(exclude={"company"}):
        raise ValueError("非息准备与本次原件的非公司别名元数据不同")
    issuer = next((row.get("exact_text") for row in payload.get("analysis_profile", {}).get("evidence", [])
                   if row.get("role") == "bank_issuer"), None)
    if not issuer:
        raise ValueError("非息准备缺少固定发行人名称")
    issuer = _compact(issuer)
    alias_quote = None
    if issuer != _compact(document.meta.company):
        legal = r"(?:法定中文名称|公司中文名称|中文全称)[：:]?([^（(]{2,60})[（(](?:简称|中文简称)[：:]?([^）)]{2,30})[）)]"
        for page in document.pages[:5]:
            compact = _compact(page.text)
            for match in re.finditer(legal, compact):
                if {match[1], match[2]} == {issuer, _compact(document.meta.company)}:
                    alias_quote = _bound_quote(document, page.number, match[0])
        if alias_quote is None:
            raise ValueError("非息准备与任务发行人名称不同，且原件没有同一法定名称和简称定义")
    prepared_view = document.model_copy(update={"id": old_id, "meta": metadata})
    validate_income_components(payload, prepared_view)
    from .financial_applicability import build_financial_profile

    rebound = copy.deepcopy(payload)
    rebound["document_id"] = document.id
    rebound["metadata"] = document.meta.model_dump(mode="json")
    rebound["analysis_profile"] = build_financial_profile(document)
    for key, quote in rebound["source_quotes"].items():
        quote["document_id"] = document.id
        rebound["source_quotes"][key] = verify_quote(VerifiedQuote.model_validate(quote),
            {document.id: document}).model_dump(mode="json")
    rebound["source_identity_rebinding"] = {"from_document_id": old_id, "to_document_id": document.id,
        "source_sha256": document.sha256, "text_sha256": document.text_sha256,
        "original_proof_sha256": _digest(payload), "legal_alias_quote": alias_quote,
        "scope": "固定准备读包与本次原件全文及原字位置相同，仅作内存身份投影；未改写原准备文件。"}
    validate_income_components(rebound, document)
    return rebound
