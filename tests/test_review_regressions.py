import copy
import subprocess
import sys
import time
from datetime import date

import pytest
from reportlab.pdfgen import canvas

from viewpoint_archive.archive import RunArchive
from viewpoint_archive.domain import DocumentMeta
from viewpoint_archive.provider import CodexProvider, ModelFailure


class ReviewProvider:
    model = "independent-review-fixture"

    def __init__(self, *, quantity=False, kind="changed", bad_first_evidence=False,
                 bad_revision_quote=False, second_finding=False):
        self.calls = []
        self.quantity = quantity
        self.kind = kind
        self.bad_first_evidence = bad_first_evidence
        self.bad_revision_quote = bad_revision_quote
        self.second_finding = second_finding
        self.assess_calls = 0

    def propose(self, task, payload, schema, output_dir, deadline, cancelled):
        self.calls.append((task, copy.deepcopy(payload)))
        if task == "extract":
            quote = {"document_id": payload["document_id"], "page": 1,
                     "text": payload["pages"][0]["text"]}
            quantity = None
            if self.quantity:
                quantity = {"company": "Review Company", "metric": "Net profit", "period": "2099",
                            "period_type": "full-year", "scope": "consolidated", "basis": "attributable",
                            "nature": "forecast", "unit": "billion CNY",
                            "value": "12" if "12" in quote["text"] else "10"}
            point = {"id": "v1", "topic": "Revenue", "statement": quote["text"],
                     "stance": "positive", "rationale": "Revenue", "quote": quote, "quantity": quantity,
                     "claim": {"kind": "business_judgment", "subject": "公司整体",
                               "metric": "Revenue", "period": None, "raw_metric": "Revenue",
                               "measure": "qualitative"}}
            points = [point]
            if self.second_finding:
                second = copy.deepcopy(point)
                second["id"] = "v2"
                second["topic"] = "Other revenue"
                second["claim"]["metric"] = "Other revenue"
                second["claim"]["raw_metric"] = "Other revenue"
                points.append(second)
            return {"narrative": points, "financial": [], "outlook": [], "risks": [],
                    "coverage": [], "limitations": []}
        if task == "align":
            changes = [{"old_id": "v1", "new_id": "v1", "kind": self.kind,
                        "explanation": "Original comparison", "questions": ["Revenue"]}]
            if self.second_finding:
                changes.append({"old_id": "v2", "new_id": "v2", "kind": "maintained",
                                "explanation": "Unaffected comparison", "questions": ["Revenue"]})
            return {"changes": changes}
        if task == "revise":
            current = payload["current"]
            while current.get("old") is None and current.get("previous_version"):
                current = current["previous_version"]
            old, new = copy.deepcopy(current["old"]), copy.deepcopy(current["new"])
            old.pop("verified_quote", None)
            new.pop("verified_quote", None)
            old["statement"] = "Corrected old statement"
            new["statement"] = "Corrected new statement"
            if self.bad_revision_quote:
                new["quote"]["text"] = "A fabricated revision quotation"
            return {"old": old, "new": new, "kind": "uncertain",
                    "explanation": "Corrected comparison", "questions": ["Revenue"]}
        if task == "assess":
            self.assess_calls += 1
            return {"assessments": [
                {"finding_id": item["finding_id"], "side": item["side"], "status": "supports",
                 "explanation": "Fixture judgment only", "follow_up": [],
                 "citations": [] if self.bad_first_evidence and self.assess_calls == 1
                 else [{"evidence_id": item["evidence_ids"][0],
                        "text": payload["evidence_pool"][item["evidence_ids"][0]]["quote"]["text"]}]}
                for item in payload["items"]]}
        raise AssertionError(f"Unexpected task {task}")


def review_inputs(archive, tmp_path):
    documents = {}
    for title, published_at, kind, text in [
        ("old", date(2025, 3, 1), "report", "Revenue outlook 10"),
        ("new", date(2025, 5, 1), "report", "Revenue outlook 12"),
        ("early", date(2025, 2, 1), "disclosure", "Revenue evidence 10"),
        ("late", date(2025, 4, 1), "disclosure", "Revenue evidence 12"),
        ("future", date(2025, 6, 1), "disclosure", "Revenue evidence 999"),
    ]:
        path = tmp_path / f"review-{title}.pdf"
        writer = canvas.Canvas(str(path))
        writer.drawString(40, 700, text)
        writer.save()
        documents[title] = archive.ingest(path, DocumentMeta(
            company="Review Company", institution="Review Broker", title=title,
            kind=kind, published_at=published_at))
    return documents


def review_finish(archive, run_id):
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        snapshot = archive.read(run_id)
        if snapshot["status"] not in {"queued", "running"}:
            return snapshot
        time.sleep(0.01)
    raise AssertionError("Review fixture did not finish")


def review_run(archive, documents, request="review-parent"):
    return review_finish(archive, archive.submit(documents["old"].id, documents["new"].id, request))


def test_unbound_quantity_never_becomes_a_computed_revision(tmp_path):
    archive = RunArchive(tmp_path / "store", ReviewProvider(quantity=True))
    try:
        result = review_run(archive, review_inputs(archive, tmp_path))
        assert result["status"] == "completed", result["errors"]
        number = result["findings"][0]["number"]
        assert number["status"] == "needs_source_review"
        assert (number["proposed_old"], number["proposed_new"]) == ("10", "12")
        assert "difference" not in number and "percent" not in number and "formula" not in number
    finally:
        archive.close()


