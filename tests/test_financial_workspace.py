"""Real small-PDF service checks; labelled renderer/replay doubles isolate concurrency state."""

from __future__ import annotations

import hashlib
import io
import json
import os
import shutil
import threading
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from pathlib import Path

import pdfplumber
import pytest
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.cidfonts import UnicodeCIDFont
from reportlab.pdfgen import canvas
from test_publication_history import EVENT_IDS, _capture, _object, _row, _write

from viewpoint_archive import _financial_exports, financial_workspace
from viewpoint_archive._financial_values import Arithmetic, BoundValue, Refusal, project_filing
from viewpoint_archive._official_history import pin
from viewpoint_archive.corpus import parse_pdf
from viewpoint_archive.domain import DocumentMeta
from viewpoint_archive.financial_facts import ReplayResult, extract_financial_facts, save_fact_bundle
from viewpoint_archive.financial_workspace import FinancialWorkspace, Pick, Selection
from viewpoint_archive.publication_history import CollectionPin, PublicationLedger


def _canonical(value, *, exclude=None):
    return (json.dumps(value.model_dump(mode="json", exclude=exclude), ensure_ascii=False,
                       sort_keys=True, indent=2) + "\n").encode("utf-8")


def _statement_pdf():
    stream = io.BytesIO()
    pdfmetrics.registerFont(UnicodeCIDFont("STSong-Light"))
    pdf = canvas.Canvas(stream, pagesize=(600, 840), invariant=1)
    pdf.setFont("STSong-Light", 10)
    for y, text in ((790, "海尔智家股份有限公司2024年年度报告"), (750, "主要会计数据"),
                    (700, "合并利润表"), (675, "2024年1-12月"), (650, "单位：元 币种：人民币")):
        pdf.drawString(50, y, text)
    edges = (50, 310, 425, 550)
    rows = (("项目", "2024年1-12月", "2023年1-12月"),
            ("一、营业总收入", "1,250.00", "1,000.00"),
            ("其中：营业收入", "1,250.00", "1,000.00"),
            ("归属于母公司所有者的净利润", "120.00", "90.00"))
    for index in range(len(rows) + 1):
        pdf.line(edges[0], 610 - index * 40, edges[-1], 610 - index * 40)
    for edge in edges:
        pdf.line(edge, 610, edge, 610 - len(rows) * 40)
    for row_index, values in enumerate(rows):
        for column, text in enumerate(values):
            pdf.drawString(edges[column] + 5, 585 - row_index * 40, text)
    pdf.save()
    return stream.getvalue()


@dataclass(frozen=True)
class WorkspaceCase:
    root: Path
    selection: Selection
    pdf_object: str
    text_object: str
    facts_path: str

    def open(self):
        return FinancialWorkspace.open(self.root / "workspace.json")

    def damaged(self, kind):
        return {
            "pdf": self.root / "financial" / self.pdf_object,
            "document": self.root / "financial" / self.text_object,
            "http": self.root / "official/capture/600690-all-1.json",
            "facts": self.root / self.facts_path,
        }[kind]


