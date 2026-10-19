"""Unresolved, source-located financial observations from a frozen collection."""

from __future__ import annotations

import hashlib
import json
import os
import re
import tempfile
from decimal import Decimal
from pathlib import Path
from typing import TYPE_CHECKING, Literal

from viewpoint_archive._financial_pdf import (
    PdfEvidence,
    Region,
    Table,
    _validate_evidence,
    capture_pdf,
    replay_pdf_region,
)
from viewpoint_archive.domain import Document, Record, text_digest

if TYPE_CHECKING:
    from viewpoint_archive._financial_context import ContextBatch
    from viewpoint_archive._financial_continuations import ContinuationBatch
    from viewpoint_archive._financial_periods import PeriodBatch
    from viewpoint_archive._financial_table_facts import TableBatch, TableFiling

Metric = Literal["revenue", "total_revenue", "parent_profit", "parent_profit_ex_nonrecurring",
                 "operating_cash_flow"]
Scale = Literal["元", "千元", "万元", "亿元"]
METRIC_LABELS: dict[str, Metric] = {
    "营业收入": "revenue", "营业总收入": "total_revenue",
    "归属于上市公司股东的净利润": "parent_profit",
    "归属于母公司所有者的净利润": "parent_profit",
    "归属于上市公司股东的扣除非经常性损益的净利润": "parent_profit_ex_nonrecurring",
    "归属于上市公司股东的扣除非经常性损益后的净利润": "parent_profit_ex_nonrecurring",
    "归属于母公司所有者的扣除非经常性损益的净利润": "parent_profit_ex_nonrecurring",
    "经营活动产生的现金流量净额": "operating_cash_flow",
}
_SCALE_SHIFT = {"元": 0, "千元": 3, "万元": 4, "亿元": 8}
_UNIT = re.compile(r"单位[：:]\s*(?:人民币)?\s*(亿元|万元|千元|元)(?![/／每])")
_ROW_UNIT = re.compile(r"[（(](?:人民币)?(亿元|万元|千元|元)[）)]$")
_PERIOD = re.compile(r"本报告期|年初至|上年同期|20\d{2}年|本期|上期|本年")
_CNY_DECLARATION = re.compile(r"币种[：:]人民币|单位[：:]人民币(?:亿元|万元|千元|元)|[（(]人民币(?:亿元|万元|千元|元)[）)]")
_NUMBER = re.compile(r"-?(?:\d+|\d{1,3}(?:,\d{3})+)(?:\.\d+)?\Z", re.ASCII)
_TOL = 1.0


class Source(Record):
    filing_id: str
    company_from_catalog: str
    snapshot_object: str
    snapshot_sha256: str
    manifest_object: str
    receipt_object: str
    pdf_object: str
    pdf_sha256: str
    text_object: str
    identity_confirmation: Literal["pending"] = "pending"
    historical_eligibility: Literal["needs_date_review"] = "needs_date_review"


class Observation(Record):
    id: str
    metric_candidate: Metric
    value_evidence: str
    row_label_evidence: tuple[str, ...]
    header_path: tuple[str, ...]
    value_state: Literal["numeric", "blank", "dash", "not_applicable", "invalid"]
    original_decimal: Decimal | None
    amount_cny: Decimal | None
    source_scale: Scale | None
    unit_evidence: tuple[str, ...]
    unapplied_unit_evidence: tuple[str, ...]
    binding: Literal["unresolved"] = "unresolved"
    reasons: tuple[str, ...]
    human_confirmation: Literal["pending"] = "pending"


class Coverage(Record):
    attempted_pages: tuple[int, ...]
    omitted_candidate_pages: tuple[int, ...]
    detected_tables: int
    search_scope: Literal["catalog_candidate_pages_and_neighbors"] = "catalog_candidate_pages_and_neighbors"
    absent_metrics_in_attempted_pages: tuple[Metric, ...]
    needs_ocr_pages: tuple[int, ...]


class FilingFacts(Record):
    filing_id: str
    source: Source | None
    evidence: PdfEvidence | None
    observations: tuple[Observation, ...]
    coverage: Coverage | None
    failure: str | None


class FactBatch(Record):
    schema_version: Literal["financial-facts-v1"] = "financial-facts-v1"
    binding_version: Literal["unresolved-observations-v1"] = "unresolved-observations-v1"
    filings: tuple[FilingFacts, ...]
    project_model_calls: Literal[0] = 0


class ReplayResult(Record):
    evidence_id: str
    status: Literal["matches", "mismatch", "unavailable"]
    detail: str


def _encoded(value: object) -> bytes:
    return (json.dumps(value, sort_keys=True, ensure_ascii=False, indent=2) + "\n").encode("utf-8")


def _read_object(root: Path, reference: str) -> bytes:
    if not isinstance(reference, str) or not re.fullmatch(r"objects/[0-9a-f]{64}\.(json|pdf)", reference):
        raise ValueError("非法散列对象路径")
    path = (root / reference).resolve()
    if not path.is_relative_to(root.resolve()):
        raise ValueError("对象路径越界")
    content = path.read_bytes()
    if hashlib.sha256(content).hexdigest() != path.stem:
        raise ValueError("对象散列不符")
    return content


