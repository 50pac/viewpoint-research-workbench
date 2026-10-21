"""Legacy revisions inherit real frozen scopes, never a client-declared waiver."""
import copy
import hashlib
import json
import uuid
from contextlib import closing
from datetime import date

import pytest
from test_archive import SyntheticProvider, finish, pdf
from test_financial_workspace import _build_case
from test_period_workflow import COMPANY, NoModelProvider, _document, _spec
from test_range_workflow import _identified_statement

from viewpoint_archive.analysis_integrity import validate_operating_period_analysis
from viewpoint_archive.analysis_workflow import model_attempt_limit, normalize_spec
from viewpoint_archive.archive import RunArchive
from viewpoint_archive.domain import DocumentMeta
from viewpoint_archive.financial_range_analysis import build_range_plan
from viewpoint_archive.provider import CodexProvider
from viewpoint_archive.workflow_compatibility import KEY, financial_limit, validate_marker


class FinancialRevisionProvider(SyntheticProvider):
    """Deterministic research responses; real extraction, proof and worker remain."""

    def propose(self, task, payload, *args):
        if task == "revise" and payload.get("analysis_mode") == "single_report":
            self.calls.append((task, payload))
            return {"old": None, "new": {key: value for key, value in payload["current"]["new"].items()
                if key != "verified_quote"}, "kind": "uncertain", "explanation": "重新核对营业收入", "questions": []}
        response = super().propose(task, payload, *args)
        if task == "extract":
            point = response["narrative"][0]
            point.update(topic="营业收入", rationale="营业收入增加")
            point["claim"].update(metric="营业收入", raw_metric="营业收入")
        return response


def _json(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True)


def legacy_parent(archive, selected, *, explicit_auto=False, status="completed", budget_root=None):
    """Write a private fixture equivalent to an old normalized workflow record."""
    complete = archive.documents(ids=selected["supporting_document_ids"])
    base = {**selected, "financial_comparison_type": "range_analysis",
            "supporting_document_ids": selected["supporting_document_ids"][:12]}
    normalized = normalize_spec(archive, base)
    normalized["supporting_document_ids"] = list(selected["supporting_document_ids"])
    normalized["source_versions"].update({doc.id: {"sha256": doc.sha256, "text_sha256": doc.text_sha256,
                                                     "parser": doc.parser} for doc in complete})
    normalized.pop("financial_comparison_type")
    if explicit_auto:
        normalized["financial_comparison_type"] = "auto"
    identifier = uuid.uuid4().hex
    snapshot = {"id": identifier, "status": status, "mode": normalized["mode"],
                "company": normalized["company"], "cutoff": normalized["cutoff"], "analysis_spec": normalized,
                "findings": [{"id": "old-finding"}], "result_version": 1,
                "schema_version": 4, "viewpoint_contract": "atomic-v2"}
    raw = _json(snapshot)
    with archive._db() as db:
        db.execute("INSERT INTO runs(id,request_id,spec,budget_root,status) VALUES(?,?,?,?,?)",
                   (identifier, normalized["request_id"], _json(normalized), budget_root or identifier, status))
        db.execute("INSERT INTO snapshots(run_id,value,sha256) VALUES(?,?,?)",
                   (identifier, raw, hashlib.sha256(raw.encode()).hexdigest()))
    return snapshot


@pytest.fixture
def archive(tmp_path):
    with closing(RunArchive(tmp_path / "archive", NoModelProvider())) as owner:
        yield owner


def documents(archive, tmp_path, *, supporting=0):
    financial = [_document(archive, tmp_path, title, published) for title, published in
                 (("2024年年度报告", "2025-03-20"), ("2025年半年度报告", "2025-08-20"))]
    extra = [_document(archive, tmp_path, f"{year}年年度报告", "2025-03-20", serial=str(year))
             for year in range(2010, 2010 + supporting)]
    return financial, extra


