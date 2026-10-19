"""Exercise historical selection through real frozen objects and raw official captures."""

from __future__ import annotations

import hashlib
import io
import json
import os
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import pytest
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.cidfonts import UnicodeCIDFont
from reportlab.pdfgen import canvas

from viewpoint_archive import publication_history
from viewpoint_archive._official_history import EvidenceRef, pin
from viewpoint_archive.corpus import parse_pdf
from viewpoint_archive.domain import Document, DocumentMeta
from viewpoint_archive.publication_history import CollectionPin, PublicationLedger

ENDPOINT = "https://www.cninfo.com.cn/new/hisAnnouncement/query"
START, END = "2024-10-01", "2026-10-16"
BEIJING = timezone(timedelta(hours=8))
ISSUERS = (("600690", "gssh0600690", "海尔智家"), ("000333", "9900005965", "美的集团"))
EVENT_IDS = {"haier": "1220000001", "midea": "1220000002",
             "correction": "1220000003", "another": "1220000004"}


def _encoded(value: object) -> bytes:
    return (json.dumps(value, ensure_ascii=False, sort_keys=True) + "\n").encode("utf-8")


def _write(path: Path, value: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(_encoded(value))


def _object(root: Path, content: bytes, suffix: str) -> str:
    reference = f"objects/{hashlib.sha256(content).hexdigest()}.{suffix}"
    target = root / reference
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(content)
    return reference


def _pdf(company: str) -> bytes:
    stream = io.BytesIO()
    pdf = canvas.Canvas(stream, invariant=1)
    pdfmetrics.registerFont(UnicodeCIDFont("STSong-Light"))
    pdf.setFont("STSong-Light", 12)
    pdf.drawString(30, 760, f"{company}2024年年度报告")
    pdf.drawString(30, 730, "营业收入100亿元，经营活动现金流量净额20亿元。")
    pdf.save()
    return stream.getvalue()


def _row(identifier: str, *, code="600690", title="海尔智家2024年年度报告",
         day: str | None = "2025-03-28", utc_instant: str | None = None) -> dict:
    identifier = EVENT_IDS.get(identifier, identifier)
    issuer = next(value for value in ISSUERS if value[0] == code)
    instant = (datetime.fromisoformat(utc_instant) if utc_instant else
               datetime.fromisoformat(day).replace(tzinfo=BEIJING) if day else None)
    return {"secCode": code, "orgId": issuer[1], "announcementId": identifier,
            "announcementTitle": title,
            "announcementTime": int(instant.timestamp() * 1000) if instant else None,
            "adjunctUrl": f"finalpage/2025-03-28/{identifier}.PDF"}


def _capture(root: Path, rows: list[dict], *, closed=True, end=END) -> EvidenceRef:
    capture_dir = root / "capture"
    queries = []
    scope = f"{START}~{end}"
    for code, org_id, _ in ISSUERS:
        company_rows = [row for row in rows if row["secCode"] == code]
        company_rows.sort(key=lambda row: row["announcementTime"] or 0, reverse=True)
        for kind in ("regular", "all"):
            selected = (company_rows if kind == "all" else
                        [row for row in company_rows
                         if row["announcementId"] in {EVENT_IDS["haier"], EVENT_IDS["midea"]}])
            filename = f"{code}-{kind}-1.json"
            receipt_name = f"{code}-{kind}-1.receipt.json"
            body = {"announcements": selected, "totalAnnouncement": len(selected),
                    "totalRecordNum": len(selected), "totalpages": len(selected) // 30,
                    "hasMore": not closed}
            _write(capture_dir / filename, body)
            raw = (capture_dir / filename).read_bytes()
            request = {"stock": f"{code},{org_id}", "column": "sse" if code == "600690" else "szse",
                       "pageNum": 1, "pageSize": 30, "seDate": scope,
                       "category": ("" if kind == "all" else
                                    "category_ndbg_szsh;category_bndbg_szsh;category_yjdbg_szsh;category_sjdbg_szsh;"),
                       "sortName": "time", "sortType": "desc", "tabName": "fulltext",
                       "isHLtitle": "false"}
            _write(capture_dir / receipt_name,
                   {"method": "POST", "url": ENDPOINT, "final_url": ENDPOINT, "status": 200,
                    "capture_state": "captured", "started_at": "2026-10-16T05:00:00+00:00",
                    "finished_at": "2026-10-16T05:00:01+00:00", "data": request,
                    "body_file": filename, "body_sha256": hashlib.sha256(raw).hexdigest(),
                    "bytes": len(raw)})
            queries.append({"code": code, "org_id": org_id, "kind": kind,
                            "capture_finished": closed, "union_count": len(selected),
                            "pages": [{"page": 1, "pass": 1, "body": filename,
                                       "receipt": receipt_name}]})
    target = capture_dir / "capture.json"
    _write(target, {"schema_version": "official-capture-probe-v1", "source": ENDPOINT,
                    "scope": scope, "queries": queries, "errors": []})
    return pin(root, target)


@dataclass
class FrozenCase:
    financial: Path
    evidence: Path
    collection_pin: CollectionPin
    capture_ref: EvidenceRef
    links_ref: EvidenceRef | None
    materials: list[dict]
    documents: dict[str, Document]

    def build(self) -> PublicationLedger:
        return PublicationLedger.build(self.financial, self.evidence, self.collection_pin,
                                       self.capture_ref, self.links_ref)


def _case(tmp_path: Path, *, events=(), day="2025-03-28", utc_instant=None,
          alternate: str | None = None, closed=True, end=END, inherited_day=None) -> FrozenCase:
    financial, evidence = tmp_path / "financial", tmp_path / "official"
    materials, receipts, documents, source_pdfs = [], {}, {}, {}
    for code, _, company in ISSUERS:
        event_id = EVENT_IDS["haier" if code == "600690" else "midea"]
        url = f"https://static.cninfo.com.cn/finalpage/2025-03-28/{event_id}.PDF"
        if alternate and code == "600690":
            url = "https://www.haier.com/investor/annual.pdf"
        pdf_bytes = _pdf(company)
        pdf_object = _object(financial, pdf_bytes, "pdf")
        metadata = DocumentMeta(company=company, institution=f"{company}股份有限公司",
                                title=f"{company}2024年年度报告", kind="disclosure",
                                published_at=inherited_day, source_url=url)
        document = parse_pdf(financial / pdf_object, metadata)
        text_object = _object(financial, document.model_dump_json().encode("utf-8"), "json")
        filing_id = f"{code}-2024FY"
        item = {"id": filing_id, "company": company, "symbol": code, "period": "2024FY",
                "kind": "disclosure", "url": url, "pdf_integrity": "verified",
                "historical_eligibility": "needs_date_review", "human_confirmation": "pending",
                "pdf_object": pdf_object, "text_object": text_object}
        materials.append(item)
        receipts[filing_id] = {"status": "downloaded", "source_url": url, "sha256": document.sha256}
        documents[filing_id], source_pdfs[filing_id] = document, pdf_bytes
    manifest = _object(financial, _encoded({"items": materials}), "json")
    receipt = _object(financial, _encoded({"items": receipts}), "json")
    snapshot = financial / "snapshots" / "test-source.json"
    _write(snapshot, {"manifest_object": manifest, "receipt_object": receipt, "materials": materials})
    collection_pin = CollectionPin(snapshot_object="snapshots/test-source.json",
                                   snapshot_sha256=hashlib.sha256(snapshot.read_bytes()).hexdigest())
    rows = [_row("haier", day=day, utc_instant=utc_instant),
            _row("midea", code="000333", title="美的集团2024年年度报告"), *events]
    capture_ref = _capture(evidence, rows, closed=closed, end=end)
    links_ref = None
    if alternate in {"equal", "different"}:
        content = source_pdfs["600690-2024FY"] if alternate == "equal" else _pdf("替换版本")
        attachment = evidence / "links" / "haier.pdf"
        attachment.parent.mkdir(parents=True)
        attachment.write_bytes(content)
        url = f"https://static.cninfo.com.cn/finalpage/2025-03-28/{EVENT_IDS['haier']}.PDF"
        link = {"announcement_id": EVENT_IDS["haier"], "filing_id": "600690-2024FY", "body_file": "haier.pdf",
                "capture_state": "captured", "status": 200, "source_url": url, "final_url": url,
                "sha256": hashlib.sha256(content).hexdigest(), "size_bytes": len(content),
                "started_at": "2026-10-16T05:00:00+00:00", "finished_at": "2026-10-16T05:00:01+00:00",
                "equal_original_bytes": True,
                "expected_original_sha256": documents["600690-2024FY"].sha256}
        _write(evidence / "links" / "links.json",
               {"schema_version": "alternate-link-capture-v1", "items": [link]})
        links_ref = pin(evidence, evidence / "links" / "links.json")
    return FrozenCase(financial, evidence, collection_pin, capture_ref, links_ref, materials, documents)


def _search(history: PublicationLedger, cutoff=date(2025, 4, 1), **changes):
    fields = {"company": "海尔智家", "cutoff": cutoff, "limit": 2}
    fields.update(changes)
    return history.search("营业收入", **fields)


def _decision(result, filing_id="600690-2024FY"):
    return next(decision for decision in result.decisions if decision.filing_id == filing_id)


def test_frozen_pdf_official_capture_save_load_search_and_exact_replay(tmp_path):
    case = _case(tmp_path)
    before = {path: path.read_bytes() for root in (case.financial, case.evidence)
              for path in root.rglob("*") if path.is_file()}
    ledger = case.build()
    saved = ledger.save(tmp_path / "saved")
    history = PublicationLedger.load(saved, financial_root=case.financial, evidence_root=case.evidence)
    result = _search(history)
    assert len(result.decisions) == 2
    assert _decision(result).code == "selected"
    assert _decision(result, "000333-2024FY").code == "company_mismatch"
    assert _decision(result).human_confirmation == "pending"
    assert result.hits and len(result.quotes) == len(result.hits)
    original = case.documents["600690-2024FY"]
    for hit, quote in zip(result.hits, result.quotes):
        assert hit.quote.text == quote.text
        assert quote.source_sha256 == original.sha256
        page = original.pages[quote.page - 1]
        assert page.text[quote.start:quote.end] == quote.text
        binding = next(value for value in result.bindings if value.view_document_id == quote.document_id)
        assert binding.original_document_id == original.id
        assert binding.pdf_sha256 == original.sha256
        assert binding.event_id == f"600690:{EVENT_IDS['haier']}"
    assert history.replay(result).status == "matches"
    assert history.replay().status == "matches"
    assert _search(history) == result
    assert all(path.read_bytes() == content for path, content in before.items())


@pytest.mark.parametrize("cutoff,code", [
    (date(2025, 3, 27), "not_yet_published"),
    (date(2025, 3, 28), "same_day_order_unknown"),
    (date(2025, 3, 29), "selected"),
    (date(2026, 10, 16), "coverage_unproven"),
    (date(2026, 10, 17), "coverage_unproven"),
])
def test_publication_day_and_capture_observation_day_are_strict(tmp_path, cutoff, code):
    result = _search(_case(tmp_path).build(), cutoff)
    assert _decision(result).code == code
    assert bool(result.hits) == (code == "selected")


def test_official_milliseconds_use_beijing_day_not_url_or_inherited_metadata(tmp_path):
    case = _case(tmp_path, utc_instant="2025-03-29T16:30:00+00:00", inherited_day=date(2025, 3, 1))
    history = case.build()
    assert _decision(_search(history, date(2025, 3, 29))).code == "not_yet_published"
    assert _decision(_search(history, date(2025, 3, 30))).code == "same_day_order_unknown"
    result = _search(history, date(2025, 3, 31))
    assert _decision(result).day == date(2025, 3, 30)
    assert result.hits[0].published_at == date(2025, 3, 30)


@pytest.mark.parametrize("day,cutoff,expected", [
    ("2025-05-01", date(2025, 4, 1), "selected"),
    ("2025-04-01", date(2025, 4, 1), "same_day_order_unknown"),
    ("2025-03-30", date(2025, 4, 1), "version_relation_unproven"),
    (None, date(2025, 4, 1), "version_day_unknown"),
])
def test_corrections_are_evaluated_at_the_requested_cutoff(tmp_path, day, cutoff, expected):
    event = _row("correction", title="关于2024年年度报告的更正公告", day=day)
    history = _case(tmp_path, events=(event,)).build()
    result = _search(history, cutoff)
    assert _decision(result).code == expected
    assert bool(result.hits) == (expected == "selected")
    assert history.replay(result).status == "matches"


@pytest.mark.parametrize("title,expected", [
    ("独立董事年度报告工作制度（2025年修订）", "selected"),
    ("公司章程（2025年修订）", "selected"),
    ("2024年年度报告摘要", "selected"),
    ("2024年年度报告英文版", "selected"),
    ("2025年第一季度报告更正公告", "selected"),
    ("关于定期报告更正的公告", "version_relation_unproven"),
    ("2024年年度报告（修订版）", "version_relation_unproven"),
    ("海尔智家2024年年度报告", "version_relation_unproven"),
])
def test_only_applicable_financial_version_signals_block_a_family(tmp_path, title, expected):
    event = _row("another", title=title, day="2025-03-30")
    result = _search(_case(tmp_path, events=(event,)).build())
    assert _decision(result).code == expected
    assert bool(result.hits) == (expected == "selected")


@pytest.mark.parametrize("alternate,expected", [
    (None, "selected"), ("missing", "byte_link_unproven"),
    ("equal", "selected"), ("different", "byte_link_unproven"),
])
def test_alternate_url_requires_actual_equal_pdf_bytes_not_declared_flag(tmp_path, alternate, expected):
    result = _search(_case(tmp_path, alternate=alternate).build())
    assert _decision(result).code == expected
    assert bool(result.hits) == (expected == "selected")


def test_linked_official_record_without_date_cannot_inherit_source_or_url_day(tmp_path):
    case = _case(tmp_path, day=None, inherited_day=date(2025, 3, 1))
    result = _search(case.build())
    assert _decision(result).code == "unknown_publication_day"
    assert not result.hits


@pytest.mark.parametrize("closed,end", [(False, END), (True, "2025-03-30")])
def test_unclosed_catalog_or_short_window_cannot_supply_correction_coverage(tmp_path, closed, end):
    result = _search(_case(tmp_path, closed=closed, end=end).build())
    assert _decision(result).code == "coverage_unproven"
    assert not result.hits


@pytest.mark.parametrize("target", ["pdf", "text", "snapshot", "http_body", "http_receipt", "attachment"])
def test_search_rechecks_original_sources_and_replay_reports_tampering(tmp_path, target):
    case = _case(tmp_path, alternate="equal" if target == "attachment" else None)
    ledger = case.build()
    result = _search(ledger)
    assert result.hits
    paths = {"pdf": case.financial / case.materials[0]["pdf_object"],
             "text": case.financial / case.materials[0]["text_object"],
             "snapshot": case.financial / case.collection_pin.snapshot_object,
             "http_body": case.evidence / "capture/600690-all-1.json",
             "http_receipt": case.evidence / "capture/600690-all-1.receipt.json",
             "attachment": case.evidence / "links/haier.pdf"}
    path = paths[target]
    path.write_bytes(path.read_bytes() + b"\nsubstituted")
    with pytest.raises(ValueError):
        _search(ledger)
    assert ledger.replay(result).status in {"mismatch", "unavailable"}


@pytest.mark.parametrize("field", [
    "ledger_sha256", "query", "company", "cutoff", "limit", "decisions", "hits", "quotes", "bindings",
])
def test_replay_rejects_changed_query_parameters_or_result_fields(tmp_path, field):
    ledger = _case(tmp_path).build()
    result = _search(ledger)
    changes = {"ledger_sha256": "0" * 64, "query": "现金流量", "company": "美的集团",
               "cutoff": date(2025, 3, 28), "limit": 3,
               "decisions": (), "hits": (), "quotes": (), "bindings": ()}
    tampered = result.model_copy(update={field: changes[field]})
    assert ledger.replay(tampered).status == "mismatch"


def test_replay_checks_quote_offsets_and_binding_identity_even_with_same_text(tmp_path):
    ledger = _case(tmp_path).build()
    result = _search(ledger)
    quote = result.quotes[0].model_copy(update={"start": result.quotes[0].start + 1})
    binding = result.bindings[0].model_copy(update={"original_document_id": "same-looking-other-source"})
    for changed in (result.model_copy(update={"quotes": (quote, *result.quotes[1:])}),
                    result.model_copy(update={"bindings": (binding, *result.bindings[1:])})):
        assert ledger.replay(changed).status == "mismatch"


def test_parameter_change_is_detected_even_if_the_actual_hits_would_not_change(tmp_path):
    ledger = _case(tmp_path).build()
    result = _search(ledger, limit=2)
    legitimate_new_query = _search(ledger, limit=3)
    assert legitimate_new_query.hits == result.hits
    assert legitimate_new_query.receipt_sha256 != result.receipt_sha256
    assert ledger.replay(legitimate_new_query).status == "matches"
    assert ledger.replay(result.model_copy(update={"limit": 3})).status == "mismatch"
    same_tokens = ledger.search("营业收入 ", company=result.company, cutoff=result.cutoff, limit=2)
    assert same_tokens.hits == result.hits
    assert ledger.replay(result.model_copy(update={"query": "营业收入 "})).status == "mismatch"


def test_replay_recomputes_the_search_after_a_forged_receipt_is_internally_resealed(tmp_path):
    ledger = _case(tmp_path).build()
    result = _search(ledger)
    forged_quote = result.quotes[0].model_copy(update={"text": "原文没有披露这一句话"})
    forged = result.model_copy(update={"quotes": (forged_quote, *result.quotes[1:])})
    payload = forged.model_dump(mode="json", exclude={"receipt_sha256"})
    sealed_bytes = (json.dumps(payload, ensure_ascii=False, sort_keys=True, indent=2) + "\n").encode("utf-8")
    forged = forged.model_copy(update={"receipt_sha256": hashlib.sha256(sealed_bytes).hexdigest()})
    assert ledger.replay(forged).status == "mismatch"


def test_changed_document_metadata_cannot_pass_just_because_its_id_and_text_match(tmp_path):
    case = _case(tmp_path)
    ledger = case.build()
    result = _search(ledger)
    target = case.financial / case.materials[0]["text_object"]
    document = json.loads(target.read_bytes())
    document["meta"]["title"] = "同一编号下被替换的标题"
    _write(target, document)
    with pytest.raises(ValueError):
        _search(ledger)
    assert ledger.replay(result).status in {"mismatch", "unavailable"}


@pytest.mark.parametrize("limit", [-1, 0, 101, True])
def test_invalid_limits_are_rejected_at_the_public_boundary(tmp_path, limit):
    ledger = _case(tmp_path).build()
    with pytest.raises(ValueError):
        _search(ledger, limit=limit)


def _save_operation(tmp_path: Path, kind: str):
    case = _case(tmp_path)
    ledger = case.build()
    directory = tmp_path / "published"
    if kind == "ledger":
        return lambda: ledger.save(directory), directory / f"publication-{ledger.sha256}.json"
    result = _search(ledger)
    target = directory / "query.json"
    return lambda: publication_history.save_search_result(result, target), target


@pytest.mark.parametrize("kind", ["ledger", "search_result"])
@pytest.mark.parametrize("failure", ["fsync", "partial_write"])
def test_interrupted_publication_leaves_no_final_file_and_normal_retry_succeeds(
    tmp_path, monkeypatch, kind, failure,
):
    save, target = _save_operation(tmp_path, kind)

    def fail_fsync(_descriptor):
        raise OSError("injected fsync interruption")

    original_temporary_file = publication_history.tempfile.NamedTemporaryFile

    def interrupted_temporary_file(*args, **kwargs):
        stream = original_temporary_file(*args, **kwargs)
        original_write = stream.write

        def partial_write(content):
            original_write(content[:17])
            raise OSError("injected partial temporary write")

        stream.write = partial_write
        return stream

    with monkeypatch.context() as injection:
        if failure == "fsync":
            injection.setattr(publication_history.os, "fsync", fail_fsync)
        else:
            injection.setattr(publication_history.tempfile, "NamedTemporaryFile", interrupted_temporary_file)
        with pytest.raises(OSError, match="injected"):
            save()
    assert not target.exists()
    assert list(target.parent.iterdir()) == []
    assert save() == target
    assert target.is_file()
    assert isinstance(json.loads(target.read_bytes()), dict)
    assert list(target.parent.iterdir()) == [target]


@pytest.mark.parametrize("kind", ["ledger", "search_result"])
def test_publication_refuses_existing_bad_file_and_preserves_it(tmp_path, kind):
    save, target = _save_operation(tmp_path, kind)
    target.parent.mkdir(parents=True)
    bad_content = b"interrupted older content"
    target.write_bytes(bad_content)
    os.utime(target, ns=(1_600_000_000_000_000_000, 1_600_000_000_000_000_000))
    before = target.stat()
    with pytest.raises(ValueError, match="不覆盖"):
        save()
    assert target.read_bytes() == bad_content
    assert target.stat().st_mtime_ns == before.st_mtime_ns
    assert list(target.parent.iterdir()) == [target]


@pytest.mark.parametrize("kind", ["ledger", "search_result"])
def test_publication_of_identical_content_preserves_the_existing_file_and_mtime(tmp_path, kind):
    save, target = _save_operation(tmp_path, kind)
    assert save() == target
    original_content = target.read_bytes()
    os.utime(target, ns=(1_600_000_000_000_000_000, 1_600_000_000_000_000_000))
    before = target.stat()
    assert save() == target
    assert target.read_bytes() == original_content
    assert target.stat().st_mtime_ns == before.st_mtime_ns
    assert list(target.parent.iterdir()) == [target]
