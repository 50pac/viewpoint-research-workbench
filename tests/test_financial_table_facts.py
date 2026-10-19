"""Composition tests use deterministic word/geometry doubles, not PDF origin claims."""

from datetime import date
from decimal import Decimal

import pytest

from viewpoint_archive import _financial_table_facts as tables
from viewpoint_archive._financial_pdf import CapturedPage, PdfEvidence, Region, Table, _recipe, _region
from viewpoint_archive._financial_periods import (
    PeriodCoverage,
    PeriodFiling,
    PeriodPagePlan,
    derive_period_projection,
)
from viewpoint_archive._financial_words import (
    ColumnWitness,
    ProjectionOrigin,
    RecoveryResult,
    RowWitness,
    SourceWord,
    StatementWitness,
    WordCapture,
    WordPage,
    WordRecipe,
)
from viewpoint_archive.financial_facts import Source


@pytest.fixture
def composition(monkeypatch):
    digest = "a" * 64
    recipe = _recipe()
    title = _region(digest, recipe, physical_page=1, bbox=(10.0, 60.0, 490.0, 70.0),
                    table_id=None, kind="line", exact_text="2025年度合并及公司利润表")
    unit = _region(digest, recipe, physical_page=1, bbox=(10.0, 80.0, 490.0, 90.0),
                   table_id=None, kind="line", exact_text="除特别注明外，金额单位为人民币千元")
    heading = _region(digest, recipe, physical_page=2, bbox=(10.0, 100.0, 490.0, 110.0),
                      table_id=None, kind="line", exact_text="(3)会计期间")
    calendar = _region(digest, recipe, physical_page=2, bbox=(10.0, 120.0, 490.0, 132.0),
                       table_id=None, kind="line", exact_text="会计年度自公历1月1日起至12月31日止。")
    page = CapturedPage(physical_page=1, width=600, height=800, rotation=0, state="text",
                        tables=(), regions=(title, unit))
    policy = CapturedPage(physical_page=2, width=600, height=800, rotation=0, state="text",
                          tables=(), regions=(heading, calendar))
    original = PdfEvidence(pdf_sha256=digest, recipe=recipe, pages=(page, policy))
    plan = PeriodPagePlan(attempted=(1, 2), discovered=(1, 2), omitted=(),
                          definition_candidates=(2,), omitted_definitions=())
    statement_id = "derived-v4-statement"
    words, regions, origins, columns, rows = [], [], [], [], []

    def word(text, bbox):
        item = SourceWord(id=f"word-{len(words)}", page=1, ordinal=len(words), text=text,
                          bbox=bbox, upright=True, direction="ltr")
        words.append(item)
        return item

    def cell(identifier, text, bbox, source_words, owner):
        regions.append(Region(id=identifier, physical_page=1, bbox=bbox, table_id=statement_id,
                              kind="cell", exact_text=text))
        origins.append(ProjectionOrigin(projected_region_id=identifier,
                                         word_ids=tuple(w.id for w in source_words),
                                         operation="test-word-projection", witness_id=owner))
        return identifier

    header_rows = [[], [], []]
    for index in range(4):
        left, right = 200.0 + index * 70, 270.0 + index * 70
        owner = f"column-{index}"
        year = word("2025年度" if index % 2 == 0 else "2024年度", (left, 100.0, right, 110.0))
        scope = word("合并" if index < 2 else "公司", (left, 112.0, right, 122.0))
        header_rows[0].append(cell(f"derived-v4-year-{index}", year.text, year.bbox, (year,), owner))
        header_rows[1].append(cell(f"derived-v4-scope-{index}", scope.text, scope.bbox, (scope,), owner))
        adjustment = word("(经重列)", (left, 124.0, right, 134.0)) if index == 1 else None
        header_rows[2].append(cell("derived-v4-adjustment", adjustment.text, adjustment.bbox,
                                   (adjustment,), owner) if adjustment else None)
        columns.append(ColumnWitness(id=owner, annual_header_word_id=year.id, scope_header_word_id=scope.id,
                                      adjustment_word_ids=(adjustment.id,) if adjustment else (),
                                      right_anchor=right, logical_lane=(left, right)))
    value_ids = []
    label_ids = []
    for index, (label, top) in enumerate((("一、营业总收入", 160.0), ("其中：营业收入", 190.0),
                                         ("归属于母公司股东的", 230.0))):
        owner = f"row-{index}"
        fragments = [word(label, (10.0, top, 190.0, top + 10))]
        if index == 2:
            fragments.append(word("净利润", (20.0, top + 13, 70.0, top + 23)))
        bottom = top + (25 if index == 2 else 12)
        label_ids.append(cell(f"derived-v4-label-{index}", "\n".join(w.text for w in fragments),
                               (10.0, top, 200.0, bottom), fragments, owner))
        present = []
        identifiers = []
        for column in range(4):
            left, right = 200.0 + column * 70, 270.0 + column * 70
            text = "(503,753)" if index == 2 and column == 2 else "1,234.5600"
            token = word(text, (left, bottom - 10, right, bottom))
            present.append(token.id)
            identifiers.append(cell(f"derived-v4-value-{index}-{column}", text,
                                     (left, top, right, bottom), (token,), owner))
        value_ids.append(identifiers)
        rows.append(RowWitness(id=owner, label_word_ids=tuple(w.id for w in fragments),
                                value_word_ids=tuple(present), inspected_word_ids=tuple(
                                    [*(w.id for w in fragments), *present]), boundary_word_ids=(),
                                row_bbox=(10.0, top, 480.0, bottom)))
    statement = StatementWitness(id=statement_id, physical_page=1, title_region_id=title.id,
                                  header_word_ids=tuple(w.id for w in words if w.bbox[1] < 140),
                                  columns=tuple(columns), rows=tuple(rows),
                                  region_bbox=(10.0, 100.0, 480.0, 255.0),
                                  inspected_word_ids=tuple(w.id for w in words),
                                  excluded_word_ids=(), boundary_word_ids=())
    origins.append(ProjectionOrigin(projected_region_id=statement_id, word_ids=statement.header_word_ids,
                                     operation="test-table-envelope", witness_id=statement_id))
    recovery = RecoveryResult(statements=(statement,), refusals=(), origins=tuple(origins))
    captured_words = WordCapture(pdf_sha256=digest,
                                 recipe=WordRecipe(settings_json='{"test":"geometry-double"}',
                                                   recipe_sha256="b" * 64),
                                 pages=(WordPage(physical_page=1, width=600, height=800, rotation=0,
                                                 words=tuple(words)),))
    grid = tuple((None, *row) for row in header_rows) + tuple(
        (label_ids[index], *row) for index, row in enumerate(value_ids))
    table = Table(id=statement_id, physical_page=1, bbox=statement.region_bbox, grid=grid)
    derived_recipe = recipe.model_copy(update={"table_settings_json": '{"projection":"v4-test"}',
                                               "recipe_sha256": "c" * 64})
    view = original.model_copy(update={"recipe": derived_recipe,
                                       "pages": (page.model_copy(update={
                                           "tables": (table,), "regions": (*page.regions, *regions),
                                       }), policy)})

    def check_words(source, supplied):
        if source != original or supplied != captured_words:
            raise ValueError("test word/source mismatch")

    monkeypatch.setattr(tables, "validate_words", check_words)
    monkeypatch.setattr(tables, "recover_word_rows", lambda *args: recovery)
    monkeypatch.setattr(tables, "semantic_view", lambda *args: view)
    source = Source(filing_id="600690-2025FY", company_from_catalog="海尔智家",
                    snapshot_object="snapshots/test.json", snapshot_sha256="d" * 64,
                    manifest_object=f"objects/{'e' * 64}.json", receipt_object=f"objects/{'f' * 64}.json",
                    pdf_object=f"objects/{digest}.pdf", pdf_sha256=digest, text_object=f"objects/{'0' * 64}.json")
    baseline = PeriodFiling(filing_id=source.filing_id, source=source, evidence=original,
                            observations=derive_period_projection(original, plan),
                            coverage=PeriodCoverage(plan=plan, detected_tables=0, needs_ocr_pages=()), failure=None)
    return original, captured_words, plan, recovery, view, baseline