@pytest.mark.parametrize("explicit_auto", [False, True])
def test_old_request_raw_and_normalized_retries_keep_exact_frozen_record(archive, tmp_path, explicit_auto):
    financial, _ = documents(archive, tmp_path)
    raw = _spec(financial, request_id="old-request")
    if not explicit_auto:
        raw.pop("financial_comparison_type")
    parent = legacy_parent(archive, raw, explicit_auto=explicit_auto)
    before = archive.read(parent["id"])
    with archive._db() as db:
        old_count = db.execute("SELECT COUNT(*) FROM runs").fetchone()[0]
    assert normalize_spec(archive, raw) == parent["analysis_spec"]
    assert archive.submit_analysis(raw) == parent["id"]
    assert archive.submit_analysis(parent["analysis_spec"]) == parent["id"]
    assert archive.read(parent["id"]) == before
    with archive._db() as db:
        assert db.execute("SELECT COUNT(*) FROM runs").fetchone()[0] == old_count
    with pytest.raises(ValueError, match="同一请求"):
        archive.submit_analysis({**raw, "cutoff": "2025-09-02"})


def test_new_auto_mix_and_forged_compatibility_still_fail(archive, tmp_path):
    financial, _ = documents(archive, tmp_path)
    raw = _spec(financial, request_id="new-auto")
    with pytest.raises(ValueError, match="累计覆盖月份"):
        normalize_spec(archive, raw)
    with pytest.raises(ValueError, match="兼容标记"):
        normalize_spec(archive, {**raw, KEY: {"version": "legacy-workflow-compat-v1"}})
    with pytest.raises(ValueError):
        normalize_spec(archive, {**raw, "parent": "f" * 32, "revision_reason": "借用旧规则"})


@pytest.mark.parametrize("mutation", ["cutoff", "dates", "company", "mode", "material", "role", "versions"])
def test_real_parent_is_not_permission_to_change_locked_legacy_scope(archive, tmp_path, mutation):
    financial, _ = documents(archive, tmp_path)
    parent = legacy_parent(archive, _spec(financial, request_id="legacy-parent"))
    proposed = copy.deepcopy(parent["analysis_spec"])
    proposed.update(parent=parent["id"], request_id="revision", revision_reason="核对原文")
    if mutation == "cutoff":
        proposed["cutoff"] = "2025-10-01"
    elif mutation == "dates":
        proposed["material_start"] = "2024-01-01"
    elif mutation == "company":
        proposed["company"]["name"] = "别的公司"
    elif mutation == "mode":
        proposed["mode"] = "research"
    elif mutation == "material":
        proposed["financial_document_ids"][0] = _document(archive, tmp_path, "2023年年度报告").id
    elif mutation == "role":
        proposed["financial_document_ids"].reverse()
    else:
        next(iter(proposed["source_versions"].values()))["sha256"] = "f" * 64
    with pytest.raises(ValueError):
        normalize_spec(archive, proposed)


def test_original_versions_are_checked_even_if_caller_omits_client_version_map(archive, tmp_path):
    financial, _ = documents(archive, tmp_path)
    parent = legacy_parent(archive, _spec(financial, request_id="parent"))
    proposed = copy.deepcopy(parent["analysis_spec"])
    proposed.pop("source_versions")
    proposed.update(parent=parent["id"], request_id="revision", revision_reason="核对原文")
    original_documents = archive.documents
    archive.documents = lambda **kw: [doc.model_copy(update={"parser": "other-parser"}) for doc in original_documents(**kw)]
    with pytest.raises(ValueError, match="原件版本"):
        normalize_spec(archive, proposed)


