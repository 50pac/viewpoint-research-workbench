"""Central workflow integration using explicitly synthetic institutions only.

All archives, PDFs, attempts and corrections live under pytest tmp_path. These
tests never open the production database, browse the web, or call a paid model.
"""
from __future__ import annotations

import copy
import threading
import time
from contextlib import closing
from datetime import date

import pytest
from test_archive import SyntheticProvider, finish, pdf

from viewpoint_archive.analysis_workflow import model_attempt_limit, normalize_spec
from viewpoint_archive.archive import RunArchive
from viewpoint_archive.domain import DocumentMeta
from viewpoint_archive.provider import ModelFailure


def _archive(*args, **kwargs):
    return closing(RunArchive(*args, **kwargs))


class CollectionSyntheticProvider(SyntheticProvider):
    model = "synthetic-multi-institution-integration-only"

    def __init__(self):
        super().__init__()
        self.fail_document_id = None
        self.block_document_id = None
        self.block_started = threading.Event()

    def propose(self, task, payload, schema, output_dir, deadline, cancelled):
        if task == "extract" and payload["document_id"] == self.fail_document_id:
            self.calls.append((task, payload))
            raise ModelFailure("provider_error", "Explicit synthetic second-report failure")
        if task == "extract" and payload["document_id"] == self.block_document_id:
            self.calls.append((task, payload))
            self.block_started.set()
            while not cancelled() and time.monotonic() < deadline:
                time.sleep(0.01)
            raise ModelFailure("cancelled" if cancelled() else "timeout", "Synthetic blocked report")
        if task == "revise":
            self.calls.append((task, payload))
            point = {key: value for key, value in payload["current"]["new"].items() if key != "verified_quote"}
            return {"old": None, "new": point, "kind": "uncertain",
                    "explanation": "Explicit synthetic correction to this report only", "questions": []}
        result = super().propose(task, payload, schema, output_dir, deadline, cancelled)
        if task == "extract":
            # Exact quote/stance from SyntheticProvider; give all reports the
            # same explicit observation period without manufacturing numbers.
            result["narrative"][0]["claim"]["period"] = "2025"
        return result


def _materials(archive, directory, count=3, *, same_broker=False, company="Company"):
    reports = []
    days = ("2025-03-01", "2025-05-01", "2025-06-10", "2025-06-11", "2025-06-12", "2025-06-13", "2025-06-14")
    for index in range(count):
        name = "Synthetic Broker A" if same_broker else f"Synthetic Broker {chr(65+index)}"
        reports.append(archive.ingest(pdf(directory / f"synthetic-report-{index}.pdf",
            f"Revenue outlook 2025 synthetic report {index}"), DocumentMeta(company=company, institution=name,
            title=f"Explicit synthetic institution fixture {index}", kind="report",
            published_at=date.fromisoformat(days[index]))))
    filings = []
    for index, published in enumerate(("2025-02-01", "2025-04-01", "2025-06-20")):
        filings.append(archive.ingest(pdf(directory / f"synthetic-filing-{index}.pdf",
            f"Revenue increased 2025 synthetic disclosure {index}"), DocumentMeta(company=company,
            institution=company, title=f"Explicit synthetic disclosure fixture {index}", kind="disclosure",
            published_at=date.fromisoformat(published))))
    return reports, filings


def _spec(reports, filings=(), *, request="synthetic-collection", mode="research", company="Company"):
    return {"mode": mode, "company": {"name": company, "code": "600001", "exchange": "SSE"},
            "cutoff": "2025-07-01", "request_id": request,
            "report_document_ids": [r.id for r in reports],
            "financial_document_ids": [], "supporting_document_ids": [d.id for d in filings]}


@pytest.mark.parametrize("count", (2, 3))
def test_cross_institution_two_or_three_normalizes_to_synthesis(tmp_path, count):
    with _archive(tmp_path / "archive", CollectionSyntheticProvider()) as archive:
        reports, filings = _materials(archive, tmp_path, count)
        normalized = normalize_spec(archive, _spec(list(reversed(reports)), filings))
        assert normalized["research_submode"] == "synthesis"
        assert normalized["report_document_ids"] == [r.id for r in reports]
        assert model_attempt_limit(normalized) == (8 if count == 2 else 12)


