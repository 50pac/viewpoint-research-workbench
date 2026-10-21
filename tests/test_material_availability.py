"""Printed dates do not establish that a later-listed report was public earlier."""
import copy
import json
from contextlib import contextmanager
from datetime import date

import pytest
import test_online_analysis_ui as online_helpers
from test_archive import SyntheticProvider, finish

from viewpoint_archive.analysis_workflow import normalize_spec
from viewpoint_archive.archive import RunArchive
from viewpoint_archive.domain import DocumentMeta
from viewpoint_archive.material_availability import source_available_dates
from viewpoint_archive.workflow_state import DraftStore, scope_key

COMPANY = online_helpers.COMPANY
PRINTED = date(2026, 8, 29)
LISTED = date(2026, 9, 2)
SOURCE = "https://pdf.dfcfw.com/pdf/H3_AP20260902123456789_1.pdf"


@pytest.fixture
def original(tmp_path):
    archive = RunArchive(tmp_path / "availability-archive", SyntheticProvider())
    path = tmp_path / "original-report.txt"
    path.write_text("Revenue outlook improved. Company research report dated 2026-08-29.", encoding="utf-8")
    doc = archive.ingest(path, DocumentMeta(company=COMPANY["short_name"], institution="示例证券",
        title="公司研究报告", kind="report", published_at=PRINTED, source_url=SOURCE))
    try:
        yield archive, doc
    finally:
        archive.close()


def receipt(doc, listing="2026-09-02"):
    return {"id": "source-receipt-" + listing, "status": "completed", "document_id": doc.id,
        "sha256": doc.sha256, "metadata": doc.meta.model_dump(mode="json"),
        "provenance": {"sha256": doc.sha256, "original_source_url": SOURCE,
            "candidate": {"company_id": "上交所:600123", "company_name": COMPANY["name"],
                "short_name": COMPANY["short_name"], "code": "600123", "exchange": "上交所",
                "source_url": SOURCE, "kind": "report", "institution": doc.meta.institution,
                "title": doc.meta.title, "published_at": listing},
            "verification": {"company_matched": True, "code_matched": True,
                "institution_matched": True, "date_conflict": False,
                "effective_published_at": str(PRINTED), "printed_dates": [str(PRINTED)]}}}


def save_receipt(archive, job):
    with archive._db() as db:
        db.execute("CREATE TABLE IF NOT EXISTS material_jobs "
            "(id TEXT PRIMARY KEY,status TEXT NOT NULL,cancelled INTEGER NOT NULL DEFAULT 0,value TEXT NOT NULL)")
        db.execute("INSERT OR REPLACE INTO material_jobs(id,status,value) VALUES(?,?,?)",
            (job["id"], job["status"], json.dumps(job, ensure_ascii=False)))


def request(doc, cutoff, identifier="new-request", **changes):
    return {"request_id": identifier, "mode": "research", "company": COMPANY, "cutoff": cutoff,
        "financial_document_ids": [], "report_document_ids": [doc.id], "supporting_document_ids": [], **changes}


def test_original_date_without_proven_directory_evidence_keeps_existing_behavior(original):
    archive, doc = original
    assert source_available_dates(archive, [doc]) == {doc.id: PRINTED}
    normalized = normalize_spec(archive, request(doc, "2026-08-30"))
    assert normalized["report_document_ids"] == [doc.id]


def test_trusted_original_listing_date_gates_new_task_without_changing_original(original):
    archive, doc = original
    before = doc.model_dump(mode="json")
    save_receipt(archive, receipt(doc))
    assert source_available_dates(archive, [doc]) == {doc.id: LISTED}
    assert source_available_dates(archive, archive.document_summaries()) == {doc.id: LISTED}
    with pytest.raises(ValueError, match="公开日晚于分析截止日"):
        normalize_spec(archive, request(doc, "2026-08-30"))
    with pytest.raises(ValueError, match="公开日期范围"):
        normalize_spec(archive, request(doc, "2026-09-10", material_end="2026-08-30"))
    assert normalize_spec(archive, request(doc, "2026-09-02"))["report_document_ids"] == [doc.id]
    assert archive.documents(ids=[doc.id])[0].model_dump(mode="json") == before


def test_our_explicit_original_listing_marker_is_not_overridden_by_corrected_candidate(original):
    archive, doc = original
    noted = doc.model_copy(update={"meta": doc.meta.model_copy(update={"date_note":
        "目录原标示日期2026-09-02；用户确认采用原文日期2026-08-29；原文唯一明确报告日期"})})
    assert source_available_dates(archive, [noted]) == {doc.id: LISTED}
    job = receipt(doc, listing="2026-08-29")
    job["provenance"]["candidate"]["date_basis"] = "目录原标示日期2026-09-02；用户确认采用原文日期2026-08-29"
    save_receipt(archive, job)
    assert source_available_dates(archive, [doc]) == {doc.id: LISTED}
    early = noted.model_copy(update={"meta": noted.meta.model_copy(update={"date_note": "目录原标示日期2026-08-20"})})
    assert source_available_dates(archive, [early]) == {doc.id: PRINTED}


