"""Public v4 source/capture failures cannot publish orphan successful values."""

from test_financial_context_integration import frozen_collection as frozen_collection
from test_financial_context_integration import statement_collection as statement_collection

from viewpoint_archive import _financial_words as words
from viewpoint_archive import financial_facts as facts


def test_v4_changed_source_is_rejected_before_any_word_capture(statement_collection, monkeypatch, tmp_path):
    root, item, _, _, calls = statement_collection
    (root / item["pdf_object"]).write_bytes(b"%PDF-1.7\nchanged after manifest")

    def forbidden(*args, **kwargs):
        raise AssertionError("source guard must precede word parsing")

    monkeypatch.setattr(words, "capture_words", forbidden)
    batch = facts.extract_financial_facts(root, rules="v4")
    filing = batch.filings[0]
    assert filing.failure and calls == []
    assert filing.baseline.evidence is filing.words is filing.recovery is None
    assert filing.baseline.coverage is None and filing.observations == ()
    path = facts.save_fact_bundle(batch, tmp_path / "output")
    assert facts.load_fact_bundle(path) == batch


def test_v4_word_capture_failure_cannot_keep_baseline_amounts_as_success(statement_collection, monkeypatch,
                                                                       tmp_path):
    root, _, _, _, calls = statement_collection

    def unavailable(*args, **kwargs):
        raise ValueError("word parser failed")

    monkeypatch.setattr(words, "recovery_pages", lambda original: ())
    monkeypatch.setattr(words, "capture_words", unavailable)
    batch = facts.extract_financial_facts(root, rules="v4")
    filing = batch.filings[0]
    assert len(calls) == 1
    assert "word parser failed" in filing.failure
    assert filing.source is not None
    assert filing.baseline.evidence is filing.words is filing.recovery is None
    assert filing.baseline.coverage is None and filing.observations == ()
    path = facts.save_fact_bundle(batch, tmp_path / "output")
    assert facts.load_fact_bundle(path) == batch
    assert facts.replay_binding(root, batch, observation_id="absent").status == "unavailable"
