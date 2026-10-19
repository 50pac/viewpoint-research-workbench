"""Financial adapter behavior over audited sources and explicit synthetic arithmetic cases."""

from __future__ import annotations

import hashlib
from collections import Counter
from datetime import date
from decimal import ROUND_DOWN, Decimal, Inexact, localcontext
from pathlib import Path

import pytest
from continuation_fixtures import sample_filing

from viewpoint_archive._financial_continuations import derive_continuations
from viewpoint_archive._financial_periods import CalendarInterval
from viewpoint_archive._financial_values import (
    Arithmetic,
    BoundValue,
    EvidencePiece,
    NoRatio,
    PositiveRatio,
    Refusal,
    RowLocator,
    UnresolvedValue,
    compare_values,
    project_filing,
)
from viewpoint_archive.financial_facts import load_fact_bundle

ROOT = Path(__file__).resolve().parents[1]
AUDITED = ROOT / "outputs/financial-continuations-20261016" / (
    "facts-ddc62e56441996c7e6bddd3d3564a09d7e0b9768a4b7cf66f7c3d5c71cc32f94.json"
)


@pytest.fixture(scope="module")
def filings():
    if not AUDITED.is_file():
        pytest.skip("Audited local financial corpus is not present in this checkout")
    assert hashlib.sha256(AUDITED.read_bytes()).hexdigest() == AUDITED.stem.removeprefix("facts-")
    batch = load_fact_bundle(AUDITED)
    return {filing.filing_id: filing for filing in batch.filings}


@pytest.fixture(scope="module")
def values(filings):
    return {identifier: project_filing(filing) for identifier, filing in filings.items()}


def _pair(values, filing="600690-2025FY", metric="revenue", scope="consolidated"):
    selected = [value for value in values[filing] if isinstance(value, BoundValue)
                and value.metric == metric and value.scope == scope]
    assert len(selected) == 2
    return tuple(sorted(selected, key=lambda value: value.interval.start))


def _synthetic_pair(old="100", new="120", *, old_start="2024-01-01", old_end="2024-12-31",
                    new_start="2025-01-01", new_end="2025-12-31"):
    """DTO-only arithmetic controls; these are deliberately not real-source verification."""
    output = []
    for slot, raw in enumerate((old, new)):
        value_id = f"value-{slot}"
        evidence = tuple(EvidencePiece(id=value_id if role == "value" else role, role=role, kind="cell",
                                       physical_page=1, bbox=(slot * 20, 10, slot * 20 + 10, 20),
                                       exact_text=raw if role == "value" else role)
                         for role in ("value", "label", "header", "unit", "period", "scope"))
        start, end = (old_start, old_end) if slot == 0 else (new_start, new_end)
        output.append(BoundValue(
            filing_id="test-filing", observation_id=f"observation-{slot}", pdf_sha256="a" * 64,
            metric="revenue", value_state="numeric", raw_value=raw, original_decimal=Decimal(raw),
            evidence=evidence, amount_cny=Decimal(raw), scope="consolidated", currency="CNY", scale="元",
            interval=CalendarInterval(start=date.fromisoformat(start), end=date.fromisoformat(end), kind="annual"),
            adjustment="not_stated", row=RowLocator(kind="native_grid", table_id="test-table",
                row_id="test-table:row:1", slot=slot, value_id=value_id, label_ids=("label",)),
        ))
    return tuple(output)


