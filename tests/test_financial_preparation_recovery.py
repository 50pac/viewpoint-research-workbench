"""Failed binding stays partial; explicit rechecks append proof without replay drift."""

import copy
import hashlib
import json
from contextlib import closing
from datetime import date
from types import SimpleNamespace

import pytest
from test_archive import SyntheticProvider, finish
from test_filing_intake import setup
from test_financial_dimensions import statement_pdf
from test_financial_workspace import _build_case

from viewpoint_archive.analysis_workflow import _financial_binding_status, verify_preparation_proofs
from viewpoint_archive.archive import RunArchive
from viewpoint_archive.domain import DocumentMeta
from viewpoint_archive.filing_intake import prepare_intake, register_filing
from viewpoint_archive.prepared_ledger import (
    PreparationRulesChanged,
    load_latest_preparation,
    load_preparation,
)


def _files(config):
    return {p: p.read_bytes() for p in
            (config.parent / "outputs/filing-intake-v1/preparations").glob("*.json")}


def _pinned_row(record, preparation, sha256):
    raw = preparation.model_dump(mode="json")
    return {"intake_id": record.id, "source_sha256": record.source_sha256,
            "preparation": raw, "dimensions": raw["dimension_report"] or {},
            "preparation_proof": {"sha256": sha256,
                "path": f"outputs/filing-intake-v1/preparations/{record.id}-{sha256}.json",
                "reading_packet_sha256": raw["reading_packet_sha256"],
                "rules_sha256": (raw["dimension_report"] or {}).get("rules_sha256", "")}}


def _empty_preparer(real_prepare):
    from viewpoint_archive.financial_dimensions import dimension_results

    def empty(*args, **kwargs):
        report = real_prepare(*args, **kwargs)
        return report.model_copy(update={"values": (),
            "dimensions": dimension_results((), report.filing_id),
            "refusals": ("本期主表列头期间证据不足，未猜测原格。",)})

    return empty


def test_failed_request_reuses_complete_reading_and_attempts_binding_once_per_request(tmp_path, monkeypatch):
    from viewpoint_archive import financial_dimensions, pdf_reading

    config, source, meta = setup(tmp_path)
    record = register_filing(config, source, meta, filing_id="600001-2025FY")
    real_prepare = financial_dimensions.prepare_dimensions
    calls = []
    empty = _empty_preparer(real_prepare)

    def prepare(*args, **kwargs):
        calls.append(1)
        return empty(*args, **kwargs)

    monkeypatch.setattr(financial_dimensions, "prepare_dimensions", prepare)
    first = prepare_intake(config, record.id, request_id="first-analysis")
    original = _files(config)
    reading = config.parent / f"outputs/pdf-reading-v2/{record.id}"
    reading_before = {p: p.read_bytes() for p in reading.iterdir() if p.is_file()}
    monkeypatch.setattr(pdf_reading, "read_document", lambda *a, **k: pytest.fail("must reuse full reading"))
    assert prepare_intake(config, record.id, request_id="first-analysis").model_dump(mode="json") == first.model_dump(mode="json")
    assert len(calls) == 1
    second = prepare_intake(config, record.id, request_id="explicit-recheck")
    assert second.state == first.state == "needs_source_binding"
    assert second.coverage["bound_values"] == 0
    assert len(calls) == 2 and second.preparation_request_id == "explicit-recheck"
    assert len(_files(config)) == 2
    assert all(path.read_bytes() == value for path, value in original.items())
    assert {p: p.read_bytes() for p in reading.iterdir() if p.is_file()} == reading_before
    assert load_latest_preparation(config, record.id, request_id="first-analysis")[0].model_dump(mode="json") == first.model_dump(mode="json")
    assert load_latest_preparation(config, record.id, request_id="explicit-recheck")[0].model_dump(mode="json") == second.model_dump(mode="json")