def _collection(root: Path, *, snapshot_object: str | None = None,
                expected_sha256: str | None = None) -> tuple[dict, dict, dict, str, str]:
    pointer = (json.loads((root / "latest.json").read_bytes()) if snapshot_object is None
               else {"snapshot": snapshot_object, "sha256": expected_sha256})
    reference = pointer["snapshot"]
    if not isinstance(reference, str) or not re.fullmatch(r"snapshots/[A-Za-z0-9-]+\.json", reference):
        raise ValueError("非法冻结快照路径")
    path = (root / reference).resolve()
    if not path.is_relative_to(root.resolve()):
        raise ValueError("快照路径越界")
    content = path.read_bytes()
    digest = hashlib.sha256(content).hexdigest()
    if digest != pointer["sha256"]:
        raise ValueError("冻结快照散列不符")
    snapshot = json.loads(content)
    manifest = json.loads(_read_object(root, snapshot["manifest_object"]))
    receipt = json.loads(_read_object(root, snapshot["receipt_object"]))
    ids = [item["id"] for item in snapshot["materials"]]
    manifest_ids = [item["id"] for item in manifest["items"]]
    if (not ids or len(ids) != len(set(ids)) or len(manifest_ids) != len(set(manifest_ids))
            or set(ids) != set(manifest_ids)
            or any(not re.fullmatch(r"\d{6}-20\d{2}(?:Q[1-4]|H1|FY)", x) for x in ids)):
        raise ValueError("财报快照编号重复或无效")
    return snapshot, manifest, receipt, reference, digest


def _source(root: Path, item: dict, collection: tuple) -> tuple[Source, Document]:
    snapshot, manifest, receipts, reference, digest = collection
    matches = [row for row in manifest["items"] if row["id"] == item["id"]]
    if len(matches) != 1 or any(matches[0].get(k) != item.get(k) for k in matches[0]):
        raise ValueError("冻结清单与材料记录不符")
    receipt = receipts["items"][item["id"]]
    if (receipt["status"] not in {"downloaded", "cached", "copied_existing"}
            or receipt["source_url"] != item["url"] or item["pdf_integrity"] != "verified"
            or item["historical_eligibility"] != "needs_date_review"
            or item["human_confirmation"] != "pending"):
        raise ValueError("来源收据或未决资格不符")
    pdf = _read_object(root, item["pdf_object"])
    if hashlib.sha256(pdf).hexdigest() != receipt["sha256"] or not pdf.startswith(b"%PDF-"):
        raise ValueError("原件与收据散列不符")
    document = Document.model_validate_json(_read_object(root, item["text_object"]))
    if (document.sha256 != receipt["sha256"] or text_digest(document.pages) != document.text_sha256
            or document.meta.company != item["company"] or document.meta.kind != "disclosure"
            or [p.number for p in document.pages] != list(range(1, len(document.pages) + 1))):
        raise ValueError("冻结文本、公司或物理页不符")
    return Source(filing_id=item["id"], company_from_catalog=item["company"],
                  snapshot_object=reference, snapshot_sha256=digest,
                  manifest_object=snapshot["manifest_object"], receipt_object=snapshot["receipt_object"],
                  pdf_object=item["pdf_object"], pdf_sha256=receipt["sha256"],
                  text_object=item["text_object"]), document


def _pages(document: Document) -> tuple[tuple[int, ...], tuple[int, ...]]:
    hits = [p.number for p in document.pages if any(t in _compact(p.text)
            for t in ("主要会计数据", "主要财务指标"))]
    candidates = sorted({n for p in hits for n in range(max(1, p - 1), min(len(document.pages), p + 2) + 1)})
    return tuple(candidates[:16]), tuple(candidates[16:])


def _compact(text: str) -> str:
    return re.sub(r"\s+", "", text)


def _value(raw: str) -> tuple[str, Decimal | None]:
    text = raw.strip()
    if not text:
        return "blank", None
    if text in {"-", "--", "—", "－", "–"}:
        return "dash", None
    if _compact(text) == "不适用":
        return "not_applicable", None
    if len(text) > 64 or not _NUMBER.fullmatch(text):
        return "invalid", None
    return "numeric", Decimal(text.replace(",", ""))


def _contains_x(a: Region, b: Region) -> bool:
    return (a.bbox[0] <= b.bbox[0] + _TOL and a.bbox[2] >= b.bbox[2] - _TOL
            or b.bbox[0] <= a.bbox[0] + _TOL and b.bbox[2] >= a.bbox[2] - _TOL)


def _row_labels(value: Region, cells: list[Region]) -> list[tuple[Metric, tuple[Region, ...]]]:
    bands: dict[tuple[float, float], list[Region]] = {}
    for cell in cells:
        if (cell.bbox[2] <= value.bbox[0] + _TOL and cell.exact_text.strip()
                and cell.bbox[1] >= value.bbox[1] - _TOL and cell.bbox[3] <= value.bbox[3] + _TOL):
            bands.setdefault((round(cell.bbox[0], 2), round(cell.bbox[2], 2)), []).append(cell)
    matches = []
    for fragments in bands.values():
        fragments.sort(key=lambda c: (c.bbox[1], c.id))
        text = _ROW_UNIT.sub("", _compact("".join(c.exact_text for c in fragments)))
        if text in METRIC_LABELS:
            matches.append((METRIC_LABELS[text], tuple(fragments)))
    return matches