def _build_case(root, *, alternate=False):
    root.mkdir(parents=True, exist_ok=True)
    financial, official = root / "financial", root / "official"
    event_id = EVENT_IDS["haier"]
    url = ("https://www.haier.com/investor/annual.pdf" if alternate else
           f"https://static.cninfo.com.cn/finalpage/2025-03-28/{event_id}.PDF")
    pdf_object = _object(financial, _statement_pdf(), "pdf")
    document = parse_pdf(financial / pdf_object, DocumentMeta(
        company="海尔智家", institution="海尔智家股份有限公司", title="海尔智家2024年年度报告",
        kind="disclosure", published_at=None, source_url=url,
    ))
    text_object = _object(financial, document.model_dump_json().encode("utf-8"), "json")
    item = {"id": "600690-2024FY", "company": "海尔智家", "symbol": "600690", "period": "2024FY",
            "kind": "disclosure", "url": url, "pdf_integrity": "verified",
            "historical_eligibility": "needs_date_review", "human_confirmation": "pending",
            "pdf_object": pdf_object, "text_object": text_object}
    manifest = _object(financial, json.dumps({"items": [item]}, ensure_ascii=False).encode(), "json")
    receipt = _object(financial, json.dumps({"items": {item["id"]: {
        "status": "downloaded", "source_url": url, "sha256": document.sha256,
    }}}, ensure_ascii=False).encode(), "json")
    snapshot = financial / "snapshots/source.json"
    _write(snapshot, {"manifest_object": manifest, "receipt_object": receipt, "materials": [item]})
    collection_pin = CollectionPin(snapshot_object="snapshots/source.json",
                                   snapshot_sha256=hashlib.sha256(snapshot.read_bytes()).hexdigest())
    _write(financial / "latest.json", {"snapshot": collection_pin.snapshot_object,
                                      "sha256": collection_pin.snapshot_sha256})
    capture_ref = _capture(official, [_row("haier")])
    ledger = PublicationLedger.build(financial, official, collection_pin, capture_ref)
    ledger_path = ledger.save(root / "ledgers")
    batch = extract_financial_facts(financial, rules="v5")
    assert len(batch.filings) == 1 and batch.filings[0].failure is None
    values = [value for value in project_filing(batch.filings[0])
              if isinstance(value, BoundValue) and value.metric == "revenue"]
    assert len(values) == 2, "the actual extraction must supply the two known annual revenue cells"
    values.sort(key=lambda value: value.interval.start)
    selection = Selection(company="海尔智家", cutoff=date(2025, 4, 1),
                          prior=Pick(filing_id=item["id"], observation_id=values[0].observation_id),
                          current=Pick(filing_id=item["id"], observation_id=values[1].observation_id))
    facts_path = save_fact_bundle(batch, root / "facts")
    _write(root / "workspace.json", {
        "schema_version": "financial-workspace-v1", "financial_root": "financial", "evidence_root": "official",
        "facts": pin(root, facts_path).model_dump(), "ledger": pin(root, ledger_path).model_dump(),
        "receipts_dir": "receipts",
    })
    return WorkspaceCase(root, selection, pdf_object, text_object, facts_path.relative_to(root).as_posix())


@pytest.fixture(scope="module")
def real_workspace_template(tmp_path_factory):
    return _build_case(tmp_path_factory.mktemp("financial-workspace-template"))


@pytest.fixture
def workspace_case(tmp_path, real_workspace_template):
    root = tmp_path / "workspace"
    shutil.copytree(real_workspace_template.root, root)
    return WorkspaceCase(root, real_workspace_template.selection, real_workspace_template.pdf_object,
                         real_workspace_template.text_object, real_workspace_template.facts_path)


@pytest.fixture
def counted_real_replay(monkeypatch):
    original = financial_workspace.replay_binding
    calls = []

    def replay(*args, **kwargs):
        result = original(*args, **kwargs)
        calls.append((kwargs["observation_id"], result.status))
        return result

    monkeypatch.setattr(financial_workspace, "replay_binding", replay)
    return calls


def _same_mtime_change(path):
    before = path.stat()
    content = path.read_bytes()
    changed = content[:-1] + (b" " if content[-1:] != b" " else b"\n")
    path.write_bytes(changed)
    os.utime(path, ns=(before.st_atime_ns, before.st_mtime_ns))
    assert path.stat().st_mtime_ns == before.st_mtime_ns and path.stat().st_size == before.st_size