def batch_for(case):
    original, words, plan, _, _, baseline = case
    recovery, observations = tables.derive_word_projection(original, words, plan)
    filing = tables.TableFiling(baseline=baseline, words=words, recovery=recovery,
                                recovered_observations=observations)
    return tables.TableBatch(filings=(filing,))


def test_composition_preserves_original_baseline_and_frozen_financial_meaning(composition):
    batch = tables.validate_table_batch(batch_for(composition))
    filing = batch.filings[0]
    assert filing.baseline == composition[5]
    assert filing.baseline.observations == ()
    assert filing.evidence == composition[0]
    assert len(filing.recovered_observations) == 12
    assert len(filing.observations) == 12
    assert all(o.id == o.interpretation.id for o in filing.recovered_observations)
    assert {o.base.metric_candidate for o in filing.observations} == {"revenue", "total_revenue", "parent_profit"}
    assert all(o.meaning.state == "mechanically_bound" for o in filing.observations)
    assert {o.meaning.interval.end for o in filing.observations} == {date(2025, 12, 31), date(2024, 12, 31)}
    company_loss = next(o for o in filing.observations if o.base.original_decimal == Decimal("-503753"))
    assert company_loss.base.amount_cny == Decimal("-503753000")
    assert company_loss.base.meaning.scope.value == "company"
    assert company_loss.base.human_confirmation == "pending"
    assert filing.source.historical_eligibility == "needs_date_review"
    restored = tables.TableBatch.model_validate_json(batch.model_dump_json())
    assert restored == batch
    assert "id" not in filing.recovered_observations[0].model_dump()


