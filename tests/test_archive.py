import time
from datetime import date
from pathlib import Path

import pytest
from reportlab.pdfgen import canvas

from viewpoint_archive.archive import RunArchive
from viewpoint_archive.domain import DocumentMeta
from viewpoint_archive.provider import ModelFailure


class SyntheticProvider:
    model = "synthetic-test-only"

    def __init__(self, bad_quote=False, slow=False):
        self.calls = []
        self.bad_quote = bad_quote
        self.slow = slow

    def propose(self, task, payload, schema, output_dir, deadline, cancelled):
        self.calls.append((task, payload))
        if self.slow:
            while not cancelled() and time.monotonic() < deadline:
                time.sleep(0.01)
            raise ModelFailure("cancelled" if cancelled() else "timeout", "test interruption")
        if task == "extract":
            quote = {"document_id": payload["document_id"], "page": 1,
                     "text": "fabricated quote" if self.bad_quote else payload["pages"][0]["text"]}
            return {"narrative": [{"id": "v1", "topic": "Revenue", "statement": quote["text"],
                    "stance": "positive", "rationale": "Revenue increased", "quote": quote,
                    "quantity": None, "claim": {"kind": "business_judgment", "subject": "公司整体",
                    "metric": "Revenue", "period": None, "raw_metric": "Revenue",
                    "measure": "qualitative"}}], "financial": [], "outlook": [], "risks": [], "coverage": [],
                    "limitations": ["Synthetic test output, not financial evaluation"]}
        if task == "align":
            return {"changes": [{"old_id": "v1", "new_id": "v1", "kind": "changed",
                    "explanation": "Revenue outlook changed", "questions": ["Revenue"]}]}
        if task == "revise":
            current = payload["current"]
            return {"old": {k: v for k, v in current["old"].items() if k != "verified_quote"},
                    "new": {k: v for k, v in current["new"].items() if k != "verified_quote"},
                    "kind": "uncertain", "explanation": "Revised after correction",
                    "questions": ["Revenue"]}
        return {"assessments": [{"finding_id": item["finding_id"], "side": item["side"],
                "status": "supports", "explanation": "Synthetic judgment", "follow_up": [],
                "citations": [{"evidence_id": item["evidence_ids"][0],
                               "text": payload["evidence_pool"][item["evidence_ids"][0]]["quote"]["text"]}]}
                for item in payload["items"]]}


def pdf(path: Path, text: str):
    writer = canvas.Canvas(str(path))
    writer.drawString(40, 700, text)
    writer.save()
    return path


def inputs(archive, tmp_path):
    ids = []
    for title, published, kind, content in [
        ("old", date(2025, 3, 1), "report", "Revenue outlook 10"),
        ("new", date(2025, 5, 1), "report", "Revenue outlook 12"),
        ("early", date(2025, 2, 1), "disclosure", "Revenue increased 10"),
        ("late", date(2025, 4, 1), "disclosure", "Revenue increased 12"),
        ("future", date(2025, 6, 1), "disclosure", "Revenue increased 999"),
    ]:
        meta = DocumentMeta(company="Company", institution="Broker", title=title, kind=kind,
                            published_at=published)
        doc = archive.ingest(pdf(tmp_path / f"{title}.pdf", content), meta)
        ids.append(doc.id)
    return ids


def finish(archive, run_id, *, timeout=15):
    until = time.monotonic() + timeout
    while time.monotonic() < until:
        result = archive.read(run_id)
        if result["status"] not in {"queued", "running"}:
            return result
        time.sleep(0.02)
    raise AssertionError("Test run did not finish")


