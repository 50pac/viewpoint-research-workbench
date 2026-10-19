from __future__ import annotations

import hashlib
import json
import sqlite3
import time
from collections import Counter
from datetime import date
from pathlib import Path

import pytest
from reportlab.pdfgen import canvas

from viewpoint_archive import corpus
from viewpoint_archive.archive import RunArchive
from viewpoint_archive.domain import DocumentMeta
from viewpoint_archive.sources import SourceFetchError

OLD_DATE = date(2025, 3, 1)
NEW_DATE = date(2025, 5, 1)


class SupplementProvider:
    model = "synthetic-supplement-test-only"

    def __init__(self, insufficient_sides=()):
        self.calls = []
        self.insufficient_sides = set(insufficient_sides)

    def propose(self, task, payload, schema, output_dir, deadline, cancelled):
        self.calls.append((task, payload))
        if task == "extract":
            quote = {"document_id": payload["document_id"], "page": 1, "text": payload["pages"][0]["text"]}
            return {"narrative": [{"id": "v1", "topic": "Revenue", "statement": quote["text"],
                    "stance": "positive", "rationale": "Revenue increased", "quote": quote,
                    "quantity": None, "claim": {"kind": "business_judgment", "subject": "公司整体",
                    "metric": "Revenue", "period": None, "raw_metric": "Revenue",
                    "measure": "qualitative"}}], "financial": [], "outlook": [], "risks": [], "coverage": [],
                    "limitations": ["Synthetic output; not financial accuracy evidence"]}
        if task == "align":
            return {"changes": [{"old_id": "v1", "new_id": "v1", "kind": "changed",
                    "explanation": "Revenue outlook changed", "questions": ["Revenue"]}]}
        if task == "revise":
            finding = payload["current"]
            return {"old": {key: value for key, value in finding["old"].items() if key != "verified_quote"},
                    "new": {key: value for key, value in finding["new"].items() if key != "verified_quote"},
                    "kind": "uncertain", "explanation": "Revised after review", "questions": ["Revenue"]}
        assert task == "assess"
        return {"assessments": [
            {"finding_id": item["finding_id"], "side": item["side"],
             "status": "insufficient" if item["side"] in self.insufficient_sides else "supports",
             "explanation": "Synthetic evidence assessment", "follow_up": ["Revenue"],
             "citations": [] if item["side"] in self.insufficient_sides else
                [{"evidence_id": item["evidence_ids"][0],
                  "text": payload["evidence_pool"][item["evidence_ids"][0]]["quote"]["text"]}]}
            for item in payload["items"]
        ]}


class RecordingCatalog:
    def __init__(self, available=(), failure_status=None):
        self.available = list(available)
        self.failure_status = failure_status
        self.calls = []

    def fetch(self, query, company, cutoff, exclude_urls, output_dir, deadline, cancelled, limit=3):
        assert deadline > time.monotonic()
        assert not cancelled()
        chosen = [(path, meta) for path, meta in self.available
                  if meta.company == company and meta.published_at < cutoff and meta.source_url not in exclude_urls]
        chosen.sort(key=lambda item: item[1].published_at, reverse=True)
        chosen = chosen[:limit]
        self.calls.append({"query": query, "cutoff": cutoff, "limit": limit,
                           "excluded": set(exclude_urls), "returned": [meta.source_url for _, meta in chosen]})
        if self.failure_status and len(self.calls) == 1:
            raise SourceFetchError(self.failure_status, "Simulated official download interruption",
                                   completed=chosen, failures=[{"source_url": "https://static.cninfo.com.cn/bad.pdf",
                                                               "error": "Simulated incomplete download"}])
        return chosen


def _pdf(path: Path, text: str) -> Path:
    writer = canvas.Canvas(str(path), invariant=1)
    writer.drawString(40, 700, text)
    writer.save()
    return path


def _disclosure(tmp_path, name, published):
    return (_pdf(tmp_path / f"{name}.pdf", f"Revenue increased in {name}"),
            DocumentMeta(company="Company", institution="Issuer", title=name, kind="disclosure",
                         published_at=published, source_url=f"https://static.cninfo.com.cn/{name}.pdf"))


def _reports(archive, tmp_path):
    result = []
    for name, published, text in (("old", OLD_DATE, "Revenue outlook 10"),
                                  ("new", NEW_DATE, "Revenue outlook 12")):
        result.append(archive.ingest(
            _pdf(tmp_path / f"{name}.pdf", text),
            DocumentMeta(company="Company", institution="Broker", title=name,
                         kind="report", published_at=published),
        ))
    return result


def _finish(archive, run_id):
    deadline = time.monotonic() + 15
    while time.monotonic() < deadline:
        result = archive.read(run_id)
        if result["status"] not in {"queued", "running"}:
            return result
        time.sleep(0.01)
    raise AssertionError("Supplement test run did not finish")


