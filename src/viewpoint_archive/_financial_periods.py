"""Source-proven periods composed with the frozen v2 financial interpreter."""

from __future__ import annotations

import calendar
import hashlib
import json
import re
from dataclasses import dataclass
from datetime import date
from typing import Literal

from pydantic import model_validator

from viewpoint_archive._financial_context import ContextObservation, derive_context
from viewpoint_archive._financial_pdf import PdfEvidence, Region
from viewpoint_archive.domain import Document, Record
from viewpoint_archive.financial_facts import Source

PeriodKind = Literal["explicit_month_interval", "annual", "half_year"]


class CalendarInterval(Record):
    start: date
    end: date
    kind: PeriodKind

    @model_validator(mode="after")
    def _ordered(self) -> CalendarInterval:
        if self.start > self.end:
            raise ValueError("期间起止顺序错误")
        return self


class ColumnMonthsProof(Record):
    rule: Literal["column-months-v3"] = "column-months-v3"
    interval: CalendarInterval
    target_table: str
    target_headers: tuple[str, ...]
    source_regions: tuple[str, ...]


class CaptionMonthsProof(Record):
    rule: Literal["same-table-caption-v3"] = "same-table-caption-v3"
    interval: CalendarInterval
    target_table: str
    target_headers: tuple[str, ...]
    title_regions: tuple[str, ...]
    caption_regions: tuple[str, ...]


class ReportTermProof(Record):
    rule: Literal["exact-year-report-term-v3"] = "exact-year-report-term-v3"
    interval: CalendarInterval
    target_table: str
    target_headers: tuple[str, ...]
    title_regions: tuple[str, ...]
    definition_row_regions: tuple[str, ...]


class AnnualCalendarProof(Record):
    rule: Literal["issuer-recurring-annual-calendar-v3"] = "issuer-recurring-annual-calendar-v3"
    interval: CalendarInterval
    target_table: str
    target_annual_headers: tuple[str, ...]
    accounting_section_regions: tuple[str, ...]
    recurring_calendar_regions: tuple[str, ...]


PeriodProof = ColumnMonthsProof | CaptionMonthsProof | ReportTermProof | AnnualCalendarProof


class PeriodInspection(Record):
    title_regions: tuple[str, ...]
    header_regions: tuple[str, ...]
    definition_regions: tuple[str, ...]
    rejected_definition_regions: tuple[str, ...]
    inspected_pages: tuple[int, ...]
    evidence_scope: Literal["captured-pages-only"] = "captured-pages-only"


class PeriodBoundMeaning(Record):
    state: Literal["mechanically_bound"] = "mechanically_bound"
    interval: CalendarInterval
    agreeing_proofs: tuple[PeriodProof, ...]
    inspection: PeriodInspection


class PeriodUnresolvedMeaning(Record):
    state: Literal["unresolved"] = "unresolved"
    interval: CalendarInterval | None
    applicable_proofs: tuple[PeriodProof, ...]
    inspection: PeriodInspection
    period_reasons: tuple[str, ...]
    retained_base_reasons: tuple[str, ...]


class PeriodObservation(Record):
    id: str
    base: ContextObservation
    meaning: PeriodBoundMeaning | PeriodUnresolvedMeaning

    @model_validator(mode="after")
    def _binding(self) -> PeriodObservation:
        base_reasons = set(getattr(self.base.meaning, "reasons", ()))
        retained = base_reasons - {"period_endpoints_unresolved"}
        if isinstance(self.meaning, PeriodBoundMeaning):
            if (retained or not self.meaning.agreeing_proofs or self.base.value_state != "numeric"
                    or self.base.amount_cny is None or self.base.meaning.scope is None
                    or self.base.meaning.unit is None or not self.base.header_path
                    or not self.base.meaning.title_regions
                    or self.base.meaning.table_role not in {"income_statement", "cash_flow_statement"}):
                raise ValueError("期间证明不能消解非期间拒绝或缺失金额口径")
            if any(p.interval != self.meaning.interval for p in self.meaning.agreeing_proofs):
                raise ValueError("期间证明必须一致")
        elif (not self.meaning.period_reasons and not self.meaning.retained_base_reasons
              or not retained <= set(self.meaning.retained_base_reasons)):
            raise ValueError("未决记录必须保留全部非期间原因")
        return self


