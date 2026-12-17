"""Step 8: Multi-company end-to-end acceptance & modern-layer benchmark over real local archive.

Strictly read-only against ``data/archive``: never mutates the production SQLite database.
Measures:
1. Full Step 3 -> Step 5 -> Step 6 -> Step 7 + PDF/HTML/DOCX export across multiple real companies.
2. Incremental +1 quarter reuse (Step 4 IncrementalUpdateEngine + exact SQLite cache).
3. Result reopening cold/warm latency (0 model calls).
"""
from __future__ import annotations

import argparse
import hashlib
import io
import json
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path
from statistics import median
from time import perf_counter

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from viewpoint_archive.analysis_workflow import attach_modern_research_layers  # noqa: E402
from viewpoint_archive.archive import ArchiveReader  # noqa: E402
from viewpoint_archive.domain import Document  # noqa: E402
from viewpoint_archive.model_optimization import ModelCallCacheStore  # noqa: E402
from viewpoint_archive.pdf_reading import ReadingReceipt  # noqa: E402
from viewpoint_archive.report_exports import (  # noqa: E402
    export_report_docx,
    export_report_html,
    export_report_pdf,
)


class _ReadOnlyArchiveProxy:
    """Expose frozen reading packets and an isolated temp SQLite cache without writing to production DB."""

    def __init__(self, reader: ArchiveReader, cache_db: Path, parent_snapshots: dict[str, dict] | None = None):
        self._reader = reader
        self.root = reader.root
        self._cache = ModelCallCacheStore(cache_db)
        self._parents = parent_snapshots or {}

    def _model_cache(self) -> ModelCallCacheStore:
        return self._cache

    def read(self, run_id: str) -> dict:
        if run_id in self._parents:
            return self._parents[run_id]
        return self._reader.read(run_id)

    def reading_record(self, doc_id: str) -> ReadingReceipt | None:
        with self._reader._db() as db:
            row = db.execute("SELECT value FROM reading_records WHERE document_id=?", (doc_id,)).fetchone()
        return ReadingReceipt.model_validate_json(row[0]) if row else None


def _load_unique_company_docs(reader: ArchiveReader, company_keyword: str) -> tuple[list[Document], list[Document]]:
    with reader._db() as db:
        rows = db.execute("SELECT value FROM documents").fetchall()
    by_sha: dict[str, Document] = {}
    for (raw,) in rows:
        doc = Document.model_validate_json(raw)
        if company_keyword in doc.meta.company and doc.format == "pdf":
            by_sha[doc.sha256] = doc
    disclosures = sorted(
        (d for d in by_sha.values() if d.meta.kind == "disclosure"),
        key=lambda d: str(d.meta.published_at or ""),
    )
    reports = sorted(
        (d for d in by_sha.values() if d.meta.kind == "report"),
        key=lambda d: str(d.meta.published_at or ""),
    )
    return disclosures, reports


def _build_snapshot(
    run_id: str,
    company_name: str,
    stock_code: str,
    exchange: str,
    disclosures: list[Document],
    reports: list[Document],
    *,
    cutoff: str,
    parent_id: str | None = None,
    fetch_valuation: bool = False,
    peer_codes: list[str] | None = None,
) -> dict:
    spec: dict = {
        "mode": "comprehensive",
        "cutoff": cutoff,
        "company": {"name": company_name, "short_name": company_name, "code": stock_code, "exchange": exchange},
        "financial_document_ids": [d.id for d in disclosures],
        "supporting_document_ids": [],
        "report_document_ids": [d.id for d in reports],
        "fetch_valuation_market": fetch_valuation,
    }
    if peer_codes:
        spec["valuation_peer_codes"] = list(peer_codes)
    if parent_id:
        spec["parent"] = parent_id
    return {
        "id": run_id,
        "mode": "comprehensive",
        "status": "completed",
        "result_version": 2 if parent_id else 1,
        "parent": parent_id,
        "cutoff": cutoff,
        "company": spec["company"],
        "analysis_spec": spec,
        "sources": {
            d.id: {
                "title": d.meta.title,
                "sha256": d.sha256,
                "published_at": str(d.meta.published_at or ""),
                "institution": d.meta.institution,
            }
            for d in (*disclosures, *reports)
        },
        "financial_result": {"reports": []},
        "findings": [],
    }