def _events(archive, run_id, kind):
    with sqlite3.connect(archive.root / "archive.sqlite3") as connection:
        rows = connection.execute("SELECT value FROM events WHERE run_id=? AND kind=? ORDER BY seq",
                                  (run_id, kind)).fetchall()
    return [json.loads(row[0]) for row in rows]


def test_supported_local_evidence_never_triggers_supplement(tmp_path):
    provider, catalog = SupplementProvider(), RecordingCatalog()
    archive = RunArchive(tmp_path / "store", provider, catalog=catalog)
    try:
        old, new = _reports(archive, tmp_path)
        archive.ingest(*_disclosure(tmp_path, "local", date(2025, 2, 1)))
        run = archive.submit(old.id, new.id, "local-supported")
        result = _finish(archive, run)
        assert result["status"] == "completed", result["errors"]
        assert {item["status"] for item in result["findings"][0]["evidence"]} == {"supports"}
        assert catalog.calls == []
        assert _events(archive, run, "official_lookup") == []
    finally:
        archive.close()


def test_supplement_uses_both_report_cutoffs_and_three_file_limit_across_sides(tmp_path):
    early = _disclosure(tmp_path, "early", date(2025, 2, 1))
    late_a = _disclosure(tmp_path, "late-a", date(2025, 4, 1))
    late_b = _disclosure(tmp_path, "late-b", date(2025, 4, 2))
    catalog = RecordingCatalog([early, late_a, late_b])
    provider = SupplementProvider()
    archive = RunArchive(tmp_path / "store", provider, catalog=catalog)
    try:
        old, new = _reports(archive, tmp_path)
        run = archive.submit(old.id, new.id, "both-cutoffs")
        result = _finish(archive, run)
        assert result["status"] == "completed", result["errors"]
        assert [(call["cutoff"], call["limit"]) for call in catalog.calls] == [(OLD_DATE, 3), (NEW_DATE, 2)]
        assert early[1].source_url in catalog.calls[1]["excluded"]
        assert len(_events(archive, run, "official_import")) == 3
        assert result["lookup_rounds"] == 1
        documents = {doc.id: doc for doc in archive.documents()}
        payload = next(payload for task, payload in provider.calls if task == "assess")
        items, pool = payload["items"], payload["evidence_pool"]
        old_hits = next([pool[key] for key in item["evidence_ids"]] for item in items if item["side"] == "old")
        new_hits = next([pool[key] for key in item["evidence_ids"]] for item in items if item["side"] == "new")
        assert {documents[hit["quote"]["document_id"]].meta.source_url for hit in old_hits} == {early[1].source_url}
        assert {documents[hit["quote"]["document_id"]].meta.source_url for hit in new_hits} == {
            early[1].source_url, late_a[1].source_url, late_b[1].source_url,
        }
        saved_calls = len(provider.calls), len(catalog.calls)
        assert archive.replay(run) == result
        assert (len(provider.calls), len(catalog.calls)) == saved_calls
    finally:
        archive.close()


def test_only_insufficient_side_triggers_fetch_even_with_existing_local_hits(tmp_path):
    provider, catalog = SupplementProvider(insufficient_sides={"new"}), RecordingCatalog()
    archive = RunArchive(tmp_path / "store", provider, catalog=catalog)
    try:
        old, new = _reports(archive, tmp_path)
        archive.ingest(*_disclosure(tmp_path, "local", date(2025, 2, 1)))
        result = _finish(archive, archive.submit(old.id, new.id, "new-insufficient"))
        assert result["status"] == "completed", result["errors"]
        assert [call["cutoff"] for call in catalog.calls] == [NEW_DATE]
        statuses = {item["side"]: item["status"] for item in result["findings"][0]["evidence"]}
        assert statuses == {"old": "supports", "new": "insufficient"}
        assert any("目录没有" in limitation for limitation in result["limitations"])
    finally:
        archive.close()


