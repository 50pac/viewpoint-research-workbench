"""Versioned financial table meanings, independent of the frozen v1 rules."""

from __future__ import annotations

import calendar
import hashlib
import json
import re
from datetime import date
from decimal import Decimal
from typing import Literal

from pydantic import model_validator

from viewpoint_archive._financial_pdf import CapturedPage, PdfEvidence, Region, Table
from viewpoint_archive.domain import Document, Record
from viewpoint_archive.financial_facts import Source

ContextMetric = Literal["revenue", "total_revenue", "parent_profit",
                        "parent_profit_ex_nonrecurring", "operating_cash_flow"]
ContextScale = Literal["元", "千元", "万元", "百万元", "亿元"]


class UnitProof(Record):
    currency: Literal["CNY"]
    scale: ContextScale
    rule: Literal["local_presentation_v2", "explicit_row_exception_v2", "open_summary_to_first_table_v2"]
    declaration_regions: tuple[str, ...]
    section_regions: tuple[str, ...]
    structure_regions: tuple[str, ...]
    target_table_id: str
    physical_pages: tuple[int, ...]
    declaring_page_suffix: tuple[str, ...] = ()
    target_page_prefix: tuple[str, ...] = ()


class PeriodMeaning(Record):
    start: date
    end: date
    rule: Literal["explicit-month-range-v2"]
    source_regions: tuple[str, ...]
    duration_qualifier: Literal["single_quarter", "year_to_date", "explicit_month_interval"]
    qualifier_regions: tuple[str, ...]

    @model_validator(mode="after")
    def _check_interval(self) -> PeriodMeaning:
        if self.start > self.end or not self.source_regions:
            raise ValueError("期间必须有原文依据和有序起止日")
        return self


class ScopeMeaning(Record):
    value: Literal["consolidated", "company"]
    rule: Literal["single_scope_title_v2", "explicit_column_scope_v2"]
    source_regions: tuple[str, ...]


class PresentationMeaning(Record):
    adjustment: Literal["adjusted", "unadjusted", "restated", "not_stated"]
    marker_regions: tuple[str, ...]
    inspected_header_regions: tuple[str, ...]
    table_id: str
    value_region: str


class MechanicallyBound(Record):
    state: Literal["mechanically_bound"]
    table_role: Literal["income_statement", "cash_flow_statement"]
    title_regions: tuple[str, ...]
    period: PeriodMeaning
    scope: ScopeMeaning
    presentation: PresentationMeaning
    unit: UnitProof


class UnresolvedMeaning(Record):
    state: Literal["unresolved"]
    table_role: Literal["summary", "income_statement", "cash_flow_statement", "unresolved"]
    title_regions: tuple[str, ...]
    period: PeriodMeaning | None
    scope: ScopeMeaning | None
    presentation: PresentationMeaning
    unit: UnitProof | None
    reasons: tuple[str, ...]
    unapplied_evidence: tuple[str, ...]


class ContextObservation(Record):
    id: str
    metric_candidate: ContextMetric
    value_evidence: str
    row_label_evidence: tuple[str, ...]
    header_path: tuple[str, ...]
    value_state: Literal["numeric", "blank", "dash", "not_applicable", "invalid"]
    original_decimal: Decimal | None
    amount_cny: Decimal | None
    meaning: MechanicallyBound | UnresolvedMeaning
    human_confirmation: Literal["pending"] = "pending"

    @model_validator(mode="after")
    def _check_numeric_binding(self) -> ContextObservation:
        if (self.value_state == "numeric") != (self.original_decimal is not None):
            raise ValueError("数值状态与原值不一致")
        for number in (self.original_decimal, self.amount_cny):
            if number is not None and not number.is_finite():
                raise ValueError("金额必须为有限 Decimal")
        unit = self.meaning.unit
        if self.amount_cny is not None:
            if self.original_decimal is None or unit is None or not unit.declaration_regions:
                raise ValueError("人民币金额必须有原始数值和单位依据")
            if self.amount_cny != _scale(self.original_decimal, unit.scale):
                raise ValueError("人民币金额与原始数值尺度不一致")
        if isinstance(self.meaning, MechanicallyBound):
            if (self.original_decimal is None or self.amount_cny is None or not self.header_path
                    or not self.meaning.title_regions or not self.meaning.scope.source_regions
                    or not unit.declaration_regions or not unit.physical_pages):
                raise ValueError("机械绑定必须有数值、人民币金额及完整口径证据")
        elif not self.meaning.reasons:
            raise ValueError("未决含义必须保留原因")
        return self


