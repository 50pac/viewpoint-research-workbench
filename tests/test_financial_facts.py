import hashlib
import json
from decimal import Decimal, localcontext

import pytest

from viewpoint_archive import financial_facts as facts
from viewpoint_archive._financial_pdf import (
    CapturedPage,
    PdfEvidence,
    Table,
    _identity,
    _recipe,
    _region,
)
from viewpoint_archive.domain import Document, DocumentMeta, Page, text_digest


def evidence(cells, *, lines=("单位：元 币种：人民币",), previous_unit=None, digest="a" * 64):
    recipe = _recipe()
    number = 2 if previous_unit is not None else 1
    table_fields = {"physical_page": number, "bbox": (10.0, 100.0, 500.0, 300.0)}
    table_id = _identity("table", digest, recipe, table_fields)
    regions = []
    identifiers = {}
    for name, text, box in cells:
        region = _region(digest, recipe, physical_page=number, bbox=box,
                         table_id=table_id, kind="cell", exact_text=text)
        regions.append(region)
        identifiers[name] = region.id
    for index, text in enumerate(lines):
        region = _region(digest, recipe, physical_page=number,
                         bbox=(10.0, 60.0 + index * 12, 490.0, 70.0 + index * 12),
                         table_id=None, kind="line", exact_text=text)
        regions.append(region)
        identifiers[f"unit-{index}"] = region.id
    table = Table(id=table_id, **table_fields, grid=(tuple(identifiers[name] for name, _, _ in cells),))
    page = CapturedPage(physical_page=number, width=600, height=800, rotation=0,
                        state="text", tables=(table,), regions=tuple(regions))
    pages = []
    if previous_unit is not None:
        region = _region(digest, recipe, physical_page=1, bbox=(10.0, 720.0, 490.0, 740.0),
                         table_id=None, kind="line", exact_text=previous_unit)
        identifiers["previous-unit"] = region.id
        pages.append(CapturedPage(physical_page=1, width=600, height=800, rotation=0,
                                  state="text", tables=(), regions=(region,)))
    pages.append(page)
    return PdfEvidence(pdf_sha256=digest, recipe=recipe, pages=tuple(pages)), identifiers


def simple_cells(value="1,234.5600", label="营业收入", header="本报告期"):
    return [
        ("header", header, (200.0, 100.0, 300.0, 120.0)),
        ("label", label, (10.0, 120.0, 200.0, 140.0)),
        ("value", value, (200.0, 120.0, 300.0, 140.0)),
    ]


def observations_by_name(pack, identifiers):
    return {name: observation for observation in facts._observations(pack)
            for name, identifier in identifiers.items() if observation.value_evidence == identifier}


@pytest.mark.parametrize("scale,expected", [
    ("元", "1234.5600"), ("千元", "1234560.0"),
    ("万元", "12345600"), ("亿元", "123456000000"),
])
def test_exact_cny_scale_preserves_original_decimal_without_rounding(scale, expected):
    pack, ids = evidence(simple_cells(), lines=(f"单位：{scale} 币种：人民币",))
    observed = observations_by_name(pack, ids)["value"]
    assert observed.original_decimal.as_tuple() == Decimal("1234.5600").as_tuple()
    assert observed.amount_cny == Decimal(expected)
    assert observed.source_scale == scale
    assert observed.unit_evidence == (ids["unit-0"],)
    assert observed.binding == "unresolved"
    assert observed.human_confirmation == "pending"
    assert "period_endpoints_unresolved" in observed.reasons
    assert "scope_unresolved" in observed.reasons


def test_cny_conversion_ignores_decimal_context_precision():
    pack, ids = evidence(simple_cells("123456789012345678901234567890.01"),
                         lines=("单位：亿元 币种：人民币",))
    with localcontext() as context:
        context.prec = 6
        observed = observations_by_name(pack, ids)["value"]
    assert observed.original_decimal == Decimal("123456789012345678901234567890.01")
    assert observed.amount_cny == Decimal("12345678901234567890123456789001000000")