def test_frozen_preparation_reads_exact_old_rule_and_old_reading_not_latest(tmp_path, monkeypatch):
    from viewpoint_archive import financial_dimensions

    config, source, meta = setup(tmp_path)
    record = register_filing(config, source, meta, filing_id="600001-2025FY")
    with monkeypatch.context() as old:
        old.setattr(financial_dimensions, "rules_digest", lambda: "0" * 64)
        first = prepare_intake(config, record.id, request_id="old-rules")
    old_files = _files(config)
    old_path = next(iter(old_files))
    old_sha = hashlib.sha256(old_files[old_path]).hexdigest()
    with pytest.raises(PreparationRulesChanged, match="规则已更新"):
        load_latest_preparation(config, record.id)
    assert load_preparation(config, record.id, old_sha)[0].model_dump(mode="json") == first.model_dump(mode="json")
    snapshot = {"financial_result": {"reports": [_pinned_row(record, first, old_sha)]}}
    assert verify_preparation_proofs(config, snapshot) == 1
    with pytest.raises(PreparationRulesChanged):
        load_preparation(config, record.id, old_sha, require_current_rules=True)
    refreshed = prepare_intake(config, record.id, request_id="new-rules")
    assert load_latest_preparation(config, record.id)[0].model_dump(mode="json") == refreshed.model_dump(mode="json")
    assert load_preparation(config, record.id, old_sha)[0].model_dump(mode="json") == first.model_dump(mode="json")
    assert verify_preparation_proofs(config, snapshot) == 1
    assert len(_files(config)) == 2
    assert all(path.read_bytes() == value for path, value in old_files.items())
    # A later pointer must not redirect or invalidate the old immutable packet.
    pointer = config.parent / f"outputs/pdf-reading-v2/{record.id}/latest.json"
    pointer.write_text(json.dumps({"record": "record-" + "f" * 64 + ".json", "sha256": "f" * 64}))
    assert load_preparation(config, record.id, old_sha)[0].model_dump(mode="json") == first.model_dump(mode="json")
    old_path.write_bytes(old_files[old_path] + b" ")
    with pytest.raises(ValueError, match="散列"):
        load_preparation(config, record.id, old_sha)


@pytest.mark.parametrize("field", ["path", "sha256", "reading_packet_sha256", "rules_sha256", "dimension_value"])
def test_fixed_preparation_pin_rejects_tampering_without_reinterpreting_legacy(tmp_path, field):
    config, source, meta = setup(tmp_path)
    record = register_filing(config, source, meta, filing_id="600001-2025FY")
    prepared = prepare_intake(config, record.id, request_id="immutable-pin")
    path = next(iter(_files(config)))
    sha256 = hashlib.sha256(path.read_bytes()).hexdigest()
    snapshot = {"financial_result": {"reports": [_pinned_row(record, prepared, sha256)]}}
    before = json.dumps(snapshot, ensure_ascii=False, sort_keys=True)
    assert verify_preparation_proofs(config, snapshot) == 1
    altered = copy.deepcopy(snapshot)
    row = altered["financial_result"]["reports"][0]
    if field == "dimension_value":
        row["dimensions"]["values"][0]["amount_cny"] = "9999999"
    else:
        row["preparation_proof"][field] = "../outside.json" if field == "path" else "f" * 64
    with pytest.raises(ValueError, match="准备证明核验失败"):
        verify_preparation_proofs(config, altered)
    assert json.dumps(snapshot, ensure_ascii=False, sort_keys=True) == before
    legacy = {"financial_result": {"reports": [{"preparation": {"old": "保留旧字段"}}]}}
    assert verify_preparation_proofs(None, legacy) == 0


def _preparation(values=(), *, refusals=(), calculated=0):
    return SimpleNamespace(reading_pages=10, coverage={"calculated_dimensions": calculated},
        dimension_report={"values": list(values), "refusals": list(refusals)})


def _current_facts():
    return [{"metric": metric, "scope": "consolidated", "end": "2026-03-31"} for metric in
            ("total_assets", "revenue", "parent_profit", "operating_cash_flow")]


def test_zero_binding_failure_exposes_actual_refusal_and_preserved_original():
    status = _financial_binding_status(_preparation(refusals=["主表期间无明确原文。"]), "002307-2026Q1")
    assert status["status"] == "failed" and status["current_bound_values"] == 0
    assert len(status["missing_primary_facts"]) == 3
    assert "主表期间无明确原文" in status["message"] and "原件、全文及已定位附注已保留" in status["message"]
    assert "补充清晰原件" in status["message"] and "复核修订" in status["message"]