class ContextCoverage(Record):
    attempted_pages: tuple[int, ...]
    discovered_candidate_pages: tuple[int, ...]
    omitted_candidate_pages: tuple[int, ...]
    detected_tables: int
    needs_ocr_pages: tuple[int, ...]
    search_scope: Literal["financial-sections-v2"] = "financial-sections-v2"


class ContextFiling(Record):
    filing_id: str
    source: Source | None
    evidence: PdfEvidence | None
    observations: tuple[ContextObservation, ...]
    coverage: ContextCoverage | None
    failure: str | None


class ContextBatch(Record):
    schema_version: Literal["financial-facts-v2"] = "financial-facts-v2"
    binding_version: Literal["source-context-v2"] = "source-context-v2"
    filings: tuple[ContextFiling, ...]
    project_model_calls: Literal[0] = 0


class PagePlan(Record):
    attempted: tuple[int, ...]
    discovered: tuple[int, ...]
    omitted: tuple[int, ...]


_LABELS: dict[str, ContextMetric] = {
    "营业收入": "revenue", "营业总收入": "total_revenue",
    "归属于上市公司股东的净利润": "parent_profit",
    "归属于母公司所有者的净利润": "parent_profit",
    "归属于母公司股东的净利润": "parent_profit",
    "归属于上市公司股东的扣除非经常性损益的净利润": "parent_profit_ex_nonrecurring",
    "归属于上市公司股东的扣除非经常性损益后的净利润": "parent_profit_ex_nonrecurring",
    "归属于母公司所有者的扣除非经常性损益的净利润": "parent_profit_ex_nonrecurring",
    "经营活动产生的现金流量净额": "operating_cash_flow",
}
_SUMMARY = re.compile(r"主要会计数据|主要财务指标|主要财务数据")
_PERIOD = re.compile(r"20\d{2}年|本报告期|年初至|上年同期|本期|上期")
_MONTHS = re.compile(r"(20\d{2})年(?:前[一二三四]季度|第[一二三四]季度)?[（(]?(\d{1,2})[-—–－至~](\d{1,2})月[）)]?")
_UNSIGNED = r"(?:\d+|\d{1,3}(?:,\d{3})+)(?:\.\d+)?"
_NUMBER = re.compile(rf"(?:-?{_UNSIGNED}|\({_UNSIGNED}\)|（{_UNSIGNED}）)\Z", re.ASCII)
_UNIT = re.compile(r"(?:单位[：:]|金额单位为)(?:人民币)?(亿元|万元|千元|元)(?![/／每])")
_ROW_UNIT = re.compile(r"[（(](?:人民币)?(亿元|万元|千元|元)[）)]$")
_CNY = re.compile(r"币种[：:]人民币|(?:单位[：:]|金额单位为)人民币(?:亿元|万元|千元|元)|[（(]人民币(?:亿元|万元|千元|元)[）)]")
_FOREIGN = re.compile(r"美元|港元|欧元|USD|HKD|EUR")
_MEASURE = re.compile(r"[%％]|增减|增长|变动|每股")
_SCOPE = {"合并": "consolidated", "公司": "company", "母公司": "company"}
_TITLE = re.compile(r"^(?:[一二三四五六七八九十\d]+[、.．])?(?:20\d{2}年?(?:年度|半年度)?)?"
                    r"(?:合并及公司|合并和公司|合并|母公司|公司)?(?:利润表|现金流量表)(?:[（(]续[）)])?$")