def _headers(value: Region, labels: tuple[Region, ...], cells: list[Region],
             metric_tops: list[float]) -> tuple[tuple[Region, ...], list[str]]:
    label_right = max(c.bbox[2] for c in labels)
    primary = [c for c in cells if c.bbox[0] >= label_right - _TOL
               and c.bbox[3] <= value.bbox[1] + _TOL and _PERIOD.search(_compact(c.exact_text))]
    if not primary:
        return (), ["header_unresolved"]
    top = max(c.bbox[1] for c in primary)
    roots = [c for c in primary if abs(c.bbox[1] - top) <= _TOL and _contains_x(c, value)]
    if not roots:
        return (), ["header_unresolved"]
    first_metric = min(y for y in metric_tops if y >= top)
    path = tuple(sorted((c for c in cells if c.bbox[0] >= label_right - _TOL
                         and c.bbox[1] >= top - _TOL and c.bbox[3] <= first_metric + _TOL
                         and c.exact_text.strip() and _contains_x(c, value)),
                        key=lambda c: (c.bbox[1], c.bbox[0], c.id)))
    reasons = []
    # A period subheader does not erase the measure stated in a parent band.
    previous_metric_top = max((y for y in metric_tops if y < top - _TOL), default=float("-inf"))
    measure_above = [c for c in cells if c.bbox[1] > previous_metric_top
                     and c.bbox[3] <= top + _TOL
                     and re.search(r"[%％]|增减|变动|增长", _compact(c.exact_text))]
    ancestors = [c for c in measure_above if _contains_x(c, value)]
    if any(not _contains_x(c, value)
           and min(c.bbox[2], value.bbox[2]) - max(c.bbox[0], value.bbox[0]) > _TOL for c in measure_above):
        reasons.append("ambiguous_header")
    path = tuple(sorted({c.id: c for c in (*ancestors, *path)}.values(),
                        key=lambda c: (c.bbox[1], c.bbox[0], c.id)))
    if len(roots) != 1:
        reasons.append("ambiguous_header")
    if any(abs(c.bbox[1] - top) <= _TOL and not _contains_x(c, value)
           and min(c.bbox[2], value.bbox[2]) - max(c.bbox[0], value.bbox[0]) > _TOL for c in primary):
        reasons.append("ambiguous_header")
    for i, a in enumerate(path):
        if any(abs(a.bbox[1] - b.bbox[1]) <= _TOL for b in path[i + 1:]):
            reasons.append("ambiguous_header")
    return path, sorted(set(reasons))


def _units(value: Region, labels: tuple[Region, ...], table: Table,
           evidence: PdfEvidence) -> tuple[Scale | None, tuple[str, ...], tuple[str, ...], list[str]]:
    page = next(p for p in evidence.pages if p.physical_page == value.physical_page)
    local = [r for r in page.regions if r.kind == "line"
             and table.bbox[1] - 100 <= r.bbox[1] and r.bbox[3] <= table.bbox[1] + _TOL
             and r.bbox[0] <= table.bbox[2] and r.bbox[2] >= table.bbox[0]
             and not any(t.id != table.id and t.bbox[3] > r.bbox[3]
                         and t.bbox[3] < table.bbox[1] for t in page.tables)]
    joined_label = _compact("".join(r.exact_text for r in labels))
    row_unit = _ROW_UNIT.search(joined_label)
    row = [(row_unit.group(1), r.id) for r in labels] if row_unit else []
    statements = [(m.group(1), r.id) for r in local for m in _UNIT.finditer(_compact(r.exact_text))]
    scales = {scale for scale, _ in row + statements}
    refs = tuple(dict.fromkeys(ref for _, ref in row + statements))
    reasons = []
    if len(scales) > 1:
        reasons.append("unit_conflict")
    elif not scales:
        reasons.append("unit_missing")
    currency_refs = [r for r in (*labels, *local) if _CNY_DECLARATION.search(_compact(r.exact_text))
                     and (r in labels or row_unit is not None or any(abs(r.bbox[1] - s.bbox[1]) <= 32
                          for s in local if s.id in refs))]
    foreign = [r for r in (*labels, *local) if re.search(r"美元|港元|欧元|USD|HKD|EUR", r.exact_text)]
    if foreign:
        reasons.append("unit_currency_conflict")
    elif not currency_refs:
        reasons.append("unit_currency_unresolved")
    refs = tuple(dict.fromkeys((*refs, *(r.id for r in currency_refs), *(r.id for r in foreign))))
    leads = tuple(r.id for p in evidence.pages if p.physical_page == value.physical_page - 1
                  for r in p.regions if r.kind == "line" and _UNIT.search(_compact(r.exact_text)))
    if leads and (not scales or not currency_refs):
        reasons.append("cross_page_unit_unproven")
    scale = next(iter(scales)) if len(scales) == 1 else None
    return scale, refs, leads, reasons