def test_all_audited_slots_preserve_source_order_and_original_fragment_coordinates(filings, values):
    counts = Counter()
    for identifier, filing in filings.items():
        projected = values[identifier]
        assert [value.observation_id for value in projected] == [o.id for o in filing.observations]
        assert len({v.observation_id for v in projected}) == len(projected)
        raw = {r.id: (r.physical_page, r.bbox, r.exact_text)
               for page in filing.evidence.pages for r in page.regions}
        raw.update({w.id: (w.page, w.bbox, w.text) for page in filing.baseline.words.pages for w in page.words})
        for value in projected:
            assert value.human_confirmation == "pending"
            assert value.pdf_sha256 == filing.source.pdf_sha256
            counts[value.state] += 1
            for piece in value.evidence:
                assert (piece.physical_page, piece.bbox, piece.exact_text) == raw[piece.id]
            if isinstance(value, BoundValue):
                counts[value.row.kind] += 1
            else:
                assert value.reasons
    assert counts["mechanically_bound"] == 123
    assert counts["unresolved"] == 438
    assert (counts["native_grid"], counts["word_witness"], counts["continuation"]) == (95, 24, 4)


def test_real_native_same_row_arithmetic_keeps_not_stated_and_pending(values, filings):
    old, new = _pair(values)
    before = filings["600690-2025FY"].model_dump_json()
    result = compare_values(old, new)
    assert isinstance(result, Arithmetic)
    assert result.difference_cny == Decimal("16331488981.78")
    assert isinstance(result.ratio, PositiveRatio)
    assert result.ratio.display_percent == "5.71"
    assert result.economic_comparability == "not_confirmed"
    assert old.adjustment == new.adjustment == "not_stated"
    assert old.row.row_id == new.row.row_id and old.row.slot != new.row.slot
    assert old.row.label_ids == new.row.label_ids
    assert {piece.physical_page for piece in new.evidence if piece.role == "value"} == {122}
    assert {piece.physical_page for piece in old.evidence if piece.role == "period"} >= {122, 136}
    assert filings["600690-2025FY"].model_dump_json() == before


def test_real_recovered_row_uses_raw_word_ids_and_preserves_split_labels(values):
    old, new = _pair(values, "000333-2025FY")
    result = compare_values(old, new)
    assert isinstance(result, Arithmetic)
    assert result.difference_cny == Decimal("49302131000")
    assert result.ratio.display_percent == "12.11"
    assert old.row.kind == new.row.kind == "word_witness"
    assert old.row.row_id == new.row.row_id
    assert new.row.value_id.startswith("word-v4-")
    assert new.raw_value == "456,451,731" and new.scale == "千元"
    assert all(piece.kind == "word" for piece in new.evidence if piece.role == "value")
    _, profit = _pair(values, "000333-2024FY", "parent_profit")
    labels = [piece.exact_text for piece in profit.evidence if piece.role == "label"]
    assert labels == ["归属于母公司股东的", "净利润"]


def test_real_continuation_retains_target_and_previous_header_proof(values, filings):
    old, new = _pair(values, metric="parent_profit")
    result = compare_values(old, new)
    assert isinstance(result, Arithmetic)
    assert result.difference_cny == Decimal("821751949.68")
    assert old.row.kind == new.row.kind == "continuation"
    assert old.row.segment_id == new.row.segment_id
    assert old.row.seeds and new.row.seeds
    assert {p.physical_page for p in new.evidence if p.role == "value"} == {123}
    assert {p.physical_page for p in new.evidence if p.role == "header"} == {122}
    assert any(p.role == "continuation" for p in new.evidence)
    originals = {o.original_observation_id for o in filings["600690-2025FY"].observations
                 if hasattr(o, "original_observation_id")}
    assert not originals.intersection(value.observation_id for value in values["600690-2025FY"])


def test_real_cross_disclosure_same_period_different_amounts_are_not_growth(values):
    _, old = _pair(values, "600690-2024FY")
    later, _ = _pair(values, "600690-2025FY")
    assert old.interval == later.interval
    assert old.adjustment == later.adjustment == "not_stated"
    assert old.amount_cny == Decimal("285981225203.93")
    assert later.amount_cny == Decimal("286015294936.52")
    result = compare_values(old, later)
    assert isinstance(result, Refusal) and result.code == "different_disclosures"