def test_same_institution_temporal_pair_uses_existing_comparison(tmp_path):
    provider = CollectionSyntheticProvider()
    with _archive(tmp_path / "archive", provider) as archive:
        reports, filings = _materials(archive, tmp_path, 2, same_broker=True)
        normalized = normalize_spec(archive, _spec(reports, filings))
        assert normalized["research_submode"] == "comparison"
        assert model_attempt_limit(normalized) == 8
        result = finish(archive, archive.submit_analysis(_spec(reports, filings)))
        assert result["status"] == "completed", result["errors"]
        assert result["research_submode"] == "comparison"
        assert result["old_document_id"] == reports[0].id and result["new_document_id"] == reports[1].id
        assert any(task == "align" for task, _ in provider.calls)
        assert not result["research_synthesis"]["consensus"] and not result["research_synthesis"]["disagreements"]


def test_duplicate_original_sha_rejected_even_with_different_registered_identity(tmp_path):
    with _archive(tmp_path / "archive", CollectionSyntheticProvider()) as archive:
        reports, _ = _materials(archive, tmp_path, 2)
        alias = archive.ingest(tmp_path / "synthetic-report-0.pdf", reports[0].meta.model_copy(
            update={"institution": "Synthetic Alias Institution", "title": "Same original registered again"}))
        assert alias.id != reports[0].id and alias.sha256 == reports[0].sha256
        with pytest.raises(ValueError, match="重复文件"):
            normalize_spec(archive, _spec([reports[0], alias]))


def test_six_reports_allowed_seventh_rejected_and_missing_institution_rejected(tmp_path):
    with _archive(tmp_path / "archive", CollectionSyntheticProvider()) as archive:
        reports, _ = _materials(archive, tmp_path, 7)
        normalized = normalize_spec(archive, _spec(reports[:6]))
        assert len(normalized["report_document_ids"]) == 6
        assert model_attempt_limit(normalized) == 24
        with pytest.raises(ValueError, match="一至六"):
            normalize_spec(archive, _spec(reports))
        missing = archive.ingest(tmp_path / "synthetic-report-6.pdf", reports[6].meta.model_copy(
            update={"institution": "", "title": "Synthetic missing institution fixture"}))
        with pytest.raises(ValueError, match="发布机构"):
            normalize_spec(archive, _spec([reports[0], missing]))


def test_three_report_run_preserves_identity_each_publication_cutoff_and_history(tmp_path):
    provider = CollectionSyntheticProvider()
    with _archive(tmp_path / "archive", provider) as archive:
        reports, filings = _materials(archive, tmp_path)
        request = _spec(reports, filings)
        identifier = archive.submit_analysis(request)
        assert archive.submit_analysis(request) == identifier
        result = finish(archive, identifier)
        assert result["status"] == "completed", result["errors"]
        assert result["research_submode"] == "synthesis"
        assert result["old_document_id"] is None and result["new_document_id"] is None
        assert all(f["kind"] == "single" and f["old"] is None for f in result["findings"])
        assert {f["origin_document_id"] for f in result["findings"]} == {r.id for r in reports}
        assert len({f["id"] for f in result["findings"]}) == 3
        assert "single_report_result" not in result and "forecast_comparisons" not in result
        assert all("机构间差异不称为前后变化" in f["conclusion"]["comparison"] for f in result["findings"])
        assert {r["institution"] for r in result["research_synthesis"]["reports"]} == {r.meta.institution for r in reports}
        report_by_finding = {f["id"]: next(r for r in reports if r.id == f["origin_document_id"])
                             for f in result["findings"]}
        pools = [payload for task, payload in provider.calls if task == "assess"]
        assert pools and not any(task == "align" for task, _ in provider.calls)
        for payload in pools:
            for item in payload["items"]:
                report = report_by_finding[item["finding_id"]]
                hits = [payload["evidence_pool"][evidence_id] for evidence_id in item["evidence_ids"]]
                assert all(date.fromisoformat(hit["published_at"]) < report.meta.published_at for hit in hits)
                assert all(hit["quote"]["document_id"] != filings[2].id for hit in hits)
                if report.id == reports[0].id:
                    assert {hit["quote"]["document_id"] for hit in hits} == {filings[0].id}
                else:
                    assert filings[1].id in {hit["quote"]["document_id"] for hit in hits}
        assert archive.replay(identifier) == result
        saved = copy.deepcopy(result)
        archive.export_snapshot(identifier)
        assert archive.read(identifier) == saved


