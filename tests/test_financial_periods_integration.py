"""Boundary integration with mocked PDF capture, not real-PDF extraction tests."""

import hashlib
import json
from datetime import date
from decimal import Decimal

import pytest
from test_financial_context_integration import (
    LEGACY_FIXTURE_BUNDLE_SHA256,
    replace_frozen_pages,
    write_json,
)
from test_financial_context_integration import frozen_collection as frozen_collection
from test_financial_context_integration import statement_collection as statement_collection

from viewpoint_archive import financial_facts as facts
from viewpoint_archive._financial_pdf import CapturedPage, Table, _identity, _region

V2_BEFORE_PERIODS_SHA256 = "5739f58f51e57ff8c3573492013d04962b565f94b69855a85098d9974a7087da"


def replace_regions(pack, replacements):
    pages = []
    for page in pack.pages:
        by_old_id = {}
        regions = []
        for region in page.regions:
            if region.id in replacements:
                fields = {**region.model_dump(exclude={"id"}), "exact_text": replacements[region.id]}
                changed = _region(pack.pdf_sha256, pack.recipe, **fields)
                by_old_id[region.id] = changed.id
                regions.append(changed)
            else:
                regions.append(region)
        tables = tuple(table.model_copy(update={"grid": tuple(
            tuple(by_old_id.get(identifier, identifier) for identifier in row) for row in table.grid
        )}) for table in page.tables)
        pages.append(page.model_copy(update={"regions": tuple(regions), "tables": tables}))
    return pack.model_copy(update={"pages": tuple(pages)})


@pytest.fixture
def half_year_collection(statement_collection, monkeypatch):
    root, item, pack, ids, _ = statement_collection
    item = replace_frozen_pages(root, item, [
        "合并及公司利润表 编制单位：海尔智家股份有限公司 单位：人民币千元 "
        "2026年半年度 2025年半年度 营业收入 净利润",
        "释义 报告期 指 2026年1月1日至2026年6月30日",
    ])
    replacements = {ids[f"period-{i}"]: "2026年半年度" if i % 2 == 0 else "2025年半年度"
                    for i in range(4)}
    pack = replace_regions(pack, replacements)
    table_fields = {"physical_page": 2, "bbox": (10.0, 100.0, 500.0, 130.0)}
    table_id = _identity("table", pack.pdf_sha256, pack.recipe, table_fields)
    definition = []
    for text, box in [
        ("报告期", (10.0, 100.0, 100.0, 130.0)),
        ("指", (100.0, 100.0, 150.0, 130.0)),
        ("2026年1月1日至2026年6月30日", (150.0, 100.0, 500.0, 130.0)),
    ]:
        definition.append(_region(pack.pdf_sha256, pack.recipe, physical_page=2, bbox=box,
                                  table_id=table_id, kind="cell", exact_text=text))
    definition_line = _region(pack.pdf_sha256, pack.recipe, physical_page=2,
                              bbox=(10.0, 105.0, 500.0, 117.0), table_id=None, kind="line",
                              exact_text="报告期 指 2026年1月1日至2026年6月30日")
    heading = _region(pack.pdf_sha256, pack.recipe, physical_page=2,
                      bbox=(10.0, 50.0, 100.0, 65.0), table_id=None, kind="line", exact_text="释义")
    table = Table(id=table_id, **table_fields, grid=(tuple(r.id for r in definition),))
    page = CapturedPage(physical_page=2, width=600, height=800, rotation=0, state="text",
                        tables=(table,), regions=(heading, *definition, definition_line))
    pack = pack.model_copy(update={"pages": (*pack.pages, page)})
    calls = []

    def capture(path, **kwargs):
        calls.append((path, kwargs))
        selected = tuple(p for p in pack.pages if p.physical_page in kwargs["pages"])
        return pack.model_copy(update={"pages": selected})

    monkeypatch.setattr(facts, "capture_pdf", capture)
    return root, item, pack, ids, calls


def period_batch(case):
    batch = facts.extract_financial_facts(case[0], rules="v3")
    assert batch.schema_version == "financial-facts-v3"
    assert batch.binding_version == "source-periods-v3"
    assert batch.base_interpreter == "source-context-v2"
    assert batch.filings[0].failure is None
    rows = {row.base.value_evidence: row for row in batch.filings[0].observations}
    assert rows[case[3]["value-0"]].meaning.state == "mechanically_bound"
    assert rows[case[3]["value-1"]].meaning.state == "unresolved"
    return batch, rows


def with_row(batch, original, changed):
    filing = batch.filings[0]
    observations = tuple(changed if row.id == original.id else row for row in filing.observations)
    return batch.model_copy(update={"filings": (filing.model_copy(update={"observations": observations}),)})