def test_real_explicit_adjustment_summary_stays_unresolved(values):
    adjusted = [value for value in values["600690-2025FY"] if value.metric == "revenue"
                and value.adjustment in {"adjusted", "unadjusted"}]
    assert len(adjusted) == 2 and all(isinstance(value, UnresolvedValue) for value in adjusted)
    assert all(value.scope is None and value.interval is None for value in adjusted)
    assert compare_values(*adjusted).code == "unresolved_value"
    for value in adjusted:
        assert any(piece.exact_text in {"调整前", "调整后"} for piece in value.evidence
                   if piece.role == "adjustment")


@pytest.mark.parametrize("field,new_value", [
    ("filing_id", "other-filing"), ("pdf_sha256", "b" * 64),
    ("metric", "total_revenue"), ("scope", "company"), ("adjustment", "restated"),
])
def test_mixed_identity_or_presentation_is_refused(field, new_value):
    old, new = _synthetic_pair()
    changed = new.model_copy(update={field: new_value})
    assert isinstance(compare_values(old, changed), Refusal)


def test_different_original_scales_are_not_mixed_even_with_cny_conversion():
    old, new = _synthetic_pair()
    changed = new.model_copy(update={"scale": "千元", "amount_cny": Decimal("120000")})
    result = compare_values(old, changed)
    assert isinstance(result, Refusal) and result.code == "presentation_mismatch"


@pytest.mark.parametrize("row_change", [
    {"row_id": "another-row"}, {"table_id": "another-table"},
    {"slot": 0}, {"value_id": "value-0"},
])
def test_same_table_alone_and_repeated_value_slot_do_not_prove_comparability(row_change):
    old, new = _synthetic_pair()
    changed = new.model_copy(update={"row": new.row.model_copy(update=row_change)})
    if "value_id" in row_change:
        # Preserve a well-formed DTO; the repeated source slot still fails the comparison.
        evidence = tuple(p.model_copy(update={"id": "value-0"}) if p.role == "value" else p
                         for p in new.evidence)
        changed = changed.model_copy(update={"evidence": evidence})
    result = compare_values(old, changed)
    assert isinstance(result, Refusal) and result.code == "different_rows"


@pytest.mark.parametrize("dates", [
    {"old_start": "2024-07-01", "old_end": "2024-09-30", "new_start": "2025-01-01",
     "new_end": "2025-09-30"},
    {"new_start": "2026-01-01", "new_end": "2026-12-31"},
    {"new_start": "2024-01-01", "new_end": "2024-12-31"},
])
def test_single_quarter_cumulative_or_nonadjacent_intervals_are_refused(dates):
    result = compare_values(*_synthetic_pair(**dates))
    assert isinstance(result, Refusal) and result.code == "noncorresponding_intervals"


def test_corresponding_dates_may_use_different_interval_kind_names():
    old, new = _synthetic_pair()
    old = old.model_copy(update={"interval": old.interval.model_copy(update={"kind": "explicit_month_interval"})})
    assert isinstance(compare_values(old, new), Arithmetic)


@pytest.mark.parametrize("old,new,reason,difference", [
    ("0", "120", "zero_prior", "120"), ("-100", "120", "negative_prior", "220"),
])
def test_zero_and_negative_prior_values_have_difference_without_growth_ratio(old, new, reason, difference):
    result = compare_values(*_synthetic_pair(old, new))
    assert isinstance(result, Arithmetic) and result.difference_cny == Decimal(difference)
    assert result.ratio == NoRatio(reason=reason)


def test_arithmetic_is_independent_of_global_precision_rounding_and_traps():
    pair = _synthetic_pair("123456789012345678901234567890.01", "223456789012345678901234567890.02")
    expected = compare_values(*pair)
    with localcontext() as hostile:
        hostile.prec = 2
        hostile.rounding = ROUND_DOWN
        hostile.traps[Inexact] = True
        hostile.Emax = 2
        hostile.Emin = -2
        actual = compare_values(*pair)
    assert actual == expected
    assert actual.difference_cny == Decimal("100000000000000000000000000000.01")