class PeriodPagePlan(Record):
    attempted: tuple[int, ...]
    discovered: tuple[int, ...]
    omitted: tuple[int, ...]
    definition_candidates: tuple[int, ...]
    omitted_definitions: tuple[int, ...]
    rule: Literal["statement-and-period-dependencies-v3"] = "statement-and-period-dependencies-v3"
    total_page_limit: Literal[16] = 16

    @model_validator(mode="after")
    def _partition(self) -> PeriodPagePlan:
        for pages in (self.attempted, self.discovered, self.omitted,
                      self.definition_candidates, self.omitted_definitions):
            if pages != tuple(sorted(set(pages))) or any(p < 1 for p in pages):
                raise ValueError("页计划必须为有序唯一物理页")
        selected, discovered, definitions = map(set, (self.attempted, self.discovered,
                                                    self.definition_candidates))
        if (len(selected) > 16 or not selected <= discovered or not definitions <= discovered
                or set(self.omitted) != discovered - selected
                or set(self.omitted_definitions) != definitions - selected):
            raise ValueError("页计划的预算或分区错误")
        return self


class PeriodCoverage(Record):
    plan: PeriodPagePlan
    detected_tables: int
    needs_ocr_pages: tuple[int, ...]


class PeriodFiling(Record):
    filing_id: str
    source: Source | None
    evidence: PdfEvidence | None
    observations: tuple[PeriodObservation, ...]
    coverage: PeriodCoverage | None
    failure: str | None


class PeriodBatch(Record):
    schema_version: Literal["financial-facts-v3"] = "financial-facts-v3"
    binding_version: Literal["source-periods-v3"] = "source-periods-v3"
    base_interpreter: Literal["source-context-v2"] = "source-context-v2"
    filings: tuple[PeriodFiling, ...]
    project_model_calls: Literal[0] = 0


_STATEMENT = re.compile(r"(?:合并(?:及公司|和公司)?|母公司|公司)(利润表|现金流量表)"
                        r"(?:[（(]续[）)])?(?:20\d{2}|编制单位|单位|[（(]除特别)")
_SUMMARY = re.compile(r"主要会计数据|主要财务指标|主要财务数据")
_TERM = re.compile(r"^(?:本)?报告期(?:指|[：:])")
_TERM_LOCATOR = re.compile(r"(?:本)?报告期(?:指|[：:])")
_SECTION = re.compile(r"^(?:[（(]?\d+[）)、.．]?|[一二三四五六七八九十]+[、.])?会计期间$")
_SECTION_LOCATOR = re.compile(r"(?:[（(]?\d+[）)、.．]|[一二三四五六七八九十]+[、.])会计期间")
_SECTION_HEADER = re.compile(r"^(?:[（(]?\d+[）)、.．]|[一二三四五六七八九十]+[、.])")
_ANNUAL = re.compile(r"^(?:本公司)?会计年度自公历(\d{1,2})月(\d{1,2})日起至"
                     r"(\d{1,2})月(\d{1,2})日止[。.]?$")
_DATES = re.compile(r"(20\d{2})年(\d{1,2})月(\d{1,2})日[至到]"
                    r"(?:(20\d{2})年)?(\d{1,2})月(\d{1,2})日")
_MONTHS = re.compile(r"(20\d{2})年(?:前[一二三四]季度|第[一二三四]季度)?[（(]?"
                     r"(\d{1,2})[-—–－至~](\d{1,2})月[）)]?")
_YEAR = re.compile(r"(20\d{2})年?(半年度|上半年|年度)")
_COLUMN_LABEL = re.compile(_YEAR.pattern + r"(?:[（(]?(?:调整前|调整后|未重列|未重述|重列前|重述前|"
                           r"经重列|经重述|重列后|重述后)[）)]?)?$")
_RESTRICTED = re.compile(r"子公司|附属|变更|变动|改为|改用|过渡|例外|自20\d{2}|适用于|仅限")
_CONTEXT_LIMIT = re.compile(r"适用于|仅限|限于|仅针对|只针对|自20\d{2}年|20\d{2}年(?:起|以后|之前)")
_COMPILED_CAPTION = re.compile(
    r"编制单位[：:][^\d：:]+?(?:有限公司|有限责任公司)"
    + _MONTHS.pattern + r"单位[：:](?:人民币)?(?:亿元|万元|千元|元)(?:币种[：:]人民币)?")


def _compact(text: str) -> str:
    return re.sub(r"\s+", "", text)


