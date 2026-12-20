"""Pure presentation model shared by PDF, Word and printable HTML reports.

This projection never changes a classification, starts research, or mutates a
snapshot. Short evidence IDs remove repeated long citations from the main text.
"""
from __future__ import annotations

import hashlib
import re
from collections import Counter, OrderedDict
from pathlib import Path

from .evidence_display import format_document
from .result_editorial import build_result_editorial, financial_binding_quality, natural_text

_PRESENTATION_FILES = ("report_presentation.py", "report_exports.py", "report_pdf_template.py", "report_document_templates.py",
                       "result_editorial.py", "core_findings.py", "reading_brief.py", "evidence_display.py",
                       "chart_coverage.py", "financial_dimensions.py",
                       "two_year_financial_review.py", "broker_thesis_tracker.py", "valuation_context.py",
                       "industry_ir_insights.py", "financial_skills_engine.py",
                       "buy_side_brief.py", "buy_side_layout.py", "company_claim_scope.py", "buy_side_bridge.py")


def presentation_fingerprint():
    """Loaded once with the service; every rendering dependency invalidates cache."""
    digest = hashlib.sha256()
    for name in _PRESENTATION_FILES:
        digest.update(name.encode("utf-8"))
        digest.update(Path(__file__).with_name(name).read_bytes())
    return digest.hexdigest()[:12]


REPORT_TEMPLATE_VERSION = "20261020.1-" + presentation_fingerprint()
_CATEGORIES = {
    "已确认变化": ("C", "已确认变化"), "可能变化／待核": ("P", "可能变化／待核"),
    "未变化对照": ("U", "未变化对照"), "已核实事实": ("F", "已核实事实"),
    "可能判断／待核": ("J", "可能判断／待核"), "一致": ("X", "一致"),
    "有冲突": ("D", "有冲突"), "证据不足": ("Q", "证据不足"),
}
_CORE_MODULES = {"财报分析", "单篇研报", "研报对比", "综合交叉验证"}
_TYPE_NAMES = {"rating": "投资评级", "risks": "风险清单", "financial": "财务事实",
               "chart": "图表核验", "finding": "观点", "forecast": "盈利预测"}
_INSTITUTION_REFS = {"机构共同认识": "G", "机构分歧": "D", "口径或时点待对齐": "B", "独家关注": "V"}


def report_company(snapshot):
    value = snapshot.get("company") or (snapshot.get("analysis_spec") or {}).get("company")
    if isinstance(value, dict):
        value = value.get("name") or value.get("short_name")
    if value and str(value).strip():
        return str(value).strip()
    sources = snapshot.get("sources") or {}
    spec = snapshot.get("analysis_spec") or {}
    chosen = [snapshot.get("new_document_id"), snapshot.get("old_document_id"),
              *spec.get("report_document_ids", []), *spec.get("financial_document_ids", [])]
    candidates = [sources[key] for key in chosen if key in sources]
    if not candidates:
        candidates = list(sources.values())
    names = {str(row.get("company") or "").strip() for row in candidates} - {""}
    if len(names) == 1:
        return next(iter(names))
    return "多公司资料（主体待确认）" if len(names) > 1 else "未注明公司"


def _tidy(value):
    return re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f]", "", str(value or "")).strip()


def _source_catalog(snapshot):
    sources = snapshot.get("sources") or {}
    first = [snapshot.get("old_document_id"), snapshot.get("new_document_id")]
    order = list(dict.fromkeys([key for key in first if key in sources] + list(sources)))
    unique, aliases, rows = {}, {}, []
    for key in order:
        source = sources[key]
        fingerprint = (str(source.get("sha256") or key), source.get("format", "pdf"))
        if fingerprint not in unique:
            ref = f"S{len(rows)+1:02d}"
            unique[fingerprint] = ref
            gaps = source.get("gaps") or []
            rows.append({"ref": ref, "title": _tidy(source.get("title") or format_document(key, snapshot)), "company": _tidy(source.get("company")),
                "institution": _tidy(source.get("institution")), "published_at": _tidy(source.get("published_at")),
                "source_url": _tidy(source.get("source_url") or "本地原件"), "sha256": _tidy(source.get("sha256")),
                "format": source.get("format", "pdf"), "date_note": _tidy(source.get("date_note")),
                "acquired_at": _tidy(source.get("acquired_at")), "aliases": [],
                "gaps": list(dict.fromkeys(_tidy(gap) for gap in gaps))})
        ref = unique[fingerprint]
        aliases[key] = ref
        destination = next(row for row in rows if row["ref"] == ref)
        destination["aliases"].append(key)
        destination["gaps"] = list(dict.fromkeys(destination["gaps"] + [_tidy(gap) for gap in source.get("gaps") or []]))
    return rows, aliases


