"""Replay the frozen pre-guard policy without weakening its numerical proofs."""
import hashlib
import json
import sqlite3
from copy import deepcopy
from datetime import date

import pytest
from test_shared_evidence import bind_text, growth_sample

from viewpoint_archive.archive import ArchiveReader
from viewpoint_archive.fact_registry import attach_fact_checks
from viewpoint_archive.shared_evidence import RULES_VERSION, attach_shared_evidence, verify_shared_evidence

LEGACY_REVISION = {
    "version": "research-9.0",
    "rules_sha256": "f95ea20265b6268b68359e2c97987ffc1dba5d0b5f16b9745aed0a47977ba307",
}
COMPOUND_STATEMENT = "公司2025年营业收入110亿元，同比增长10%，归母净利润20亿元。"


def compound_sample():
    snapshot, docs = growth_sample()
    bind_text(snapshot, docs, COMPOUND_STATEMENT)
    snapshot["findings"][0]["new"]["statement"] = COMPOUND_STATEMENT
    snapshot["analysis_revision"] = deepcopy(LEGACY_REVISION)
    attach_fact_checks(snapshot, docs)
    attach_shared_evidence(snapshot, docs)
    return snapshot, docs


def legacy_sample():
    snapshot, docs = compound_sample()
    # The sole policy change since 9949dc4 was the complete-statement guard.
    # Undo only that delta to reconstruct its frozen pre-guard output.
    evidence = snapshot["findings"][0]["evidence"][0]
    evidence.update(evidence.pop("statement_scope_original"))
    evidence.pop("statement_scope_guard")
    snapshot["shared_fact_ledger"].pop("report_period_context_policy", None)
    snapshot["shared_fact_ledger"].pop("rules_version")
    return snapshot, docs


def test_known_legacy_revision_replays_without_rewriting_its_frozen_assessment():
    snapshot, docs = legacy_sample()
    before = deepcopy(snapshot)
    assert snapshot["findings"][0]["evidence"][0]["status"] == "supports"
    verify_shared_evidence(snapshot, docs)
    assert snapshot == before
    # New analysis of the identical material must still apply today's guard.
    attach_shared_evidence(snapshot, docs)
    assert snapshot["shared_fact_ledger"]["rules_version"] == RULES_VERSION
    assert snapshot["findings"][0]["evidence"][0]["status"] == "insufficient"
    verify_shared_evidence(snapshot, docs)


@pytest.mark.parametrize("revision", [
    {},
    {**LEGACY_REVISION, "rules_sha256": "unknown-or-post-guard-rules"},
    {**LEGACY_REVISION, "version": "research-9.1"},
])
def test_display_version_or_unrecognized_revision_never_enables_legacy_policy(revision):
    snapshot, docs = legacy_sample()
    snapshot["analysis_revision"] = revision
    with pytest.raises(ValueError, match="统一证据"):
        verify_shared_evidence(snapshot, docs)


@pytest.mark.parametrize("rules_version", [None, "", "shared-evidence-rules-v1", "unknown"])
def test_unknown_or_explicit_legacy_rules_are_not_accepted(rules_version):
    snapshot, docs = legacy_sample()
    snapshot["shared_fact_ledger"]["rules_version"] = rules_version
    with pytest.raises(ValueError, match="统一证据规则版本"):
        verify_shared_evidence(snapshot, docs)


def test_explicit_current_rules_take_precedence_over_a_legacy_revision():
    snapshot, docs = legacy_sample()
    snapshot["shared_fact_ledger"]["rules_version"] = RULES_VERSION
    with pytest.raises(ValueError, match="统一证据"):
        verify_shared_evidence(snapshot, docs)


def test_unversioned_post_guard_record_uses_guarded_policy_at_same_display_version():
    snapshot, docs = compound_sample()
    snapshot["analysis_revision"]["rules_sha256"] = "post-guard-research-9.0"
    snapshot["shared_fact_ledger"].pop("report_period_context_policy", None)
    snapshot["shared_fact_ledger"].pop("rules_version")
    before = deepcopy(snapshot)
    verify_shared_evidence(snapshot, docs)
    assert snapshot == before
    snapshot["findings"][0]["evidence"][0]["status"] = "supports"
    with pytest.raises(ValueError, match="统一证据"):
        verify_shared_evidence(snapshot, docs)


def test_legacy_revision_with_guard_metadata_cannot_claim_the_legacy_policy():
    snapshot, docs = compound_sample()
    snapshot["shared_fact_ledger"].pop("report_period_context_policy", None)
    snapshot["shared_fact_ledger"].pop("rules_version")
    with pytest.raises(ValueError, match="旧规则记录混入"):
        verify_shared_evidence(snapshot, docs)


@pytest.mark.parametrize("statement,reason", [
    ("预计公司2025年营业收入110亿元，同比增长10%。", "forecast_or_conditional_text"),
    ("公司2025年海外营业收入110亿元，同比增长10%。", "business_scope_mismatch"),
    ("公司2025年营业收入110亿美元，同比增长10%。", "foreign_currency"),
])
def test_legacy_replay_still_enforces_forecast_business_scope_and_currency_blocks(statement, reason):
    snapshot, docs = growth_sample()
    bind_text(snapshot, docs, statement)
    snapshot["analysis_revision"] = deepcopy(LEGACY_REVISION)
    attach_fact_checks(snapshot, docs)
    attach_shared_evidence(snapshot, docs)
    snapshot["shared_fact_ledger"].pop("report_period_context_policy", None)
    snapshot["shared_fact_ledger"].pop("rules_version")
    finding = snapshot["findings"][0]
    assert finding["shared_fact_blocks"][0]["reason_code"] == reason
    assert finding["evidence"][0]["status"] == "insufficient"
    verify_shared_evidence(snapshot, docs)
    finding["evidence"][0]["status"] = "supports"
    with pytest.raises(ValueError, match="统一证据"):
        verify_shared_evidence(snapshot, docs)


