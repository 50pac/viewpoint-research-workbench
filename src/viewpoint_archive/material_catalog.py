"""Audit a bounded discovery set without promoting candidates into research facts."""

from __future__ import annotations

import math
import re
from collections import Counter
from dataclasses import asdict, dataclass
from datetime import date
from pathlib import Path

from viewpoint_archive.corpus import parse_pdf
from viewpoint_archive.domain import DocumentMeta

_REPORT_ID = re.compile(r"AP\d{12,30}\Z")
_DATE = re.compile(r"(?<!\d)(20\d{2})[-/.年](\d{1,2})[-/.月](\d{1,2})日?(?!\d)")


@dataclass(frozen=True)
class ReportCandidate:
    id: str
    code: str
    company: str
    institution: str
    institution_label: str
    institution_source_id: str
    title: str
    listed_at: str
    pdf_url: str


@dataclass(frozen=True)
class ListingAudit:
    code: str
    start: str
    end: str
    declared_hits: int | None
    received_pages: tuple[int, ...]
    candidates: tuple[ReportCandidate, ...]
    issues: tuple[str, ...]

    @property
    def query_closed(self) -> bool:
        return not self.issues

    def to_dict(self) -> dict:
        return {**asdict(self), "query_closed": self.query_closed,
                "candidate_count": len(self.candidates),
                "institution_counts": dict(Counter(c.institution for c in self.candidates)),
                "closure_scope": "observed source query only; global coverage unknown"}


def audit_report_pages(pages: list[dict], *, code: str, company: str,
                       start: date, end: date, request_params: dict | None = None) -> ListingAudit:
    """Reject wrong issuers and incomplete pagination even when HTTP succeeded."""
    if not re.fullmatch(r"\d{6}", code) or not company.strip() or start > end:
        raise ValueError("公司代码、名称或日期窗口无效")
    issues: list[str] = []
    candidates: list[ReportCandidate] = []
    numbers: list[int] = []
    ids: set[str] = set()
    totals: set[int] = set()
    expected_pages: set[int] = set()
    sizes: set[int] = set()
    requested_size = None
    if request_params is not None:
        if any(request_params.get(key) != value for key, value in {
                "code": code, "beginTime": start.isoformat(), "endTime": end.isoformat()}.items()):
            issues.append("request_scope_mismatch")
        requested_size = request_params.get("pageSize")
        if type(requested_size) is not int or requested_size < 1:
            issues.append("invalid_requested_page_size")
    if not pages:
        issues.append("no_response_pages")
    for page_index, page in enumerate(pages):
        if not isinstance(page, dict):
            issues.append(f"page[{page_index}]:invalid_shape")
            continue
        metadata = [page.get(k) for k in ("pageNo", "hits", "size", "TotalPage")]
        if any(type(v) is not int for v in metadata):
            issues.append(f"page[{page_index}]:invalid_pagination")
            continue
        number, hits, size, total = metadata
        if number < 1 or hits < 0 or size < 1 or total < 0:
            issues.append(f"page[{page_index}]:invalid_pagination")
            continue
        totals.add(hits)
        expected_pages.add(total)
        page_size = requested_size if type(requested_size) is int and requested_size > 0 else size
        sizes.add(page_size)
        numbers.append(number)
        if total != math.ceil(hits / page_size):
            issues.append(f"page[{number}]:inconsistent_total_pages")
        rows = page.get("data")
        if not isinstance(rows, list):
            issues.append(f"page[{number}]:missing_rows")
            continue
        # The observed source returns size=41/56 for a one-page request of 100.
        # With a saved request, size may be capacity or returned rows; offsets use the request.
        if requested_size is not None and size not in {page_size, len(rows)}:
            issues.append(f"page[{number}]:requested_page_size_mismatch")
        expected_rows = min(page_size, max(0, hits - (number - 1) * page_size))
        if len(rows) != expected_rows:
            issues.append(f"page[{number}]:row_count_mismatch")
        for index, row in enumerate(rows):
            prefix = f"page[{number}].row[{index}]"
            if not isinstance(row, dict) or row.get("stockCode") != code:
                issues.append(f"{prefix}:issuer_mismatch")
                continue
            listed = row.get("publishDate")
            try:
                listed_date = date.fromisoformat(listed[:10]) if isinstance(listed, str) else None
            except ValueError:
                listed_date = None
            if listed_date is None or not start <= listed_date <= end:
                issues.append(f"{prefix}:date_outside_scope_or_invalid")
                continue
            source_id = row.get("infoCode")
            text_keys = ("stockName", "orgName", "orgSName", "orgCode", "title")
            if (not isinstance(source_id, str) or not _REPORT_ID.fullmatch(source_id)
                    or any(not isinstance(row.get(k), str) or not row[k].strip() for k in text_keys)):
                issues.append(f"{prefix}:invalid_identity_fields")
                continue
            if row["stockName"] != company:
                issues.append(f"{prefix}:issuer_name_mismatch")
                continue
            if source_id in ids:
                issues.append(f"{prefix}:duplicate_source_id:{source_id}")
                continue
            ids.add(source_id)
            candidates.append(ReportCandidate(
                source_id, code, company, row["orgName"], row["orgSName"], row["orgCode"],
                row["title"], listed_date.isoformat(), f"https://pdf.dfcfw.com/pdf/H3_{source_id}_1.pdf"))
    if len(totals) > 1 or len(expected_pages) > 1:
        issues.append("pagination_totals_drift")
    if len(sizes) > 1:
        issues.append("pagination_size_drift")
    expected = next(iter(expected_pages), None)
    # A zero-hit source may return an empty first-page envelope. It is not a global absence claim.
    required = {1} if expected == 0 else set(range(1, (expected or 0) + 1))
    if set(numbers) != required or len(numbers) != len(set(numbers)):
        issues.append("missing_repeated_or_extra_pages")
    hits = next(iter(totals)) if len(totals) == 1 else None
    if hits is not None and len(candidates) != hits:
        issues.append("unique_candidate_count_mismatch")
    return ListingAudit(code, start.isoformat(), end.isoformat(), hits, tuple(numbers),
                        tuple(candidates), tuple(issues))