def _scope_text(row):
    return _tidy(row.get("适用范围与缺口"))


def _project_two_year_review(snapshot, mode):
    saved = snapshot.get("two_year_financial_review")
    if isinstance(saved, dict) and saved.get("headline") and (
        saved.get("period_metrics") or not (snapshot.get("financial_result") or {}).get("reports")
    ):
        return saved
    if mode not in {"financial", "comprehensive"}:
        return None
    try:
        from .two_year_financial_review import (
            TwoYearFinancialReviewGenerator,
            period_snapshots_from_financial_result,
        )
        periods = period_snapshots_from_financial_result(snapshot)
        if not periods:
            return None
        company_info = (snapshot.get("analysis_spec") or {}).get("company") or snapshot.get("company") or {}
        stock_code = str(company_info.get("code") or "") if isinstance(company_info, dict) else ""
        review = TwoYearFinancialReviewGenerator().generate(
            report_company(snapshot),
            periods,
            stock_code=stock_code,
            use_ai=False,
        )
        return review.model_dump(mode="json")
    except Exception:
        return None


def _project_broker_lookback(snapshot, mode):
    saved = snapshot.get("broker_thesis_lookback")
    if isinstance(saved, dict) and saved:
        from .broker_thesis_tracker import screen_archived_lookback
        return screen_archived_lookback(snapshot)
    if mode not in {"research", "comprehensive"}:
        return None
    try:
        from .broker_thesis_tracker import build_lookback_from_snapshot

        lookback = build_lookback_from_snapshot(snapshot)
        if lookback is None:
            return None
        dumped = lookback.model_dump(mode="json")
        if (
            (dumped.get("scope_audit") or {}).get("input_count")
            or dumped.get("verification_pairs")
            or dumped.get("consensus_estimates")
            or dumped.get("shared_risk_factors")
        ):
            return dumped
    except Exception:
        return None
    return None


def _project_valuation_context(snapshot, mode):
    saved = snapshot.get("valuation_context")
    if not isinstance(saved, dict) or saved.get("calculation_version") != "pit-v2":
        return None
    spec = snapshot.get("analysis_spec") or {}
    company = spec.get("company") or snapshot.get("company") or {}
    code = str(company.get("code") or "") if isinstance(company, dict) else ""
    if code and saved.get("stock_code") and code != saved["stock_code"]:
        return None
    cutoff = str(spec.get("cutoff") or snapshot.get("cutoff") or "")
    latest = saved.get("latest_snapshot") or {}
    if cutoff and any(str(p.get("trade_date") or "") > cutoff
                      for p in [latest, *(saved.get("history_series") or [])]):
        return None
    return saved if latest or saved.get("multiple_stats") or saved.get("peer_comparison") else None


