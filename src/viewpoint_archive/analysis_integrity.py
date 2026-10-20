"""Replay verification for derived analysis without rewriting historical records.

Exact recomputation is conditional on schema and analysis-rule fingerprints.
Older rules retain source/quote/cell binding checks, never today's conclusions.
The caller supplies already source-checked, task-canonicalized Documents.
"""
from __future__ import annotations

import json

from .domain import Document, Quote, VerifiedQuote, text_digest, verify_quote
from .financial_dimensions import DimensionValue


def _canonical(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, default=str)


def _projection(assessment):
    reused = assessment.get("fact_reuse") or {}
    component = {"supports": "consistent", "conflicts": "conflict"}.get(assessment.get("status"), "insufficient")
    return {"component_status": component,
            "status": "insufficient" if component == "consistent" and reused.get("unproven_components") else component,
            "citations": assessment.get("citations", []), "fact_ids": reused.get("fact_ids", []),
            "remaining": reused.get("unproven_components", []), "conclusion": assessment.get("explanation", "")}


def validate_operating_period_analysis(snapshot, docs):
    """Verify multi-source quarterly arithmetic independently of single-file cards."""
    from .financial_operating_trends import analyze_operating_trends, rules_digest

    financial = snapshot.get("financial_result") or {}
    period = financial.get("period_analysis")
    if not period:
        return
    spec = snapshot.get("analysis_spec") or {}
    if (period.get("schema_version") != "financial-operating-trends-v1"
            or period.get("policy") != "annual_interim" or period.get("cutoff") != snapshot.get("cutoff")
            or spec.get("financial_comparison_type") != "annual_interim"):
        raise ValueError("年度与季度经营分析的任务范围或规则版本不一致")
    reports = financial.get("reports", []) + financial.get("supporting_reports", [])
    primary_ids = set(spec.get("financial_document_ids", []))
    supporting_ids = set(spec.get("supporting_document_ids", []))
    primary_rows = [row.get("document_id") for row in financial.get("reports", [])]
    auxiliary_rows = [row.get("document_id") for row in financial.get("supporting_reports", [])]
    if (not primary_ids or not set(primary_rows) <= primary_ids or not set(auxiliary_rows) <= supporting_ids
            or len(set(primary_rows + auxiliary_rows)) != len(primary_rows + auxiliary_rows)):
        raise ValueError("经营分析的主财报或辅助原件不属于本次选材角色")
    raw_values = {}
    for report in reports:
        identifier = report.get("document_id")
        source = docs.get(identifier)
        if source is None or source.sha256 != report.get("source_sha256"):
            raise ValueError("经营分析引用的财报不属于本次原件")
        if str(source.meta.published_at) != report.get("published_at"):
            raise ValueError("经营分析引用的财报公开日期与原文记录不一致")
        disclosed = str(source.meta.published_at or "")
        if (not disclosed or source.meta.date_conflict
                or disclosed > min(spec.get("material_end") or snapshot["cutoff"], snapshot["cutoff"])
                or spec.get("material_start") and disclosed < spec["material_start"]):
            raise ValueError("经营分析的财报公开日期超出本次材料范围")
        dimensions = report.get("dimensions") or (report.get("analysis") or {}).get("dimensions") or {}
        for raw in dimensions.get("values", []):
            value = DimensionValue.model_validate(raw)
            if value.pdf_sha256 != source.sha256 or value.filing_id != report.get("filing_id"):
                raise ValueError("经营分析输入原格与所属财报不一致")
            raw_values[identifier, value.observation_id] = _canonical(raw)
    indexed = {row.get("id"): row for row in financial.get("conclusions", [])}
    projected = [row for row in financial.get("conclusions", []) if row.get("fact_type") == "financial_operating_context"]
    cards = period.get("cards", [])
    if (len({row.get("id") for row in cards}) != len(cards)
            or len(projected) != len(cards)
            or sorted(map(_canonical, projected)) != sorted(map(_canonical, cards))):
        raise ValueError("经营分析的分类结论集合与计算原结果不一致")
    for card in cards:
        if indexed.get(card.get("id")) != card:
            raise ValueError("经营分析的分类结论与计算原结果不一致")
        checked = []
        for value in card.get("values", []):
            raw = {k: v for k, v in value.items() if k != "document_id"}
            if raw_values.get((value.get("document_id"), value.get("observation_id"))) != _canonical(raw):
                raise ValueError("经营分析卡片的输入金额不属于本次原格")
            checked.append(raw)
        if card.get("inputs") != checked:
            raise ValueError("经营分析卡片的公式输入与来源金额不一致")
    if period.get("rules_sha256") == rules_digest() and period != analyze_operating_trends(reports, snapshot["cutoff"]):
        raise ValueError("经营分析与同版本原格重算结果不一致")