def _observations(evidence: PdfEvidence) -> tuple[Observation, ...]:
    output = []
    for page in evidence.pages:
        for table in page.tables:
            cells = [r for r in page.regions if r.kind == "cell" and r.table_id == table.id]
            associations = [(v, _row_labels(v, cells)) for v in cells]
            metric_tops = [min(c.bbox[1] for c in labels) for _, matches in associations
                           for _, labels in matches]
            for value, matches in associations:
                if not matches:
                    continue
                for metric, labels in matches:
                    headers, reasons = _headers(value, labels, cells, metric_tops)
                    # Empty padding beside a label is not an observed period value.
                    if not value.exact_text.strip() and not headers:
                        continue
                    if len(matches) != 1:
                        reasons.append("ambiguous_row")
                    state, number = _value(value.exact_text)
                    header_text = _compact("".join(c.exact_text for c in headers))
                    if ("%" in value.exact_text or "％" in value.exact_text
                            or re.search(r"[%％]|增减|变动|增长", header_text)):
                        reasons.append("unsupported_measure")
                    if state == "invalid":
                        reasons.append("invalid_numeric")
                    scale, unit_refs, leads, unit_reasons = _units(value, labels, table, evidence)
                    reasons.extend(unit_reasons)
                    amount = None
                    if not reasons and number is not None and scale is not None:
                        sign, digits, exponent = number.as_tuple()
                        amount = Decimal((sign, digits, exponent + _SCALE_SHIFT[scale]))
                    reasons.extend(("period_endpoints_unresolved", "scope_unresolved",
                                    "full_binding_not_implemented"))
                    identity = _encoded({"value": value.id, "labels": [c.id for c in labels],
                                         "metric": metric, "binding": "unresolved-observations-v1"})
                    output.append(Observation(
                        id=hashlib.sha256(identity).hexdigest(), metric_candidate=metric,
                        value_evidence=value.id, row_label_evidence=tuple(c.id for c in labels),
                        header_path=tuple(c.id for c in headers), value_state=state,
                        original_decimal=number, amount_cny=amount, source_scale=scale,
                        unit_evidence=unit_refs, unapplied_unit_evidence=leads,
                        reasons=tuple(sorted(set(reasons)))))
    return tuple(output)


def extract_financial_facts(collection_root: Path, *, filing_ids: tuple[str, ...] | None = None,
                            rules: Literal["v1", "v2", "v3", "v4", "v5"] = "v1"
                            ) -> FactBatch | ContextBatch | PeriodBatch | TableBatch | ContinuationBatch:
    """Produce candidates while preserving pending date and human-review gates."""
    if rules not in {"v1", "v2", "v3", "v4", "v5"}:
        raise ValueError("未知财务规则版本")
    root = collection_root.resolve()
    try:
        collection = _collection(root)
    except (OSError, ValueError, KeyError, TypeError) as exc:
        raise ValueError(f"无效财报集合：{exc}") from exc
    items = collection[0]["materials"]
    if filing_ids is not None and (not filing_ids or len(set(filing_ids)) != len(filing_ids)
                                  or not set(filing_ids) <= {i["id"] for i in items}):
        raise ValueError("请求的财报编号为空、重复或不存在")
    if rules == "v5":
        return _extract_continuations(root, collection, [i for i in items
                                                        if filing_ids is None or i["id"] in filing_ids])
    if rules == "v4":
        return _extract_tables(root, collection, [i for i in items
                                                 if filing_ids is None or i["id"] in filing_ids])
    if rules == "v3":
        return _extract_periods(root, collection, [i for i in items
                                                  if filing_ids is None or i["id"] in filing_ids])
    if rules == "v2":
        return _extract_context(root, collection, [i for i in items
                                                  if filing_ids is None or i["id"] in filing_ids])
    results = []
    for item in items:
        if filing_ids is not None and item["id"] not in filing_ids:
            continue
        source = None
        try:
            source, document = _source(root, item, collection)
            pages, omitted = _pages(document)
            if not pages:
                raise ValueError("冻结文本中没有主要指标候选页，未自动扩大检索范围")
            evidence = capture_pdf(root / source.pdf_object, expected_sha256=source.pdf_sha256, pages=pages)
            observations = _observations(evidence)
            seen = {o.metric_candidate for o in observations}
            coverage = Coverage(attempted_pages=pages, omitted_candidate_pages=omitted,
                                detected_tables=sum(len(p.tables) for p in evidence.pages),
                                absent_metrics_in_attempted_pages=tuple(sorted(set(METRIC_LABELS.values()) - seen)),
                                needs_ocr_pages=tuple(p.physical_page for p in evidence.pages
                                                      if p.state == "needs_ocr"))
            results.append(FilingFacts(filing_id=item["id"], source=source, evidence=evidence,
                                       observations=observations, coverage=coverage, failure=None))
        except (OSError, ValueError, KeyError, TypeError) as exc:
            results.append(FilingFacts(filing_id=item["id"], source=source, evidence=None,
                                       observations=(), coverage=None, failure=f"{type(exc).__name__}: {exc}"))
    return FactBatch(filings=tuple(results))


def _extract_context(root: Path, collection: tuple, items: list[dict]) -> ContextBatch:
    from viewpoint_archive._financial_context import (
        ContextBatch,
        ContextCoverage,
        ContextFiling,
        derive_context,
        select_context_pages,
    )

    results = []
    for item in items:
        source = None
        try:
            source, document = _source(root, item, collection)
            plan = select_context_pages(document)
            if not plan.attempted:
                raise ValueError("没有可捕获的财务上下文候选页")
            evidence = capture_pdf(root / source.pdf_object, expected_sha256=source.pdf_sha256,
                                   pages=plan.attempted)
            coverage = ContextCoverage(
                attempted_pages=plan.attempted, discovered_candidate_pages=plan.discovered,
                omitted_candidate_pages=plan.omitted,
                detected_tables=sum(len(p.tables) for p in evidence.pages),
                needs_ocr_pages=tuple(p.physical_page for p in evidence.pages if p.state == "needs_ocr"))
            results.append(ContextFiling(filing_id=item["id"], source=source, evidence=evidence,
                                          observations=derive_context(evidence), coverage=coverage, failure=None))
        except (OSError, ValueError, KeyError, TypeError) as exc:
            results.append(ContextFiling(filing_id=item["id"], source=source, evidence=None,
                                          observations=(), coverage=None, failure=f"{type(exc).__name__}: {exc}"))
    return ContextBatch(filings=tuple(results))