def test_real_v5_source_capture_review_all_downloads_and_forced_replay(workspace_case, counted_real_replay):
    workspace = workspace_case.open()
    view = workspace.review(workspace_case.selection)
    assert isinstance(view.receipt.outcome, Arithmetic)
    assert str(view.receipt.outcome.difference_cny) == "250.00"
    assert view.receipt.outcome.ratio.display_percent == "25.00"
    assert len(view.receipt.values) == 2 and len(view.receipt.witnesses) == 1
    assert len(counted_real_replay) == 1 and counted_real_replay[0][1] == "matches"
    assert view.previews and view.previews[0].png.startswith(b"\x89PNG\r\n\x1a\n")
    for artifact, prefix in (("json", b"{"), ("csv", b"\xef\xbb\xbf"), ("pdf", b"%PDF-"),
                             ("prior_pdf", b"%PDF-"), ("current_pdf", b"%PDF-")):
        downloaded = workspace.download(view.token, artifact)
        assert downloaded.content.startswith(prefix)
    assert len(counted_real_replay) == 1, "downloads reuse one verified whole filing after actual byte checks"
    reopened = workspace_case.open()
    assert reopened.replay(view.receipt.id).status == "matches"
    assert len(counted_real_replay) == 2, "persistent replay must bypass the successful cache"


def test_two_selected_slots_share_one_real_whole_filing_replay(workspace_case, counted_real_replay):
    workspace = workspace_case.open()
    first = workspace.review(workspace_case.selection)
    second = workspace.review(workspace_case.selection)
    assert first.receipt == second.receipt and first.token != second.token
    assert len(counted_real_replay) == 1


@pytest.mark.parametrize("kind", ["pdf", "document", "http", "facts"])
def test_warm_cache_checks_actual_dependency_bytes_even_with_same_size_and_mtime(
    workspace_case, counted_real_replay, kind,
):
    workspace = workspace_case.open()
    first = workspace.review(workspace_case.selection)
    workspace.review(workspace_case.selection)
    active = workspace.review(workspace_case.selection)
    assert len(counted_real_replay) == 1 and first.receipt.id == active.receipt.id
    _same_mtime_change(workspace_case.damaged(kind))
    with pytest.raises(ValueError):
        workspace.download(active.token, "json")
    with pytest.raises(ValueError, match="撤下"):
        workspace.current(active.token)
    assert len(counted_real_replay) == 1, "a cached replay cannot excuse an invalid byte dependency"


@pytest.mark.parametrize("artifact", ["pdf", "csv", "json"])
def test_every_report_download_rechecks_source_before_calling_renderer(workspace_case, monkeypatch, artifact):
    workspace = workspace_case.open()
    view = workspace.review(workspace_case.selection)
    _same_mtime_change(workspace_case.damaged("pdf"))

    def forbidden(*args, **kwargs):
        raise AssertionError("invalid source must be refused before rendering")

    monkeypatch.setattr(_financial_exports, "render_financial", forbidden)
    with pytest.raises(ValueError):
        workspace.download(view.token, artifact)


def test_warm_cache_rejects_changed_runtime_parser_then_recovers_after_restore(
    workspace_case, counted_real_replay, monkeypatch,
):
    workspace = workspace_case.open()
    view = workspace.review(workspace_case.selection)
    assert len(counted_real_replay) == 1
    version = pdfplumber.__version__
    monkeypatch.setattr(pdfplumber, "__version__", version + "-changed-at-runtime")
    with pytest.raises(ValueError, match="解析"):
        workspace.download(view.token, "json")
    with pytest.raises(ValueError, match="撤下"):
        workspace.current(view.token)
    monkeypatch.setattr(pdfplumber, "__version__", version)
    restored = workspace.review(workspace_case.selection)
    assert isinstance(restored.receipt.outcome, Arithmetic)
    assert workspace.current(restored.token) is restored
    assert restored.receipt.id == view.receipt.id


def test_same_day_refusal_has_no_values_replay_or_original_pdf(workspace_case, counted_real_replay):
    workspace = workspace_case.open()
    selection = workspace_case.selection.model_copy(update={"cutoff": date(2025, 3, 28)})
    view = workspace.review(selection)
    assert isinstance(view.receipt.outcome, Refusal)
    assert view.receipt.outcome.code == "same_day_order_unknown"
    assert not view.receipt.values and not view.receipt.witnesses and counted_real_replay == []
    result = json.loads(workspace.download(view.token, "json").content)
    assert result["values"] == [] and result["human_confirmation"] == "pending"
    with pytest.raises(ValueError):
        workspace.download(view.token, "prior_pdf")