@pytest.mark.parametrize("defect", ["proof", "observation", "source", "baseline"])
def test_complete_recomputation_rejects_nested_tampering(composition, defect):
    batch = batch_for(composition)
    filing = batch.filings[0]
    if defect == "proof":
        origin = filing.recovery.origins[0].model_copy(update={"word_ids": ("word-forged",)})
        recovery = filing.recovery.model_copy(update={"origins": (origin, *filing.recovery.origins[1:])})
        filing = filing.model_copy(update={"recovery": recovery})
    elif defect == "observation":
        item = filing.recovered_observations[0]
        proof = item.meaning.agreeing_proofs[0].model_copy(update={"recurring_calendar_regions": ("orphan",)})
        meaning = item.meaning.model_copy(update={"agreeing_proofs": (proof,)})
        item = item.model_copy(update={"interpretation": item.interpretation.model_copy(update={"meaning": meaning})})
        filing = filing.model_copy(update={"recovered_observations": (item, *filing.recovered_observations[1:])})
    elif defect == "source":
        source = filing.source.model_copy(update={"pdf_sha256": "0" * 64})
        filing = filing.model_copy(update={"baseline": filing.baseline.model_copy(update={"source": source})})
    else:
        filing = filing.model_copy(update={"baseline": filing.baseline.model_copy(update={"observations": (
            filing.recovered_observations[0].interpretation,
        )})})
    with pytest.raises(ValueError):
        tables.validate_table_batch(batch.model_copy(update={"filings": (filing,)}))


@pytest.mark.parametrize("field", ["recurring_calendar_regions", "target_annual_headers", "target_table"])
def test_derived_financial_nested_refs_are_checked_before_return(composition, monkeypatch, field):
    original, words, plan, _, view, _ = composition
    interpreted = derive_period_projection(view, plan)
    first = interpreted[0]
    proof = first.meaning.agreeing_proofs[0]
    bad = proof.model_copy(update={field: "unknown-table" if field == "target_table" else ("unknown-region",)})
    meaning = first.meaning.model_copy(update={"agreeing_proofs": (bad,)})
    corrupted = first.model_copy(update={"meaning": meaning})
    monkeypatch.setattr(tables, "derive_period_projection", lambda *args: (corrupted, *interpreted[1:]))
    with pytest.raises(ValueError, match="引用"):
        tables.derive_word_projection(original, words, plan)


def test_nested_unit_proof_cannot_reference_an_uncaptured_page(composition, monkeypatch):
    original, words, plan, _, view, _ = composition
    interpreted = derive_period_projection(view, plan)
    first = interpreted[0]
    unit = first.base.meaning.unit.model_copy(update={"physical_pages": (999,)})
    meaning = first.base.meaning.model_copy(update={"unit": unit})
    base = first.base.model_copy(update={"meaning": meaning})
    corrupted = first.model_copy(update={"base": base})
    monkeypatch.setattr(tables, "derive_period_projection", lambda *args: (corrupted, *interpreted[1:]))
    with pytest.raises(ValueError, match="未捕获页"):
        tables.derive_word_projection(original, words, plan)