def _extract_periods(root: Path, collection: tuple, items: list[dict]) -> PeriodBatch:
    from viewpoint_archive._financial_periods import (
        PeriodBatch,
        PeriodCoverage,
        PeriodFiling,
        derive_period_projection,
        select_period_pages,
    )

    results = []
    for item in items:
        source = None
        try:
            source, document = _source(root, item, collection)
            plan = select_period_pages(document)
            if not plan.attempted:
                raise ValueError("没有可捕获的财务期间候选页")
            evidence = capture_pdf(root / source.pdf_object, expected_sha256=source.pdf_sha256,
                                   pages=plan.attempted)
            coverage = PeriodCoverage(
                plan=plan, detected_tables=sum(len(p.tables) for p in evidence.pages),
                needs_ocr_pages=tuple(p.physical_page for p in evidence.pages if p.state == "needs_ocr"))
            results.append(PeriodFiling(
                filing_id=item["id"], source=source, evidence=evidence, coverage=coverage,
                observations=derive_period_projection(evidence, plan), failure=None))
        except (OSError, ValueError, KeyError, TypeError) as exc:
            results.append(PeriodFiling(filing_id=item["id"], source=source, evidence=None,
                                        observations=(), coverage=None, failure=f"{type(exc).__name__}: {exc}"))
    return PeriodBatch(filings=tuple(results))


def _extract_tables(root: Path, collection: tuple, items: list[dict]) -> TableBatch:
    from viewpoint_archive._financial_periods import PeriodFiling
    from viewpoint_archive._financial_table_facts import TableBatch, TableFiling, derive_word_projection
    from viewpoint_archive._financial_words import capture_words, recovery_pages

    results = []
    for baseline in _extract_periods(root, collection, items).filings:
        if baseline.failure is not None:
            results.append(TableFiling(baseline=baseline, words=None, recovery=None,
                                       recovered_observations=()))
            continue
        try:
            words = capture_words(root / baseline.source.pdf_object,
                                  expected_sha256=baseline.source.pdf_sha256,
                                  pages=recovery_pages(baseline.evidence))
            recovery, rows = derive_word_projection(baseline.evidence, words, baseline.coverage.plan)
            results.append(TableFiling(baseline=baseline, words=words, recovery=recovery,
                                       recovered_observations=rows))
        except (OSError, ValueError, KeyError, TypeError) as exc:
            failed = PeriodFiling(filing_id=baseline.filing_id, source=baseline.source,
                                   evidence=None, observations=(), coverage=None,
                                   failure=f"{type(exc).__name__}: {exc}")
            results.append(TableFiling(baseline=failed, words=None, recovery=None,
                                       recovered_observations=()))
    return TableBatch(filings=tuple(results))


def _extract_continuations(root: Path, collection: tuple, items: list[dict]) -> ContinuationBatch:
    from viewpoint_archive._financial_continuations import (
        ContinuationBatch,
        ContinuationFiling,
        derive_continuations,
    )
    from viewpoint_archive._financial_periods import PeriodFiling
    from viewpoint_archive._financial_table_facts import TableFiling

    results = []
    for baseline in _extract_tables(root, collection, items).filings:
        try:
            results.append(derive_continuations(baseline))
        except (OSError, ValueError, KeyError, TypeError) as exc:
            failed = PeriodFiling(filing_id=baseline.filing_id, source=baseline.source,
                                   evidence=None, observations=(), coverage=None,
                                   failure=f"{type(exc).__name__}: {exc}")
            empty = TableFiling(baseline=failed, words=None, recovery=None, recovered_observations=())
            results.append(ContinuationFiling(baseline=empty, segments=(), refusals=()))
    return ContinuationBatch(filings=tuple(results))


def _checked_v1(batch: FactBatch) -> FactBatch:
    """The original v1 validation and interpretation contract stays frozen."""
    checked = FactBatch.model_validate_json(batch.model_dump_json())
    if len({f.filing_id for f in checked.filings}) != len(checked.filings):
        raise ValueError("批次财报编号重复")
    for filing in checked.filings:
        if filing.source is not None and filing.source.filing_id != filing.filing_id:
            raise ValueError("财报编号与来源不符")
        if filing.evidence is None:
            if filing.observations or filing.coverage is not None or not filing.failure:
                raise ValueError("无证据的材料只可保存明确失败，不能附数值候选或覆盖声明")
            continue
        if filing.evidence is not None:
            _validate_evidence(filing.evidence)
            if filing.source is None or filing.evidence.pdf_sha256 != filing.source.pdf_sha256:
                raise ValueError("证据与来源散列不符")
            if (filing.failure is not None or filing.coverage is None
                    or filing.coverage.attempted_pages != tuple(p.physical_page for p in filing.evidence.pages)
                    or filing.coverage.detected_tables != sum(len(p.tables) for p in filing.evidence.pages)):
                raise ValueError("材料失败状态、覆盖声明与实际证据不符")
            if filing.observations != _observations(filing.evidence):
                raise ValueError("候选与原始数值、标签或约束重算结果不符")
    return checked