def test_v2_keeps_pre_periods_bytes_and_exact_load(statement_collection, tmp_path):
    batch = facts.extract_financial_facts(statement_collection[0], rules="v2")
    path = facts.save_fact_bundle(batch, tmp_path / "output")
    before = path.read_bytes()
    loaded = facts.load_fact_bundle(path)
    assert type(loaded) is type(batch)
    assert facts.save_fact_bundle(loaded, path.parent).read_bytes() == before
    assert hashlib.sha256(before).hexdigest() == V2_BEFORE_PERIODS_SHA256


def test_v1_fixed_bytes_are_unchanged_without_a_v2_fixture(frozen_collection, tmp_path):
    batch = facts.extract_financial_facts(frozen_collection[0])
    assert batch == facts.extract_financial_facts(frozen_collection[0], rules="v1")
    path = facts.save_fact_bundle(batch, tmp_path / "output")
    assert hashlib.sha256(path.read_bytes()).hexdigest() == LEGACY_FIXTURE_BUNDLE_SHA256
    restored = facts.load_fact_bundle(path)
    assert restored.schema_version == "financial-facts-v1"
    assert facts.save_fact_bundle(restored, path.parent).read_bytes() == path.read_bytes()


@pytest.mark.parametrize("rules", ["v6", "source-periods-v3", "V3", "", None])
def test_unknown_rules_fail_before_pdf_capture(frozen_collection, rules):
    with pytest.raises(ValueError):
        facts.extract_financial_facts(frozen_collection[0], rules=rules)
    assert frozen_collection[2] == []


def test_v3_definitions_share_one_capture_and_only_current_half_year_binds(half_year_collection, tmp_path):
    _, _, _, ids, calls = half_year_collection
    batch, rows = period_batch(half_year_collection)
    row = rows[ids["value-0"]]
    company = rows[ids["value-2"]]
    assert len(calls) == 1
    assert set(calls[0][1]["pages"]) == {1, 2}
    assert len(calls[0][1]["pages"]) <= 16
    assert row.meaning.interval.start == date(2026, 1, 1)
    assert row.meaning.interval.end == date(2026, 6, 30)
    assert row.meaning.interval.kind == "half_year"
    assert row.base.original_decimal.as_tuple() == Decimal("1234.5600").as_tuple()
    assert row.base.amount_cny == Decimal("1234560.0")
    assert row.base.meaning.scope.value == "consolidated"
    assert company.base.meaning.scope.value == "company"
    assert company.base.original_decimal == Decimal("-503753")
    assert rows[ids["value-1"]].meaning.interval is None
    assert rows[ids["value-3"]].meaning.state == "unresolved"
    assert row.base.human_confirmation == "pending"
    assert batch.filings[0].source.historical_eligibility == "needs_date_review"
    destination = facts.save_fact_bundle(batch, tmp_path / "output")
    payload = json.loads(destination.read_bytes())
    encoded = next(o for o in payload["filings"][0]["observations"] if o["id"] == row.id)
    assert set(encoded) == {"id", "base", "meaning"}
    assert encoded["meaning"]["state"] == "mechanically_bound"
    assert encoded["meaning"]["interval"]["end"] == "2026-06-30"
    assert facts.load_fact_bundle(destination) == batch


def test_v3_source_failure_cannot_carry_observations_or_coverage(half_year_collection):
    root, item, _, _, calls = half_year_collection
    (root / item["pdf_object"]).write_bytes(b"%PDF-1.7\ncorrupted source")
    filing = facts.extract_financial_facts(root, rules="v3").filings[0]
    assert filing.failure
    assert filing.observations == ()
    assert filing.evidence is None
    assert filing.coverage is None
    assert calls == []


def test_period_proof_does_not_clear_an_unrelated_currency_refusal(half_year_collection, monkeypatch):
    root, _, pack, ids, _ = half_year_collection
    replacements = {r.id: r.exact_text.replace("人民币千元", "千元")
                    for p in pack.pages for r in p.regions if "单位：人民币千元" in r.exact_text}
    changed = replace_regions(pack, replacements)
    monkeypatch.setattr(facts, "capture_pdf", lambda *args, **kwargs: changed)
    batch = facts.extract_financial_facts(root, rules="v3")
    row = next(o for o in batch.filings[0].observations if o.base.value_evidence == ids["value-0"])
    assert row.meaning.state == "unresolved"
    assert row.meaning.interval.end == date(2026, 6, 30)
    assert row.base.amount_cny is None
    assert "unit_currency_unresolved" in row.meaning.retained_base_reasons