def test_full_run_dual_cutoffs_replay_idempotency_and_revision(tmp_path):
    provider = SyntheticProvider()
    archive = RunArchive(tmp_path / "store", provider)
    try:
        ids = inputs(archive, tmp_path)
        run = archive.submit(ids[0], ids[1], "first")
        assert archive.submit(ids[0], ids[1], "first") == run
        result = finish(archive, run)
        assert result["status"] == "completed", result["errors"]
        assessments = provider.calls[-1][1]["items"]
        pool = provider.calls[-1][1]["evidence_pool"]
        before = next(item for item in assessments if item["side"] == "old")
        after = next(item for item in assessments if item["side"] == "new")
        assert {pool[h]["quote"]["document_id"] for h in before["evidence_ids"]} == {ids[2]}
        assert ids[3] in {pool[h]["quote"]["document_id"] for h in after["evidence_ids"]}
        assert all(pool[h]["quote"]["document_id"] != ids[4]
                   for item in assessments for h in item["evidence_ids"])
        for item in assessments:
            expected = pool[item["evidence_ids"][0]]["quote"]
            saved = next(entry for entry in result["findings"][0]["evidence"]
                         if entry["side"] == item["side"])["citations"][0]
            assert (saved["document_id"], saved["page"]) == (
                expected["document_id"], expected["page"])
            assert saved["text"] == expected["text"]
            assert saved["end"] - saved["start"] == len(saved["text"])
        calls = len(provider.calls)
        assert archive.replay(run) == result and len(provider.calls) == calls
        exported = archive.export_snapshot(run)
        assert exported["sources"][ids[0]]["title"] == "old"
        assert exported["export_provenance"]["snapshot_sha256"]
        assert archive.read(run) == result and len(provider.calls) == calls
        child = archive.fork(run, "f1", "Check again", "revision")
        revision = finish(archive, child)
        assert revision["budget_used"] == 6 and len(provider.calls) == 6
        assert revision["findings"][0]["review_status"] == "reassessed"
        assert revision["findings"][0]["kind"] == "uncertain"
        assert revision["findings"][0]["explanation"] == "Revised after correction"
        assert archive.read(run) == result
        archive.cancel(run)
        assert archive.read(run) == result
        parent = child
        for n in range(2):
            parent = archive.fork(parent, "f1", "Check again", f"revision-{n}")
            last = finish(archive, parent)
        assert last["status"] == "partial" and last["budget_used"] == 8
        assert last["findings"][0]["review_status"] == "pending"
        assert last["findings"][0]["evidence"] == []
        assert len(provider.calls) == 8
    finally:
        archive.close()


def test_fabricated_quote_is_rejected_before_alignment(tmp_path):
    provider = SyntheticProvider(bad_quote=True)
    archive = RunArchive(tmp_path / "store", provider)
    try:
        ids = inputs(archive, tmp_path)
        result = finish(archive, archive.submit(ids[0], ids[1], "fake"))
        assert result["status"] == "failed" and not result["findings"]
        assert len(provider.calls) == 1 and result["budget_used"] == 1
        assert any("引用拒绝" in e for e in result["errors"])
    finally:
        archive.close()


def test_cancel_stops_work_and_preserves_spent_attempt(tmp_path):
    provider = SyntheticProvider(slow=True)
    archive = RunArchive(tmp_path / "store", provider)
    try:
        ids = inputs(archive, tmp_path)
        run = archive.submit(ids[0], ids[1], "cancel")
        until = time.monotonic() + 5
        while not provider.calls and time.monotonic() < until:
            time.sleep(0.01)
        archive.cancel(run)
        result = finish(archive, run)
        assert result["status"] == "cancelled" and result["budget_used"] == 1
        assert len(provider.calls) == 1
    finally:
        archive.close()


def test_source_tamper_and_multiple_service_instances_fail_closed(tmp_path):
    archive = RunArchive(tmp_path / "store", SyntheticProvider())
    try:
        with pytest.raises(RuntimeError, match="已有"):
            RunArchive(tmp_path / "store", SyntheticProvider())
        ids = inputs(archive, tmp_path)
        run = archive.submit(ids[0], ids[1], "first")
        finish(archive, run)
        old = next(d for d in archive.documents() if d.id == ids[0])
        source = archive.root / "sources" / f"{old.sha256}.pdf"
        source.write_bytes(b"changed")
        with pytest.raises(ValueError, match="被改变"):
            archive.replay(run)
    finally:
        archive.close()


def test_changed_metadata_creates_new_source_revision(tmp_path):
    archive = RunArchive(tmp_path / "store", SyntheticProvider())
    try:
        ids = inputs(archive, tmp_path)
        old = next(d for d in archive.documents() if d.id == ids[0])
        changed = archive.ingest(tmp_path / "old.pdf", old.meta.model_copy(update={"date_conflict": True}))
        assert changed.id != old.id and changed.sha256 == old.sha256
        assert not next(d for d in archive.documents() if d.id == old.id).meta.date_conflict
        with pytest.raises(ValueError, match="日期"):
            archive.submit(changed.id, ids[1], "bad-date")
    finally:
        archive.close()