def _checked_context(batch: ContextBatch) -> ContextBatch:
    from viewpoint_archive._financial_context import ContextBatch, derive_context

    checked = ContextBatch.model_validate_json(batch.model_dump_json())
    if len({f.filing_id for f in checked.filings}) != len(checked.filings):
        raise ValueError("批次财报编号重复")
    for filing in checked.filings:
        if filing.source is not None and filing.source.filing_id != filing.filing_id:
            raise ValueError("财报编号与来源不符")
        if filing.evidence is None:
            if filing.observations or filing.coverage is not None or not filing.failure:
                raise ValueError("无证据的材料只可保存明确失败，不能附数值候选或覆盖声明")
            continue
        _validate_evidence(filing.evidence)
        if filing.source is None or filing.evidence.pdf_sha256 != filing.source.pdf_sha256:
            raise ValueError("证据与来源散列不符")
        coverage = filing.coverage
        attempted = tuple(p.physical_page for p in filing.evidence.pages)
        if (filing.failure is not None or coverage is None or coverage.attempted_pages != attempted
                or coverage.detected_tables != sum(len(p.tables) for p in filing.evidence.pages)
                or coverage.needs_ocr_pages != tuple(p.physical_page for p in filing.evidence.pages
                                                      if p.state == "needs_ocr")):
            raise ValueError("材料失败状态、覆盖声明与实际证据不符")
        discovered = coverage.discovered_candidate_pages
        if (discovered != tuple(sorted(set(discovered))) or any(p < 1 for p in discovered)
                or not set(attempted) <= set(discovered)
                or coverage.omitted_candidate_pages != tuple(sorted(set(discovered) - set(attempted)))):
            raise ValueError("捕获及遗漏候选页与覆盖不符")
        if filing.observations != derive_context(filing.evidence):
            raise ValueError("候选与原始数值、金融含义或证明重算结果不符")
    return checked


def _checked_periods(batch: PeriodBatch) -> PeriodBatch:
    from viewpoint_archive._financial_periods import PeriodBatch, derive_period_projection

    checked = PeriodBatch.model_validate_json(batch.model_dump_json())
    if len({f.filing_id for f in checked.filings}) != len(checked.filings):
        raise ValueError("批次财报编号重复")
    for filing in checked.filings:
        if filing.source is not None and filing.source.filing_id != filing.filing_id:
            raise ValueError("财报编号与来源不符")
        if filing.evidence is None:
            if filing.observations or filing.coverage is not None or not filing.failure:
                raise ValueError("无证据的材料只可保存明确失败，不能附数值候选或覆盖声明")
            continue
        _validate_evidence(filing.evidence)
        if filing.source is None or filing.evidence.pdf_sha256 != filing.source.pdf_sha256:
            raise ValueError("证据与来源散列不符")
        coverage = filing.coverage
        attempted = tuple(p.physical_page for p in filing.evidence.pages)
        if (filing.failure is not None or coverage is None or coverage.plan.attempted != attempted
                or coverage.detected_tables != sum(len(p.tables) for p in filing.evidence.pages)
                or coverage.needs_ocr_pages != tuple(p.physical_page for p in filing.evidence.pages
                                                      if p.state == "needs_ocr")):
            raise ValueError("材料失败状态、覆盖声明与实际证据不符")
        plan = coverage.plan
        discovered = plan.discovered
        definitions = plan.definition_candidates
        if (discovered != tuple(sorted(set(discovered))) or any(p < 1 for p in discovered)
                or not set(attempted) <= set(discovered)
                or plan.omitted != tuple(sorted(set(discovered) - set(attempted)))
                or definitions != tuple(sorted(set(definitions))) or not set(definitions) <= set(discovered)
                or plan.omitted_definitions != tuple(sorted(set(definitions) - set(attempted)))):
            raise ValueError("期间捕获、定义及遗漏页与覆盖不符")
        if filing.observations != derive_period_projection(filing.evidence, plan):
            raise ValueError("候选与冻结金融基线、期间或完整证明重算结果不符")
    return checked


def _checked_batch(batch: FactBatch | ContextBatch | PeriodBatch | TableBatch | ContinuationBatch
                   ) -> FactBatch | ContextBatch | PeriodBatch | TableBatch | ContinuationBatch:
    from viewpoint_archive._financial_context import ContextBatch
    from viewpoint_archive._financial_continuations import ContinuationBatch, validate_continuation_batch
    from viewpoint_archive._financial_periods import PeriodBatch
    from viewpoint_archive._financial_table_facts import TableBatch, validate_table_batch

    if isinstance(batch, ContinuationBatch):
        return validate_continuation_batch(batch)
    if isinstance(batch, TableBatch):
        return validate_table_batch(batch)
    if isinstance(batch, PeriodBatch):
        return _checked_periods(batch)
    if isinstance(batch, ContextBatch):
        return _checked_context(batch)
    if isinstance(batch, FactBatch):
        return _checked_v1(batch)
    raise ValueError("不支持的财报候选包类型")


def load_fact_bundle(path: Path) -> FactBatch | ContextBatch | PeriodBatch | TableBatch | ContinuationBatch:
    """Read an exact version pair and check internal consistency without PDF access."""
    from viewpoint_archive._financial_context import ContextBatch
    from viewpoint_archive._financial_continuations import ContinuationBatch
    from viewpoint_archive._financial_periods import PeriodBatch
    from viewpoint_archive._financial_table_facts import TableBatch

    content = Path(path).read_bytes()
    raw = json.loads(content)
    if not isinstance(raw, dict):
        raise ValueError("财报候选包须为JSON对象")
    models = {
        ("financial-facts-v1", "unresolved-observations-v1"): FactBatch,
        ("financial-facts-v2", "source-context-v2"): ContextBatch,
        ("financial-facts-v3", "source-periods-v3"): PeriodBatch,
        ("financial-facts-v4", "source-word-rows-v4"): TableBatch,
        ("financial-facts-v5", "closed-native-income-v5"): ContinuationBatch,
    }
    pair = (raw.get("schema_version"), raw.get("binding_version"))
    if not all(isinstance(version, str) for version in pair):
        raise ValueError("财报schema与binding版本须为字符串")
    model = models.get(pair)
    if model is None:
        raise ValueError("不支持的财报schema与binding版本组合")
    return _checked_batch(model.model_validate_json(content))