def test_unlinked_alternate_url_refusal_never_exposes_amounts(tmp_path, counted_real_replay):
    case = _build_case(tmp_path / "alternate", alternate=True)
    workspace = case.open()
    view = workspace.review(case.selection)
    assert isinstance(view.receipt.outcome, Refusal) and view.receipt.outcome.code == "byte_link_unproven"
    assert not view.receipt.values and not view.choices and not view.previews and counted_real_replay == []


def test_clear_invalidates_an_old_download(workspace_case):
    workspace = workspace_case.open()
    view = workspace.review(workspace_case.selection)
    workspace.clear()
    assert workspace.current(view.token) is None
    with pytest.raises(ValueError, match="失效"):
        workspace.download(view.token, "json")


def test_failed_new_selection_cannot_keep_an_earlier_success(workspace_case):
    workspace = workspace_case.open()
    view = workspace.review(workspace_case.selection)
    broken = workspace_case.selection.model_copy(update={
        "current": Pick(filing_id="600690-2024FY", observation_id="not-in-that-filing"),
    })
    with pytest.raises(ValueError, match="观测"):
        workspace.review(broken)
    assert workspace.current(view.token) is None


def test_concurrent_clear_during_renderer_revokes_final_bytes(workspace_case, monkeypatch):
    workspace = workspace_case.open()
    view = workspace.review(workspace_case.selection)
    entered, release = threading.Event(), threading.Event()

    def blocked_renderer(*args, **kwargs):
        entered.set()
        assert release.wait(10), "test renderer was not released"
        return b"would-have-been-a-json-download"

    monkeypatch.setattr(_financial_exports, "render_financial", blocked_renderer)
    with ThreadPoolExecutor(max_workers=1) as executor:
        future = executor.submit(workspace.download, view.token, "json")
        try:
            assert entered.wait(10), "download did not reach the renderer"
            workspace.clear()
        finally:
            release.set()
        with pytest.raises(ValueError, match="撤销"):
            future.result(timeout=10)
    assert workspace.current(view.token) is None


def test_old_renderer_failure_does_not_clear_a_new_success(workspace_case, monkeypatch):
    workspace = workspace_case.open()
    old = workspace.review(workspace_case.selection)
    entered, release = threading.Event(), threading.Event()

    def failed_renderer(*args, **kwargs):
        entered.set()
        assert release.wait(10), "test renderer was not released"
        raise RuntimeError("old renderer failure")

    monkeypatch.setattr(_financial_exports, "render_financial", failed_renderer)
    with ThreadPoolExecutor(max_workers=1) as executor:
        future = executor.submit(workspace.download, old.token, "json")
        try:
            assert entered.wait(10)
            new_selection = workspace_case.selection.model_copy(update={"cutoff": date(2025, 4, 2)})
            new = workspace.review(new_selection)
        finally:
            release.set()
        with pytest.raises(RuntimeError, match="old renderer failure"):
            future.result(timeout=10)
    assert workspace.current(new.token) is new
    assert workspace.current(old.token) is None


@pytest.mark.parametrize("artifact", ["pdf", "csv", "json"])
def test_renderer_exception_withdraws_current_result(workspace_case, monkeypatch, artifact):
    workspace = workspace_case.open()
    view = workspace.review(workspace_case.selection)

    def failed(*args, **kwargs):
        raise RuntimeError("synthetic rendering failure")

    monkeypatch.setattr(_financial_exports, "render_financial", failed)
    with pytest.raises(RuntimeError, match="synthetic"):
        workspace.download(view.token, artifact)
    with pytest.raises(ValueError, match="撤下"):
        workspace.current(view.token)


def test_source_change_inside_renderer_is_caught_before_returning_bytes(workspace_case, monkeypatch):
    workspace = workspace_case.open()
    view = workspace.review(workspace_case.selection)

    def change_source(*args, **kwargs):
        _same_mtime_change(workspace_case.damaged("document"))
        return b"must-never-be-returned"

    monkeypatch.setattr(_financial_exports, "render_financial", change_source)
    with pytest.raises(ValueError):
        workspace.download(view.token, "json")
    with pytest.raises(ValueError, match="撤下"):
        workspace.current(view.token)