_STATEMENT_LOCATOR = re.compile(
    r"(?:合并(?:及公司|和公司)?|母公司|公司)(利润表|现金流量表)(?:[（(]续[）)])?"
    r"(?:20\d{2}|编制单位|单位|[（(]除特别)")
_ADJUSTMENTS = {"调整前": "unadjusted", "调整后": "adjusted", "未重列": "unadjusted",
                "未重述": "unadjusted", "重列前": "unadjusted", "重述前": "unadjusted",
                "经重列": "restated", "经重述": "restated", "重列后": "restated",
                "重述后": "restated", "重列": "restated", "重述": "restated"}
_ADJUSTMENT = re.compile("|".join(_ADJUSTMENTS))
_TOL = 1.0


def _compact(text: str) -> str:
    return re.sub(r"\s+", "", text)


def _scale(number: Decimal, scale: ContextScale) -> Decimal:
    sign, digits, exponent = number.as_tuple()
    return Decimal((sign, digits, exponent + {"元": 0, "千元": 3, "万元": 4, "百万元": 6, "亿元": 8}[scale]))


def _numeric(raw: str) -> tuple[str, Decimal | None]:
    text = raw.strip()
    if not text:
        return "blank", None
    if text in {"-", "--", "—", "－", "–"}:
        return "dash", None
    if _compact(text) == "不适用":
        return "not_applicable", None
    if len(text) > 64 or not _NUMBER.fullmatch(text):
        return "invalid", None
    if text[0] in "(（":
        text = "-" + text[1:-1]
    return "numeric", Decimal(text.replace(",", ""))


def select_context_pages(document: Document) -> PagePlan:
    """Budget complete first contexts before later candidate matches and definitions."""
    texts = {p.number: _compact(p.text) for p in document.pages}
    groups: list[list[int]] = [[], [], [], []]
    for number, text in texts.items():
        for match in _STATEMENT_LOCATOR.finditer(text):
            group = groups[0 if match.group(1) == "利润表" else 1]
            if number not in group:
                group.append(number)
        if (_SUMMARY.search(text) or "营业收入" in text and "扣除非经常性损益" in text
                and "现金流量净额" in text and "本报告期" in text):
            groups[2].append(number)
        if ("报告期" in text and re.search(r"20\d{2}年1月1日[至到]", text)
                or "会计年度自公历" in text):
            groups[3].append(number)
    groups[2].sort(key=lambda n: ("目录" in texts[n],
                                 -sum(term in texts[n] for term in ("营业收入", "归属于", "现金流", "单位")), n))
    blocks: list[tuple[int, ...]] = []
    for index, group in enumerate(groups):
        for number in group:
            offsets = (-1, 0, 1, 2) if index == 2 else (0, 1) if index < 2 else (0,)
            blocks.append(tuple(n for offset in offsets if (n := number + offset) in texts))
    first_blocks = []
    for index, group in enumerate(groups[:3]):
        if group:
            number = group[0]
            offsets = (-1, 0, 1, 2) if index == 2 else (0, 1)
            first_blocks.append(tuple(n for offset in offsets if (n := number + offset) in texts))
    selected = list(dict.fromkeys(n for block in (*first_blocks, *blocks) for n in block))[:16]
    discovered = sorted({n for block in blocks for n in block})
    return PagePlan(attempted=tuple(sorted(selected)), discovered=tuple(discovered),
                    omitted=tuple(n for n in discovered if n not in selected))


def _contains_x(a: Region, b: Region) -> bool:
    return (a.bbox[0] <= b.bbox[0] + _TOL and a.bbox[2] >= b.bbox[2] - _TOL
            or b.bbox[0] <= a.bbox[0] + _TOL and b.bbox[2] >= a.bbox[2] - _TOL)


def _label_text(text: str) -> str:
    label = _ROW_UNIT.sub("", _compact(text))
    label = re.sub(r"^(?:[一二三四五六七八九十\d]+[、.．]|其中[：:])", "", label)
    return re.sub(r"[（(]净亏损以[“\"‘']?[-－—][”\"’']?号填列[）)]$", "", label)


