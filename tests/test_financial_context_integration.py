import hashlib
import json
from datetime import date
from decimal import Decimal

import pytest
from test_financial_facts import evidence, write_json
from test_financial_facts import frozen_collection as frozen_collection

from viewpoint_archive import financial_facts as facts
from viewpoint_archive._financial_pdf import _region
from viewpoint_archive.domain import Document, Page, text_digest

LEGACY_FIXTURE_BUNDLE_SHA256 = "1c686c0555046c4289c6559d4ee0712b1929274a11863306c406e24a4c05bd74"


def replace_frozen_pages(root, item, texts):
    document = Document.model_validate_json((root / item["text_object"]).read_bytes())
    pages = [Page(number=i, text=text, status="text") for i, text in enumerate(texts, 1)]
    document = document.model_copy(update={"pages": pages, "text_sha256": text_digest(pages)})
    content = document.model_dump_json().encode("utf-8")
    item = {**item, "text_object": f"objects/{hashlib.sha256(content).hexdigest()}.json"}
    (root / item["text_object"]).write_bytes(content)
    snapshot_path = root / "snapshots/20261015T000000Z-test.json"
    snapshot = json.loads(snapshot_path.read_text(encoding="utf-8"))
    manifest = json.dumps({"items": [item]}, ensure_ascii=False).encode("utf-8")
    manifest_object = f"objects/{hashlib.sha256(manifest).hexdigest()}.json"
    (root / manifest_object).write_bytes(manifest)
    snapshot.update(materials=[item], manifest_object=manifest_object)
    write_json(snapshot_path, snapshot)
    write_json(root / "latest.json", {"snapshot": "snapshots/20261015T000000Z-test.json",
                                      "sha256": hashlib.sha256(snapshot_path.read_bytes()).hexdigest()})
    return item


@pytest.fixture
def statement_collection(frozen_collection, monkeypatch):
    root, item, _, _ = frozen_collection
    item = replace_frozen_pages(root, item, [
        "海尔智家 2026年第一季度报告\n主要会计数据\n合并及公司利润表\n2026年1-3月\n营业收入 净利润",
    ])
    digest = hashlib.sha256((root / item["pdf_object"]).read_bytes()).hexdigest()
    cells = []
    values = ("1,234.5600", "1,100.0000", "(503,753)", "245,043")
    for i in range(4):
        left, right = 200.0 + i * 70, 270.0 + i * 70
        cells.extend([
            (f"period-{i}", "2026年1-3月" if i % 2 == 0 else "2025年1-3月",
             (left, 100.0, right, 120.0)),
            (f"scope-{i}", "合并" if i < 2 else "公司", (left, 120.0, right, 140.0)),
            (f"value-{i}", values[i], (left, 140.0, right, 160.0)),
        ])
    cells.append(("label", "营业收入", (10.0, 140.0, 200.0, 160.0)))
    pack, identifiers = evidence(cells, digest=digest, lines=(
        "合并及公司利润表", "编制单位：海尔智家股份有限公司 单位：人民币千元",
    ))
    page = pack.pages[0]
    grid = (
        (None, *(identifiers[f"period-{i}"] for i in range(4))),
        (None, *(identifiers[f"scope-{i}"] for i in range(4))),
        (identifiers["label"], *(identifiers[f"value-{i}"] for i in range(4))),
    )
    table = page.tables[0].model_copy(update={"grid": grid})
    pack = pack.model_copy(update={"pages": (page.model_copy(update={"tables": (table,)}),)})
    calls = []

    def capture(path, **kwargs):
        calls.append((path, kwargs))
        return pack

    monkeypatch.setattr(facts, "capture_pdf", capture)
    return root, item, pack, identifiers, calls


