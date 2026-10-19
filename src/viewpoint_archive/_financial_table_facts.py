"""Financial composition of source-proven word rows over an unchanged baseline."""

from __future__ import annotations

from typing import Literal

from pydantic import model_validator

from viewpoint_archive._financial_context import ContextObservation
from viewpoint_archive._financial_pdf import PdfEvidence, Region, _validate_evidence
from viewpoint_archive._financial_periods import (
    PeriodBatch,
    PeriodBoundMeaning,
    PeriodFiling,
    PeriodObservation,
    PeriodPagePlan,
    PeriodUnresolvedMeaning,
    derive_period_projection,
)
from viewpoint_archive._financial_words import (
    ProjectionOrigin,
    RecoveryResult,
    WordCapture,
    recover_word_rows,
    semantic_view,
    validate_words,
)
from viewpoint_archive.domain import Record
from viewpoint_archive.financial_facts import Source


class RecoveredObservation(Record):
    statement_id: str
    interpretation: PeriodObservation

    @property
    def id(self) -> str:
        return self.interpretation.id

    @property
    def base(self) -> ContextObservation:
        return self.interpretation.base

    @property
    def meaning(self) -> PeriodBoundMeaning | PeriodUnresolvedMeaning:
        return self.interpretation.meaning


class TableFiling(Record):
    baseline: PeriodFiling
    words: WordCapture | None
    recovery: RecoveryResult | None
    recovered_observations: tuple[RecoveredObservation, ...]

    @model_validator(mode="after")
    def _extension_state(self) -> TableFiling:
        if self.baseline.failure is not None:
            if (self.baseline.evidence is not None or self.baseline.coverage is not None
                    or self.baseline.observations or self.words is not None or self.recovery is not None
                    or self.recovered_observations):
                raise ValueError("失败材料不能附原件证据、词证据、恢复结果或观测")
        elif (self.baseline.source is None or self.baseline.evidence is None or self.baseline.coverage is None
              or self.words is None or self.recovery is None):
            raise ValueError("成功材料必须保留原始基线及显式词捕获和恢复结果")
        return self

    @property
    def filing_id(self) -> str:
        return self.baseline.filing_id

    @property
    def source(self) -> Source | None:
        return self.baseline.source

    @property
    def evidence(self) -> PdfEvidence | None:
        return self.baseline.evidence

    @property
    def failure(self) -> str | None:
        return self.baseline.failure

    @property
    def observations(self) -> tuple[PeriodObservation | RecoveredObservation, ...]:
        return (*self.baseline.observations, *self.recovered_observations)


class TableBatch(Record):
    schema_version: Literal["financial-facts-v4"] = "financial-facts-v4"
    binding_version: Literal["source-word-rows-v4"] = "source-word-rows-v4"
    base_interpreter: Literal["source-periods-v3"] = "source-periods-v3"
    filings: tuple[TableFiling, ...]
    project_model_calls: Literal[0] = 0