def _labels(value: Region, cells: list[Region]) -> list[tuple[ContextMetric, tuple[Region, ...]]]:
    bands: dict[tuple[float, float], list[Region]] = {}
    for cell in cells:
        if (cell.bbox[2] <= value.bbox[0] + _TOL and cell.exact_text.strip()
                and cell.bbox[1] >= value.bbox[1] - _TOL and cell.bbox[3] <= value.bbox[3] + _TOL):
            bands.setdefault((round(cell.bbox[0], 2), round(cell.bbox[2], 2)), []).append(cell)
    output = []
    for fragments in bands.values():
        fragments.sort(key=lambda r: (r.bbox[1], r.id))
        label = _label_text("".join(r.exact_text for r in fragments))
        if label in _LABELS:
            output.append((_LABELS[label], tuple(fragments)))
    return output


def _headers(value: Region, labels: tuple[Region, ...], cells: list[Region]) -> tuple[tuple[Region, ...], list[str]]:
    left = max(r.bbox[2] for r in labels)
    first_metric = min((r.bbox[1] for r in cells if _label_text(r.exact_text) in _LABELS),
                       default=min(r.bbox[1] for r in labels))
    available = [r for r in cells if r.bbox[0] >= left - _TOL
                 and r.bbox[3] <= min(value.bbox[1], first_metric) + _TOL and r.exact_text.strip()]
    periods = [r for r in available if _PERIOD.search(_compact(r.exact_text))]
    if not periods:
        return (), ["header_unresolved"]
    anchor = max(r.bbox[1] for r in periods)
    roots = [r for r in periods if abs(r.bbox[1] - anchor) <= _TOL and _contains_x(r, value)]
    path = [r for r in available if r.bbox[1] >= anchor - _TOL and _contains_x(r, value)
            and (_PERIOD.search(_compact(r.exact_text)) or _compact(r.exact_text) in _SCOPE
                 or re.search(r"调整前|调整后|重列|重述|[%％]|增减|增长", r.exact_text))]
    ancestors = [r for r in available if r.bbox[1] < anchor and r.bbox[3] <= first_metric + _TOL
                 and _MEASURE.search(_compact(r.exact_text))
                 and _contains_x(r, value)]
    path = sorted({r.id: r for r in (*ancestors, *path)}.values(), key=lambda r: (r.bbox[1], r.bbox[0], r.id))
    reasons = []
    if len(roots) != 1:
        reasons.append("ambiguous_header")
    if any(r.bbox[1] < anchor and _MEASURE.search(_compact(r.exact_text)) and not _contains_x(r, value)
           and min(r.bbox[2], value.bbox[2]) - max(r.bbox[0], value.bbox[0]) > _TOL for r in available):
        reasons.append("ambiguous_header")
    relevant = [r for r in available if abs(r.bbox[1] - anchor) <= _TOL]
    if any(not _contains_x(r, value)
           and min(r.bbox[2], value.bbox[2]) - max(r.bbox[0], value.bbox[0]) > _TOL for r in relevant):
        reasons.append("ambiguous_header")
    if any(abs(a.bbox[1] - b.bbox[1]) <= _TOL for i, a in enumerate(path) for b in path[i + 1:]):
        reasons.append("ambiguous_header")
    return tuple(path), sorted(set(reasons))


def _local_lines(page: CapturedPage, table: Table) -> tuple[Region, ...]:
    lower = max((t.bbox[3] for t in page.tables if t.bbox[3] <= table.bbox[1] and t.id != table.id), default=0)
    return tuple(r for r in page.regions if r.kind == "line" and r.bbox[1] >= lower
                 and r.bbox[3] <= table.bbox[1] + _TOL)