def _replace_evidence(filing, evidence):
    period = filing.baseline.baseline.model_copy(update={"evidence": evidence})
    return filing.model_copy(update={"baseline": filing.baseline.model_copy(update={"baseline": period})})


def test_native_value_appearing_in_two_grid_slots_cannot_become_bound(filings, values):
    filing = filings["600690-2025FY"]
    _, current = _pair(values)
    pages = []
    for page in filing.evidence.pages:
        tables = []
        for table in page.tables:
            if table.id == current.row.table_id:
                rows = list(table.grid)
                rows[3] = tuple(current.row.value_id if n == current.row.slot else cell
                                for n, cell in enumerate(rows[3]))
                table = table.model_copy(update={"grid": tuple(rows)})
            tables.append(table)
        pages.append(page.model_copy(update={"tables": tuple(tables)}))
    changed = _replace_evidence(filing, filing.evidence.model_copy(update={"pages": tuple(pages)}))
    target = next(v for v in project_filing(changed) if v.observation_id == current.observation_id)
    assert isinstance(target, UnresolvedValue)
    assert any("row_structure_unproven" in reason for reason in target.reasons)


def test_recovered_words_cannot_borrow_the_other_years_column_witness(filings, values):
    filing = filings["000333-2025FY"]
    old, new = _pair(values, "000333-2025FY")
    recovery = filing.baseline.recovery
    statements = []
    for statement in recovery.statements:
        rows = []
        for row in statement.rows:
            if row.id == new.row.row_id:
                slots = list(row.value_word_ids)
                slots[new.row.slot], slots[old.row.slot] = slots[old.row.slot], slots[new.row.slot]
                row = row.model_copy(update={"value_word_ids": tuple(slots)})
            rows.append(row)
        statements.append(statement.model_copy(update={"rows": tuple(rows)}))
    changed = filing.model_copy(update={"baseline": filing.baseline.model_copy(update={
        "recovery": recovery.model_copy(update={"statements": tuple(statements)})})})
    target = next(v for v in project_filing(changed) if v.observation_id == new.observation_id)
    assert isinstance(target, UnresolvedValue)
    assert any("row_structure_unproven" in reason for reason in target.reasons)


def test_continuation_lane_must_equal_the_actual_previous_and_target_grids(filings, values):
    filing = filings["600690-2025FY"]
    _, current = _pair(values, metric="parent_profit")
    segment = next(s for s in filing.segments if s.id == current.row.segment_id)
    lanes = tuple(lane.model_copy(update={"source_slots": lane.target_slots}) if lane.role == "value" else lane
                  for lane in segment.lanes)
    changed = filing.model_copy(update={"segments": (segment.model_copy(update={"lanes": lanes}),)})
    target = next(v for v in project_filing(changed) if v.observation_id == current.observation_id)
    assert isinstance(target, UnresolvedValue)
    assert any("row_structure_unproven" in reason for reason in target.reasons)


def test_generated_real_pdf_continuation_projection_remains_pure_and_preserves_missing_slots(tmp_path):
    _, baseline = sample_filing(tmp_path, missing=True)
    filing = derive_continuations(baseline)
    before = filing.model_dump_json()
    projected = project_filing(filing)
    assert len(projected) == len(filing.observations)
    targets = [v for v in projected if isinstance(v, BoundValue) and v.row.kind == "continuation"]
    assert len(targets) == 1 and targets[0].amount_cny == Decimal("90")
    assert targets[0].interval.start.year == 2024
    assert filing.model_dump_json() == before


@pytest.mark.parametrize("field,value", [
    ("amount_cny", Decimal("Infinity")), ("original_decimal", None), ("value_state", "dash"),
])
def test_bound_dto_requires_finite_numeric_amount_and_original_value(field, value):
    _, valid = _synthetic_pair()
    with pytest.raises(ValueError):
        BoundValue.model_validate({**valid.model_dump(), field: value})