def inspect_report_pdf(path: Path, candidate: ReportCandidate, expected_sha256: str) -> tuple[dict, dict]:
    """Return marker/readability observations; never infer content quality or a public date."""
    import hashlib

    if hashlib.sha256(path.read_bytes()).hexdigest() != expected_sha256:
        raise ValueError("原PDF与下载收据的散列不一致")
    document = parse_pdf(path, DocumentMeta(
        company=candidate.company, institution=candidate.institution, title=candidate.title,
        kind="report", published_at=None, source_url=candidate.pdf_url,
        date_note="目录归档日另记listed_at；封面成文日和可靠公开日尚待核验。"))
    cover = document.pages[0].text if document.pages else ""
    compact = re.sub(r"\s+", "", cover)
    markers = {"company": candidate.company in compact,
               "security_code": bool(re.search(rf"(?<!\d){candidate.code}(?!\d)", compact)),
               "institution": candidate.institution_label in compact or candidate.institution in compact}
    dates = []
    for match in _DATE.finditer(cover):
        try:
            value = date(*(int(v) for v in match.groups())).isoformat()
        except ValueError:
            continue
        dates.append({"value": value, "start": match.start(), "end": match.end(),
                      "context": cover[max(0, match.start()-24):match.end()+24]})
    empty = [page.number for page in document.pages if not page.text.strip()]
    inspection = {
        "pdf_sha256": document.sha256, "text_sha256": document.text_sha256,
        "parser": document.parser, "page_count": len(document.pages), "empty_text_pages": empty,
        "cover_markers": markers, "cover_marker_status": "observed" if all(markers.values()) else "needs_review",
        "cover_date_candidates": dates, "document_date": None, "publicly_available_at": None,
        "date_status": "needs_review", "content_quality": "not_assessed", "human_confirmation": "pending",
        "readability": "needs_ocr_or_review" if empty else "text_extracted_all_pages",
        "note": "字符标记和可提文本不证明身份、成文日期、公开日、专业质量或金融结论正确。"}
    return inspection, document.model_dump(mode="json")