def test_two_lookup_rounds_are_shared_with_descendants_and_each_imports_at_most_three(tmp_path):
    available = [_disclosure(tmp_path, f"early-{index}", date(2025, 2, index + 1)) for index in range(3)]
    available += [_disclosure(tmp_path, f"late-{index}", date(2025, 4, index + 1)) for index in range(3)]
    provider = SupplementProvider(insufficient_sides={"old", "new"})
    catalog = RecordingCatalog(available)
    archive = RunArchive(tmp_path / "store", provider, catalog=catalog)
    try:
        old, new = _reports(archive, tmp_path)
        run = archive.submit(old.id, new.id, "two-rounds")
        result = _finish(archive, run)
        assert result["status"] == "completed", result["errors"]
        assert result["lookup_rounds"] == 2
        lookups = _events(archive, run, "official_lookup")
        per_round = Counter()
        assert len(lookups) == len(catalog.calls)
        for event, call in zip(lookups, catalog.calls):
            per_round[event["round"]] += len(call["returned"])
        assert dict(per_round) == {1: 3, 2: 3}
        assert len(_events(archive, run, "official_import")) == 6

        catalog_calls = len(catalog.calls)
        child = archive.fork(run, "f1", "Recheck the explanation", "review-after-two-rounds")
        revised = _finish(archive, child)
        assert revised["status"] == "completed", revised["errors"]
        assert revised["findings"][0]["review_status"] == "reassessed"
        assert len(catalog.calls) == catalog_calls
        with sqlite3.connect(archive.root / "archive.sqlite3") as connection:
            assert connection.execute("SELECT COUNT(*) FROM lookups").fetchone()[0] == 2
        assert archive.read(run) == result
        assert archive.replay(child) == revised
        assert len(catalog.calls) == catalog_calls
    finally:
        archive.close()


def test_empty_catalog_rounds_are_still_shared_across_multiple_corrections(tmp_path):
    provider, catalog = SupplementProvider(), RecordingCatalog()
    archive = RunArchive(tmp_path / "store", provider, catalog=catalog)
    try:
        old, new = _reports(archive, tmp_path)
        parent = archive.submit(old.id, new.id, "empty-parent")
        original = _finish(archive, parent)
        assert original["lookup_rounds"] == 1
        assert len(catalog.calls) == 2
        child = archive.fork(parent, "f1", "Check the missing evidence again", "empty-child")
        revised = _finish(archive, child)
        assert revised["lookup_rounds"] == 2
        assert len(catalog.calls) == 4
        grandchild = archive.fork(child, "f1", "Keep the unresolved question visible", "empty-grandchild")
        final = _finish(archive, grandchild)
        assert final["status"] == "completed", final["errors"]
        assert len(catalog.calls) == 4
        assert {item["status"] for item in final["findings"][0]["evidence"]} == {"insufficient"}
        with sqlite3.connect(archive.root / "archive.sqlite3") as connection:
            assert connection.execute("SELECT COUNT(*) FROM lookups").fetchone()[0] == 2
        assert archive.replay(parent) == original
    finally:
        archive.close()


@pytest.mark.parametrize("failure_status,expected_status", [
    ("failed", "partial"), ("cancelled", "cancelled"), ("timeout", "partial"),
])
def test_supplement_failure_retains_completed_downloads_and_prior_findings(
    tmp_path, monkeypatch, failure_status, expected_status,
):
    completed = _disclosure(tmp_path, "completed-before-error", date(2025, 2, 1))
    catalog = RecordingCatalog([completed], failure_status=failure_status)
    provider = SupplementProvider()
    archive = RunArchive(tmp_path / "store", provider, catalog=catalog)
    try:
        old, new = _reports(archive, tmp_path)
        parse_attempts = []
        original_parse = corpus.parse_pdf

        def record_parse(path, metadata, **kwargs):
            parse_attempts.append(path)
            return original_parse(path, metadata, **kwargs)

        monkeypatch.setattr(corpus, "parse_pdf", record_parse)
        run = archive.submit(old.id, new.id, f"partial-{failure_status}")
        result = _finish(archive, run)
        assert result["status"] == expected_status, result["errors"]
        assert len(result["findings"]) == 1
        assert result["findings"][0]["quotes"]
        assert result["errors"]
        imported = [doc for doc in archive.documents() if doc.meta.source_url == completed[1].source_url]
        if failure_status == "failed":
            assert len(imported) == 1
            assert imported[0].id in result["source_ids"]
            assert len(parse_attempts) == 1
        else:
            assert imported == [], "Cancelled downloads must not become searchable without parsing"
            assert parse_attempts == [], "Cancellation or timeout must not start an expensive PDF parse"
            assert [task for task, _ in provider.calls] == ["extract", "extract", "align"]
            pending = result["pending_imports"]
            assert len(pending) == 1
            assert pending[0]["status"] == "downloaded_not_parsed"
            assert pending[0]["metadata"]["source_url"] == completed[1].source_url
            saved_file = Path(pending[0]["path"])
            assert saved_file.read_bytes() == completed[0].read_bytes()
            assert hashlib.sha256(saved_file.read_bytes()).hexdigest() == pending[0]["sha256"]
        calls = len(catalog.calls)
        model_calls = len(provider.calls)
        assert archive.replay(run) == result
        assert len(catalog.calls) == calls
        assert len(provider.calls) == model_calls
        if failure_status in {"cancelled", "timeout"}:
            saved_file.write_bytes(b"pending download was changed")
            with pytest.raises(ValueError):
                archive.replay(run)
    finally:
        archive.close()