def test_frozen_large_supporting_scope_gets_only_its_original_bound(archive, tmp_path):
    financial, extra = documents(archive, tmp_path, supporting=13)
    raw = _spec(financial, supporting=extra, request_id="old-large")
    parent = legacy_parent(archive, raw)
    proposed = {**parent["analysis_spec"], "parent": parent["id"], "request_id": "large-revision", "revision_reason": "复核"}
    normalized = normalize_spec(archive, proposed)
    assert normalized["financial_comparison_type"] == "range_analysis"
    assert normalized["supporting_document_ids"] == raw["supporting_document_ids"]
    assert financial_limit(normalized) == 15 and normalized[KEY]["supporting_limit"] == 13
    assert normalized["source_versions"] == parent["analysis_spec"]["source_versions"]
    reports = [{"document_id": doc.id, "source_sha256": doc.sha256,
                "filing_id": f"600001-{2010+index}FY"} for index, doc in enumerate(financial + extra)]
    assert build_range_plan(reports, max_reports=financial_limit(normalized))["material_groups"]
    with pytest.raises(ValueError, match="十四"):
        build_range_plan(reports)
    new_raw = {**raw, "request_id": "brand-new-large"}
    with pytest.raises(ValueError, match="12"):
        normalize_spec(archive, new_raw)
    changed = {**proposed, "supporting_document_ids": extra[1:] + [financial[0].id]}
    with pytest.raises(ValueError):
        normalize_spec(archive, changed)
    # Every frozen material must reach the saved worker output even when native
    # financial parsing has a declared gap; the capacity grant never truncates.
    identifier = archive.revise_analysis(parent["id"], "原十五份资料重新核对", "large-worker")
    saved = finish(archive, identifier)
    assert saved["status"] == "partial", saved["errors"]
    result = saved["financial_result"]
    assert len(result["reports"]) == 2 and len(result["supporting_reports"]) == 13
    assert set(saved["source_ids"]) == set(parent["analysis_spec"]["source_versions"])
    assert sum(len(group["document_ids"]) for group in result["range_analysis"]["material_groups"]) == 15
    assert archive.replay(identifier) == saved
    corrupt = copy.deepcopy(saved)
    corrupt["analysis_spec"][KEY]["financial_limit"] += 1
    archive._save(corrupt)
    with pytest.raises(ValueError, match="兼容标记"):
        archive.replay(identifier)


def test_finding_normalization_keeps_old_root_budget_and_rejects_request_collisions(archive, tmp_path):
    financial, _ = documents(archive, tmp_path)
    report = _document(archive, tmp_path, "研究观点", kind="report")
    parent = legacy_parent(archive, _spec(financial, mode="comprehensive", reports=[report], request_id="parent"))
    archive.provider = CodexProvider(executable="unused-normalization-only")
    correction = {**parent["analysis_spec"], "parent": parent["id"], "request_id": "finding-fork",
                  "finding_id": "old-finding", "correction": "核对收入期间", "revision_reason": "核对收入期间"}
    normalized = normalize_spec(archive, correction)
    assert normalized["financial_comparison_type"] == "range_analysis"
    assert "model_budget_policy" not in normalized and model_attempt_limit(normalized) == 8
    # Do not run this synthetic finding through a provider. Freeze exactly the
    # normalized request to exercise normal request replay and its budget root.
    child = legacy_parent(archive, _spec(financial, request_id="placeholder"))
    child_snapshot = archive.read(child["id"])
    child_snapshot.update(analysis_spec=normalized, mode="comprehensive", company=normalized["company"])
    value = _json(child_snapshot)
    with archive._db() as db:
        db.execute("UPDATE runs SET request_id=?,spec=?,budget_root=? WHERE id=?",
                   (normalized["request_id"], _json(normalized), parent["id"], child["id"]))
        db.execute("UPDATE snapshots SET value=?,sha256=? WHERE run_id=?",
                   (value, hashlib.sha256(value.encode()).hexdigest(), child["id"]))
    assert archive.submit_analysis(correction) == child["id"]
    assert archive.submit_analysis(normalized) == child["id"]
    for update in ({"correction": "换一个意见"}, {"revision_reason": "换原因"}, {"finding_id": "unknown"}):
        with pytest.raises(ValueError, match="同一请求"):
            archive.submit_analysis({**correction, **update})
    with archive._db() as db:
        assert db.execute("SELECT budget_root FROM runs WHERE id=?", (child["id"],)).fetchone()[0] == parent["id"]