def _role(local: tuple[Region, ...], metrics: set[str]) -> tuple[str, tuple[Region, ...]]:
    titles = [r for r in local if _TITLE.fullmatch(_compact(r.exact_text))]
    if titles:
        title = max(titles, key=lambda r: r.bbox[1])
        return ("cash_flow_statement" if "现金流量表" in title.exact_text else "income_statement"), (title,)
    summaries = [r for r in local if _SUMMARY.search(_compact(r.exact_text))]
    if summaries or {"revenue", "parent_profit", "parent_profit_ex_nonrecurring", "operating_cash_flow"} <= metrics:
        return "summary", tuple(summaries[-1:])
    return "unresolved", ()


def _period(headers: tuple[Region, ...]) -> PeriodMeaning | None:
    matches = [(r, m) for r in headers for m in _MONTHS.finditer(_compact(r.exact_text))]
    if len(matches) != 1:
        return None
    region, match = matches[0]
    year, first, last = map(int, match.groups())
    if not 1 <= first <= last <= 12:
        return None
    wording = _compact(region.exact_text)
    qualifier = "year_to_date" if re.search(r"年初至|前[一二三四]季度", wording) else "explicit_month_interval"
    if "本季度" in wording:
        qualifier = "single_quarter"
    return PeriodMeaning(start=date(year, first, 1), end=date(year, last, calendar.monthrange(year, last)[1]),
                         rule="explicit-month-range-v2", source_regions=(region.id,),
                         duration_qualifier=qualifier, qualifier_regions=(region.id,))


def _scope(headers: tuple[Region, ...], titles: tuple[Region, ...]) -> ScopeMeaning | None:
    scopes = [(r, _SCOPE[_compact(r.exact_text)]) for r in headers if _compact(r.exact_text) in _SCOPE]
    if len(scopes) == 1:
        region, value = scopes[0]
        if len(titles) == 1:
            text = _compact(titles[0].exact_text)
            if (("合并利润表" in text or "合并现金流量表" in text) and value != "consolidated"
                    or ("母公司利润表" in text or "母公司现金流量表" in text) and value != "company"):
                return None
        return ScopeMeaning(value=value, rule="explicit_column_scope_v2", source_regions=(region.id,))
    if scopes or len(titles) != 1:
        return None
    text = _compact(titles[0].exact_text)
    if "合并及公司" in text or "合并和公司" in text:
        return None
    if "合并利润表" in text or "合并现金流量表" in text:
        return ScopeMeaning(value="consolidated", rule="single_scope_title_v2", source_regions=(titles[0].id,))
    if "母公司利润表" in text or "母公司现金流量表" in text:
        return ScopeMeaning(value="company", rule="single_scope_title_v2", source_regions=(titles[0].id,))
    return None


def _presentation(value: Region, table: Table, headers: tuple[Region, ...]) -> tuple[PresentationMeaning, list[str]]:
    markers = [(r, _ADJUSTMENTS[m.group()]) for r in headers
               for m in _ADJUSTMENT.finditer(_compact(r.exact_text))]
    states = {state for _, state in markers}
    return PresentationMeaning(adjustment=next(iter(states)) if len(states) == 1 else "not_stated",
                               marker_regions=tuple(dict.fromkeys(r.id for r, _ in markers)),
                               inspected_header_regions=tuple(r.id for r in headers), table_id=table.id,
                               value_region=value.id), ["adjustment_conflict"] if len(states) > 1 else []