@pytest.fixture
def summary_collection(frozen_collection, monkeypatch):
    root, item, _, _ = frozen_collection
    item = replace_frozen_pages(root, item, [
        "海尔智家 主要财务数据\n（一）主要会计数据和财务指标\n单位：元 币种：人民币",
        "项目 本报告期 年初至报告期末 上年同期\n营业收入\n归属于上市公司股东的净利润\n"
        "归属于上市公司股东的扣除非经常性损益的净利润\n经营活动产生的现金流量净额",
    ])
    digest = hashlib.sha256((root / item["pdf_object"]).read_bytes()).hexdigest()
    labels = ("营业收入", "归属于上市公司股东的净利润",
              "归属于上市公司股东的扣除非经常性损益的净利润", "经营活动产生的现金流量净额")
    cells = [("item", "项目", (10.0, 100.0, 200.0, 120.0)),
             ("current-period", "本报告期", (200.0, 100.0, 290.0, 120.0)),
             ("ytd-period", "年初至报告期末", (290.0, 100.0, 380.0, 120.0)),
             ("prior-period", "上年同期", (380.0, 100.0, 470.0, 120.0))]
    for index, label in enumerate(labels):
        top, bottom = 120.0 + index * 20, 140.0 + index * 20
        cells.extend([
            (f"label-{index}", label, (10.0, top, 200.0, bottom)),
            (f"current-{index}", "不适用" if index == 3 else "1,234.56", (200.0, top, 290.0, bottom)),
            (f"ytd-{index}", "4,567.89", (290.0, top, 380.0, bottom)),
            (f"prior-{index}", "4,000.00", (380.0, top, 470.0, bottom)),
        ])
    pack, ids = evidence(cells, lines=(), previous_unit="单位：元 币种：人民币", digest=digest)
    first, second = pack.pages
    section = _region(digest, pack.recipe, physical_page=1, bbox=(10.0, 690.0, 490.0, 710.0),
                      table_id=None, kind="line", exact_text="（一）主要会计数据和财务指标")
    first = first.model_copy(update={"regions": (section, *first.regions)})
    grid = [(ids["item"], ids["current-period"], ids["ytd-period"], ids["prior-period"])]
    grid.extend((ids[f"label-{i}"], ids[f"current-{i}"], ids[f"ytd-{i}"], ids[f"prior-{i}"])
                for i in range(4))
    table = second.tables[0].model_copy(update={"grid": tuple(grid)})
    second = second.model_copy(update={"tables": (table,)})
    pack = pack.model_copy(update={"pages": (first, second)})
    monkeypatch.setattr(facts, "capture_pdf", lambda *args, **kwargs: pack)
    return root, item, pack, ids


def get_bound_batch(statement_collection):
    root, _, _, _, _ = statement_collection
    batch = facts.extract_financial_facts(root, rules="v2")
    assert batch.schema_version == "financial-facts-v2"
    assert batch.filings[0].failure is None
    assert len(batch.filings[0].observations) == 4
    assert all(o.meaning.state == "mechanically_bound" for o in batch.filings[0].observations)
    return batch


def replace_observation(batch, changed):
    filing = batch.filings[0]
    observations = (changed, *filing.observations[1:])
    return batch.model_copy(update={"filings": (filing.model_copy(update={"observations": observations}),)})


def test_default_v1_serialization_matches_recorded_pre_v2_bytes(frozen_collection, tmp_path):
    root, _, _, _ = frozen_collection
    implicit = facts.extract_financial_facts(root)
    explicit = facts.extract_financial_facts(root, rules="v1")
    assert implicit == explicit
    destination = facts.save_fact_bundle(implicit, tmp_path / "output")
    original = destination.read_bytes()
    assert hashlib.sha256(original).hexdigest() == LEGACY_FIXTURE_BUNDLE_SHA256
    restored = facts.FactBatch.model_validate_json(original)
    assert facts.save_fact_bundle(restored, destination.parent) == destination
    assert destination.read_bytes() == original


@pytest.mark.parametrize("rules", ["", "v0", "v6", None, True])
def test_invalid_rules_are_rejected_before_source_capture(frozen_collection, rules):
    root, _, calls, _ = frozen_collection
    with pytest.raises(ValueError):
        facts.extract_financial_facts(root, rules=rules)
    assert calls == []


def test_v2_source_failure_has_no_observations_or_coverage(statement_collection):
    root, item, _, _, calls = statement_collection
    (root / item["pdf_object"]).write_bytes(b"%PDF-1.7\nchanged source")
    batch = facts.extract_financial_facts(root, rules="v2")
    filing = batch.filings[0]
    assert filing.failure
    assert filing.evidence is None
    assert filing.observations == ()
    assert filing.coverage is None
    assert calls == []


def test_v2_retains_scope_period_decimal_and_pending_qualification(statement_collection, tmp_path):
    batch = get_bound_batch(statement_collection)
    filing = batch.filings[0]
    rows = {o.value_evidence: o for o in filing.observations}
    ids = statement_collection[3]
    consolidated = rows[ids["value-0"]]
    company = rows[ids["value-2"]]
    assert consolidated.original_decimal.as_tuple() == Decimal("1234.5600").as_tuple()
    assert consolidated.amount_cny == Decimal("1234560.0")
    assert consolidated.meaning.period.start == date(2026, 1, 1)
    assert consolidated.meaning.period.end == date(2026, 3, 31)
    assert consolidated.meaning.scope.value == "consolidated"
    assert company.meaning.scope.value == "company"
    assert company.original_decimal == Decimal("-503753")
    assert company.amount_cny == Decimal("-503753000")
    assert consolidated.meaning.presentation.adjustment == "not_stated"
    assert all(o.human_confirmation == "pending" for o in filing.observations)
    assert filing.source.historical_eligibility == "needs_date_review"
    path = facts.save_fact_bundle(batch, tmp_path / "output")
    saved_bytes = path.read_bytes()
    assert facts.save_fact_bundle(batch, path.parent) == path
    assert path.read_bytes() == saved_bytes