@pytest.mark.parametrize("raw,state,number", [
    ("", "blank", None), ("  ", "blank", None), ("—", "dash", None),
    ("--", "dash", None), ("不\n适用", "not_applicable", None),
    ("0", "numeric", Decimal("0")), ("-0.01", "numeric", Decimal("-0.01")),
    ("1,23.00", "invalid", None), ("NaN", "invalid", None), ("Infinity", "invalid", None),
])
def test_missing_values_are_distinct_from_observed_zero(raw, state, number):
    pack, ids = evidence(simple_cells(raw))
    observed = observations_by_name(pack, ids)["value"]
    assert observed.value_state == state
    assert observed.original_decimal == number
    assert observed.amount_cny == number
    raw_region = next(r for p in pack.pages for r in p.regions if r.id == observed.value_evidence)
    assert raw_region.exact_text == raw


@pytest.mark.parametrize("raw", ["5.71", "5.71%"])
def test_growth_column_cannot_become_a_cny_amount(raw):
    cells = simple_cells("302,346,783,918.30", header="2025年") + [
        ("growth-header", "本期比上年同期增减（%）", (300.0, 100.0, 400.0, 120.0)),
        ("growth", raw, (300.0, 120.0, 400.0, 140.0)),
    ]
    pack, ids = evidence(cells)
    observed = observations_by_name(pack, ids)
    assert observed["value"].amount_cny == Decimal("302346783918.30")
    assert observed["growth"].amount_cny is None
    assert "unsupported_measure" in observed["growth"].reasons


@pytest.mark.parametrize("order", [("调整前", "调整后"), ("调整后", "调整前")])
def test_adjustment_header_path_follows_geometry_in_both_source_orders(order):
    cells = [
        ("year", "2024年", (200.0, 100.0, 400.0, 120.0)),
        ("left-adjustment", order[0], (200.0, 120.0, 300.0, 140.0)),
        ("right-adjustment", order[1], (300.0, 120.0, 400.0, 140.0)),
        ("label", "营业收入", (10.0, 140.0, 200.0, 160.0)),
        ("left", "285,981,225,203.93", (200.0, 140.0, 300.0, 160.0)),
        ("right", "286,015,294,936.52", (300.0, 140.0, 400.0, 160.0)),
    ]
    pack, ids = evidence(cells)
    observed = observations_by_name(pack, ids)
    assert observed["left"].header_path == (ids["year"], ids["left-adjustment"])
    assert observed["right"].header_path == (ids["year"], ids["right-adjustment"])
    assert observed["left"].amount_cny == Decimal("285981225203.93")
    assert observed["right"].amount_cny == Decimal("286015294936.52")
    assert observed["left"].id != observed["right"].id


def test_midea_narrow_header_covers_wide_amount_and_split_label_remains_separate():
    cells = [
        ("header", "本报告期", (240.0, 100.0, 270.0, 120.0)),
        ("label-top", "归属于上市公司股东的扣除非经常性损益的", (10.0, 140.0, 200.0, 160.0)),
        ("label-bottom", "净利润（千元）", (10.0, 160.0, 200.0, 180.0)),
        ("value", "10,961,722", (200.0, 140.0, 300.0, 180.0)),
    ]
    pack, ids = evidence(cells, lines=("币种：人民币 单位：千元",))
    observed = observations_by_name(pack, ids)["value"]
    assert observed.metric_candidate == "parent_profit_ex_nonrecurring"
    assert observed.row_label_evidence == (ids["label-top"], ids["label-bottom"])
    assert observed.header_path == (ids["header"],)
    assert observed.original_decimal == Decimal("10961722")
    assert observed.amount_cny == Decimal("10961722000")


def test_partial_header_overlap_is_unresolved_instead_of_assigned():
    pack, ids = evidence(simple_cells()[:1] + simple_cells()[1:])
    original = pack.pages[0].regions[0]
    bad_header = original.model_copy(update={"bbox": (250.0, 100.0, 350.0, 120.0)})
    page = pack.pages[0].model_copy(update={"regions": (bad_header, *pack.pages[0].regions[1:])})
    pack = pack.model_copy(update={"pages": (page,)})
    observed = observations_by_name(pack, ids)["value"]
    assert observed.header_path == ()
    assert "header_unresolved" in observed.reasons
    assert observed.amount_cny is None


def test_split_label_outside_amount_height_is_not_stolen_from_adjacent_row():
    cells = [
        ("header", "本报告期", (200.0, 100.0, 300.0, 120.0)),
        ("top", "归属于上市公司股东的扣除非经常性损益的", (10.0, 140.0, 200.0, 160.0)),
        ("bottom", "净利润（千元）", (10.0, 160.0, 200.0, 180.0)),
        ("value", "10,961,722", (200.0, 140.0, 300.0, 160.0)),
    ]
    pack, _ = evidence(cells)
    assert facts._observations(pack) == ()