def test_resealed_false_calculation_cannot_pass_actual_source_replay(workspace_case, counted_real_replay):
    workspace = workspace_case.open()
    view = workspace.review(workspace_case.selection)
    fake_outcome = view.receipt.outcome.model_copy(update={"difference_cny": Decimal("999.00")})
    forged = view.receipt.model_copy(update={"outcome": fake_outcome})
    forged_id = hashlib.sha256(_canonical(forged, exclude={"id"})).hexdigest()
    forged = forged.model_copy(update={"id": forged_id})
    (workspace_case.root / "receipts" / f"review-{forged_id}.json").write_bytes(_canonical(forged))
    actual = workspace.replay(forged_id)
    assert actual.status == "mismatch" and "保存记录不符" in actual.detail
    assert len(counted_real_replay) == 2 and all(status == "matches" for _, status in counted_real_replay)


def test_identical_review_publication_preserves_existing_bytes_and_mtime(workspace_case):
    workspace = workspace_case.open()
    first = workspace.review(workspace_case.selection)
    path = workspace_case.root / "receipts" / f"review-{first.receipt.id}.json"
    before, stat = path.read_bytes(), path.stat()
    second = workspace.review(workspace_case.selection)
    assert first.receipt == second.receipt and path.read_bytes() == before
    assert path.stat().st_mtime_ns == stat.st_mtime_ns
    assert not list(path.parent.glob("*.tmp"))


def test_existing_bad_receipt_is_not_overwritten_or_shown_as_current(workspace_case):
    workspace = workspace_case.open()
    first = workspace.review(workspace_case.selection)
    path = workspace_case.root / "receipts" / f"review-{first.receipt.id}.json"
    path.write_bytes(b"deliberately damaged existing record")
    with pytest.raises(ValueError, match="不覆盖"):
        workspace.review(workspace_case.selection)
    assert path.read_bytes() == b"deliberately damaged existing record"
    assert workspace.current(first.token) is None


def test_current_record_real_source_replay_failure_withdraws_active(workspace_case):
    workspace = workspace_case.open()
    view = workspace.review(workspace_case.selection)
    _same_mtime_change(workspace_case.damaged("pdf"))
    replayed = workspace.replay(view.receipt.id)
    assert replayed.status == "mismatch"
    with pytest.raises(ValueError, match="回放.*撤下"):
        workspace.current(view.token)


def test_blocked_old_replay_double_failure_does_not_withdraw_new_success(workspace_case, monkeypatch):
    """Only the old worker's delayed replay failure is doubled; both review paths are real."""
    workspace = workspace_case.open()
    old = workspace.review(workspace_case.selection)
    entered, release = threading.Event(), threading.Event()
    owner_thread = threading.get_ident()
    actual_replay = financial_workspace.replay_binding

    def delayed_failed_replay(*args, **kwargs):
        if threading.get_ident() == owner_thread:
            return actual_replay(*args, **kwargs)
        entered.set()
        assert release.wait(10), "the old replay double was not released"
        return ReplayResult(evidence_id=kwargs["observation_id"], status="mismatch",
                            detail="delayed old-worker replay failure double")

    monkeypatch.setattr(financial_workspace, "replay_binding", delayed_failed_replay)
    with ThreadPoolExecutor(max_workers=1) as executor:
        future = executor.submit(workspace.replay, old.receipt.id)
        try:
            assert entered.wait(10), "forced replay did not reach the controlled boundary"
            new = workspace.review(workspace_case.selection)
            assert new.token != old.token and new.receipt.id == old.receipt.id
        finally:
            release.set()
        replayed = future.result(timeout=10)
    assert replayed.status == "mismatch" and "old-worker" in replayed.detail
    assert workspace.current(new.token) is new
    assert workspace.current(old.token) is None