def test_real_legacy_reanalysis_migrates_once_is_idempotent_replays_and_keeps_old_snapshot(tmp_path):
    configured = _build_case(tmp_path / "financial-config")
    provider = NoModelProvider()
    root = tmp_path / "store"
    with closing(RunArchive(root, provider, financial_config=configured.root / "workspace.json")) as owner:
        financial = []
        for year, kind, published in ((2024, "FY", "2025-03-20"), (2025, "H1", "2025-08-20")):
            source = _identified_statement(tmp_path / f"{kind}.pdf", year, kind, 1000, 900, 600, 500)
            financial.append(owner.ingest(source, DocumentMeta(company=COMPANY["name"],institution=COMPANY["name"],
                title=f"{year}年"+{"FY":"年度报告","H1":"半年度报告"}[kind], kind="disclosure",
                published_at=date.fromisoformat(published))))
        parent = legacy_parent(owner, _spec(financial, request_id="legacy"), status="cancelled")
        original = owner.read(parent["id"])
        identifier = owner.revise_analysis(parent["id"], "原选材重新核对", "repeat-revision")
        assert owner.revise_analysis(parent["id"], "原选材重新核对", "repeat-revision") == identifier
        result = finish(owner, identifier)
        assert result["status"] == "completed", result["errors"]
        assert result["mode"] == "financial" and result["cutoff"] == parent["cutoff"]
        assert result["analysis_spec"]["financial_document_ids"] == parent["analysis_spec"]["financial_document_ids"]
        assert result["analysis_spec"]["financial_comparison_type"] == "range_analysis"
        assert not result["financial_result"]["range_analysis"]["pairs"]
        assert owner.read(parent["id"]) == original
        assert owner.replay(identifier) == result and not provider.calls
        next_id = owner.revise_analysis(identifier, "再核对同一范围", "second-generation")
        descendant = finish(owner, next_id)
        assert descendant["analysis_spec"][KEY] == result["analysis_spec"][KEY]
        assert owner.replay(next_id) == descendant
        corrupt = copy.deepcopy(result)
        corrupt["analysis_spec"][KEY]["financial_limit"] += 1
        with pytest.raises(ValueError, match="兼容标记"):
            validate_operating_period_analysis(corrupt, {doc.id:doc for doc in financial})
        with pytest.raises(ValueError, match="兼容标记"):
            validate_marker(corrupt["analysis_spec"])
    with closing(RunArchive(root, provider, financial_config=configured.root / "workspace.json")) as reopened:
        assert reopened.replay(identifier) == result
        assert reopened.read(parent["id"]) == original