def save_fact_bundle(batch: FactBatch | ContextBatch | PeriodBatch | TableBatch | ContinuationBatch,
                      output_root: Path) -> Path:
    """Publish versioned deterministic JSON after its own interpretation checks."""
    checked = _checked_batch(batch)
    content = _encoded(checked.model_dump(mode="json"))
    output_root.mkdir(parents=True, exist_ok=True)
    destination = output_root / f"facts-{hashlib.sha256(content).hexdigest()}.json"
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(dir=output_root, suffix=".tmp", delete=False) as stream:
            temporary = Path(stream.name)
            stream.write(content)
            stream.flush()
            os.fsync(stream.fileno())
        try:
            os.link(temporary, destination)
        except FileExistsError:
            if destination.read_bytes() != content:
                raise ValueError("同名不可变候选包内容不符")
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)
    return destination


def replay_evidence(collection_root: Path,
                    batch: FactBatch | ContextBatch | PeriodBatch | TableBatch | ContinuationBatch,
                    *, evidence_id: str) -> ReplayResult:
    """Reparse a real PDF location. A match does not confirm financial meaning."""
    from viewpoint_archive._financial_continuations import ContinuationBatch
    from viewpoint_archive._financial_table_facts import TableBatch

    if isinstance(batch, ContinuationBatch):
        return _replay_continuation_bundle(collection_root, batch, target_id=evidence_id, kind="evidence")
    if isinstance(batch, TableBatch):
        return _replay_table_bundle(collection_root, batch, target_id=evidence_id, kind="evidence")
    matches = [f for f in batch.filings if f.evidence is not None
               and any(r.id == evidence_id for p in f.evidence.pages for r in p.regions)]
    if len(matches) != 1:
        return ReplayResult(evidence_id=evidence_id, status="unavailable", detail="证据编号不存在或不唯一")
    filing = matches[0]
    try:
        root = collection_root.resolve()
        if filing.source is None:
            raise ValueError("缺少批次来源")
        collection = _collection(root, snapshot_object=filing.source.snapshot_object,
                                 expected_sha256=filing.source.snapshot_sha256)
        item = next(i for i in collection[0]["materials"] if i["id"] == filing.filing_id)
        source, _ = _source(root, item, collection)
        if source != filing.source:
            raise ValueError("本次集合指针或来源链与批次不符")
        okay, detail = replay_pdf_region(root / source.pdf_object, filing.evidence, evidence_id=evidence_id)
        return ReplayResult(evidence_id=evidence_id, status="matches" if okay else "mismatch", detail=detail)
    except (OSError, ValueError, KeyError, TypeError, StopIteration) as exc:
        return ReplayResult(evidence_id=evidence_id, status="mismatch", detail=str(exc))


def replay_binding(collection_root: Path, batch: ContextBatch | PeriodBatch | TableBatch | ContinuationBatch,
                   *, observation_id: str) -> ReplayResult:
    """Recheck the original source, complete bounded pages, and financial derivation."""
    from viewpoint_archive._financial_context import ContextBatch, derive_context
    from viewpoint_archive._financial_continuations import ContinuationBatch
    from viewpoint_archive._financial_periods import PeriodBatch
    from viewpoint_archive._financial_table_facts import TableBatch

    if isinstance(batch, ContinuationBatch):
        return _replay_continuation_bundle(collection_root, batch, target_id=observation_id, kind="binding")
    if isinstance(batch, TableBatch):
        return _replay_table_bundle(collection_root, batch, target_id=observation_id, kind="binding")
    if isinstance(batch, PeriodBatch):
        return _replay_period_binding(collection_root, batch, observation_id=observation_id)

    if not isinstance(batch, ContextBatch):
        return ReplayResult(evidence_id=observation_id, status="unavailable", detail="完整口径回放仅支持v2与v3")
    matches = [(f, o) for f in batch.filings for o in f.observations if o.id == observation_id]
    if len(matches) != 1:
        return ReplayResult(evidence_id=observation_id, status="unavailable", detail="观测编号不存在或不唯一")
    filing, observation = matches[0]
    try:
        _checked_context(batch)
        if filing.source is None or filing.evidence is None:
            raise ValueError("缺少原件来源或上下文证据")
        root = collection_root.resolve()
        collection = _collection(root, snapshot_object=filing.source.snapshot_object,
                                 expected_sha256=filing.source.snapshot_sha256)
        item = next(i for i in collection[0]["materials"] if i["id"] == filing.filing_id)
        source, _ = _source(root, item, collection)
        if source != filing.source:
            raise ValueError("原始来源链与批次不符")
        fresh = capture_pdf(root / source.pdf_object, expected_sha256=source.pdf_sha256,
                            pages=tuple(p.physical_page for p in filing.evidence.pages))
        if fresh != filing.evidence:
            raise ValueError("重新解析的完整证据页与批次不符")
        if observation not in derive_context(fresh):
            raise ValueError("金融口径或跨页证明回放不符")
        return ReplayResult(evidence_id=observation_id, status="matches",
                            detail="原件、全部捕获页与金融口径重算一致；人工和历史日期资格仍待核")
    except (OSError, ValueError, KeyError, TypeError, StopIteration) as exc:
        return ReplayResult(evidence_id=observation_id, status="mismatch", detail=str(exc))