def derive_word_projection(
    original: PdfEvidence, words: WordCapture, plan: PeriodPagePlan,
) -> tuple[RecoveryResult, tuple[RecoveredObservation, ...]]:
    """Verify geometry, then apply only the frozen financial interpreter."""
    _validate_evidence(original)
    plan = PeriodPagePlan.model_validate(plan.model_dump())
    if tuple(page.physical_page for page in original.pages) != plan.attempted:
        raise ValueError("原始捕获页与恢复计划不符")
    validate_words(original, words)
    recovery = recover_word_rows(original, words)
    if not recovery.statements:
        if recovery.origins:
            raise ValueError("无恢复报表不能附派生引用")
        return recovery, ()
    view = semantic_view(original, words, recovery)
    derived_regions, origins = _validate_view(original, words, recovery, view)
    rows = {row.id: (statement.id, row) for statement in recovery.statements for row in statement.rows}
    expected_values = {}
    mapped_slots = set()
    for identifier, region in derived_regions.items():
        origin = origins[identifier]
        owner = rows.get(origin.witness_id)
        if owner is None or len(origin.word_ids) != 1:
            continue
        statement_id, row = owner
        word_id = origin.word_ids[0]
        if word_id not in row.value_word_ids:
            continue
        source_word = next(word for page in words.pages for word in page.words if word.id == word_id)
        if region.exact_text != source_word.text:
            raise ValueError("派生金额必须保留单个原始词的完整字符串")
        if region.table_id != statement_id or (row.id, word_id) in mapped_slots:
            raise ValueError("金额派生引用与唯一原始行槽不符")
        expected_values[identifier] = statement_id
        mapped_slots.add((row.id, word_id))
    slots = {(row.id, identifier) for _, row in rows.values()
             for identifier in row.value_word_ids if identifier is not None}
    if mapped_slots != slots:
        raise ValueError("原始非空金额槽必须逐一映射到派生值")
    results = []
    for interpretation in derive_period_projection(view, plan):
        value_id = interpretation.base.value_evidence
        if value_id not in derived_regions:
            continue
        if value_id not in expected_values:
            raise ValueError("金融解释引用了非金额派生区域")
        _validate_interpretation_references(interpretation, view)
        statement_id = expected_values[value_id]
        if interpretation.base.meaning.presentation.table_id != statement_id:
            raise ValueError("金融解释与恢复报表所属关系不符")
        results.append(RecoveredObservation(statement_id=statement_id, interpretation=interpretation))
    actual = [item.base.value_evidence for item in results]
    if len(actual) != len(set(actual)) or set(actual) != set(expected_values):
        raise ValueError("冻结金融解释未完整且唯一返回恢复金额槽")
    return recovery, tuple(results)


def _validate_view(original: PdfEvidence, words: WordCapture, recovery: RecoveryResult,
                   view: PdfEvidence) -> tuple[dict[str, Region], dict[str, ProjectionOrigin]]:
    if view.pdf_sha256 != original.pdf_sha256 or view.recipe == original.recipe:
        raise ValueError("派生视图必须显式区分原始来源配方")
    if tuple(p.physical_page for p in view.pages) != tuple(p.physical_page for p in original.pages):
        raise ValueError("派生视图不能增删原始捕获页")
    source_regions = {r.id: r for p in original.pages for r in p.regions}
    source_tables = {t.id: t for p in original.pages for t in p.tables}
    view_regions = {}
    view_tables = {}
    for original_page, page in zip(original.pages, view.pages, strict=True):
        if ((page.width, page.height, page.rotation, page.state)
                != (original_page.width, original_page.height, original_page.rotation, original_page.state)):
            raise ValueError("派生视图不能改写原始页面身份")
        for region in page.regions:
            if (region.id in view_regions or region.physical_page != page.physical_page
                    or not 0 <= region.bbox[0] <= region.bbox[2] <= page.width
                    or not 0 <= region.bbox[1] <= region.bbox[3] <= page.height):
                raise ValueError("派生区域编号重复、页码或几何越界")
            view_regions[region.id] = region
        for table in page.tables:
            if table.id in view_tables or table.physical_page != page.physical_page:
                raise ValueError("派生报表编号重复或页码不符")
            view_tables[table.id] = table
    if (any(view_regions.get(identifier) != region for identifier, region in source_regions.items())
            or any(view_tables.get(identifier) != table for identifier, table in source_tables.items())):
        raise ValueError("派生视图不得改写或删除原始区域和报表")
    for table in view_tables.values():
        for row in table.grid:
            for identifier in row:
                if identifier is None:
                    continue
                cell = view_regions.get(identifier)
                if cell is None or cell.kind != "cell" or cell.table_id != table.id:
                    raise ValueError("派生格槽必须引用所属报表的区域")
    derived_regions = {identifier: r for identifier, r in view_regions.items() if identifier not in source_regions}
    derived_tables = {identifier: t for identifier, t in view_tables.items() if identifier not in source_tables}
    statements = {s.id for s in recovery.statements}
    if len(statements) != len(recovery.statements) or set(derived_tables) != statements:
        raise ValueError("派生报表必须与恢复证明一一对应")
    origins = {origin.projected_region_id: origin for origin in recovery.origins}
    if len(origins) != len(recovery.origins) or set(origins) != set(derived_regions) | set(derived_tables):
        raise ValueError("全部派生区域和报表必须具有唯一来源映射")
    word_index = {word.id: word for page in words.pages for word in page.words}
    witnesses = statements | {c.id for s in recovery.statements for c in s.columns}
    witnesses.update(row.id for s in recovery.statements for row in s.rows)
    for identifier, origin in origins.items():
        target = derived_regions.get(identifier) or derived_tables.get(identifier)
        if (not identifier.startswith("derived-v4-") or not origin.word_ids
                or origin.witness_id not in witnesses
                or any(w not in word_index or word_index[w].page != target.physical_page for w in origin.word_ids)):
            raise ValueError("派生引用必须指向同页真实词与已知恢复证明")
        if identifier in derived_regions:
            source_text = "".join(word_index[w].text for w in origin.word_ids)
            if "".join(target.exact_text.split()) != "".join(source_text.split()):
                raise ValueError("派生原文不能增加、删减或改写所引用的原始词")
    return derived_regions, origins