def test_conflicting_row_and_table_scales_keep_original_but_block_cny():
    pack, ids = evidence(simple_cells(label="营业收入（千元）"), lines=("单位：元 币种：人民币",))
    observed = observations_by_name(pack, ids)["value"]
    assert observed.original_decimal == Decimal("1234.5600")
    assert observed.amount_cny is None
    assert observed.source_scale is None
    assert "unit_conflict" in observed.reasons
    assert set(observed.unit_evidence) == {ids["label"], ids["unit-0"]}


def test_row_scale_and_separate_explicit_table_currency_can_establish_cny():
    pack, ids = evidence(simple_cells(label="营业收入（千元）"), lines=("币种：人民币",))
    observed = observations_by_name(pack, ids)["value"]
    assert observed.original_decimal == Decimal("1234.5600")
    assert observed.source_scale == "千元"
    assert observed.amount_cny == Decimal("1234560.0")
    assert set(observed.unit_evidence) == {ids["label"], ids["unit-0"]}


@pytest.mark.parametrize("declaration", ["单位：元", "单位：元 公司人民币业务增长", "单位：元 币种：美元"])
def test_scale_without_explicit_cny_does_not_guess_currency(declaration):
    pack, ids = evidence(simple_cells(), lines=(declaration,))
    observed = observations_by_name(pack, ids)["value"]
    assert observed.original_decimal == Decimal("1234.5600")
    assert observed.source_scale == "元"
    assert observed.amount_cny is None
    assert any(reason.startswith("unit_currency_") for reason in observed.reasons)


def test_preceding_page_unit_is_retained_but_never_automatically_applied():
    pack, ids = evidence(simple_cells(), lines=(), previous_unit="单位：元 币种：人民币")
    observed = observations_by_name(pack, ids)["value"]
    assert observed.original_decimal == Decimal("1234.5600")
    assert observed.amount_cny is None
    assert observed.unit_evidence == ()
    assert observed.unapplied_unit_evidence == (ids["previous-unit"],)
    assert "cross_page_unit_unproven" in observed.reasons


def test_revenue_and_total_revenue_are_distinct_metrics():
    first, first_ids = evidence(simple_cells(label="营业收入"))
    second, second_ids = evidence(simple_cells(label="营业总收入"))
    assert observations_by_name(first, first_ids)["value"].metric_candidate == "revenue"
    assert observations_by_name(second, second_ids)["value"].metric_candidate == "total_revenue"


def test_company_information_table_does_not_create_financial_observations():
    pack, _ = evidence(simple_cells("海尔智家股份有限公司", label="公司的中文名称", header="公司信息"))
    assert facts._observations(pack) == ()


def write_json(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, ensure_ascii=False), encoding="utf-8")


@pytest.fixture
def frozen_collection(tmp_path, monkeypatch):
    root = tmp_path / "collection"
    objects = root / "objects"
    objects.mkdir(parents=True)

    def store(content, suffix="json"):
        digest = hashlib.sha256(content).hexdigest()
        reference = f"objects/{digest}.{suffix}"
        (root / reference).write_bytes(content)
        return reference

    def store_json(value):
        return store(json.dumps(value, ensure_ascii=False).encode("utf-8"))

    pdf = b"%PDF-1.7\nfinancial source fixture\n"
    digest = hashlib.sha256(pdf).hexdigest()
    pdf_object = store(pdf, "pdf")
    pages = [Page(number=1, text="海尔智家 2026年第一季度报告 主要会计数据", status="text")]
    document = Document(id="frozen-financial-test", sha256=digest, text_sha256=text_digest(pages),
                        pages=pages, acquired_at="2026-10-15T00:00:00Z", parser="fixture",
                        meta=DocumentMeta(company="海尔智家", institution="海尔智家股份有限公司",
                                          title="2026年第一季度报告", kind="disclosure", published_at=None))
    text_object = store(document.model_dump_json().encode("utf-8"))
    item = {"id": "600690-2026Q1", "company": "海尔智家", "url": "https://example.invalid/report.pdf",
            "pdf_object": pdf_object, "text_object": text_object, "pdf_integrity": "verified",
            "historical_eligibility": "needs_date_review", "human_confirmation": "pending"}
    manifest_object = store_json({"items": [item.copy()]})
    receipt_object = store_json({"items": {item["id"]: {
        "status": "downloaded", "source_url": item["url"], "sha256": digest}}})
    snapshot = {"materials": [item], "manifest_object": manifest_object, "receipt_object": receipt_object}
    snapshot_path = root / "snapshots/20261015T000000Z-test.json"
    write_json(snapshot_path, snapshot)
    write_json(root / "latest.json", {"snapshot": "snapshots/20261015T000000Z-test.json",
                                      "sha256": hashlib.sha256(snapshot_path.read_bytes()).hexdigest()})
    pack, identifiers = evidence(simple_cells(), digest=digest)
    calls = []

    def capture(path, **kwargs):
        calls.append((path, kwargs))
        return pack

    monkeypatch.setattr(facts, "capture_pdf", capture)
    return root, item, calls, identifiers


