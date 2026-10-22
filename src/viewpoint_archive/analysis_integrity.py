"""Replay verification for derived analysis without rewriting historical records.

Exact recomputation is conditional on schema and analysis-rule fingerprints.
Older rules retain source/quote/cell binding checks, never today's conclusions.
The caller supplies already source-checked, task-canonicalized Documents.
"""
from __future__ import annotations

import hashlib
import json
import re
from decimal import Decimal, localcontext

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


def _validate_range_groups(financial, spec, raw_values):
    from .financial_dimensions import _filing
    from .financial_range_analysis import build_comparison_card, build_range_plan

    saved = financial.get("range_analysis")
    if spec.get("financial_comparison_type") != "range_analysis":
        if saved:
            raise ValueError("范围对照结果不属于本次分析方式")
        return
    if not isinstance(saved, dict):
        raise ValueError("范围分析缺少已归档的选材与对照计划")
    reports = financial.get("reports", []) + financial.get("supporting_reports", [])
    from .workflow_compatibility import financial_limit

    expected = build_range_plan(reports, max_reports=financial_limit(spec))
    if saved.get("rules_sha256") == expected.get("rules_sha256"):
        if any(saved.get(key) != value for key, value in expected.items() if key != "gaps"):
            raise ValueError("范围对照计划与本次原件期间不一致")
        if not set(expected.get("gaps", [])) <= set(saved.get("gaps", [])):
            raise ValueError("范围对照缺少原计划中的版本或期间警示")
    pairs, groups = saved.get("pairs", []), saved.get("comparison_groups", [])
    if len(pairs) != len(groups) or any(any(group.get(key) != value for key, value in pair.items())
                                      for pair, group in zip(pairs, groups)):
        raise ValueError("范围对照组与已归档计划不一致")
    by_id = {row["document_id"]: row for row in reports}
    cards = [card for card in financial.get("conclusions", []) if card.get("fact_type") == "selected_financial_comparison"]
    expected_cards = []
    for group_index, group in enumerate(groups):
        if group.get("status") != "completed":
            if not group.get("error"):
                raise ValueError("未完成的范围对照缺少原因")
            continue
        old_id, new_id = group["old_document_id"], group["new_document_id"]
        if old_id not in by_id or new_id not in by_id:
            raise ValueError("范围对照引用了未选原件")
        old_filing, new_filing = by_id[old_id]["filing_id"], by_id[new_id]["filing_id"]
        if (group.get("old_filing_id") != old_filing or group.get("new_filing_id") != new_filing
                or old_filing[:6] != new_filing[:6] or old_filing[11:] != new_filing[11:]
                or old_filing[7:11] >= new_filing[7:11]):
            raise ValueError("范围对照期间或证券主体不匹配")
        comparison = group.get("comparison", {})
        if (comparison.get("old_intake_id") != by_id[old_id].get("intake_id")
                or comparison.get("new_intake_id") != by_id[new_id].get("intake_id")
                or comparison.get("cutoff") != spec.get("cutoff")):
            raise ValueError("范围对照的准备记录或截止日不一致")
        for index, row in enumerate(comparison.get("comparisons", [])):
            for side, identifier in (("old", old_id), ("new", new_id)):
                value = row.get(side)
                if value and raw_values.get((identifier, value.get("observation_id"))) != _canonical(value):
                    raise ValueError("范围对照金额不属于对应原件")
                if value:
                    start, end = _filing(by_id[identifier]["filing_id"])
                    if (value.get("metric") != row.get("metric") or value.get("scope") != "consolidated"
                            or value.get("end") != str(end)
                            or value.get("temporal") == "duration" and value.get("start") != str(start)):
                        raise ValueError("范围对照没有使用该指标对应的本期原格")
            category = "possible_change"
            if row.get("status") == "calculated":
                if not row.get("old") or not row.get("new") or row.get("gaps"):
                    raise ValueError("已计算的范围对照仍存在来源缺口")
                old_value, new_value = row["old"], row["new"]
                if any(old_value.get(key) != new_value.get(key) for key in ("scope", "currency", "adjustment", "temporal")):
                    raise ValueError("范围对照的主体、币种或重述口径不一致")
                comparative_values = by_id[new_id].get("dimensions", {}).get("values", [])
                if any(all(value.get(key) == old_value.get(key) for key in
                           ("metric", "scope", "currency", "temporal", "start", "end"))
                       and Decimal(value["amount_cny"]) != Decimal(old_value["amount_cny"])
                       for value in comparative_values):
                    raise ValueError("范围对照跳过了新报告的同期间版本冲突")
                with localcontext() as context:
                    context.prec = 34
                    old, new = Decimal(row["old"]["amount_cny"]), Decimal(row["new"]["amount_cny"])
                    difference = new - old
                    change = str((new / old - 1) * 100) if old > 0 else None
                    if row.get("difference_cny") != str(difference) or row.get("change_pct") != change:
                        raise ValueError("范围对照差额或增幅与原格重算不一致")
                category = "confirmed_change" if difference != 0 else "unchanged"
            rebuilt = build_comparison_card(group, comparison, row, group_index, index,
                source_sha256=by_id[new_id]["source_sha256"], cutoff=spec["cutoff"])
            expected_cards.append((f"range-comparison-{group_index}-{index}", row, [old_id, new_id], category, rebuilt))
    if len(cards) != len(expected_cards) or len({card.get("id") for card in cards}) != len(cards):
        raise ValueError("范围对照分类结论数量与原计算不一致")
    indexed = {card["id"]: card for card in cards}
    for identity, row, identifiers, category, rebuilt in expected_cards:
        card = indexed.get(identity, {})
        if (card.get("comparison") != row or card.get("comparison_document_ids") != identifiers
                or card.get("category") != category):
            raise ValueError("范围对照分类结论与对应原件不一致")
        if saved.get("rules_sha256") == expected.get("rules_sha256") and card != rebuilt:
            raise ValueError("范围对照分类结论的展示文字、公式或来源与原计算不一致")