@pytest.mark.parametrize("change", ["endpoint", "base_amount", "orphan_base", "projection_id"])
def test_v3_save_recomputes_financial_base_and_period(half_year_collection, tmp_path, change):
    batch, rows = period_batch(half_year_collection)
    row = rows[half_year_collection[3]["value-0"]]
    if change == "endpoint":
        interval = row.meaning.interval.model_copy(update={"end": date(2026, 12, 31)})
        changed = row.model_copy(update={"meaning": row.meaning.model_copy(update={"interval": interval})})
    elif change == "base_amount":
        changed = row.model_copy(update={"base": row.base.model_copy(update={"amount_cny": Decimal("999")})})
    elif change == "orphan_base":
        changed = row.model_copy(update={"base": row.base.model_copy(update={"value_evidence": "orphan"})})
    else:
        changed = row.model_copy(update={"id": "not-derived"})
    with pytest.raises(ValueError):
        facts.save_fact_bundle(with_row(batch, row, changed), tmp_path / "output")
    assert not (tmp_path / "output").exists()


@pytest.mark.parametrize("change", ["attempted", "omitted", "omitted_definitions"])
def test_v3_save_rejects_plan_inconsistent_with_captured_evidence(half_year_collection, tmp_path, change):
    batch, _ = period_batch(half_year_collection)
    filing = batch.filings[0]
    plan = filing.coverage.plan
    if change == "attempted":
        plan = plan.model_copy(update={"attempted": (1,)})
    elif change == "omitted":
        plan = plan.model_copy(update={"omitted": (2,)})
    else:
        plan = plan.model_copy(update={"omitted_definitions": (2,)})
    coverage = filing.coverage.model_copy(update={"plan": plan})
    changed = batch.model_copy(update={"filings": (filing.model_copy(update={"coverage": coverage}),)})
    with pytest.raises(ValueError):
        facts.save_fact_bundle(changed, tmp_path / "output")
    assert not (tmp_path / "output").exists()


def test_v3_save_rejects_failure_with_orphan_rows(half_year_collection, tmp_path):
    batch, _ = period_batch(half_year_collection)
    filing = batch.filings[0].model_copy(update={"evidence": None, "coverage": None, "failure": "failed"})
    with pytest.raises(ValueError):
        facts.save_fact_bundle(batch.model_copy(update={"filings": (filing,)}), tmp_path / "output")


@pytest.mark.parametrize("pair", [
    ("financial-facts-v2", "source-periods-v3"),
    ("financial-facts-v3", "source-context-v2"),
    ("financial-facts-v4", "source-periods-v3"),
    ("financial-facts-v3", "unknown"),
])
def test_load_rejects_cross_version_and_unknown_pairs(half_year_collection, tmp_path, pair):
    batch, _ = period_batch(half_year_collection)
    fields = batch.model_dump(mode="json")
    fields.update(schema_version=pair[0], binding_version=pair[1])
    path = tmp_path / "untrusted.json"
    write_json(path, fields)
    with pytest.raises(ValueError):
        facts.load_fact_bundle(path)


def test_load_does_not_default_a_missing_binding_version(half_year_collection, tmp_path):
    batch, _ = period_batch(half_year_collection)
    fields = batch.model_dump(mode="json")
    del fields["binding_version"]
    path = tmp_path / "missing-version.json"
    write_json(path, fields)
    with pytest.raises(ValueError):
        facts.load_fact_bundle(path)


@pytest.mark.parametrize("payload", [None, [], [1, 2], "financial-facts-v3", 3])
def test_load_rejects_non_object_json_with_value_error(tmp_path, payload):
    path = tmp_path / "non-object.json"
    write_json(path, payload)
    with pytest.raises(ValueError):
        facts.load_fact_bundle(path)


@pytest.mark.parametrize("key,value", [
    ("schema_version", []), ("schema_version", {}), ("schema_version", 3),
    ("binding_version", []), ("binding_version", {}), ("binding_version", None),
])
def test_load_rejects_non_string_versions_without_indexing_them(tmp_path, key, value):
    fields = {"schema_version": "financial-facts-v3", "binding_version": "source-periods-v3"}
    fields[key] = value
    path = tmp_path / "bad-version-type.json"
    write_json(path, fields)
    with pytest.raises(ValueError):
        facts.load_fact_bundle(path)


def test_load_recomputes_instead_of_trusting_serialized_state(half_year_collection, tmp_path):
    batch, rows = period_batch(half_year_collection)
    prior = rows[half_year_collection[3]["value-1"]]
    fields = batch.model_dump(mode="json")
    payload = next(o for o in fields["filings"][0]["observations"] if o["id"] == prior.id)
    payload["meaning"]["state"] = "mechanically_bound"
    path = tmp_path / "promoted-prior-year.json"
    write_json(path, fields)
    with pytest.raises(ValueError):
        facts.load_fact_bundle(path)