def test_collection_source_lineage_preserves_pending_gates(frozen_collection):
    root, item, calls, _ = frozen_collection
    batch = facts.extract_financial_facts(root)
    filing = batch.filings[0]
    assert filing.failure is None
    assert len(calls) == 1
    assert calls[0][0] == root / item["pdf_object"]
    assert filing.source.historical_eligibility == "needs_date_review"
    assert filing.source.identity_confirmation == "pending"
    assert filing.source.text_object == item["text_object"]
    assert filing.observations[0].human_confirmation == "pending"
    assert batch.project_model_calls == 0


def test_damaged_pdf_object_fails_before_pdf_capture(frozen_collection):
    root, item, calls, _ = frozen_collection
    (root / item["pdf_object"]).write_bytes(b"%PDF-1.7\nchanged source")
    filing = facts.extract_financial_facts(root).filings[0]
    assert "散列" in filing.failure
    assert filing.observations == ()
    assert filing.evidence is None
    assert calls == []


@pytest.mark.parametrize("path", ["../outside.json", "snapshots/../../outside.json", "/outside.json"])
def test_unsafe_snapshot_paths_are_rejected_before_pdf_capture(frozen_collection, path):
    root, _, calls, _ = frozen_collection
    write_json(root / "latest.json", {"snapshot": path, "sha256": "0" * 64})
    with pytest.raises(ValueError, match="路径"):
        facts.extract_financial_facts(root)
    assert calls == []


def test_object_traversal_is_rejected_even_when_snapshot_digest_is_valid(frozen_collection):
    root, _, calls, _ = frozen_collection
    snapshot_path = root / "snapshots/20261015T000000Z-test.json"
    snapshot = json.loads(snapshot_path.read_text(encoding="utf-8"))
    snapshot["manifest_object"] = "objects/../outside.json"
    write_json(snapshot_path, snapshot)
    write_json(root / "latest.json", {"snapshot": "snapshots/20261015T000000Z-test.json",
                                      "sha256": hashlib.sha256(snapshot_path.read_bytes()).hexdigest()})
    with pytest.raises(ValueError, match="路径"):
        facts.extract_financial_facts(root)
    assert calls == []


def test_damaged_snapshot_digest_is_rejected_before_pdf_capture(frozen_collection):
    root, _, calls, _ = frozen_collection
    snapshot_path = root / "snapshots/20261015T000000Z-test.json"
    snapshot_path.write_bytes(snapshot_path.read_bytes() + b" ")
    with pytest.raises(ValueError, match="快照散列"):
        facts.extract_financial_facts(root)
    assert calls == []


def test_repeated_save_preserves_existing_file_without_overwriting(frozen_collection, tmp_path):
    root, _, _, _ = frozen_collection
    batch = facts.extract_financial_facts(root)
    output = tmp_path / "output"
    first = facts.save_fact_bundle(batch, output)
    first_bytes = first.read_bytes()
    modified_ns = first.stat().st_mtime_ns
    second = facts.save_fact_bundle(batch, output)
    assert second == first
    assert second.read_bytes() == first_bytes
    assert second.stat().st_mtime_ns == modified_ns
    assert list(output.iterdir()) == [first]
    assert json.loads(first_bytes)["filings"][0]["observations"][0]["original_decimal"] == "1234.5600"