def build_report_model(snapshot):
    # Lazy imports permit the public export functions to call this projection.
    from .exports import STATUS_LABELS
    from .financial_dimensions import LABELS
    from .report_exports import chart_rows, metadata_lines, report_rows
    from .workflow_exports import _result_title

    source_rows, source_alias = _source_catalog(snapshot)
    metric_labels = {}
    for label, metric in LABELS.items():
        metric_labels.setdefault(metric, label)
    materials = []
    spec = snapshot.get("analysis_spec") or {}
    if snapshot.get("old_document_id") and snapshot.get("old_document_id") != snapshot.get("new_document_id"):
        material_ids = [(snapshot.get("old_document_id"), "旧研报"), (snapshot.get("new_document_id"), "新研报")]
    else:
        groups = ((snapshot.get("financial_result") or {}).get("range_analysis") or {}).get("material_groups", [])
        material_ids = [(key, group["label"] + str(index)) for group in groups
                        for index, key in enumerate(group.get("document_ids", []), 1)] if groups else [
                            (key, "财报" + str(index)) for index, key in enumerate(spec.get("financial_document_ids") or [], 1)]
        material_ids += [(key, "研报" + str(index)) for index, key in enumerate(spec.get("report_document_ids") or [], 1)]
    for key, label in material_ids:
        source = (snapshot.get("sources") or {}).get(key)
        if source:
            materials.append({"ref": source_alias[key], "label": label, "title": source.get("title", ""),
                              "published_at": source.get("published_at", ""), "institution": source.get("institution", "")})
    all_rows = report_rows(snapshot, presentation=True)
    chart_table, chart_coverage = chart_rows(snapshot)
    counters = Counter()
    evidence_index, evidence = {}, []
    scopes = OrderedDict()
    sections, topics, notices = OrderedDict(), [], []
    core_rows = []
    editorial_rows = []
    excerpts, excerpt_index = [], {}

    def add_excerpt(text, reference):
        text = _tidy(text)
        if text not in excerpt_index:
            value = {"ref": f"L{len(excerpts)+1:03d}", "refs": [], "text": text}
            excerpt_index[text] = value
            excerpts.append(value)
        value = excerpt_index[text]
        if reference not in value["refs"]:
            value["refs"].append(reference)
        return value["ref"]

    def evidence_ids(value):
        refs = []
        for line in str(value or "").splitlines():
            line = _tidy(line)
            if not line:
                continue
            # report_rows binds the public source number while the original
            # document ID/SHA is still available. A title can belong to two
            # institutions, so rendered prose is never reverse-matched here.
            if line not in evidence_index:
                ref = f"E{len(evidence)+1:03d}"
                evidence_index[line] = ref
                evidence.append({"ref": ref, "text": line})
            refs.append(evidence_index[line])
        return list(dict.fromkeys(refs))

    for original in all_rows:
        module, category = original["模块"], original["结论分类"]
        if module == "范围与未完成事项":
            text = _tidy(original["结论与原文"])
            if text and text not in notices:
                notices.append(text)
            continue
        if original.get("_kind") == "institution_synthesis":
            prefix = _INSTITUTION_REFS.get(category, "I")
        elif module.startswith("重要主题"):
            prefix = "T"
        elif module == "原格复核修订":
            prefix = "R"
        elif module in _CORE_MODULES:
            prefix = _CATEGORIES.get(category, ("A", category))[0]
        else:
            prefix = "M"
        counters[prefix] += 1
        row = {"ref": f"{prefix}{counters[prefix]:02d}", "module": module, "category": category,
               "topic": metric_labels.get(original["主题"], _TYPE_NAMES.get(original["主题"], _tidy(original["主题"]))),
               "period": natural_text(original["期间"]), "conclusion": _tidy(original["结论与原文"]),
               "evidence_refs": evidence_ids(original["证据定位"]), "scope": natural_text(_scope_text(original))}
        editorial_rows.append({**original, "ref": row["ref"]})
        # Generated analytical statements use reader-facing labels and exact
        # decimal amounts.  Source paragraphs remain verbatim in conclusions
        # and appendices, even when they contain an English technical term.
        primary = _tidy(original.get("_primary_text"))
        if primary and row["conclusion"].startswith(primary):
            row["display_conclusion"] = (primary if original.get("_primary_verbatim") else natural_text(primary)) + row["conclusion"][len(primary):]
        elif module not in {"附注分析", "重要主题原文", "重要主题"}:
            literal = re.search(r"(?:旧研报原文|新研报原文|研报原文(?:（非整句认证）)?|完整引文|原文)[：:]", row["conclusion"])
            boundary = literal.start() if literal else len(row["conclusion"])
            row["display_conclusion"] = natural_text(row["conclusion"][:boundary]) + row["conclusion"][boundary:]
        if original.get("_kind") in {"financial_interpretation", "comprehensive_interpretation"}:
            row["display_conclusion"] = natural_text(row["conclusion"])
            row["period"] = natural_text(row["period"])
            row["scope"] = natural_text(row["scope"])
        if module in {"财报分析", "财务维度"}:
            display = row["conclusion"]
            for metric, label in metric_labels.items():
                display = re.sub(r"(?<![A-Za-z0-9_])" + re.escape(metric) + r"(?![A-Za-z0-9_])", label, display)
            if display != row["conclusion"]:
                row["display_conclusion"] = natural_text(display)
        full = row["conclusion"]
        # Wide appendices retain every original character. The main report
        # presents the saved conclusion and its locator rather than repeating
        # entire source pages in a narrow conclusion column.
        move_original = (original.get("_kind") == "institution_synthesis" and primary and full != primary
                         or module == "附注分析" and len(full) > 280 or module.startswith("重要主题") and len(full) > 360
                         or len(full) > 1600)
        if move_original:
            text = full
            if primary and full.startswith(primary) and primary != full:
                text = full[len(primary):].strip()
            if not primary or len(primary) > 800:
                primary = "已保存完整长文；正文按原记录分类，详见附录中的完整节选。"
            excerpt = add_excerpt(text, row["ref"])
            row["display_conclusion"] = (primary if original.get("_primary_verbatim") else natural_text(primary)) + "\n完整原文：" + excerpt + "（附录）"
        if module == "研报对比":
            kind = original.get("_kind") or "finding"
            if kind == "financial":
                section_name, intro = "财务事实与指标 · " + category, "保留原分类；列示金额与计算成立不等于经营归因或投资判断已获证实。"
            elif kind == "chart_conclusion":
                section_name, intro = "累计与单季原格变化 · " + category, "累计、单季、同比与环比按原结果分别列示；局部支撑不等于全图核准。"
            elif kind == "forecast" or "预测" in row["conclusion"].split("\n", 1)[0]:
                section_name, intro = "研报预测与表述对照 · " + category, "比较的是研报列示预测或表述；预测合理性、未来实现和原因验证单独评估。"
            else:
                section_name, intro = "研报观点对照 · " + category, "单侧观点或跨期间事实更新保留原分类，不据此认定新增、撤回或同口径修订。"
        elif original.get("_kind") == "institution_synthesis":
            section_name, intro = module + " · " + category, "按相同主体、期间和量度区分共识、分歧、未对齐口径和独家观点；机构数量不作为观点正确性的依据。"
        elif module in {"财报分析", "单篇研报", "综合交叉验证", "财务关系研判", "综合证据研判"}:
            section_name, intro = module + " · " + category, "每条结论保留原分类、期间与证据范围。"
        else:
            section_name, intro = module, "已保存的分析维度、缺口和历史复核记录。"
        if module.startswith("重要主题"):
            topics.append(row)
        else:
            if section_name not in sections:
                sections[section_name] = {"key": f"section-{len(sections)+1:02d}", "title": section_name, "intro": intro, "rows": []}
            sections[section_name]["rows"].append(row)
        if module in _CORE_MODULES:
            core_rows.append(row)
        if row["scope"]:
            scopes.setdefault(row["scope"], []).append(row["ref"])

    core_counts = Counter(row["category"] for row in core_rows)
    counts = [{"label": label, "count": core_counts.get(label, 0)} for label in _CATEGORIES if core_counts.get(label)]
    has_comparison = any(row["category"] in {"已确认变化", "可能变化／待核", "未变化对照"} for row in core_rows)
    if has_comparison:
        for label in ("已确认变化", "可能变化／待核", "未变化对照"):
            if not any(item["label"] == label for item in counts):
                counts.append({"label": label, "count": 0})
    if snapshot.get("single_report_result"):
        for label in ("已核实事实", "可能判断／待核"):
            if not any(item["label"] == label for item in counts):
                counts.append({"label": label, "count": 0})
    legacy_overview = bool(snapshot.get("legacy") and not core_rows)
    if legacy_overview:
        old_rows = [row for section in sections.values() for row in section["rows"]]
        observed = sum(row["category"] == "原记录列示观察" for row in old_rows)
        calculated = sum(row["module"] == "财务维度" and row["category"] in {"已计算核验", "已计算"} for row in old_rows)
        pending = sum(row["module"] in {"历史财务分析", "财务维度"}
                      and row["category"] not in {"原记录列示观察", "已计算核验", "已计算"} for row in old_rows)
        counts = [{"label": label, "count": count} for label, count in (
            ("原记录列示观察", observed), ("原记录已计算维度", calculated), ("原记录待补条目", pending))]
    # A complete, saved statement must say something substantive before it
    # occupies the opening brief. Pure working notes are grouped separately;
    # every original row/classification remains in the detailed sections.
    editorial = build_result_editorial(snapshot, editorial_rows)
    if editorial.get("research_overview"):
        counts = editorial["research_overview"]
    summary = [{key: item.get(key, "") for key in ("ref", "title", "text", "category")}
               for item in editorial["highlights"][:4]]

    from .research_source_identity import identity_notices
    notices.extend(value for value in identity_notices(snapshot) if value not in notices)
    for source in source_rows:
        for gap in source["gaps"]:
            text = source["ref"] + " 原件解析缺口：" + gap
            if text not in notices:
                notices.append(text)
    if legacy_overview:
        notices.insert(0, "历史记录按原状态只读展示；列示观察、已计算维度与待补条目分别统计，可能相互引用，不相加为独立发现。未补造新版已确认变化。")
    elif not core_rows and not any(row.get("_kind") == "institution_synthesis" for row in editorial_rows):
        notices.insert(0, "本记录尚无可导出的分类结论；只展示已经保存的分析、来源与缺口。")
    partial = snapshot.get("status") not in {"complete", "completed"}
    binding = financial_binding_quality(snapshot)
    if binding["notice"]:
        partial = True
        notices.insert(0, binding["notice"])
    if partial:
        notices.insert(0, "本次分析尚未完整完成，当前为已保存的阶段结果；未完成范围须与结论一并阅读。")
    subtitle = "来源可查 · 分类结论 · 证据附录"
    if snapshot.get("single_report_result"):
        subtitle = "单篇解读 · 原文观点 · 事实核验"
    metadata = metadata_lines(snapshot)
    quality_label = binding["label"]
    if quality_label:
        metadata = [("状态：" + quality_label + "（原任务状态保留） · 结果版本：" + str(snapshot.get("result_version", 1)))
                    if line.startswith("状态：") else line for line in metadata]
    mode_value = spec.get("mode") or snapshot.get("mode")
    two_year_review = _project_two_year_review(snapshot, mode_value)
    broker_lookback = _project_broker_lookback(snapshot, mode_value)
    valuation_context = _project_valuation_context(snapshot, mode_value)
    industry_ir_insights = snapshot.get("industry_ir_insights") if isinstance(snapshot.get("industry_ir_insights"), dict) else None
    from .financial_skills_engine import build_financial_skills_execution_report

    skills_exec = build_financial_skills_execution_report({
        **snapshot,
        "two_year_financial_review": two_year_review,
        "broker_thesis_lookback": broker_lookback,
        "valuation_context": valuation_context,
        "industry_ir_insights": industry_ir_insights,
    }).model_dump(mode="json")
    return {"template_version": REPORT_TEMPLATE_VERSION, "title": _result_title(snapshot),
            "mode": mode_value,
            "company": report_company(snapshot), "subtitle": subtitle,
            "status_label": quality_label or STATUS_LABELS.get(snapshot.get("status"), snapshot.get("status") or "未知"),
            "partial": partial, "run_id": str(snapshot.get("id") or ""), "version": snapshot.get("result_version") or 1,
            "metadata": metadata, "materials": materials, "counts": counts, "summary": summary,
            "editorial": editorial,
            "two_year_financial_review": two_year_review,
            "broker_thesis_lookback": broker_lookback,
            "valuation_context": valuation_context,
            "industry_ir_insights": industry_ir_insights,
            "financial_skills_execution": skills_exec,
            "sections": list(sections.values()), "topics": topics,
            "topics_title": "重要主题与限定词" if snapshot.get("single_report_result") else "重要主题必检",
            "charts": {"rows": chart_table, "summary": (chart_coverage or {}).get("summary", {}),
                       "scope_note": (chart_coverage or {}).get("scope_note", "")},
            "sources": source_rows, "evidence": evidence,
            "scopes": [{"refs": refs, "text": text} for text, refs in scopes.items()], "excerpts": excerpts, "notices": notices,
            "count_scope": ("历史记录状态概览；列示观察与计算维度可能重叠，不表示已确认经营变化，也不代表重新核验已完成。"
                            if legacy_overview else "条目可能描述同一变化；不同模块及重要主题存在重叠，数量不代表独立投资机会或结论正确率。")}