@pytest.mark.parametrize("change", ["amount", "period", "scope", "adjustment", "orphan"])
def test_v2_save_rederives_instead_of_trusting_submitted_meaning(statement_collection, tmp_path, change):
    batch = get_bound_batch(statement_collection)
    row = batch.filings[0].observations[0]
    if change == "amount":
        row = row.model_copy(update={"amount_cny": Decimal("999")})
    elif change == "period":
        period = row.meaning.period.model_copy(update={"end": date(2026, 12, 31)})
        row = row.model_copy(update={"meaning": row.meaning.model_copy(update={"period": period})})
    elif change == "scope":
        scope = row.meaning.scope.model_copy(update={"value": "company"})
        row = row.model_copy(update={"meaning": row.meaning.model_copy(update={"scope": scope})})
    elif change == "adjustment":
        presentation = row.meaning.presentation.model_copy(update={"adjustment": "unadjusted"})
        row = row.model_copy(update={"meaning": row.meaning.model_copy(update={"presentation": presentation})})
    else:
        row = row.model_copy(update={"value_evidence": "region-not-in-source-evidence"})
    modified = replace_observation(batch, row)
    with pytest.raises(ValueError):
        facts.save_fact_bundle(modified, tmp_path / "output")
    assert not (tmp_path / "output").exists()


def test_v2_save_rejects_failed_filing_with_orphan_observations(statement_collection, tmp_path):
    batch = get_bound_batch(statement_collection)
    filing = batch.filings[0].model_copy(update={"evidence": None, "coverage": None, "failure": "source failed"})
    modified = batch.model_copy(update={"filings": (filing,)})
    with pytest.raises(ValueError):
        facts.save_fact_bundle(modified, tmp_path / "output")
    assert not (tmp_path / "output").exists()


def test_v2_save_rejects_duplicate_observation_not_generated_by_engine(statement_collection, tmp_path):
    batch = get_bound_batch(statement_collection)
    filing = batch.filings[0]
    duplicate = filing.observations[0].model_copy(update={"id": "unjustified-duplicate"})
    filing = filing.model_copy(update={"observations": (*filing.observations, duplicate)})
    modified = batch.model_copy(update={"filings": (filing,)})
    with pytest.raises(ValueError):
        facts.save_fact_bundle(modified, tmp_path / "output")
    assert not (tmp_path / "output").exists()


def test_v2_mechanically_bound_type_requires_a_finite_numeric_amount(statement_collection):
    row = get_bound_batch(statement_collection).filings[0].observations[0]
    for update in ({"value_state": "blank", "original_decimal": None, "amount_cny": None},
                   {"amount_cny": Decimal("Infinity")}, {"amount_cny": None}):
        fields = row.model_dump()
        fields.update(update)
        with pytest.raises(ValueError):
            type(row).model_validate(fields)


def test_v2_schema_pair_cannot_be_relabelled_to_v1(statement_collection, tmp_path):
    batch = get_bound_batch(statement_collection)
    modified = batch.model_copy(update={"schema_version": "financial-facts-v1"})
    with pytest.raises(ValueError):
        facts.save_fact_bundle(modified, tmp_path / "output")


def test_v2_binding_replay_uses_saved_snapshot_when_latest_advances(statement_collection):
    root, _, _, _, calls = statement_collection
    batch = get_bound_batch(statement_collection)
    write_json(root / "latest.json", {"snapshot": "snapshots/later.json", "sha256": "0" * 64})
    row = batch.filings[0].observations[0]
    result = facts.replay_binding(root, batch, observation_id=row.id)
    assert result.status == "matches"
    assert len(calls) == 2
    assert calls[-1][1]["pages"] == tuple(p.physical_page for p in batch.filings[0].evidence.pages)
    assert row.human_confirmation == "pending"
    assert batch.filings[0].source.historical_eligibility == "needs_date_review"


def test_v2_binding_replay_rejects_changed_original_before_recapture(statement_collection):
    root, item, _, _, calls = statement_collection
    batch = get_bound_batch(statement_collection)
    (root / item["pdf_object"]).write_bytes(b"%PDF-1.7\nchanged source")
    result = facts.replay_binding(root, batch, observation_id=batch.filings[0].observations[0].id)
    assert result.status == "mismatch"
    assert len(calls) == 1