def validate_operating_period_analysis(snapshot, docs):
    """Verify multi-source quarterly arithmetic independently of single-file cards."""
    from .financial_operating_trends import analyze_operating_trends, rules_digest

    financial = snapshot.get("financial_result") or {}
    period = financial.get("period_analysis")
    if not period:
        if ((snapshot.get("analysis_spec") or {}).get("financial_comparison_type") == "range_analysis"
                and snapshot.get("status") == "completed" and financial.get("reports")):
            raise ValueError("已完成的范围分析缺少经营计算与复核记录")
        return
    spec = snapshot.get("analysis_spec") or {}
    if (period.get("schema_version") != "financial-operating-trends-v1"
            or period.get("policy") not in {"annual_interim", "range_analysis"}
            or period.get("cutoff") != snapshot.get("cutoff")
            or spec.get("financial_comparison_type") != period.get("policy")):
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
    _validate_range_groups(financial, spec, raw_values)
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
    if period.get("rules_sha256") == rules_digest() and period != analyze_operating_trends(
            reports, snapshot["cutoff"], policy=period["policy"]):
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
    from .research_identity_view import validate_task_source_identity_review
    validate_task_source_identity_review(snapshot, documents)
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

    bank_preparations = {}

    def internal_bank_reading_profile(value, source, identifier, path):
        """Bind an intake reading ID inside a complete typed bank proof only.

        The archive ID remains the owner of the financial input. A reading ID
        is derived from the same PDF, and its original profile quotes are
        checked against that owner's frozen pages without rewriting either.
        """
        proof = value.get("word_proof")
        if not (path == "financial_interpretation.conclusions[].inputs[]" and isinstance(proof, dict)
                and str(proof.get("schema_version", "")).startswith("bank-primary-word-dimensions-")):
            return False
        from .filing_intake import _encode
        from .financial_applicability import resolve_financial_profile
        from .financial_bank_statements import VERSION

        if proof.get("schema_version") != VERSION:
            raise ValueError("银行原格内部阅读编号的证明版本不受支持")
        try:
            checked = DimensionValue.model_validate(value)
        except (ValueError, TypeError, KeyError, IndexError) as error:
            raise ValueError("银行内部阅读编号缺少完整原格重验") from error
        if source is None or checked.pdf_sha256 != source.sha256 or _canonical(value) not in raw_by_document.get(identifier, set()):
            raise ValueError("银行内部阅读原格不属于本次原件及固定输入")
        if identifier not in bank_preparations:
            owners = [r for r in (snapshot.get("financial_result") or {}).get("reports", [])
                      if r.get("document_id") == identifier]
            if len(owners) != 1:
                raise ValueError("银行内部阅读编号缺少唯一原件准备记录")
            owner = owners[0]
            pin, preparation = owner.get("preparation_proof"), owner.get("preparation")
            if not isinstance(pin, dict) or not isinstance(preparation, dict):
                raise ValueError("银行内部阅读编号缺少固定准备证明")
            digest = hashlib.sha256(_encode(preparation)).hexdigest()
            expected = f"outputs/filing-intake-v1/preparations/{owner.get('intake_id')}-{digest}.json"
            dimensions = owner.get("dimensions") or {}
            if (owner.get("source_sha256") != source.sha256 or preparation.get("source_sha256") != source.sha256
                    or preparation.get("intake_id") != owner.get("intake_id")
                    or preparation.get("dimension_report") != dimensions
                    or pin.get("sha256") != digest or pin.get("path") != expected
                    or pin.get("reading_packet_sha256") != preparation.get("reading_packet_sha256")
                    or pin.get("rules_sha256") != dimensions.get("rules_sha256")):
                raise ValueError("银行内部阅读编号与固定准备路径、原件或内容不一致")
            bank_preparations[identifier] = source.sha256[:24]
        reading_id = bank_preparations[identifier]
        profile = proof.get("analysis_profile") or {}
        if (profile.get("document_id") != reading_id or profile.get("scanned_pages") != len(source.pages)
                or resolve_financial_profile({"document_id": reading_id, "source_sha256": source.sha256,
                    "analysis_profile": profile}).get("kind") != "bank"):
            raise ValueError("银行内部阅读编号或适用性原件对照不一致")
        aliases = {re.sub(r"\s+", "", source.meta.company)}
        pages = {page.number: page for page in source.pages}
        for item in profile["evidence"]:
            page = pages.get(item.get("physical_page"))
            start, end = item.get("start_offset"), item.get("end_offset")
            if (item.get("document_id") != reading_id or item.get("source_sha256") != source.sha256 or page is None
                    or item.get("page_text_sha256") != hashlib.sha256(page.text.encode()).hexdigest()
                    or type(start) is not int or type(end) is not int or not 0 <= start < end <= len(page.text)
                    or page.text[start:end] != item.get("exact_text")):
                raise ValueError("银行内部阅读适用性原文、原ID或原件出处被改变")
            if item.get("role") == "bank_issuer":
                issuer = re.sub(r"\s+", "", item["exact_text"])
                if issuer not in aliases:
                    # Match the same explicit legal-name/short-name original
                    # definition used by intake component identity rebinding.
                    from .financial_income_components import _bound_quote
                    legal = (r"(?:法定中文名称|公司中文名称|中文全称)[：:]?([^（(]{2,60})"
                             r"[（(](?:简称|中文简称)[：:]?([^）)]{2,30})[）)]")
                    # Annual reports can put company information after a long
                    # introductory section (the actual FY original uses p11).
                    witnesses = [(page, match[0]) for page in source.pages if page.number <= 20
                        for match in re.finditer(legal, re.sub(r"\s+", "", page.text))
                        if {match[1], match[2]} == {issuer, re.sub(r"\s+", "", source.meta.company)}]
                    if not witnesses:
                        raise ValueError("银行内部阅读简称没有原件法定名称及简称定义")
                    for page, literal in witnesses:
                        check_quote(_bound_quote(source, page.number, literal))
        return True

    def visit(value, inherited=None, path=""):
        if isinstance(value, list):
            for item in value:
                visit(item, inherited, path + "[]")
            return
        if not isinstance(value, dict):
            return
        identifier = value.get("document_id") or inherited
        source = document(identifier) if identifier else None
        internal_profile = internal_bank_reading_profile(value, source, identifier, path)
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
            if key == "word_proof" and internal_profile:
                for proof_key, proof_value in item.items():
                    if proof_key != "analysis_profile":
                        visit(proof_value, identifier, path + ".word_proof." + proof_key)
                continue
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
