"""V5 public source/capture failures must not retain successful observations."""

from continuation_fixtures import sample_filing
from test_financial_context_integration import frozen_collection as frozen_collection
from test_financial_context_integration import statement_collection as statement_collection

from viewpoint_archive import _financial_continuations as continuations
from viewpoint_archive import financial_facts as facts
from viewpoint_archive._financial_table_facts import TableBatch


def test_source_change_is_rejected_before_continuation_derivation(statement_collection, monkeypatch,
                                                                 tmp_path):
    root, item, _, _, calls = statement_collection
    (root / item["pdf_object"]).write_bytes(b"%PDF-1.7\nchanged after manifest")
    batch = facts.extract_financial_facts(root, rules="v5")
    filing = batch.filings[0]
    assert filing.failure and calls == []
    assert filing.evidence is None and filing.observations == ()
    assert not filing.segments and not filing.refusals
    path = facts.save_fact_bundle(batch, tmp_path / "output")
    assert facts.load_fact_bundle(path) == batch


def test_derivation_failure_cannot_publish_orphan_baseline_values(statement_collection, monkeypatch,
                                                                 tmp_path):
    root, _, _, _, _ = statement_collection
    _, original = sample_filing(tmp_path)
    monkeypatch.setattr(facts, "_extract_tables", lambda *args: TableBatch(filings=(original,)))

    def unavailable(*args, **kwargs):
        raise ValueError("continuation derivation failed")

    monkeypatch.setattr(continuations, "derive_continuations", unavailable)
    batch = facts.extract_financial_facts(root, rules="v5")
    filing = batch.filings[0]
    assert "continuation derivation failed" in filing.failure
    assert filing.source is not None
    assert filing.evidence is None and filing.observations == ()
    assert not filing.segments and not filing.refusals
    monkeypatch.undo()
    path = facts.save_fact_bundle(batch, tmp_path / "output")
    assert facts.load_fact_bundle(path) == batch