def select_period_pages(document: Document) -> PeriodPagePlan:
    """Locate complete candidate blocks before applying one shared capture budget."""
    texts = {p.number: _compact(p.text) for p in document.pages}
    lines = {p.number: [_compact(line) for line in p.text.splitlines()] for p in document.pages}
    groups: list[list[tuple[int, ...]]] = [[], [], [], []]
    for number, text in texts.items():
        for match in _STATEMENT.finditer(text):
            groups[1 if match.group(1) == "利润表" else 2].append(
                tuple(n for n in (number, number + 1) if n in texts))
        anchors = sorted([(m.start(), m.end(), "term") for m in _TERM_LOCATOR.finditer(text)]
                         + [(m.start(), m.end(), "annual") for m in _SECTION_LOCATOR.finditer(text)])
        if not anchors and (any(_SECTION.fullmatch(line) for line in lines[number])
                            or "会计年度自公历" in text):
            anchors = [(0, 0, "annual")]
        for i, (_, end, kind) in enumerate(anchors):
            stop = anchors[i + 1][0] if i + 1 < len(anchors) else len(text)
            own_context = text[end:stop]
            complete = (_DATES.search(own_context) if kind == "term"
                        else re.search(r"会计年度自公历.*?日止", own_context))
            block = (number,)
            if not complete and number + 1 in texts:
                block += (number + 1,)
            groups[0].append(block)
        if _SUMMARY.search(text):
            groups[3].append(tuple(n for n in (number - 1, number, number + 1, number + 2) if n in texts))
    groups[3].sort(key=lambda block: (any("目录" in texts[n] for n in block),
                                     -sum("营业收入" in texts[n] for n in block), block))
    selected: set[int] = set()
    definitions = {p for block in groups[0] for p in block}
    definition_limit = 14 if groups[1] or groups[2] else 16
    for block in groups[0]:
        if len(selected | set(block)) <= definition_limit:
            selected.update(block)
    statement_blocks = [g[0] for g in groups[1:3] if g]
    statement_blocks += [block for g in groups[1:3] for block in g[1:]]
    for block in (*statement_blocks, *groups[3]):
        if len(selected | set(block)) <= 16:
            selected.update(block)
    discovered = {p for group in groups for block in group for p in block}
    return PeriodPagePlan(attempted=tuple(sorted(selected)), discovered=tuple(sorted(discovered)),
                          omitted=tuple(sorted(discovered - selected)),
                          definition_candidates=tuple(sorted(definitions)),
                          omitted_definitions=tuple(sorted(definitions - selected)))


@dataclass(frozen=True)
class _Definition:
    regions: tuple[str, ...]
    section: tuple[str, ...]
    interval: CalendarInterval | None = None
    calendar_days: tuple[int, int, int, int] | None = None


def _kind(start: date, end: date) -> PeriodKind:
    if start.year == end.year and (start.month, start.day) == (1, 1):
        if (end.month, end.day) == (12, 31):
            return "annual"
        if (end.month, end.day) == (6, 30):
            return "half_year"
    return "explicit_month_interval"


def _dated(text: str) -> CalendarInterval | None:
    term = _TERM.match(text)
    match = re.fullmatch(_DATES.pattern + r"[。.]?", text[term.end():] if term else text)
    if match is None:
        return None
    y, m, d, ey, em, ed = match.groups()
    try:
        start, end = date(int(y), int(m), int(d)), date(int(ey or y), int(em), int(ed))
        return CalendarInterval(start=start, end=end, kind=_kind(start, end))
    except ValueError:
        return None


def _month_interval(text: str) -> CalendarInterval | None:
    matches = list(_MONTHS.finditer(text))
    if len(matches) != 1:
        return None
    y, m, em = map(int, matches[0].groups())
    try:
        start, end = date(y, m, 1), date(y, em, calendar.monthrange(y, em)[1])
        return CalendarInterval(start=start, end=end, kind=_kind(start, end))
    except ValueError:
        return None


def _definition_limits(lines: list[Region]) -> tuple[Region, ...]:
    """Explicit restrictions anywhere on this page need independent applicability proof."""
    limits = []
    for region in lines:
        text = _compact(region.exact_text)
        entity_heading = "指" not in text and re.fullmatch(
            r"(?:子公司|附属公司).*(?:会计政策|财务报表附注|会计期间)", text)
        if _CONTEXT_LIMIT.search(text) or entity_heading:
            limits.append(region)
    return tuple(limits)