def test_single_report_remains_single_with_no_cross_institution_invention(tmp_path):
    with _archive(tmp_path / "archive", CollectionSyntheticProvider()) as archive:
        reports, filings = _materials(archive, tmp_path, 1)
        result = finish(archive, archive.submit_analysis(_spec(reports, filings)))
        assert result["status"] == "completed", result["errors"]
        assert result["research_submode"] == "single"
        assert all(f["old"] is None and f["kind"] == "single" for f in result["findings"])
        assert result["research_synthesis"]["mode"] == "single"
        assert not result["research_synthesis"]["consensus"] and not result["research_synthesis"]["disagreements"]


def test_comprehensive_collection_with_real_financial_fixture_keeps_cross_identity(tmp_path):
    from decimal import Decimal

    from test_financial_dimensions_annual import annual_pdf
    from test_financial_workspace import _build_case

    from viewpoint_archive.financial_dimensions import DimensionValue

    # The workspace helper's own one-page profit-only PDF deliberately has no
    # issuer code, balance sheet or cash statement. Use a fresh complete native
    # annual original here; all three statements and identity witnesses must
    # survive the actual intake instead of weakening its production guard.
    case = _build_case(tmp_path / "financial-fixture")
    full_original = tmp_path / "complete-synthetic-annual.pdf"
    annual_pdf(full_original, security="600001")
    provider = CollectionSyntheticProvider()
    with _archive(tmp_path / "archive", provider, financial_config=case.root / "workspace.json") as archive:
        reports, support = _materials(archive, tmp_path, company="样本")
        reports = [archive.ingest(tmp_path / f"synthetic-report-{index}.pdf", report.meta.model_copy(
            update={"published_at": report.meta.published_at.replace(year=2026)}))
            for index, report in enumerate(reports)]
        filing = archive.ingest(full_original, DocumentMeta(company="样本",
            institution="样本股份有限公司", title="样本股份有限公司2025年年度报告", kind="disclosure",
            published_at=date(2026, 2, 20), date_note="Synthetic integration fixture date, not production data"))
        request = _spec(reports, support, mode="comprehensive", company="样本")
        request["cutoff"] = "2026-07-01"
        request["financial_document_ids"] = [filing.id]
        # Native three-statement preparation took 15.56 s on the Windows audit
        # host. Only extend this fixture's polling allowance; the task deadline
        # and shared model budget are unchanged.
        result = finish(archive, archive.submit_analysis(request), timeout=30)
        assert result["status"] == "completed", result["errors"]
        assert result["mode"] == "comprehensive" and result["research_submode"] == "synthesis"
        financial = result["financial_result"]["reports"][0]
        assert financial["document_id"] == filing.id and financial["filing_id"] == "600001-2025FY"
        assert financial["source_binding"]["status"] == "ready"
        assert not financial["source_binding"]["missing_primary_facts"]
        values = financial["dimensions"]["values"]
        current = {value["metric"]: Decimal(value["amount_cny"]) for value in values
                   if value["scope"] == "consolidated" and value["end"] == "2025-12-31"}
        assert {metric: current[metric] for metric in
                ("revenue", "parent_profit", "total_assets", "operating_cash_flow")} == {
                    "revenue": Decimal("1000"), "parent_profit": Decimal("90"),
                    "total_assets": Decimal("500"), "operating_cash_flow": Decimal("120")}
        assert values and all(value["pdf_sha256"] == filing.sha256 for value in values)
        restored = [DimensionValue.model_validate(value) for value in values]
        annual_values = [value for value in restored if (value.relative_proof or {}).get("version") == "annual-native-v1"]
        assert annual_values
        assert all(value.relative_proof["security"]["exact_text"] == "证券代码：600001" for value in annual_values)
        assert result["financial_interpretation"]
        rows = result["cross_validation"]["rows"]
        assert {row["report_document_id"] for row in rows} == {r.id for r in reports}
        assert {row["institution"] for row in rows} == {r.meta.institution for r in reports}
        assert {row["report_cutoff"] for row in rows} == {str(r.meta.published_at) for r in reports}
        assert result["comprehensive_interpretation"]
        assert "investment_research" not in result
        assert archive.replay(result["id"]) == result