def test_revision_replaces_claim_and_preserves_other_findings_and_parent(tmp_path):
    provider = ReviewProvider(second_finding=True)
    archive = RunArchive(tmp_path / "store", provider)
    try:
        parent = review_run(archive, review_inputs(archive, tmp_path))
        child = review_finish(archive, archive.fork(parent["id"], "f1", "Correct the pairing.", "revision"))
        assert child["status"] == "completed", child["errors"]
        revised = child["findings"][0]
        assert revised["kind"] == "uncertain" and revised["explanation"] == "Corrected comparison"
        assert revised["old"]["statement"] == "Corrected old statement"
        assert revised["new"]["statement"] == "Corrected new statement"
        assert revised["review_status"] == "reassessed"
        assert revised["previous_version"]["explanation"] == parent["findings"][0]["explanation"]
        assert child["findings"][1] == parent["findings"][1]
        assert archive.read(parent["id"]) == parent
        assert archive.replay(child["id"]) == child
        assert child["budget_used"] == 6
    finally:
        archive.close()


def test_bad_revision_quote_keeps_correction_pending_and_withdraws_current_claim(tmp_path):
    archive = RunArchive(tmp_path / "store", ReviewProvider(bad_revision_quote=True))
    try:
        parent = review_run(archive, review_inputs(archive, tmp_path))
        child = review_finish(archive, archive.fork(parent["id"], "f1", "Check the source.", "bad-revision"))
        finding = child["findings"][0]
        assert child["status"] == "partial" and child["errors"]
        assert finding["review_status"] == "pending"
        assert finding["old"] is None and finding["new"] is None
        assert finding["quotes"] == [] and finding["number"] == {} and finding["evidence"] == []
        assert finding["previous_version"]["old"] == parent["findings"][0]["old"]
        assert archive.read(parent["id"]) == parent
    finally:
        archive.close()


def test_exhausted_shared_budget_keeps_current_claim_pending(tmp_path):
    provider = ReviewProvider()
    archive = RunArchive(tmp_path / "store", provider)
    try:
        current = review_run(archive, review_inputs(archive, tmp_path))
        for index in range(3):
            current = review_finish(archive, archive.fork(current["id"], "f1", "Recheck.", f"revision-{index}"))
        assert current["status"] == "partial" and current["budget_used"] == 8
        assert len(provider.calls) == 8
        finding = current["findings"][0]
        assert finding["review_status"] == "pending" and finding["old"] is None and finding["new"] is None
        assert finding["quotes"] == [] and finding["evidence"] == [] and finding["number"] == {}
        assert finding["previous_version"]["old"] is not None
    finally:
        archive.close()


@pytest.mark.parametrize("kind", ["new", "not_mentioned"])
def test_one_sided_change_rejects_two_sided_model_pair(tmp_path, kind):
    provider = ReviewProvider(kind=kind)
    archive = RunArchive(tmp_path / "store", provider)
    try:
        result = review_run(archive, review_inputs(archive, tmp_path))
        assert result["status"] == "partial" and result["errors"]
        assert len(result["findings"]) == 2
        assert all(f["kind"] == "uncertain" for f in result["findings"])
        assert all(bool(f["old"]) != bool(f["new"]) for f in result["findings"])
        assert any(r["disposition"] == "rejected" for r in result["pairing_rejections"])
        assert [task for task, _ in provider.calls] == ["extract", "extract", "align", "assess"]
    finally:
        archive.close()


def test_future_tamper_is_irrelevant_but_used_source_tamper_blocks_replay(tmp_path):
    archive = RunArchive(tmp_path / "store", ReviewProvider())
    try:
        documents = review_inputs(archive, tmp_path)
        future = documents["future"]
        (archive.root / "sources" / f"{future.sha256}.pdf").write_bytes(b"changed irrelevant source")
        result = review_run(archive, documents)
        assert result["status"] == "completed", result["errors"]
        assert future.id not in result["source_ids"]
        assert archive.replay(result["id"]) == result
        used = documents["early"]
        (archive.root / "sources" / f"{used.sha256}.pdf").write_bytes(b"changed used source")
        with pytest.raises(ValueError, match="被改变"):
            archive.replay(result["id"])
    finally:
        archive.close()


def test_repaired_evidence_errors_are_history_instead_of_current_errors(tmp_path):
    archive = RunArchive(tmp_path / "store", ReviewProvider(bad_first_evidence=True))
    try:
        parent = review_run(archive, review_inputs(archive, tmp_path))
        assert parent["status"] == "partial" and parent["errors"]
        child = review_finish(archive, archive.fork(parent["id"], "f1", "Find valid citations.", "repair"))
        assert child["status"] == "completed" and child["errors"] == []
        assert child["parent_errors"] == parent["errors"]
        assert child["findings"][0]["review_status"] == "reassessed"
        assert {item["status"] for item in child["findings"][0]["evidence"]} == {"supports"}
        assert archive.read(parent["id"]) == parent
    finally:
        archive.close()


def test_provider_deadline_works_when_large_input_is_never_read(tmp_path, monkeypatch):
    original = subprocess.Popen
    started_processes = []

    def never_read_input(command, **kwargs):
        child = original([sys._base_executable, "-c", "import time; time.sleep(30)"], **kwargs)
        started_processes.append(child)
        return child

    def terminate_fixture(child):
        child.kill()
        child.wait(timeout=3)

    monkeypatch.setattr("viewpoint_archive.provider.subprocess.Popen", never_read_input)
    monkeypatch.setattr("viewpoint_archive.provider._stop_process", terminate_fixture)
    started = time.monotonic()
    try:
        with pytest.raises(ModelFailure) as error:
            CodexProvider(executable=sys.executable).propose(
                "extract", {"text": "x" * 250_000}, {}, tmp_path / "model-call",
                time.monotonic() + 0.1, lambda: False)
        assert error.value.status == "timeout"
        assert time.monotonic() - started < 3
        assert all(child.poll() is not None for child in started_processes)
    finally:
        for child in started_processes:
            if child.poll() is None:
                terminate_fixture(child)