@pytest.mark.parametrize("defect", ["missing_table_origin", "missing_value_origin", "unknown_word", "recipe"])
def test_adapter_requires_complete_provenance_for_all_projected_material(composition, monkeypatch, defect):
    original, words, plan, recovery, view, _ = composition
    if defect == "recipe":
        view = view.model_copy(update={"recipe": original.recipe})
        monkeypatch.setattr(tables, "semantic_view", lambda *args: view)
    else:
        origins = list(recovery.origins)
        if defect == "missing_table_origin":
            origins = [o for o in origins if o.projected_region_id != recovery.statements[0].id]
        elif defect == "missing_value_origin":
            origins = [o for o in origins if o.projected_region_id != "derived-v4-value-0-0"]
        else:
            origins[0] = origins[0].model_copy(update={"word_ids": ("unknown-word",)})
        recovery = recovery.model_copy(update={"origins": tuple(origins)})
        monkeypatch.setattr(tables, "recover_word_rows", lambda *args: recovery)
    with pytest.raises(ValueError):
        tables.derive_word_projection(original, words, plan)


def test_adapter_cannot_clip_parentheses_or_change_a_source_number(composition, monkeypatch):
    original, words, plan, _, view, _ = composition
    page = view.pages[0]
    regions = tuple(r.model_copy(update={"exact_text": "503,753"}) if r.exact_text == "(503,753)" else r
                    for r in page.regions)
    changed = view.model_copy(update={"pages": (page.model_copy(update={"regions": regions}), view.pages[1])})
    monkeypatch.setattr(tables, "semantic_view", lambda *args: changed)
    with pytest.raises(ValueError, match="原始词"):
        tables.derive_word_projection(original, words, plan)


def test_whole_filing_failure_has_no_extension_or_orphan_data(composition):
    _, _, _, _, _, baseline = composition
    failed = baseline.model_copy(update={"failure": "word capture failed", "evidence": None,
                                         "coverage": None, "observations": ()})
    filing = tables.TableFiling(baseline=failed, words=None, recovery=None, recovered_observations=())
    assert tables.validate_table_batch(tables.TableBatch(filings=(filing,))).filings[0].failure
    with pytest.raises(ValueError):
        tables.TableFiling(baseline=failed, words=composition[1], recovery=composition[3], recovered_observations=())


def test_success_requires_explicit_word_capture_even_when_it_is_empty(composition):
    with pytest.raises(ValueError):
        tables.TableFiling(baseline=composition[5], words=None, recovery=None, recovered_observations=())


def test_empty_eligible_word_set_preserves_native_baseline_without_projection(composition, monkeypatch):
    original, words, _, _, _, baseline = composition
    empty = words.model_copy(update={"pages": ()})
    recovery = RecoveryResult(statements=(), refusals=(), origins=())
    monkeypatch.setattr(tables, "validate_words", lambda *args: None)
    monkeypatch.setattr(tables, "recover_word_rows", lambda *args: recovery)

    def forbidden(*args):
        raise AssertionError("Empty recovery cannot enter a projected financial view")

    monkeypatch.setattr(tables, "semantic_view", forbidden)
    result, observations = tables.derive_word_projection(original, empty, baseline.coverage.plan)
    assert result == recovery
    assert observations == ()
    filing = tables.TableFiling(baseline=baseline, words=empty, recovery=result, recovered_observations=observations)
    assert tables.validate_table_batch(tables.TableBatch(filings=(filing,))).filings[0].baseline == baseline


def test_duplicate_filing_and_identity_gate_forgery_are_rejected(composition):
    batch = batch_for(composition)
    with pytest.raises(ValueError):
        tables.validate_table_batch(batch.model_copy(update={"filings": (*batch.filings, *batch.filings)}))
    filing = batch.filings[0]
    source = filing.source.model_copy(update={"identity_confirmation": "confirmed"})
    baseline = filing.baseline.model_copy(update={"source": source})
    with pytest.raises(ValueError):
        tables.validate_table_batch(batch.model_copy(update={"filings": (filing.model_copy(update={
            "baseline": baseline,
        }),)}))