@pytest.mark.parametrize("report_count", [1, 2])
def test_completed_legacy_financial_worker_finding_rebuilds_proof_and_shares_eight_attempts(tmp_path, monkeypatch, report_count):
    from viewpoint_archive import analysis_workflow

    configured = _build_case(tmp_path / "financial-config")
    provider = FinancialRevisionProvider()
    root = tmp_path / "completed-store"
    saved = {}
    with closing(RunArchive(root, provider, financial_config=configured.root / "workspace.json")) as owner:
        financial = []
        for year, kind, published in ((2024, "FY", "2025-03-20"), (2025, "H1", "2025-08-20")):
            source = _identified_statement(tmp_path / f"{kind}.pdf", year, kind, 1000, 900, 600, 500)
            financial.append(owner.ingest(source, DocumentMeta(company=COMPANY["name"], institution=COMPANY["name"],
                title=f"{year}年" + {"FY": "年度报告", "H1": "半年度报告"}[kind], kind="disclosure",
                published_at=date.fromisoformat(published), date_note="测试已核实公告日期")))
        reports = [owner.ingest(pdf(tmp_path / f"report-{index}.pdf", f"Revenue outlook {10+index}"),
            DocumentMeta(company=COMPANY["name"], institution="北辰证券", title=f"研究报告{index}",
                kind="report", published_at=date(2025, 8, 25 + index))) for index in range(report_count)]
        selected = _spec(financial, mode="comprehensive", reports=reports, request_id="completed-old-auto")
        original_normalize = analysis_workflow.normalize_spec

        def legacy_normalize(archive, spec):
            # Recreate the pre-period-selection contract, then run the complete
            # real worker, native PDF readers, arithmetic, research and archive.
            normalized = original_normalize(archive, {**spec, "financial_comparison_type": "range_analysis"})
            normalized.pop("financial_comparison_type")
            return normalized

        with monkeypatch.context() as old_contract:
            old_contract.setattr(analysis_workflow, "normalize_spec", legacy_normalize)
            # Native PDF preparation completed in 15.937 s on the Windows
            # audit host. This is only the test's polling allowance; the
            # workflow's 300 s deadline and shared eight-call budget stay fixed.
            parent = finish(owner, owner.submit_analysis(selected), timeout=30)
        assert parent["status"] == "completed", parent["errors"]
        assert len(parent["financial_result"]["reports"]) == 2
        assert not parent["financial_result"].get("period_analysis")
        assert not parent["financial_result"].get("range_analysis")
        assert parent["findings"] and parent["budget_limit"] == 8
        assert owner.replay(parent["id"]) == parent
        original = copy.deepcopy(parent)

        full_id = owner.revise_analysis(parent["id"], "完整复核冻结原选材", "complete-reanalysis")
        assert owner.revise_analysis(parent["id"], "完整复核冻结原选材", "complete-reanalysis") == full_id
        whole = finish(owner, full_id)
        assert whole["status"] == "completed", whole["errors"]
        assert whole["budget_limit"] == 8
        assert whole["financial_result"]["period_analysis"]["policy"] == "range_analysis"
        assert owner.replay(full_id) == whole
        saved[full_id] = whole

        calls_before = len(provider.calls)
        child_id = owner.fork(parent["id"], "f1", "只复核该条原文", "completed-finding-fork")
        assert owner.fork(parent["id"], "f1", "只复核该条原文", "completed-finding-fork") == child_id
        child = finish(owner, child_id)
        assert child["status"] == "completed", child["errors"]
        assert [task for task, _ in provider.calls[calls_before:]] == ["revise", "assess"]
        assert child["analysis_spec"]["source_versions"] == parent["analysis_spec"]["source_versions"]
        assert child["financial_result"]["period_analysis"]["policy"] == "range_analysis"
        assert child["financial_result"]["range_analysis"]["pairs"] == []
        assert child["financial_analysis"]["conclusions"] == child["financial_result"]["conclusions"]
        assert child["financial_analysis"]["proof"] != parent["financial_analysis"]["proof"]
        assert child["budget_limit"] == 8 and "model_budget_policy" not in child["analysis_spec"]
        assert owner.replay(child_id) == child
        saved[child_id] = child
        with owner._db() as db:
            assert db.execute("SELECT budget_root FROM runs WHERE id=?", (child_id,)).fetchone()[0] == parent["id"]
            assert db.execute("SELECT budget_root FROM runs WHERE id=?", (full_id,)).fetchone()[0] == full_id
        # Further local corrections keep the same legacy quota and marker.
        latest = child
        for index in range(4):
            next_id = owner.fork(latest["id"], "f1", f"继续核对原句{index}", f"shared-budget-{index}")
            latest = finish(owner, next_id)
            assert latest["budget_limit"] == 8 and latest["budget_used"] <= 8
            assert latest["analysis_spec"][KEY] == child["analysis_spec"][KEY]
            assert owner.replay(next_id) == latest
            saved[next_id] = latest
            if latest["status"] != "completed":
                break
        assert latest["budget_used"] == 8 and latest["status"] == "partial"
        assert any("budget_exhausted" in error for error in latest["errors"])
        assert owner.read(parent["id"]) == original
    with closing(RunArchive(root, provider, financial_config=configured.root / "workspace.json")) as reopened:
        assert reopened.read(parent["id"]) == original
        assert {identifier: reopened.replay(identifier) for identifier in saved} == saved