_REGION_FIELDS = {"value_evidence", "value_region"}
_TABLE_FIELDS = {"table_id", "target_table_id", "target_table"}
_REGION_LIST_FIELDS = {
    "row_label_evidence", "header_path", "title_regions", "source_regions", "qualifier_regions",
    "marker_regions", "inspected_header_regions", "declaration_regions", "section_regions",
    "structure_regions", "declaring_page_suffix", "target_page_prefix", "unapplied_evidence",
    "target_headers", "caption_regions", "definition_row_regions", "target_annual_headers",
    "accounting_section_regions", "recurring_calendar_regions", "header_regions",
    "definition_regions", "rejected_definition_regions",
}
_PAGE_LIST_FIELDS = {"physical_pages", "inspected_pages"}


def _validate_interpretation_references(interpretation: PeriodObservation, view: PdfEvidence) -> None:
    regions = {r.id for p in view.pages for r in p.regions}
    tables = {t.id for p in view.pages for t in p.tables}
    pages = {p.physical_page for p in view.pages}

    def visit(value: object) -> None:
        if isinstance(value, dict):
            for key, item in value.items():
                if key in _REGION_FIELDS and item not in regions:
                    raise ValueError("金融解释含未知区域引用")
                if key in _TABLE_FIELDS and item not in tables:
                    raise ValueError("金融解释含未知报表引用")
                if key in _REGION_LIST_FIELDS and any(identifier not in regions for identifier in item):
                    raise ValueError("金融嵌套证明含未知区域引用")
                if key in _PAGE_LIST_FIELDS and any(type(number) is not int or number not in pages for number in item):
                    raise ValueError("金融嵌套证明含未捕获页引用")
                visit(item)
        elif isinstance(value, list):
            for item in value:
                visit(item)

    visit(interpretation.model_dump(mode="json"))


def validate_table_batch(batch: TableBatch) -> TableBatch:
    """Recheck unchanged baselines, words, assignments, and all interpretations."""
    from viewpoint_archive.financial_facts import _checked_periods

    checked = TableBatch.model_validate_json(batch.model_dump_json())
    _checked_periods(PeriodBatch(filings=tuple(filing.baseline for filing in checked.filings)))
    for filing in checked.filings:
        if filing.failure is not None:
            continue
        recovery, observations = derive_word_projection(filing.evidence, filing.words,
                                                       filing.baseline.coverage.plan)
        if recovery != filing.recovery or observations != filing.recovered_observations:
            raise ValueError("恢复证明、原始词或金融解释重算结果不符")
        identifiers = [observation.id for observation in filing.observations]
        if len(set(identifiers)) != len(identifiers):
            raise ValueError("材料观测编号重复")
    return checked