def _unit(local: tuple[Region, ...], labels: tuple[Region, ...], table: Table) -> tuple[UnitProof | None, list[str]]:
    nearby = tuple(r for r in local if r.bbox[1] >= table.bbox[1] - 140)
    declarations = [(m.group(1), r) for r in nearby for m in _UNIT.finditer(_compact(r.exact_text))]
    row_match = _ROW_UNIT.search(_compact("".join(r.exact_text for r in labels)))
    row_scale = row_match.group(1) if row_match else None
    scales = {s for s, _ in declarations}
    if len(scales) > 1:
        return None, ["unit_conflict"]
    exception = row_scale is not None and any("除特别注明外" in _compact(r.exact_text) for _, r in declarations)
    if row_scale and not exception:
        scales.add(row_scale)
    if exception:
        scales = {row_scale}
    refs = tuple(dict.fromkeys((*[r.id for _, r in declarations], *[r.id for r in labels if row_match])))
    currencies = [r for r in (*labels, *nearby) if _CNY.search(_compact(r.exact_text))]
    foreign = [r for r in (*labels, *nearby) if _FOREIGN.search(r.exact_text)]
    reasons = []
    if len(scales) != 1:
        reasons.append("unit_conflict" if scales else "unit_missing")
    if foreign:
        reasons.append("unit_currency_conflict")
    elif not currencies:
        reasons.append("unit_currency_unresolved")
    if reasons:
        return None, reasons
    refs = tuple(dict.fromkeys((*refs, *(r.id for r in currencies))))
    return UnitProof(currency="CNY", scale=next(iter(scales)),
                     rule="explicit_row_exception_v2" if exception else "local_presentation_v2",
                     declaration_regions=refs, section_regions=(), structure_regions=(),
                     target_table_id=table.id, physical_pages=(table.physical_page,)), []


def _page_furniture(region: Region, page: CapturedPage, other: CapturedPage) -> bool:
    text = _compact(region.exact_text)
    if region.bbox[1] >= page.height * 0.90 and re.fullmatch(r"\d+(?:/\d+)?", text):
        return True
    return (region.bbox[3] <= 70 and "报告" in text
            and any(r.kind == "line" and r.bbox[3] <= 70 and _compact(r.exact_text) == text
                    for r in other.regions))


def _summary_unit_bridge(
    evidence: PdfEvidence, page: CapturedPage, table: Table,
    associations: list[tuple[Region, list]], cells: list[Region],
) -> UnitProof | None:
    previous = next((p for p in evidence.pages if p.physical_page == page.physical_page - 1), None)
    if previous is None or not page.tables or page.tables[0].id != table.id:
        return None
    lines = [r for r in previous.regions if r.kind == "line"]
    headings = [r for r in lines if _SUMMARY.search(_compact(r.exact_text))]
    if not headings:
        return None
    heading = max(headings, key=lambda r: r.bbox[1])
    section = [r for r in lines if r.bbox[1] >= heading.bbox[3]]
    declarations = [r for r in section if _UNIT.search(_compact(r.exact_text))]
    if len(declarations) != 1 or any(t.bbox[3] > heading.bbox[1] for t in previous.tables):
        return None
    declaration = declarations[0]
    if any(not _page_furniture(r, previous, page) for r in section if r.id != declaration.id):
        return None
    suffix = tuple(r for r in lines if r.bbox[1] >= declaration.bbox[3])
    prefix = tuple(r for r in page.regions if r.kind == "line" and r.bbox[3] <= table.bbox[1] + _TOL)
    if any(not _page_furniture(r, page, previous) for r in prefix):
        return None
    metrics = {metric for _, matches in associations for metric, _ in matches}
    if not {"revenue", "parent_profit", "parent_profit_ex_nonrecurring", "operating_cash_flow"} <= metrics:
        return None
    structure = []
    for value, matches in associations:
        for _, labels in matches:
            headers, reasons = _headers(value, labels, cells)
            if not value.exact_text.strip() and not headers:
                continue
            if reasons or not headers:
                return None
            structure.extend((*labels, *headers))
    wording = "".join(_compact(r.exact_text) for r in structure)
    if "上年同期" not in wording or not ("本报告期" in wording or "年初至" in wording):
        return None
    scopes = list(_UNIT.finditer(_compact(declaration.exact_text)))
    if len(scopes) != 1 or not _CNY.search(_compact(declaration.exact_text)) or _FOREIGN.search(declaration.exact_text):
        return None
    return UnitProof(currency="CNY", scale=scopes[0].group(1), rule="open_summary_to_first_table_v2",
                     declaration_regions=(declaration.id,), section_regions=(heading.id,),
                     structure_regions=tuple(dict.fromkeys(r.id for r in structure)), target_table_id=table.id,
                     physical_pages=(previous.physical_page, page.physical_page),
                     declaring_page_suffix=tuple(r.id for r in suffix),
                     target_page_prefix=tuple(r.id for r in prefix))