@pytest.mark.parametrize("tamper", [
    "amount", "period", "formula", "ledger", "quote", "source_identity", "future_source", "chart_point",
])
def test_legacy_compatibility_keeps_original_amount_period_formula_and_availability_checks(tamper):
    snapshot, docs = legacy_sample()
    checks = snapshot["findings"][0]["shared_fact_checks"]
    if tamper == "amount":
        checks[0]["source_value"] = "999"
    elif tamper == "period":
        checks[0]["period"] = "2024FY"
    elif tamper == "formula":
        next(c for c in checks if c["component"] == "year_on_year")["formula"] = "1 + 1"
    elif tamper == "ledger":
        snapshot["shared_fact_ledger"]["facts"][0]["value"] = "999"
    elif tamper == "quote":
        snapshot["findings"][0]["new"]["verified_quote"]["text"] += "改动"
    elif tamper == "source_identity":
        docs["filing"] = docs["filing"].model_copy(update={"sha256": "another-original"})
    elif tamper == "future_source":
        filing = docs["filing"]
        docs["filing"] = filing.model_copy(update={"meta": filing.meta.model_copy(
            update={"published_at": date(2027, 1, 1)})})
    else:
        snapshot["chart_review"]["observations"][0]["series"][0]["points"][0]["value"] = "999"
    with pytest.raises(ValueError, match="统一证据"):
        verify_shared_evidence(snapshot, docs)


@pytest.mark.parametrize("tamper", ["guard_missing", "original_missing", "guard_content", "original_status",
    "status", "explanation", "follow_up"])
def test_current_statement_scope_guard_is_rebuilt_and_verified(tamper):
    snapshot, docs = compound_sample()
    evidence = snapshot["findings"][0]["evidence"][0]
    if tamper == "guard_missing":
        evidence.pop("statement_scope_guard")
    elif tamper == "original_missing":
        evidence.pop("statement_scope_original")
    elif tamper == "guard_content":
        evidence["statement_scope_guard"]["unproven_components"] = []
    elif tamper == "original_status":
        evidence["statement_scope_original"]["status"] = "insufficient"
    elif tamper == "status":
        evidence["status"] = "supports"
    elif tamper == "explanation":
        evidence["explanation"] = "全部已经认证"
    else:
        evidence["follow_up"] = []
    with pytest.raises(ValueError, match="统一证据"):
        verify_shared_evidence(snapshot, docs)


def test_current_original_insufficient_statement_and_idempotent_guard_remain_valid():
    snapshot, docs = compound_sample()
    before = deepcopy(snapshot)
    verify_shared_evidence(snapshot, docs)
    assert snapshot == before
    attach_shared_evidence(snapshot, docs)
    assert snapshot == before
    evidence = snapshot["findings"][0]["evidence"][0]
    evidence.pop("statement_scope_guard")
    evidence.pop("statement_scope_original")
    # A model assessment that was already insufficient needs no downgrade.
    verify_shared_evidence(snapshot, docs)


@pytest.mark.parametrize("tamper", ["original_text", "remove_both_scope_fields", "downgrade_revision"])
def test_archive_envelope_rejects_changes_to_preserved_assessment_or_rule_identity(tmp_path, tamper):
    snapshot, _ = compound_sample()
    snapshot["id"] = "frozen-guarded-run"
    raw = json.dumps(snapshot, ensure_ascii=False, sort_keys=True)
    digest = hashlib.sha256(raw.encode()).hexdigest()
    db_path = tmp_path / "archive.sqlite3"
    with sqlite3.connect(db_path) as db:
        db.execute("CREATE TABLE snapshots (seq INTEGER, run_id TEXT, value TEXT, sha256 TEXT)")
        db.execute("INSERT INTO snapshots VALUES (1, ?, ?, ?)", (snapshot["id"], raw, digest))
    reader = ArchiveReader(tmp_path)
    assert reader.read(snapshot["id"]) == snapshot
    evidence = snapshot["findings"][0]["evidence"][0]
    if tamper == "original_text":
        evidence["statement_scope_original"]["explanation"] = "改写原评价"
    elif tamper == "remove_both_scope_fields":
        evidence.pop("statement_scope_guard")
        evidence.pop("statement_scope_original")
    else:
        snapshot["shared_fact_ledger"].pop("report_period_context_policy", None)
        snapshot["shared_fact_ledger"].pop("rules_version")
        snapshot["analysis_revision"] = deepcopy(LEGACY_REVISION)
    with sqlite3.connect(db_path) as db:
        db.execute("UPDATE snapshots SET value=?", (json.dumps(snapshot, ensure_ascii=False, sort_keys=True),))
    with pytest.raises(ValueError, match="运行快照校验失败"):
        reader.read(snapshot["id"])