def _cross_inputs(snapshot, documents):
    """A derived decision cannot substitute a different assessment/claim row."""
    findings = {f.get("id"): f for f in snapshot.get("findings", [])}
    for row in (snapshot.get("cross_validation") or {}).get("rows", []):
        finding = findings.get(row.get("finding_id"), {})
        point = finding.get(row.get("side")) or {}
        quote = point.get("verified_quote") or point.get("quote") or {}
        document = documents.get(quote.get("document_id"))
        if not point or document is None:
            raise ValueError("综合判断引用的交叉核验对象与原观点不一致")
        claim = point.get("claim") or {}
        expected = {"statement": point.get("statement", ""), "report_document_id": document.id,
            "report_quote": quote, "institution": document.meta.institution, "report_title": document.meta.title,
            "claim_kind": claim.get("kind"), "claim_metric": claim.get("metric"), "claim_period": claim.get("period"),
            "claim_measure": claim.get("measure"), "report_cutoff": str(document.meta.published_at)}
        if any(key in row and row[key] != value for key, value in expected.items()):
            raise ValueError("交叉核验中的研报身份、期间或原文与原观点不一致")
        candidates = [_projection(a) for a in finding.get("evidence", []) if a.get("side") == row.get("side")]
        if not any(all(row.get(key, [] if isinstance(value, list) else "") == value
                       for key, value in candidate.items()) for candidate in candidates):
            raise ValueError("综合判断的交叉核验状态与原证据评价不一致")