def test_earliest_successful_identity_matched_directory_proof_is_used(original):
    archive, doc = original
    for listing in ("2026-09-05", "2026-09-02", "2026-09-01"):
        save_receipt(archive, receipt(doc, listing))
    assert source_available_dates(archive, [doc]) == {doc.id: date(2026, 9, 1)}


@pytest.mark.parametrize("path,value", [
    (("status",), "failed"), (("document_id",), "another-document"),
    (("sha256",), "b" * 64), (("provenance", "sha256"), "b" * 64),
    (("provenance", "original_source_url"), "https://example.com/different.pdf"),
    (("provenance", "candidate", "source_url"), "https://example.com/different.pdf"),
    (("provenance", "candidate", "company_name"), "错误公司"),
    (("provenance", "candidate", "short_name"), "错误简称"),
    (("provenance", "candidate", "institution"), "错误机构"),
    (("provenance", "candidate", "title"), "公司研究报告（更正后）"),
    (("provenance", "candidate", "kind"), "disclosure"),
    (("provenance", "candidate", "company_id"), "深交所:600123"),
    (("provenance", "verification", "company_matched"), False),
    (("provenance", "verification", "institution_matched"), False),
    (("provenance", "verification", "code_matched"), False),
    (("provenance", "verification", "date_conflict"), True),
    (("provenance", "verification", "effective_published_at"), "2026-08-28"),
    (("metadata", "published_at"), "2026-08-28"),
])
def test_unverified_wrong_original_or_identity_cannot_supply_listing_date(original, path, value):
    archive, doc = original
    job = receipt(doc)
    target = job
    for key in path[:-1]:
        target = target[key]
    target[path[-1]] = value
    # Neither full-name nor short-name alone can prove a deliberately mismatched company.
    if path[-1] in {"company_name", "short_name"}:
        job["provenance"]["candidate"].update(company_name="错误公司", short_name="错误简称")
    save_receipt(archive, job)
    assert source_available_dates(archive, [doc]) == {doc.id: PRINTED}


def test_lightweight_summary_uses_one_batched_receipt_query(original, monkeypatch):
    archive, doc = original
    save_receipt(archive, receipt(doc))
    summaries = archive.document_summaries()
    statements = []
    database = archive._db

    @contextmanager
    def observed_database():
        with database() as db:
            db.set_trace_callback(statements.append)
            try:
                yield db
            finally:
                db.set_trace_callback(None)

    monkeypatch.setattr(archive, "_db", observed_database)
    assert source_available_dates(archive, summaries) == {doc.id: LISTED}
    assert sum("SELECT value FROM material_jobs" in query for query in statements) == 1
    assert sum("SELECT id,json_extract(value,'$.sha256') FROM documents" in query for query in statements) == 1


def test_preexisting_frozen_request_and_replay_remain_readable_after_new_proof(original):
    archive, doc = original
    supplied = request(doc, "2026-08-30", "old-frozen-request")
    run = archive.submit_analysis(supplied)
    result = finish(archive, run)
    frozen = copy.deepcopy(result)
    save_receipt(archive, receipt(doc))
    assert archive.submit_analysis(supplied) == run
    assert archive.replay(run) == frozen and archive.read(run) == frozen
    with pytest.raises(ValueError, match="公开日晚于分析截止日"):
        archive.submit_analysis(request(doc, "2026-08-30", "new-after-proof"))


def test_picker_explains_two_dates_and_filters_by_proven_public_availability(original):
    archive, doc = original
    save_receipt(archive, receipt(doc))
    store = DraftStore(archive)
    key = scope_key("research", COMPANY)
    store.save("global", company=COMPANY, company_candidates=[COMPANY], mode="research")
    store.save(key, report_ids=[doc.id], material_start="2026-01-01", material_end="2026-08-30")
    ui = online_helpers.app(archive)
    assert ui.button(key=key + "-start").disabled
    captions = "\n".join(item.value for item in ui.caption)
    assert "可证实公开日：2026-09-02" in captions and "原文报告日：2026-08-29" in captions
    ui.date_input(key=key + "-material-end").set_value(LISTED).run()
    online_helpers.assert_clean(ui)
    assert not ui.button(key=key + "-start").disabled
    assert archive.documents(ids=[doc.id])[0].meta.published_at == PRINTED