def test_correct_one_report_preserves_other_findings_and_parent(tmp_path):
    with _archive(tmp_path / "archive", CollectionSyntheticProvider()) as archive:
        reports, filings = _materials(archive, tmp_path)
        parent = finish(archive, archive.submit_analysis(_spec(reports, filings)))
        target = next(f for f in parent["findings"] if f["origin_document_id"] == reports[1].id)
        child = finish(archive, archive.fork(parent["id"], target["id"], "Synthetic correction for second source only", "child"))
        assert child["status"] == "completed", child["errors"]
        assert child["parent"] == parent["id"]
        before, after = {f["id"]: f for f in parent["findings"]}, {f["id"]: f for f in child["findings"]}
        assert all(after[key] == value for key, value in before.items() if key != target["id"])
        assert after[target["id"]]["new"]["quote"]["document_id"] == reports[1].id
        assert after[target["id"]]["review_status"] == "reassessed"
        assert archive.read(parent["id"]) == parent
        assert archive.replay(child["id"]) == child


@pytest.mark.parametrize("count,limit", ((2, 8), (3, 12), (6, 24)))
def test_root_attempt_budget_shared_by_all_finding_corrections(tmp_path, count, limit):
    provider = CollectionSyntheticProvider()
    with _archive(tmp_path / "archive", provider) as archive:
        reports, filings = _materials(archive, tmp_path, count)
        parent = finish(archive, archive.submit_analysis(_spec(reports, filings)))
        assert parent["status"] == "completed", parent["errors"]
        assert parent["budget_limit"] == limit
        root_id = parent["id"]
        seen_attempts = parent["budget_used"]
        for index in range(limit):
            child_id = archive.fork(parent["id"], parent["findings"][0]["id"], f"Synthetic budget correction {index}", f"budget-child-{index}")
            child = finish(archive, child_id)
            with archive._db() as db:
                child_root = db.execute("SELECT budget_root FROM runs WHERE id=?", (child_id,)).fetchone()[0]
                actual_attempts = db.execute("SELECT COUNT(*) FROM attempts WHERE budget_root=?", (root_id,)).fetchone()[0]
            assert child_root == root_id
            assert seen_attempts <= actual_attempts <= limit
            assert child["budget_limit"] == limit
            seen_attempts = actual_attempts
            parent = child
            if child["status"] == "partial":
                assert actual_attempts == limit and child["budget_used"] == limit
                break
        else:
            pytest.fail("Budget cap was not reached by bounded synthetic corrections")
        assert len(provider.calls) == limit
        spent = parent
        exhausted = finish(archive, archive.fork(spent["id"], spent["findings"][0]["id"],
            "Synthetic correction after all root attempts are spent", "already-exhausted"))
        assert exhausted["status"] == "partial"
        assert exhausted["budget_limit"] == limit and exhausted["budget_used"] == limit
        assert len(provider.calls) == limit
        assert archive.read(spent["id"]) == spent


def test_failed_second_report_retains_first_and_third_with_explicit_partial_status(tmp_path):
    provider = CollectionSyntheticProvider()
    with _archive(tmp_path / "archive", provider) as archive:
        reports, filings = _materials(archive, tmp_path)
        provider.fail_document_id = reports[1].id
        result = finish(archive, archive.submit_analysis(_spec(reports, filings)))
        assert result["status"] == "partial"
        assert {f["origin_document_id"] for f in result["findings"]} == {reports[0].id, reports[2].id}
        assert any("Synthetic Broker B" in error and "未完成" in error for error in result["errors"])
        assert set(result["research_collection_result"]["document_ids"]) == {r.id for r in reports}
        assert archive.replay(result["id"]) == result


def test_cancel_second_report_preserves_first_original_and_reading_history(tmp_path):
    provider = CollectionSyntheticProvider()
    with _archive(tmp_path / "archive", provider) as archive:
        reports, filings = _materials(archive, tmp_path)
        provider.block_document_id = reports[1].id
        identifier = archive.submit_analysis(_spec(reports, filings))
        assert provider.block_started.wait(5), "Synthetic second report never started"
        archive.cancel(identifier)
        result = finish(archive, identifier)
        assert result["status"] == "cancelled"
        assert {f["origin_document_id"] for f in result["findings"]} == {reports[0].id}
        assert result["budget_used"] == 2
        assert reports[0].id in result["extractions"]
        assert result["research_collection_result"]["groups"]["possible_judgment"]
        assert result["research_synthesis"]
        assert archive.replay(identifier) == result