def _table_evidence_ids(filing: TableFiling) -> set[str]:
    identifiers = {r.id for p in filing.baseline.evidence.pages for r in p.regions}
    identifiers.update(w.id for p in filing.words.pages for w in p.words)
    identifiers.update(origin.projected_region_id for origin in filing.recovery.origins)
    return identifiers


def _replay_table_bundle(root: Path, batch: TableBatch, *, target_id: str,
                         kind: Literal["binding", "evidence"]) -> ReplayResult:
    from viewpoint_archive._financial_table_facts import validate_table_batch

    try:
        checked = validate_table_batch(batch)
        matches = [f for f in checked.filings if f.failure is None and (
            any(o.id == target_id for o in f.observations) if kind == "binding"
            else target_id in _table_evidence_ids(f))]
        if len(matches) != 1:
            return ReplayResult(evidence_id=target_id, status="unavailable", detail="编号不存在或不唯一")
        filing = matches[0]
        root = root.resolve()
        collection = _collection(root, snapshot_object=filing.source.snapshot_object,
                                 expected_sha256=filing.source.snapshot_sha256)
        item = next(i for i in collection[0]["materials"] if i["id"] == filing.filing_id)
        fresh = _extract_tables(root, collection, [item]).filings[0]
        if fresh != filing:
            raise ValueError("原始来源、冻结选页、完整原页/词页或配对及金融解释回放不符")
        return ReplayResult(evidence_id=target_id, status="matches",
                            detail="原件、全部有界原页及完整恢复词页、配对和金融解释一致；人工及历史日期仍待核")
    except (OSError, ValueError, KeyError, TypeError, StopIteration) as exc:
        return ReplayResult(evidence_id=target_id, status="mismatch", detail=str(exc))


def _replay_continuation_bundle(root: Path, batch: ContinuationBatch, *, target_id: str,
                                kind: Literal["binding", "evidence"]) -> ReplayResult:
    from viewpoint_archive._financial_continuations import validate_continuation_batch

    try:
        checked = validate_continuation_batch(batch)
        matches = [f for f in checked.filings if f.failure is None and (
            any(o.id == target_id for o in (*f.observations, *f.baseline.observations)) if kind == "binding"
            else target_id in _table_evidence_ids(f.baseline))]
        if len(matches) != 1:
            return ReplayResult(evidence_id=target_id, status="unavailable", detail="编号不存在或不唯一")
        filing = matches[0]
        root = root.resolve()
        collection = _collection(root, snapshot_object=filing.source.snapshot_object,
                                 expected_sha256=filing.source.snapshot_sha256)
        item = next(i for i in collection[0]["materials"] if i["id"] == filing.filing_id)
        fresh = _extract_continuations(root, collection, [item]).filings[0]
        if fresh != filing:
            raise ValueError("保存来源、全部原页/词页或完整续页证明与原件重算不符")
        return ReplayResult(evidence_id=target_id, status="matches",
                            detail="原件、完整有界页及续页证明重算一致；人审和历史日期资格仍待核")
    except (OSError, ValueError, KeyError, TypeError, StopIteration) as exc:
        return ReplayResult(evidence_id=target_id, status="mismatch", detail=str(exc))


def _replay_period_binding(collection_root: Path, batch: PeriodBatch, *, observation_id: str) -> ReplayResult:
    from viewpoint_archive._financial_periods import derive_period_projection, select_period_pages

    matches = [(f, o) for f in batch.filings for o in f.observations if o.id == observation_id]
    if len(matches) != 1:
        return ReplayResult(evidence_id=observation_id, status="unavailable", detail="观测编号不存在或不唯一")
    filing, observation = matches[0]
    try:
        _checked_periods(batch)
        if filing.source is None or filing.evidence is None or filing.coverage is None:
            raise ValueError("缺少原件来源或期间上下文证据")
        root = collection_root.resolve()
        collection = _collection(root, snapshot_object=filing.source.snapshot_object,
                                 expected_sha256=filing.source.snapshot_sha256)
        item = next(i for i in collection[0]["materials"] if i["id"] == filing.filing_id)
        source, document = _source(root, item, collection)
        if source != filing.source:
            raise ValueError("原始来源链与批次不符")
        plan = select_period_pages(document)
        if plan != filing.coverage.plan:
            raise ValueError("冻结文本重新规划与保存的期间上下文不符")
        fresh = capture_pdf(root / source.pdf_object, expected_sha256=source.pdf_sha256,
                            pages=plan.attempted)
        if fresh != filing.evidence:
            raise ValueError("重新解析的完整期间证据页与批次不符")
        if observation not in derive_period_projection(fresh, plan):
            raise ValueError("期间证明或最终金融状态回放不符")
        return ReplayResult(evidence_id=observation_id, status="matches",
                            detail="原件、冻结选页、全部捕获页与期间证明一致；人工和历史日期资格仍待核")
    except (OSError, ValueError, KeyError, TypeError, StopIteration) as exc:
        return ReplayResult(evidence_id=observation_id, status="mismatch", detail=str(exc))