def validate_analysis_interpretations(snapshot, docs) -> dict:
    """Raise ValueError on altered sources/projections; return a replay receipt.

    Changed rule fingerprints trigger source-only compatibility checks.
    Original source-file hashes remain the archive's responsibility.
    """
    from .comprehensive_interpretation import build_comprehensive_interpretation
    from .comprehensive_interpretation import rules_digest as comprehensive_digest
    from .financial_interpretation import build_financial_interpretation
    from .financial_interpretation import rules_digest as financial_digest
    from .research_synthesis import SYNTHESIS_VERSION, build_research_synthesis
    from .research_synthesis import rules_digest as research_digest

    documents = {key: value if isinstance(value, Document) else Document.model_validate(value)
                 for key, value in docs.items()}
    if any(key != value.id for key, value in documents.items()):
        raise ValueError("资料目录编号与原件身份不一致")
    receipt = {"schema_version": "derived-analysis-replay-v1", "checked_fields": [], "recomputed_fields": [],
               "source_only_fields": [], "quotes_verified": 0, "raw_cells_verified": 0}
    active = [(key, snapshot[key]) for key in ("financial_interpretation", "research_synthesis", "comprehensive_interpretation")
              if isinstance(snapshot.get(key), dict) and snapshot[key]]
    if not active:
        return receipt
    checked_documents, checked_quotes = set(), set()

    def document(identifier):
        if identifier not in documents:
            raise ValueError("派生分析引用了原任务中不存在的资料")
        source = documents[identifier]
        if identifier not in checked_documents:
            if text_digest(source.pages) != source.text_sha256:
                raise ValueError("派生分析的来源冻结文本摘要不一致")
            checked_documents.add(identifier)
        return source

    def check_quote(value):
        identity = _canonical(value)
        if identity in checked_quotes:
            return
        identifier = value.get("document_id")
        source = document(identifier)
        if "location" in value:
            page = next((page for page in source.pages if page.number == value.get("page")), None)
            if page is None or value["location"] != page.location:
                raise ValueError("派生分析的原文展示位置与来源页定位不一致")
        extended = any(key in value for key in ("start", "end", "source_sha256", "text_sha256"))
        model = VerifiedQuote if extended else Quote
        fields = model.model_fields
        try:
            verify_quote(model.model_validate({k: v for k, v in value.items() if k in fields}), documents)
        except (TypeError, ValueError) as error:
            raise ValueError("派生分析中的原文引用与冻结来源不一致") from error
        checked_quotes.add(identity)
        receipt["quotes_verified"] += 1

    def visit(value, inherited=None, path=""):
        if isinstance(value, list):
            for item in value:
                visit(item, inherited, path + "[]")
            return
        if not isinstance(value, dict):
            return
        identifier = value.get("document_id") or inherited
        source = document(identifier) if identifier else None
        if value.get("document_id") and {"page", "text"} <= value.keys():
            check_quote(value)
        if source:
            for key in ("source_sha256", "pdf_sha256"):
                if value.get(key) and value[key] != source.sha256:
                    raise ValueError("派生分析的原件指纹与任务资料不一致")
            if value.get("text_sha256") and value["text_sha256"] != source.text_sha256:
                raise ValueError("派生分析的冻结文本指纹与任务资料不一致")
        # A conclusion title is distinct from the title of its cited report.
        identity_record = bool(value.get("document_id") and (
            ".reports[]" in path or "quote" in value and "institution" in value))
        if source and value.get("document_id"):
            pairs = [("report_title", source.meta.title), ("source_url", source.meta.source_url),
                     ("published_at", str(source.meta.published_at or ""))]
            if identity_record:
                pairs.extend((key, getattr(source.meta, key)) for key in
                             ("title", "institution", "company", "source_url", "date_conflict", "date_note"))
                pairs.append(("published_at", str(source.meta.published_at or "")))
            elif "institution" in value:
                pairs.append(("institution", source.meta.institution or "机构未注明"))
            for key, expected in pairs:
                if key in value and str(value[key] or "") != str(expected or ""):
                    raise ValueError("派生分析的发布机构、日期或来源身份摘要被改变")
        for key, item in value.items():
            visit(item, identifier, path + "." + key)

    raw_by_document = {}
    for report in (snapshot.get("financial_result") or {}).get("reports", []):
        identifier = report.get("document_id")
        dimensions = report.get("dimensions") or (report.get("analysis") or {}).get("dimensions") or {}
        raw_by_document.setdefault(identifier, set()).update(_canonical(v) for v in dimensions.get("values", []))

    def financial_inputs(value, *, exact_schema):
        for row in value.get("conclusions", []):
            identifier = row.get("document_id")
            source = document(identifier)
            inputs = row.get("inputs", [])
            for raw in inputs:
                if _canonical(raw) not in raw_by_document.get(identifier, set()):
                    raise ValueError("财报解释的输入原格不属于本次财报分析原结果")
                if raw.get("pdf_sha256") != source.sha256:
                    raise ValueError("财报解释的输入金额与原件指纹不一致")
                if exact_schema:
                    try:
                        DimensionValue.model_validate(raw)
                    except (TypeError, ValueError) as error:
                        raise ValueError("财报解释的输入原格未通过单位、期间和原文证明校验") from error
                receipt["raw_cells_verified"] += 1
            for evidence in row.get("evidence", []):
                if evidence.get("document_id") != identifier:
                    raise ValueError("财报解释的证据出处与输入原件不一致")
                if {"raw_value", "unit", "physical_page"} <= evidence.keys() and not any(
                    raw.get("raw_value") == evidence["raw_value"] and raw.get("scale") == evidence["unit"]
                    and any(p.get("role") == "value" and p.get("physical_page") == evidence["physical_page"]
                            for p in raw.get("evidence", []))
                    for raw in inputs
                ):
                    raise ValueError("财报解释的证据原格值、单位或物理页与输入证明不一致")

    current = {
        "financial_interpretation": lambda v: v.get("schema_version") == "financial-interpretation-v1" and v.get("rules_sha256") == financial_digest(),
        "research_synthesis": lambda v: v.get("version") == SYNTHESIS_VERSION and v.get("rules_sha256") == research_digest(),
        "comprehensive_interpretation": lambda v: v.get("schema_version") == "comprehensive-interpretation-v1" and v.get("rules_sha256") == comprehensive_digest(),
    }
    for key, value in active:
        visit(value, path=key)
        receipt["checked_fields"].append(key)
        matches = current[key](value)
        if key == "financial_interpretation":
            financial_inputs(value, exact_schema=matches)
        if not matches:
            receipt["source_only_fields"].append(key)
            continue
        if key == "financial_interpretation":
            expected = build_financial_interpretation(snapshot.get("financial_result") or {})
        elif key == "research_synthesis":
            expected = build_research_synthesis(snapshot, documents)
        else:
            _cross_inputs(snapshot, documents)
            expected = build_comprehensive_interpretation(snapshot, documents)
        if value != expected:
            raise ValueError("派生分析与同版本的原结果确定性重算不一致：" + key)
        receipt["recomputed_fields"].append(key)
    return receipt