def _definitions(evidence: PdfEvidence, plan: PeriodPagePlan) -> tuple[list[_Definition], set[str], set[str]]:
    definitions: list[_Definition] = []
    inspected: set[str] = set()
    problems: set[str] = set()
    if plan.omitted_definitions:
        problems.add("period_context_not_captured")
    for page in evidence.pages:
        if page.physical_page in plan.definition_candidates and page.state == "needs_ocr":
            problems.add("period_context_not_captured")
        lines = sorted((r for r in page.regions if r.kind == "line"), key=lambda r: r.bbox[1:2] + r.bbox[:1])
        limits = _definition_limits(lines)
        found = False
        for index, region in enumerate(lines):
            text = _compact(region.exact_text)
            term = _TERM.match(text)
            annual = "会计年度" in text and ("公历" in text or "期间" in text)
            if not term and not annual:
                continue
            found = True
            inspected.add(region.id)
            inspected.update(r.id for r in limits)
            if limits:
                problems.add("period_definition_unparsed")
                continue
            if term:
                interval = _dated(text)
                if interval is None or _RESTRICTED.search(text):
                    problems.add("period_definition_unparsed")
                else:
                    definitions.append(_Definition((region.id,), (), interval=interval))
                continue
            preceding = lines[:index]
            headings = [i for i, r in enumerate(preceding)
                        if _SECTION_HEADER.match(_compact(r.exact_text))
                        or _SECTION.fullmatch(_compact(r.exact_text))]
            section_start = headings[-1] if headings else 0
            sections = [preceding[section_start]] if headings and _SECTION.fullmatch(
                _compact(preceding[section_start].exact_text)) else []
            match = _ANNUAL.fullmatch(text)
            inspected.update(r.id for r in preceding)
            context = preceding[section_start:] + [region]
            for following in lines[index + 1:]:
                if _SECTION_HEADER.match(_compact(following.exact_text)):
                    break
                context.append(following)
            inspected.update(r.id for r in context)
            context_text = _compact("".join(r.exact_text for r in context))
            if not match or len(sections) != 1 or _RESTRICTED.search(context_text):
                problems.add("period_definition_unparsed")
            else:
                days = tuple(map(int, match.groups()))
                try:
                    date(2000, days[0], days[1])
                    date(2000, days[2], days[3])
                except ValueError:
                    problems.add("period_definition_unparsed")
                else:
                    definitions.append(_Definition((region.id,), (sections[0].id,), calendar_days=days))
        if page.physical_page in plan.definition_candidates and not found:
            problems.add("period_definition_unparsed")
    return definitions, inspected, problems