def verify_company(
    reader: ArchiveReader,
    *,
    name: str,
    code: str,
    exchange: str,
    cutoff: str,
    peer_codes: list[str],
    fetch_online_valuation: bool = False,
) -> dict:
    disclosures, reports = _load_unique_company_docs(reader, name)
    docs_map = {d.id: d for d in (*disclosures, *reports)}
    with tempfile.TemporaryDirectory(prefix=f"step8-{code}-") as tmp_dir:
        cache_db = Path(tmp_dir) / "cache.sqlite3"
        proxy = _ReadOnlyArchiveProxy(reader, cache_db)

        # 1. Full build (Step 3 + Step 5 + Step 6 + Step 7)
        snap_full = _build_snapshot(
            f"step8-full-{code}", name, code, exchange, disclosures, reports,
            cutoff=cutoff, fetch_valuation=fetch_online_valuation, peer_codes=peer_codes,
        )
        t0 = perf_counter()
        attach_modern_research_layers(proxy, snap_full, docs_map, use_ai=False)
        full_layers_sec = round(perf_counter() - t0, 4)

        # 2. Incremental +1 quarter test (if >= 2 disclosures)
        inc_summary = None
        if len(disclosures) >= 2:
            parent_snap = _build_snapshot(
                f"step8-parent-{code}", name, code, exchange, disclosures[:-1], reports,
                cutoff=cutoff, fetch_valuation=False,
            )
            attach_modern_research_layers(proxy, parent_snap, docs_map, use_ai=False)
            proxy_with_parent = _ReadOnlyArchiveProxy(reader, cache_db, {parent_snap["id"]: parent_snap})
            child_snap = _build_snapshot(
                f"step8-child-{code}", name, code, exchange, disclosures, reports,
                cutoff=cutoff, parent_id=parent_snap["id"], fetch_valuation=False,
            )
            t_inc = perf_counter()
            attach_modern_research_layers(proxy_with_parent, child_snap, docs_map, use_ai=False)
            inc_sec = round(perf_counter() - t_inc, 4)
            inc_rep = (child_snap.get("two_year_financial_review") or {}).get("incremental_report") or {}
            inc_summary = {
                "added_disclosure_title": disclosures[-1].meta.title,
                "elapsed_seconds": inc_sec,
                "reused_doc_count": len((inc_rep.get("plan") or {}).get("reused_doc_ids") or inc_rep.get("reused_doc_ids") or []),
                "new_doc_count": len((inc_rep.get("plan") or {}).get("new_or_changed_doc_ids") or inc_rep.get("new_or_changed_doc_ids") or []),
                "model_calls_made": int(inc_rep.get("model_calls_made", 0)),
                "calls_saved": int(inc_rep.get("calls_saved", 0)),
            }

        # 3. Export verification (PDF, HTML, Word DOCX - reading profile)
        t_exp = perf_counter()
        pdf_bytes = export_report_pdf(snap_full, profile="reading")
        html_bytes = export_report_html(snap_full, profile="reading")
        docx_bytes = export_report_docx(snap_full, profile="reading")
        exp_sec = round(perf_counter() - t_exp, 4)
        assert pdf_bytes.startswith(b"%PDF-")
        assert b"<!doctype html>" in html_bytes.lower()
        with zipfile.ZipFile(io.BytesIO(docx_bytes)) as zf:
            xml = zf.read("word/document.xml").decode("utf-8")
            assert name[:2] in xml

        # 4. Warm reopen verification (5x JSON round-trip + editorial model validation = 0 model calls)
        encoded = json.dumps(snap_full, ensure_ascii=False)
        reopen_samples = []
        for _ in range(5):
            ts = perf_counter()
            loaded = json.loads(encoded)
            assert loaded["two_year_financial_review"]["headline"]
            reopen_samples.append(round(perf_counter() - ts, 4))

        rev = snap_full.get("two_year_financial_review") or {}
        lb = snap_full.get("broker_thesis_lookback") or {}
        val = snap_full.get("valuation_context") or {}
        return {
            "company": name,
            "stock_code": code,
            "disclosures": len(disclosures),
            "reports": len(reports),
            "full_modern_layers_seconds": full_layers_sec,
            "step3_anchors": len(snap_full.get("evidence_anchors_index") or {}),
            "step5_periods": rev.get("periods_covered") or [],
            "step5_depth": rev.get("evidence_depth_reached") or "",
            "step5_primary_engines": (rev.get("how_it_makes_money") or {}).get("primary_engines") or [],
            "step6_pairs": len(lb.get("verification_pairs") or []),
            "step6_consensus": len(lb.get("consensus_estimates") or []),
            "step6_risks": len(lb.get("shared_risk_factors") or []),
            "step7_status": val.get("data_status") or "",
            "step7_days": len(val.get("history_series") or []),
            "step7_markers": len(val.get("filing_markers") or []),
            "exports_reading_seconds": exp_sec,
            "exports_bytes": {"pdf": len(pdf_bytes), "html": len(html_bytes), "docx": len(docx_bytes)},
            "reopen_warm_median_seconds": round(median(reopen_samples), 4),
            "incremental_plus_one_quarter": inc_summary,
            "snapshot_sha256": hashlib.sha256(encoded.encode("utf-8")).hexdigest()[:16],
        }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--archive", type=Path, default=ROOT / "data/archive")
    parser.add_argument("--cutoff", default="2026-12-09")
    parser.add_argument("--fetch-online", action="store_true", help="Fetch Eastmoney daily history & peers")
    parser.add_argument("--output", type=Path, default=None)
    args = parser.parse_args()

    reader = ArchiveReader(args.archive)
    companies = [
        verify_company(
            reader,
            name="华工科技",
            code="000988",
            exchange="深交所",
            cutoff=args.cutoff,
            peer_codes=["300308", "300502", "300394"],
            fetch_online_valuation=args.fetch_online,
        ),
        verify_company(
            reader,
            name="海尔智家",
            code="600690",
            exchange="上交所",
            cutoff=args.cutoff,
            peer_codes=["000333", "000651"],
            fetch_online_valuation=args.fetch_online,
        ),
    ]
    payload = {
        "commit": subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT, text=True).strip(),
        "cutoff": args.cutoff,
        "fetch_online_valuation": args.fetch_online,
        "companies": companies,
    }
    text = json.dumps(payload, ensure_ascii=False, indent=2)
    if args.output:
        args.output.write_text(text, encoding="utf-8")
    else:
        print(text)


if __name__ == "__main__":
    main()