def derive_context(evidence: PdfEvidence) -> tuple[ContextObservation, ...]:
    """Interpret only captured source regions, preserving partial meaning and refusals."""
    output = []
    for page in evidence.pages:
        for table in page.tables:
            cells = [r for r in page.regions if r.kind == "cell" and r.table_id == table.id]
            associations = [(value, _labels(value, cells)) for value in cells]
            metrics = {metric for _, matches in associations for metric, _ in matches}
            if not metrics:
                continue
            local = _local_lines(page, table)
            role, titles = _role(local, metrics)
            bridge = _summary_unit_bridge(evidence, page, table, associations, cells) if role == "summary" else None
            for value, matches in associations:
                for metric, labels in matches:
                    headers, reasons = _headers(value, labels, cells)
                    if not value.exact_text.strip() and not headers:
                        continue
                    if len(matches) != 1:
                        reasons.append("ambiguous_row")
                    state, number = _numeric(value.exact_text)
                    measure_bad = bool(_MEASURE.search(_compact("".join(r.exact_text for r in headers)))
                                       or re.search(r"[%％]", value.exact_text))
                    if measure_bad:
                        reasons.append("unsupported_measure")
                    unit, unit_reasons = _unit(local, labels, table)
                    if unit is None and bridge is not None and not any("conflict" in r for r in unit_reasons):
                        row_scale = _ROW_UNIT.search(_compact("".join(r.exact_text for r in labels)))
                        if row_scale is None or row_scale.group(1) == bridge.scale:
                            unit, unit_reasons = bridge, []
                        else:
                            unit_reasons = ["unit_conflict"]
                    reasons.extend(unit_reasons)
                    period = _period(headers) if role in {"income_statement", "cash_flow_statement"} else None
                    scope = _scope(headers, titles) if role in {"income_statement", "cash_flow_statement"} else None
                    presentation, adjustment_reasons = _presentation(value, table, headers)
                    reasons.extend(adjustment_reasons)
                    amount = _scale(number, unit.scale) if number is not None and unit is not None and not reasons else None
                    if state != "numeric":
                        reasons.append("invalid_numeric" if state == "invalid" else "value_not_numeric")
                    if period is None:
                        reasons.append("period_endpoints_unresolved")
                    if scope is None:
                        reasons.append("scope_unresolved")
                    if role == "unresolved":
                        reasons.append("table_role_unresolved")
                    leads = tuple(r.id for p in evidence.pages if p.physical_page == page.physical_page - 1
                                  for r in p.regions if r.kind == "line" and _UNIT.search(_compact(r.exact_text)))
                    if role == "summary" and unit is None and leads:
                        reasons.append("cross_page_unit_unproven")
                    common = dict(table_role=role, title_regions=tuple(r.id for r in titles), period=period,
                                  scope=scope, presentation=presentation, unit=unit)
                    meaning = (UnresolvedMeaning(state="unresolved", **common,
                                                 reasons=tuple(sorted(set(reasons))), unapplied_evidence=leads)
                               if reasons else MechanicallyBound(state="mechanically_bound", **common))
                    fields = dict(metric_candidate=metric, value_evidence=value.id,
                                  row_label_evidence=tuple(r.id for r in labels), header_path=tuple(r.id for r in headers),
                                  value_state=state, original_decimal=number, amount_cny=amount, meaning=meaning)
                    provisional = ContextObservation(id="pending", **fields)
                    identity = {"version": "source-context-v2", **provisional.model_dump(mode="json", exclude={"id"})}
                    identifier = hashlib.sha256(json.dumps(identity, sort_keys=True, ensure_ascii=False).encode()).hexdigest()
                    output.append(provisional.model_copy(update={"id": identifier}))
    return tuple(output)