def test_same_named_corrupted_bundle_is_not_overwritten(frozen_collection, tmp_path):
    root, _, _, _ = frozen_collection
    batch = facts.extract_financial_facts(root)
    destination = facts.save_fact_bundle(batch, tmp_path / "output")
    destination.write_bytes(b"preserve this conflicting content")
    with pytest.raises(ValueError, match="不可变候选包"):
        facts.save_fact_bundle(batch, destination.parent)
    assert destination.read_bytes() == b"preserve this conflicting content"
    assert list(destination.parent.iterdir()) == [destination]


def test_modified_derived_amount_cannot_be_saved(frozen_collection, tmp_path):
    root, _, _, _ = frozen_collection
    batch = facts.extract_financial_facts(root)
    filing = batch.filings[0]
    changed = filing.observations[0].model_copy(update={"amount_cny": Decimal("999")})
    modified = batch.model_copy(update={"filings": (filing.model_copy(update={"observations": (changed,)}),)})
    with pytest.raises(ValueError, match="重算"):
        facts.save_fact_bundle(modified, tmp_path / "output")
    assert not (tmp_path / "output").exists()


def test_replay_keeps_frozen_snapshot_when_latest_advances(frozen_collection, monkeypatch):
    root, _, _, ids = frozen_collection
    batch = facts.extract_financial_facts(root)
    write_json(root / "latest.json", {"snapshot": "snapshots/new-snapshot.json", "sha256": "0" * 64})
    monkeypatch.setattr(facts, "replay_pdf_region", lambda *args, **kwargs: (True, "fixture replay"))
    result = facts.replay_evidence(root, batch, evidence_id=ids["value"])
    assert result.status == "matches"
    assert result.detail == "fixture replay"


def test_measure_ancestor_above_period_prevents_growth_amount_normalization():
    cells = [
        ("amount-parent", "金额", (200.0, 100.0, 300.0, 120.0)),
        ("growth-parent", "同比增长率（%）", (300.0, 100.0, 400.0, 120.0)),
        ("amount-year", "2025年", (200.0, 120.0, 300.0, 140.0)),
        ("growth-year", "2025年", (300.0, 120.0, 400.0, 140.0)),
        ("label", "营业收入", (10.0, 140.0, 200.0, 160.0)),
        ("amount", "100.00", (200.0, 140.0, 300.0, 160.0)),
        ("growth", "5.00", (300.0, 140.0, 400.0, 160.0)),
    ]
    pack, ids = evidence(cells, lines=("单位：人民币万元",))
    observed = observations_by_name(pack, ids)
    assert observed["amount"].amount_cny == Decimal("1000000")
    assert observed["growth"].original_decimal == Decimal("5.00")
    assert observed["growth"].amount_cny is None
    assert "unsupported_measure" in observed["growth"].reasons
    assert observed["growth"].header_path == (ids["growth-parent"], ids["growth-year"])


def test_stripped_evidence_cannot_hide_an_orphan_observation_on_save(frozen_collection, tmp_path):
    root, _, _, _ = frozen_collection
    batch = facts.extract_financial_facts(root)
    filing = batch.filings[0]
    changed = filing.observations[0].model_copy(update={"amount_cny": Decimal("999")})
    orphan = filing.model_copy(update={
        "evidence": None, "coverage": None, "observations": (changed,), "failure": None,
    })
    modified = batch.model_copy(update={"filings": (orphan,)})
    output = tmp_path / "output"
    with pytest.raises(ValueError, match="无证据"):
        facts.save_fact_bundle(modified, output)
    assert not output.exists()


def test_partially_overlapping_measure_parent_cannot_authorize_amount_conversion():
    cells = [
        ("growth-parent", "同比增长率（%）", (250.0, 100.0, 350.0, 120.0)),
        ("year", "2025年", (200.0, 120.0, 300.0, 140.0)),
        ("label", "营业收入", (10.0, 140.0, 200.0, 160.0)),
        ("value", "5.00", (200.0, 140.0, 300.0, 160.0)),
    ]
    pack, ids = evidence(cells, lines=("单位：人民币万元",))
    observed = observations_by_name(pack, ids)["value"]
    assert observed.original_decimal == Decimal("5.00")
    assert observed.amount_cny is None
    assert "ambiguous_header" in observed.reasons