def test_v2_binding_replay_rejects_omitted_page_content_even_if_financial_cells_match(
    statement_collection, monkeypatch,
):
    root, _, pack, _, _ = statement_collection
    batch = get_bound_batch(statement_collection)
    page = pack.pages[0]
    added = _region(pack.pdf_sha256, pack.recipe, physical_page=1, bbox=(10.0, 40.0, 490.0, 50.0),
                    table_id=None, kind="line", exact_text="新的正文边界，不能从已保存证据中省略")
    page = page.model_copy(update={"regions": (added, *page.regions)})
    changed = pack.model_copy(update={"pages": (page,)})
    monkeypatch.setattr(facts, "capture_pdf", lambda *args, **kwargs: changed)
    result = facts.replay_binding(root, batch, observation_id=batch.filings[0].observations[0].id)
    assert result.status == "mismatch"


def test_v2_binding_replay_rejects_forged_self_consistent_region_ids(statement_collection):
    from viewpoint_archive._financial_context import derive_context

    root, _, pack, _, _ = statement_collection
    batch = get_bound_batch(statement_collection)
    fresh_page = pack.pages[0]
    altered_regions = []
    replacements = {}
    for region in fresh_page.regions:
        if region.exact_text == "1,234.5600":
            altered = _region(pack.pdf_sha256, pack.recipe,
                              **{**region.model_dump(exclude={"id"}), "exact_text": "9,999.0000"})
            replacements[region.id] = altered.id
            altered_regions.append(altered)
        else:
            altered_regions.append(region)
    tables = tuple(t.model_copy(update={"grid": tuple(
        tuple(replacements.get(identifier, identifier) for identifier in row) for row in t.grid
    )}) for t in fresh_page.tables)
    changed = pack.model_copy(update={"pages": (fresh_page.model_copy(update={
        "regions": tuple(altered_regions), "tables": tables,
    }),)})
    derived = derive_context(changed)
    filing = batch.filings[0].model_copy(update={"evidence": changed, "observations": derived})
    forged = batch.model_copy(update={"filings": (filing,)})
    target = next(o for o in derived if o.value_evidence in replacements.values())
    result = facts.replay_binding(root, forged, observation_id=target.id)
    assert result.status == "mismatch"


def test_v2_region_replay_still_uses_frozen_source_owner(statement_collection, monkeypatch):
    root, _, _, _, _ = statement_collection
    batch = get_bound_batch(statement_collection)
    write_json(root / "latest.json", {"snapshot": "snapshots/later.json", "sha256": "0" * 64})
    monkeypatch.setattr(facts, "replay_pdf_region", lambda *args, **kwargs: (True, "source-checked fixture"))
    row = batch.filings[0].observations[0]
    result = facts.replay_evidence(root, batch, evidence_id=row.value_evidence)
    assert result.status == "matches"


def test_v2_cross_page_summary_unit_does_not_invent_period_or_scope(summary_collection):
    root, _, _, ids = summary_collection
    batch = facts.extract_financial_facts(root, rules="v2")
    filing = batch.filings[0]
    assert filing.failure is None
    row = next(o for o in filing.observations if o.value_evidence == ids["ytd-0"])
    assert row.meaning.state == "unresolved"
    assert row.meaning.period is None
    assert row.meaning.scope is None
    assert row.meaning.unit.rule == "open_summary_to_first_table_v2"
    assert row.meaning.unit.physical_pages == (1, 2)
    assert row.amount_cny == Decimal("4567.89")


def test_v2_cross_page_proof_replay_checks_new_content_after_declaration(summary_collection, monkeypatch):
    root, _, pack, ids = summary_collection
    batch = facts.extract_financial_facts(root, rules="v2")
    filing = batch.filings[0]
    row = next(o for o in filing.observations if o.value_evidence == ids["ytd-0"])
    assert row.meaning.unit.rule == "open_summary_to_first_table_v2"
    declaring_page = pack.pages[0]
    boundary = _region(pack.pdf_sha256, pack.recipe, physical_page=1,
                       bbox=(10.0, 760.0, 490.0, 780.0), table_id=None, kind="line",
                       exact_text="二、其他表格 单位：千元")
    changed_page = declaring_page.model_copy(update={"regions": (*declaring_page.regions, boundary)})
    changed = pack.model_copy(update={"pages": (changed_page, pack.pages[1])})
    monkeypatch.setattr(facts, "capture_pdf", lambda *args, **kwargs: changed)
    result = facts.replay_binding(root, batch, observation_id=row.id)
    assert result.status == "mismatch"