@pytest.mark.parametrize("remove", ["total_assets", "revenue", "parent_profit", "operating_cash_flow"])
def test_partial_primary_statement_coverage_is_not_a_complete_financial_analysis(remove):
    values = [value for value in _current_facts() if value["metric"] != remove]
    status = _financial_binding_status(_preparation(values, calculated=12), "002307-2026Q1")
    assert status["status"] == "partial" and status["missing_primary_facts"]


def test_normal_refusals_and_optional_ratio_gaps_do_not_fail_available_primary_facts():
    status = _financial_binding_status(_preparation(_current_facts(), calculated=12,
        refusals=["租赁负债原格为空，未猜零。", "早期通用主表路径未绑定。"]), "002307-2026Q1")
    assert status["status"] == "ready" and not status["missing_primary_facts"] and not status["message"]


def test_parent_company_or_prior_period_values_cannot_mask_current_consolidated_failure():
    values = [dict(value, scope="parent") for value in _current_facts()]
    values += [dict(value, end="2025-03-31") for value in _current_facts()]
    assert _financial_binding_status(_preparation(values), "002307-2026Q1")["status"] == "failed"


def test_worker_partial_then_recheck_restores_facts_without_mutating_old_result_or_budget(tmp_path, monkeypatch):
    from viewpoint_archive import financial_dimensions

    configured = _build_case(tmp_path / "financial-config")
    config = configured.root / "workspace.json"
    source = tmp_path / "company.pdf"
    statement_pdf(source)
    provider = SyntheticProvider()
    with closing(RunArchive(tmp_path / "archive", provider, financial_config=config)) as archive:
        document = archive.ingest(source, DocumentMeta(company="样本股份有限公司", institution="样本股份有限公司",
            title="样本股份有限公司2025年年度报告", kind="disclosure", published_at=date(2026, 3, 1)))
        selected = {"mode": "financial", "company": {"name": "样本股份有限公司", "code": "600001"},
            "cutoff": "2026-04-01", "financial_document_ids": [document.id], "request_id": "initial-failure"}
        with monkeypatch.context() as first:
            first.setattr(financial_dimensions, "prepare_dimensions",
                          _empty_preparer(financial_dimensions.prepare_dimensions))
            initial = finish(archive, archive.submit_analysis(selected))
        assert initial["status"] == initial["stages"]["financial"] == "partial"
        assert "财务原格取证失败" in " ".join(initial["errors"])
        failed_report = initial["financial_result"]["reports"][0]
        assert failed_report["reading"]["pages"] == 3
        assert failed_report["source_binding"]["status"] == "failed"
        saved = _files(config)
        initial_serialized = json.dumps(initial, ensure_ascii=False, sort_keys=True)
        child = finish(archive, archive.revise_analysis(initial["id"], "重新绑定主表原格", "bind-recheck"))
        assert child["status"] == "completed", child["errors"]
        good_report = child["financial_result"]["reports"][0]
        assert good_report["source_binding"]["status"] == "ready"
        assert good_report["preparation_proof"]["sha256"] != failed_report["preparation_proof"]["sha256"]
        assert good_report["preparation"]["preparation_request_id"] == "bind-recheck"
        assert child["parent"] == initial["id"] and child["result_version"] == 2
        assert child["source_ids"] == initial["source_ids"] == [document.id]
        assert child["budget_used"] == initial["budget_used"] == 0 and not provider.calls
        assert json.dumps(archive.read(initial["id"]), ensure_ascii=False, sort_keys=True) == initial_serialized
        assert archive.replay(initial["id"]) == initial and archive.replay(child["id"]) == child
        from viewpoint_archive.archive import ArchiveReader
        reader = ArchiveReader(archive.root, financial_config=config)
        assert reader.replay(initial["id"]) == initial and reader.replay(child["id"]) == child
        assert len(_files(config)) == 2 and all(path.read_bytes() == value for path, value in saved.items())
        proof_path = config.parent / good_report["preparation_proof"]["path"]
        proof_bytes = proof_path.read_bytes()
        proof_path.write_bytes(proof_bytes + b" ")
        try:
            with pytest.raises(ValueError, match="准备证明核验失败"):
                archive.replay(child["id"])
            with pytest.raises(ValueError, match="准备证明核验失败"):
                reader.replay(child["id"])
            assert archive.replay(initial["id"]) == initial
        finally:
            proof_path.write_bytes(proof_bytes)
        assert archive.replay(child["id"]) == child