def _projection(base: ContextObservation, evidence: PdfEvidence, regions: dict[str, Region],
                definitions: list[_Definition], inspected: set[str], problems: set[str]
                ) -> PeriodBoundMeaning | PeriodUnresolvedMeaning:
    headers = [regions[r] for r in base.header_path]
    title_ids = base.meaning.title_regions
    retained = set(getattr(base.meaning, "reasons", ()))
    reasons: set[str] = set()
    rejected: set[str] = set()
    proofs: list[PeriodProof] = []
    value = regions[base.value_evidence]
    table_id = value.table_id
    years = {(int(m.group(1)), "half_year" if m.group(2) in {"半年度", "上半年"} else "annual")
             for r in headers for m in _YEAR.finditer(_compact(r.exact_text))}
    if any(_YEAR.search(_compact(r.exact_text)) and not _COLUMN_LABEL.fullmatch(_compact(r.exact_text))
           for r in headers):
        reasons.add("period_header_unparsed")
    if len({m for r in headers for m in re.findall(r"20\d{2}(?=年)", _compact(r.exact_text))}) > 1:
        reasons.add("period_header_conflict")
    period = base.meaning.period
    year, kind = (period.start.year, _kind(period.start, period.end)) if period else (None, None)
    if len(years) == 1:
        header_year, header_kind = next(iter(years))
        if period and (header_year != year or header_kind != kind):
            reasons.add("period_header_conflict")
        year, kind = header_year, header_kind
    elif len(years) > 1:
        reasons.add("period_header_conflict")
    statement = base.meaning.table_role in {"income_statement", "cash_flow_statement"}
    if not statement or not headers or not title_ids or table_id is None:
        reasons.add("period_statement_context_unproven")
    elif year is None:
        reasons.add("period_column_unresolved")
    else:
        if period:
            interval = CalendarInterval(start=period.start, end=period.end, kind=kind)
            proofs.append(ColumnMonthsProof(interval=interval, target_table=table_id,
                                             target_headers=base.header_path, source_regions=period.source_regions))
        page = next(p for p in evidence.pages if p.physical_page == value.physical_page)
        table = next(t for t in page.tables if t.id == table_id)
        title_bottom = max(regions[r].bbox[3] for r in title_ids)
        local = [r for r in page.regions if r.kind == "line"
                 and title_bottom <= r.bbox[1] and r.bbox[3] <= table.bbox[1] + 1]
        for region in local:
            raw = _compact(region.exact_text)
            caption_valid = _MONTHS.fullmatch(raw) or _COMPILED_CAPTION.fullmatch(raw)
            if not caption_valid or re.search(r"预测|预计|示例|模拟|更正", raw):
                if _MONTHS.search(raw):
                    inspected.add(region.id)
                    reasons.add("period_caption_unparsed")
                continue
            interval = _month_interval(raw)
            if interval is None:
                reasons.add("period_caption_unparsed")
                continue
            inspected.add(region.id)
            if interval.start.year == year and (kind == "explicit_month_interval" or interval.kind == kind):
                proofs.append(CaptionMonthsProof(interval=interval, target_table=table_id,
                                                  target_headers=base.header_path, title_regions=title_ids,
                                                  caption_regions=(region.id,)))
            else:
                rejected.add(region.id)
                if interval.start.year == year:
                    reasons.add("period_kind_conflict")
        if kind in {"annual", "half_year"}:
            reasons.update(problems)
        for definition in definitions:
            interval = definition.interval
            if interval is not None:
                if interval.start.year == year and interval.end.year == year and (
                        interval.kind == kind or kind == "explicit_month_interval"):
                    proofs.append(ReportTermProof(interval=interval, target_table=table_id,
                                                   target_headers=base.header_path, title_regions=title_ids,
                                                   definition_row_regions=definition.regions))
                else:
                    rejected.update(definition.regions)
                    if interval.start.year == year:
                        reasons.add("period_kind_conflict")
            elif kind == "annual" and definition.calendar_days is not None:
                sm, sd, em, ed = definition.calendar_days
                try:
                    interval = CalendarInterval(start=date(year, sm, sd), end=date(year, em, ed), kind="annual")
                except ValueError:
                    reasons.add("period_definition_unparsed")
                    continue
                proofs.append(AnnualCalendarProof(interval=interval, target_table=table_id,
                                                   target_annual_headers=base.header_path,
                                                   accounting_section_regions=definition.section,
                                                   recurring_calendar_regions=definition.regions))
            else:
                rejected.update(definition.regions)
    endpoints = {(p.interval.start, p.interval.end) for p in proofs}
    if len(endpoints) > 1:
        reasons.add("period_conflict")
    if not proofs:
        reasons.add("period_endpoints_unresolved")
    interval = proofs[0].interval if len(endpoints) == 1 and not reasons else None
    if interval is not None:
        retained.discard("period_endpoints_unresolved")
    inspection = PeriodInspection(title_regions=title_ids, header_regions=base.header_path,
                                  definition_regions=tuple(sorted(inspected)),
                                  rejected_definition_regions=tuple(sorted(rejected)),
                                  inspected_pages=tuple(p.physical_page for p in evidence.pages))
    if interval is not None and not retained:
        return PeriodBoundMeaning(interval=interval, agreeing_proofs=tuple(proofs), inspection=inspection)
    return PeriodUnresolvedMeaning(interval=interval, applicable_proofs=tuple(proofs), inspection=inspection,
                                   period_reasons=tuple(sorted(reasons)), retained_base_reasons=tuple(sorted(retained)))


def derive_period_projection(evidence: PdfEvidence, plan: PeriodPagePlan) -> tuple[PeriodObservation, ...]:
    """Recompute the frozen financial base and every applicable captured period path."""
    if tuple(p.physical_page for p in evidence.pages) != plan.attempted:
        raise ValueError("实际捕获页与期间页计划不一致")
    regions = {r.id: r for p in evidence.pages for r in p.regions}
    definitions, inspected, problems = _definitions(evidence, plan)
    output = []
    for base in derive_context(evidence):
        meaning = _projection(base, evidence, regions, definitions, set(inspected), problems)
        payload = {"version": "source-periods-v3", "base": base.model_dump(mode="json"),
                   "meaning": meaning.model_dump(mode="json")}
        identifier = hashlib.sha256(json.dumps(payload, sort_keys=True, ensure_ascii=False).encode()).hexdigest()
        output.append(PeriodObservation(id=identifier, base=base, meaning=meaning))
    return tuple(output)