def test_v3_replay_uses_original_snapshot_and_all_definition_pages(half_year_collection):
    root, _, _, ids, calls = half_year_collection
    batch, rows = period_batch(half_year_collection)
    write_json(root / "latest.json", {"snapshot": "snapshots/later.json", "sha256": "0" * 64})
    result = facts.replay_binding(root, batch, observation_id=rows[ids["value-0"]].id)
    assert result.status == "matches"
    assert len(calls) == 2
    assert set(calls[-1][1]["pages"]) == {1, 2}
    assert rows[ids["value-0"]].base.human_confirmation == "pending"


def test_v3_replay_rejects_changed_source_before_pdf_capture(half_year_collection):
    root, item, _, ids, calls = half_year_collection
    batch, rows = period_batch(half_year_collection)
    (root / item["pdf_object"]).write_bytes(b"%PDF-1.7\nchanged bytes")
    result = facts.replay_binding(root, batch, observation_id=rows[ids["value-0"]].id)
    assert result.status == "mismatch"
    assert len(calls) == 1


def test_v3_replay_rejects_new_competing_definition_outside_selected_proof(
    half_year_collection, monkeypatch,
):
    root, _, pack, ids, _ = half_year_collection
    batch, rows = period_batch(half_year_collection)
    page = pack.pages[1]
    conflict = _region(pack.pdf_sha256, pack.recipe, physical_page=2,
                       bbox=(10.0, 180.0, 500.0, 195.0), table_id=None, kind="line",
                       exact_text="报告期 指 2026年1月1日至2026年5月31日")
    page = page.model_copy(update={"regions": (*page.regions, conflict)})
    changed = pack.model_copy(update={"pages": (pack.pages[0], page)})
    monkeypatch.setattr(facts, "capture_pdf", lambda *args, **kwargs: changed)
    result = facts.replay_binding(root, batch, observation_id=rows[ids["value-0"]].id)
    assert result.status == "mismatch"


def test_first_extract_rejects_complete_competing_report_period_with_different_kind(
    half_year_collection, monkeypatch,
):
    root, _, pack, ids, _ = half_year_collection
    page = pack.pages[1]
    conflicting_term = _region(pack.pdf_sha256, pack.recipe, physical_page=2,
                               bbox=(10.0, 180.0, 500.0, 195.0), table_id=None, kind="line",
                               exact_text="报告期 指 2026年1月1日至2026年5月31日")
    page = page.model_copy(update={"regions": (*page.regions, conflicting_term)})
    changed = pack.model_copy(update={"pages": (pack.pages[0], page)})
    monkeypatch.setattr(facts, "capture_pdf", lambda *args, **kwargs: changed)
    batch = facts.extract_financial_facts(root, rules="v3")
    assert batch.filings[0].failure is None
    rows = {row.base.value_evidence: row for row in batch.filings[0].observations}
    for name in ("value-0", "value-2"):
        assert rows[ids[name]].meaning.state == "unresolved"


def test_v3_replay_rejects_self_consistent_forged_definition(half_year_collection):
    from viewpoint_archive._financial_periods import derive_period_projection

    root, _, pack, ids, _ = half_year_collection
    batch, _ = period_batch(half_year_collection)
    replacements = {r.id: r.exact_text.replace("6月30日", "5月31日")
                    for p in pack.pages for r in p.regions if "6月30日" in r.exact_text}
    changed = replace_regions(pack, replacements)
    filing = batch.filings[0]
    derived = derive_period_projection(changed, filing.coverage.plan)
    forged_filing = filing.model_copy(update={"evidence": changed, "observations": derived})
    forged = batch.model_copy(update={"filings": (forged_filing,)})
    target = next(o for o in derived if o.base.value_evidence == ids["value-0"])
    result = facts.replay_binding(root, forged, observation_id=target.id)
    assert result.status == "mismatch"


def test_v3_replay_replans_instead_of_trusting_self_reported_discovery(half_year_collection):
    from viewpoint_archive._financial_periods import derive_period_projection

    root, _, _, ids, _ = half_year_collection
    batch, _ = period_batch(half_year_collection)
    filing = batch.filings[0]
    plan = filing.coverage.plan
    forged_plan = plan.model_copy(update={"discovered": tuple(sorted((*plan.discovered, 999))),
                                          "omitted": tuple(sorted((*plan.omitted, 999)))})
    derived = derive_period_projection(filing.evidence, forged_plan)
    coverage = filing.coverage.model_copy(update={"plan": forged_plan})
    changed_filing = filing.model_copy(update={"coverage": coverage, "observations": derived})
    changed = batch.model_copy(update={"filings": (changed_filing,)})
    target = next(o for o in derived if o.base.value_evidence == ids["value-0"])
    result = facts.replay_binding(root, changed, observation_id=target.id)
    assert result.status == "mismatch"
