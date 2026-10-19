"""Frozen company cases built from bounded analyses and independently located originals."""
from __future__ import annotations

import hashlib
import html
import json
import os
import re
from collections import Counter, defaultdict
from datetime import date
from decimal import Decimal
from pathlib import Path

from .archive import ArchiveReader
from .company_sources import Candidate, verify_local_material
from .domain import Document, DocumentMeta, VerifiedQuote, text_digest, verify_quote

VERSION = "company-tracking-v1"
CASES = (
    {"id": "haier-overseas", "company": "海尔智家", "code": "600690", "exchange": "上交所",
     "topic_id": "overseas", "topic": "海外经营与盈利兑现",
     "keywords": ["海外", "欧洲", "美洲", "新兴市场", "南亚", "境外"],
     "fallback_reports": ["AP202411041640708820", "AP202509031738372559", "AP202511041774868809", "AP202509021738088832"],
     "reports": ["AP202411041640708820", "AP202509031738372559", "AP202609101829204189", "AP202608301828744645"]},
    {"id": "midea-overseas", "company": "美的集团", "code": "000333", "exchange": "深交所",
     "topic_id": "overseas-obm", "topic": "海外自主品牌与增长质量",
     "keywords": ["海外", "OBM", "自主品牌", "境外", "欧洲"],
     "fallback_reports": ["AP202411041640708828", "AP202509021738050890", "AP202511041774868842", "AP202509031738338909"],
     "reports": ["AP202411041640708828", "AP202509021738050890", "AP202609101829204192", "AP202608301828744650"]},
)


def encoded(value):
    return (json.dumps(value, ensure_ascii=False, sort_keys=True, indent=2) + "\n").encode("utf-8")


def digest(value):
    return hashlib.sha256(encoded(value)).hexdigest()


def engine_signature():
    return digest({p.name: hashlib.sha256(p.read_bytes()).hexdigest()
                   for p in sorted(Path(__file__).parent.glob("*.py"))})


def _path(root, relative):
    root = Path(root).resolve()
    target = (root / relative).resolve()
    if not target.is_relative_to(root):
        raise ValueError("原件路径超出冻结资料目录")
    return target


def _pinned_json(path, expected):
    raw = Path(path).read_bytes()
    if hashlib.sha256(raw).hexdigest() != expected:
        raise ValueError("资料清单或冻结文本指纹不一致")
    return json.loads(raw)


def save_version(root, value, prefix):
    """A repeated write converges; a later result never overwrites an older one."""
    root = Path(root)
    root.mkdir(parents=True, exist_ok=True)
    raw = encoded(value)
    path = root / f"{prefix}-{hashlib.sha256(raw).hexdigest()}.json"
    try:
        with path.open("xb") as stream:
            stream.write(raw)
    except FileExistsError:
        if path.read_bytes() != raw:
            raise ValueError("不可变案例版本内容冲突") from None
    return path


def _document(project, row):
    pdf = _path(project, row["path"])
    if hashlib.sha256(pdf.read_bytes()).hexdigest() != row["sha256"]:
        raise ValueError("原件指纹已变化")
    doc = Document.model_validate(_pinned_json(_path(project, row["text_path"]), row["text_object_sha256"]))
    if doc.sha256 != row["sha256"] or text_digest(doc.pages) != doc.text_sha256:
        raise ValueError("原件与冻结解析文本不一致")
    return doc


def _execution_document(project, row):
    original = _document(project, row)
    pin = row.get("execution")
    if not pin:
        return original
    doc = Document.model_validate(_pinned_json(_path(project, pin["path"]), pin["sha256"]))
    if (doc.sha256 != row["sha256"] or doc.text_sha256 != pin["text_sha256"] or
            doc.parser != pin["parser"] or text_digest(doc.pages) != doc.text_sha256):
        raise ValueError("执行文本版本与冻结原件不一致")
    return doc


def freeze_execution_materials(project, materials, draft, *, reader=None):
    """Freeze the current parser's actual input before assigning a model task key."""
    from .corpus import parse_pdf
    from .pdf_reading import recipe_identity

    project = Path(project).resolve()
    wanted = {pin["id"] for case in draft["cases"] for pin in case["task"]["pins"]}
    cached = reader.documents() if reader is not None else []
    marker = f"recipe/{recipe_identity()};"
    for row in materials:
        if row["id"] not in wanted:
            continue
        original = _document(project, row)
        doc = next((d for d in cached if d.sha256 == row["sha256"] and marker in d.parser
                    and text_digest(d.pages) == d.text_sha256), None)
        if doc is None:
            doc = parse_pdf(_path(project, row["path"]), DocumentMeta.model_validate(row["metadata"]))
        doc = doc.model_copy(update={"id": row["sha256"][:24], "acquired_at": original.acquired_at,
                                    "meta": DocumentMeta.model_validate(row["metadata"])})
        path = save_version(project / "data/tracking-texts", doc.model_dump(mode="json"), "document")
        row["execution"] = {"path": path.relative_to(project).as_posix(),
                            "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
                            "text_sha256": doc.text_sha256, "parser": doc.parser}


def _excerpts(document, keywords, limit=4):
    """Literal hits are review candidates, never inferred topic assignments."""
    result, seen = [], set()
    for page in document.pages:
        # Keep the entire containing sentence, including conditions and negatives.
        for match in re.finditer(r"[^。！？!?]+[。！？!?]?", page.text):
            text = match.group().strip()
            if not any(word.casefold() in text.casefold() for word in keywords) or len(text) > 1200:
                continue
            if text in seen:
                continue
            seen.add(text)
            start = page.text.find(text, match.start())
            result.append({"document_id": document.id, "page": page.number, "text": text,
                           "start": start, "end": start + len(text), "text_sha256": document.text_sha256})
            if len(result) >= limit:
                return result
    return result


def audit_reports(project, material_root, *, progress=lambda value: None):
    project, material_root = Path(project).resolve(), Path(material_root).resolve()
    pointer = json.loads((material_root / "catalog-latest.json").read_bytes())
    catalog = _pinned_json(_path(material_root, pointer["snapshot"]), pointer["sha256"])
    rows = []
    for number, item in enumerate(catalog["materials"], 1):
        code = item["code"]
        pdf, text = (_path(material_root, item[key]) for key in ("pdf_object", "text_object"))
        row = {"id": item["id"], "company": item["company"], "code": code, "title": item["title"],
               "kind": "report", "institution": item["institution"], "listed_at": item["listed_at"],
               "path": pdf.relative_to(project).as_posix(), "text_path": text.relative_to(project).as_posix(),
               "sha256": item["inspection"]["pdf_sha256"], "text_object_sha256": text.stem,
               "human_review": "pending", "content_quality": "not_assessed"}
        candidate = Candidate(item["id"], code, item["company"], code,
            "上交所" if code == "600690" else "深交所", "report", item["title"], "", item["listed_at"],
            item["institution"], "东方财富转载目录", item["pdf_url"], short_name=item["company"],
            date_basis="平台目录日与原文标示日期分别保存；首次公开时刻未独立核实")
        try:
            _document(project, row)
            material = verify_local_material(candidate, pdf, expected_sha256=row["sha256"])
            row.update(metadata=material.metadata.model_dump(mode="json"), verification=material.provenance["verification"],
                       state="date_conflict" if material.metadata.date_conflict else "source_bound")
        except (OSError, ValueError) as error:
            row.update(state="blocked", error=str(error))
        rows.append(row)
        progress(f"研报核验 {number}/{len(catalog['materials'])}: {row['state']}")
    return {"catalog_sha256": pointer["sha256"], "query_scope": catalog["scope"],
            "source_queries": [{key: q.get(key) for key in ("code", "candidate_count", "query_closed", "issues")}
                               for q in catalog["queries"]], "materials": rows}


def audit_filings(project, config, cutoff):
    from .financial_workspace import FinancialWorkspace

    project = Path(project).resolve()
    workspace = FinancialWorkspace.open(Path(config))
    rows = []
    for case in CASES:
        qualified = workspace.catalog(company=case["company"], cutoff=date.fromisoformat(cutoff))
        decisions = {d.filing_id: d for d in qualified.decisions}
        for material in qualified.materials:
            if material.company != case["company"]:
                continue
            source, decision = material.source, decisions[material.source.filing_id]
            pdf = workspace.financial_root / source.pdf_object
            text = workspace.financial_root / source.text_object
            # Official byte linkage and amendment coverage are separate from date existence.
            meta = DocumentMeta(company=case["company"], institution=case["company"], kind="disclosure",
                title=f"{case['company']}{material.period}定期报告", published_at=decision.day,
                source_url=material.original_url, date_note=f"官方披露台账 {qualified.ledger_sha256}；{decision.detail}")
            row = {"id": source.filing_id, "code": case["code"], "company": case["company"], "kind": "disclosure",
                   "institution": case["company"], "period": material.period, "title": meta.title,
                   "path": pdf.relative_to(project).as_posix(), "text_path": text.relative_to(project).as_posix(),
                   "sha256": source.pdf_sha256, "text_object_sha256": material.document_object_sha256,
                   "state": "source_bound" if decision.code == "selected" else "blocked",
                   "metadata": meta.model_dump(mode="json"), "ledger_decision": decision.model_dump(mode="json"),
                   "human_review": "pending", "content_quality": "not_assessed"}
            _document(project, row)
            rows.append(row)
    return rows


def make_plan(audit, filings, *, start="2024-10-15", end="2026-10-15", cutoff="2026-10-19"):
    if not date.fromisoformat(start) <= date.fromisoformat(end) <= date.fromisoformat(cutoff):
        raise ValueError("案例时间窗口无效")
    engine = engine_signature()
    model_identity = {"model": os.environ.get("VIEWPOINT_MODEL", "gpt-6-astra"),
                      "reasoning_effort": os.environ.get("VIEWPOINT_REASONING_EFFORT", "low")}
    cases = []
    for definition in CASES:
        materials = [r for r in audit["materials"] + filings if r["code"] == definition["code"]]
        eligible = {r["id"]: r for r in materials if r["state"] == "source_bound" and
                    r["metadata"]["published_at"] and start <= r["metadata"]["published_at"] <= end}
        preferred_missing = [identifier for identifier in definition["reports"] if identifier not in eligible]
        pilot = definition["fallback_reports"] if preferred_missing else definition["reports"]
        selected = [identifier for identifier in pilot if identifier in eligible]
        financial = [f"{definition['code']}-{period}" for period in ("2025H1", "2026H1")
                     if f"{definition['code']}-{period}" in eligible]
        # Earlier, officially qualified filings provide text evidence at each report's own date.
        supporting = []
        for identifier in selected:
            candidates = [r for r in eligible.values() if r["kind"] == "disclosure" and
                          r["metadata"]["published_at"] < eligible[identifier]["metadata"]["published_at"]]
            if candidates:
                latest = max(candidates, key=lambda r: r["metadata"]["published_at"])["id"]
                if latest not in financial and latest not in supporting:
                    supporting.append(latest)
        missing = [r for r in pilot if r not in selected]
        input_ids = selected + financial + supporting
        task = {"mode": "comprehensive" if financial else "research", "engine_sha256": engine,
            "model_identity": model_identity, "company": {
            "name": definition["company"], "short_name": definition["company"],
            "code": definition["code"], "exchange": definition["exchange"]}, "cutoff": cutoff,
            "report_material_ids": selected, "financial_material_ids": financial,
            "supporting_material_ids": supporting,
            "pins": [{"id": identifier, "sha256": eligible[identifier]["sha256"],
                      "text_object_sha256": eligible[identifier]["text_object_sha256"],
                      "execution": eligible[identifier].get("execution"),
                      "metadata": eligible[identifier]["metadata"]} for identifier in input_ids]}
        # No parent/plan-wide digest in this key: another company's update does not rerun this task.
        batch_key = digest({"version": VERSION, "task": task})
        cases.append({**definition, "materials": materials, "task": task, "batch_key": batch_key,
                      "request_id": "tracking:" + batch_key, "missing_pilot_materials": missing,
                      "preferred_material_gaps": preferred_missing,
                      "selection_reason": "首选2026原件来源或日期未通过；明确改用已核日期三期样例，未覆盖全程" if preferred_missing else "首选样例元数据通过",
                      "max_model_attempts": max(8, len(selected) * 4) if len(selected) > 1 else 8,
                      "ready": len(selected) == 4 and len(financial) == 2,
                      "human_review": "pending"})
    return {"version": VERSION, "start": start, "end": end, "cutoff": cutoff,
            "catalog_sha256": audit["catalog_sha256"], "query_scope": audit["query_scope"],
            "source_queries": audit["source_queries"], "cases": cases,
            "limitations": ["目录闭合仅限该来源和冻结窗口，全网完整性未知。",
                "2026-10-16至分析截止日的新增目录尚未补查。", "原文标示日不是独立核准的首次公开时刻。",
                "来源元数据核验不证明全文质量、主题归属、观点准确或人工审核通过。",
                "辅助财报仅供历史文本检索；主表计算证明仅覆盖明确选定的两份财报。"]}


def source_view(project, plan, *, case_ids=None):
    result = {"version": VERSION, "plan_sha256": digest(plan), "cases": [], "limitations": plan["limitations"]}
    for case in plan["cases"]:
        if case_ids is not None and case["id"] not in case_ids:
            continue
        rows = []
        for material in case["materials"]:
            doc = _execution_document(project, material)
            rows.append({**material, "excerpts": _excerpts(doc, case["keywords"]),
                         "selected_for_pilot": material["id"] in case["task"]["report_material_ids"],
                         "topic_assignment": "literal_candidate", "human_review": "pending"})
        result["cases"].append({"id": case["id"], "company": case["company"], "topic": case["topic"],
                                "ready": case["ready"], "materials": rows,
                                "counts": dict(Counter(r["state"] for r in rows)), "model_calls": 0})
    return result


def select_case_plans(reader, plans, *, case_id=None):
    """Choose each case's actual run without guessing between frozen versions.

    Identical case contexts may appear in plans changed only for another case.
    Their representative is stable regardless of command-line order. Different
    contexts sharing a request still require an explicit plan selection because
    their follow-up sources or review limitations may differ.
    """
    candidates = defaultdict(dict)
    for plan in plans:
        seen = set()
        for case in plan["cases"]:
            identifier = case["id"]
            if identifier in seen:
                raise ValueError(f"冻结计划重复包含案例 {identifier}")
            seen.add(identifier)
            if case_id is not None and identifier != case_id:
                continue
            context = digest({"case": case, "limitations": plan["limitations"], "version": plan["version"]})
            previous = candidates[identifier].get(context)
            if previous is None or digest(plan) < digest(previous):
                candidates[identifier][context] = plan
    if case_id is not None and case_id not in candidates:
        raise ValueError(f"所选计划未包含案例 {case_id}")
    selected = []
    for identifier, contexts in sorted(candidates.items()):
        choices = list(contexts.values())
        actual = [plan for plan in choices if reader.run_for_request(
            next(case["request_id"] for case in plan["cases"] if case["id"] == identifier))]
        choices = actual or choices
        if len(choices) != 1:
            versions = "、".join(sorted(digest(plan) for plan in choices))
            state = "已有运行对应多个来源版本" if actual else "尚无运行且来源版本不唯一"
            raise ValueError(f"案例 {identifier} {state}；请仅传入明确选定的计划，必要时用 --case 单独汇编。计划：{versions}")
        selected.append((choices[0], identifier))
    if not selected:
        raise ValueError("没有可汇编的案例计划")
    return selected


def compile_cases(project, reader, plans, *, case_id=None):
    """Bind each result and its source view to the same selected case plan."""
    selections = select_case_plans(reader, plans, case_id=case_id)
    case_plans = {identifier: digest(plan) for plan, identifier in selections}
    plan_versions = set(case_plans.values())
    view = {"version": VERSION, "plan_sha256": next(iter(plan_versions)) if len(plan_versions) == 1 else "",
            "selection_sha256": digest(case_plans), "case_plans": case_plans, "cases": [], "limitations": []}
    analyses = []
    for plan, identifier in selections:
        scoped = source_view(project, plan, case_ids={identifier})
        for case in scoped["cases"]:
            view["cases"].append({**case, "plan_sha256": digest(plan)})
        view["limitations"].extend(item for item in scoped["limitations"] if item not in view["limitations"])
        analyses.append(compile_case(project, reader, plan, identifier))
    return view, analyses


def execute_case(project, archive, plan, case_id, *, max_attempts):
    """Submit one bounded pilot; use the archive's request identity after a crash."""
    case = next(c for c in plan["cases"] if c["id"] == case_id)
    expected_key = digest({"version": plan["version"], "task": case["task"]})
    if case["batch_key"] != expected_key or case["request_id"] != "tracking:" + expected_key:
        raise ValueError("批次身份与冻结任务不一致")
    if not case["ready"]:
        raise ValueError("样例原件或日期未齐，不能提交模型分析")
    by_id = {r["id"]: r for r in case["materials"]}
    for pin in case["task"]["pins"]:
        row = by_id[pin["id"]]
        _execution_document(project, row)
        if {key: row.get(key) for key in ("sha256", "text_object_sha256", "metadata", "execution")} != {
                key: pin.get(key) for key in ("sha256", "text_object_sha256", "metadata", "execution")}:
            raise ValueError("材料版本与批次计划不一致")
    existing = ArchiveReader(archive.root).run_for_request(case["request_id"])
    if existing:
        recorded = archive.read(existing)
        versions = recorded.get("analysis_spec", {}).get("source_versions", {})
        actual_hashes = {value["sha256"] for value in versions.values()}
        if actual_hashes != {pin["sha256"] for pin in case["task"]["pins"]}:
            raise ValueError("已有任务实际来源与冻结计划不一致")
        return existing
    if case["max_model_attempts"] > max_attempts:
        raise ValueError("本次模型尝试预算不足，未提交任务")
    identity = case["task"]["model_identity"]
    if (getattr(archive.provider, "model", "") != identity["model"] or
            getattr(archive.provider, "reasoning_effort", "") != identity["reasoning_effort"]):
        raise ValueError("模型配置与冻结计划不一致")
    if engine_signature() != case["task"]["engine_sha256"]:
        raise ValueError("执行代码与冻结计划不一致，请生成新计划；旧结果仍可回放")
    mapped = {}
    for pin in case["task"]["pins"]:
        row = by_id[pin["id"]]
        frozen = _execution_document(project, row)
        doc = archive.ingest(_path(project, row["path"]), DocumentMeta.model_validate(row["metadata"]))
        if (doc.sha256, doc.text_sha256, doc.parser) != (frozen.sha256, frozen.text_sha256, frozen.parser):
            raise ValueError("实际解析文本或解析器与冻结文本不一致，未提交模型")
        mapped[pin["id"]] = doc.id
    task = case["task"]
    return archive.submit_analysis({"request_id": case["request_id"], "mode": task["mode"],
        "company": task["company"], "cutoff": task["cutoff"],
        "report_document_ids": [mapped[key] for key in task["report_material_ids"]],
        "financial_document_ids": [mapped[key] for key in task["financial_material_ids"]],
        "supporting_document_ids": [mapped[key] for key in task["supporting_material_ids"]]})


_BASIS = ("company", "subject", "metric", "nature", "measure", "period", "period_type", "scope", "basis", "unit", "constraint")
_UNKNOWN = {"", "unknown", "none", "null", "n/a", "未说明", "未知", "不详", "待核", "未明确", "未记录", "不适用"}


def compare_observations(left, right):
    if left["institution"] != right["institution"]:
        return {"kind": "cross_institution", "numeric_revision": None, "detail": "机构间原文差异，待审。"}
    missing = [key for key in _BASIS if any(str(row.get(key) or "").strip().casefold() in _UNKNOWN for row in (left, right))]
    different = [key for key in _BASIS if left.get(key) != right.get(key)]
    for row in (left, right):
        if row.get("constraint") not in {"unconditional", "point", "exact", "无条件"}:
            different.append("constraint")
        if row.get("quantity_company") != row.get("company") or row.get("quantity_nature") != row.get("nature"):
            different.append("quantity_identity")
    if missing or different:
        return {"kind": "source_comparison", "numeric_revision": None,
                "blockers": sorted(set(missing + different)), "detail": "同主题原文对照，口径未全部对齐。"}
    if left.get("numeric_located") and right.get("numeric_located") and left.get("nature") == "forecast":
        try:
            a, b = Decimal(str(left["value"])), Decimal(str(right["value"]))
            if a.is_finite() and b.is_finite():
                return {"kind": "numeric_forecast_revision", "numeric_revision": str(b-a),
                        "detail": "同口径原文预测数值差额；未来实现及原因仍待核查。"}
        except (ValueError, ArithmeticError):
            pass
    return {"kind": "source_comparison", "numeric_revision": None, "detail": "原文对照候选，语义变化待审。"}


def compile_case(project, reader, plan, case_id):
    case = next(c for c in plan["cases"] if c["id"] == case_id)
    identifier = reader.run_for_request(case["request_id"])
    if not identifier:
        return {"case_id": case_id, "plan_sha256": digest(plan), "status": "not_run", "human_review": "pending"}
    snapshot = reader.replay(identifier)
    if snapshot["status"] not in {"completed", "partial"}:
        return {"case_id": case_id, "plan_sha256": digest(plan), "run_id": identifier,
                "status": snapshot["status"], "human_review": "pending"}
    docs = {d.id: d for d in reader.documents()}
    rows = []
    for observation in (snapshot.get("research_synthesis") or {}).get("observations", []):
        quote = observation.get("quote")
        if not quote or not any(word.casefold() in quote["text"].casefold() for word in case["keywords"]):
            continue
        claim = " ".join(str(observation.get(key) or "") for key in ("statement", "subject")).strip()
        if claim and not any(word.casefold() in claim.casefold() for word in case["keywords"]):
            # A long quote may mention overseas business while the atomic claim
            # is a company rating or unrelated forecast. Keep the quote in the
            # source pack, without promoting that claim into this topic.
            continue
        verified = verify_quote(VerifiedQuote.model_validate({key: value for key, value in quote.items() if key != "location"}), docs)
        row = dict(observation, quote=verified.model_dump(mode="json"), run_id=identifier,
                   topic_id=case["topic_id"], topic_assignment="literal_candidate", human_review="pending",
                   path=reader.source_path(docs[observation["document_id"]]).relative_to(Path(project).resolve()).as_posix())
        row["observation_id"] = digest({"run_id": identifier, "observation": observation})
        rows.append(row)
    branches = defaultdict(list)
    for row in rows:
        branches[row["institution"]].append(row)
    longitudinal = []
    for institution, observations in sorted(branches.items()):
        observations.sort(key=lambda r: (r["published_at"], r["document_id"], r["observation_id"]))
        days = sorted({r["published_at"] for r in observations})
        comparisons = []
        for previous, following in zip(days, days[1:]):
            for left in (r for r in observations if r["published_at"] == previous):
                for right in (r for r in observations if r["published_at"] == following and r.get("metric") == left.get("metric")):
                    comparisons.append({"old": left["observation_id"], "new": right["observation_id"],
                                        **compare_observations(left, right), "human_review": "pending"})
        longitudinal.append({"institution": institution, "days": days, "observations": observations,
                             "three_date_candidates": len(days) >= 3, "confirmed_topic_chain": False,
                             "comparisons": comparisons})
    topic_findings = {(r["finding_id"], r["document_id"]) for r in rows if r.get("finding_id")}
    actual_support = [r for r in (snapshot.get("cross_validation") or {}).get("rows", [])
                      if (r.get("finding_id"), r.get("report_document_id")) in topic_findings]
    followup = []
    for material in case["materials"]:
        if material["kind"] != "disclosure" or material["state"] != "source_bound":
            continue
        doc = _document(project, material)
        for quote in _excerpts(doc, case["keywords"], limit=2):
            earlier = [row["observation_id"] for row in rows if row["published_at"] < material["metadata"]["published_at"]]
            if earlier:
                followup.append({"material_id": material["id"], "published_at": material["metadata"]["published_at"],
                    "quote": quote, "earlier_observation_ids": earlier, "status": "followup_candidate",
                    "detail": "后续原始披露候选；未证明同口径支持、削弱或因果关系。", "human_review": "pending"})
    # Cross-institution synthesis already checks scope and keeps incomparable observations.
    synthesis = snapshot.get("research_synthesis") or {}
    return {"version": VERSION, "case_id": case_id, "topic": case["topic"], "plan_sha256": digest(plan),
            "run_id": identifier, "run_sha256": digest(snapshot), "status": snapshot["status"],
            "branches": longitudinal, "historical_evidence": actual_support, "followup": followup,
            "cross_institution": {"status": "topic_alignment_pending", "observations": rows,
                "detail": "本主题候选原文并列；尚未将全任务共识或分歧认定为本主题的结论。"},
            "task_background": {key: synthesis.get(key, []) for key in ("consensus", "disagreements", "not_comparable", "unique_views")},
            "stages": snapshot.get("stages", {}),
            "model_new_attempts": snapshot.get("model_new_attempts", 0), "errors": snapshot.get("errors", []),
            "unobserved_reports": [r for r in synthesis.get("reports", []) if r["document_id"] not in {o["document_id"] for o in rows}],
            "human_review": "pending", "limitations": plan["limitations"] + [
                "关键词归属只产生主题候选；三日期候选不等于人工确认三期主题变化。",
                "未抽到主题的报告不能认定全文未提及或撤回。", "历史支持状态与后续披露候选分别保留。"]}


def render_review(project, output_path, view, analyses=()):
    """An offline source pack; review decisions download separately from evidence."""
    project, output_path = Path(project).resolve(), Path(output_path).resolve()
    def escape(value):
        return html.escape(str(value), quote=True)
    def status_label(value):
        return {"completed": "已运行完成，待人工审核", "partial": "部分完成，存在未通过环节",
                "not_run": "尚未运行", "running": "运行中", "failed": "运行失败",
                "supports": "原证据校验支持", "conflicts": "原证据校验冲突",
                "insufficient": "依据不足", "source_bound": "来源元数据通过",
                "date_conflict": "日期冲突", "blocked": "需补核"}.get(value, value)
    parts = ["<!doctype html><html lang='zh-CN'><meta charset='utf-8'><title>两年主题追踪复核</title>",
        "<style>body{font:16px/1.7 system-ui;background:#f4f5f7;color:#182639;max-width:1180px;margin:auto;padding:32px}"
        "article,section{background:white;padding:22px;margin:18px 0;border-radius:10px}blockquote{border-left:3px solid #428282;"
        "margin:12px 0;padding:12px;background:#f2f7f7}small{color:#536375}input,textarea,select,button{font:inherit;padding:8px}"
        "textarea{width:85%;min-height:50px}table{border-collapse:collapse;width:100%}td,th{border:1px solid #ddd;padding:8px}"
        "button{cursor:pointer;background:#246767;color:white;border:0;border-radius:5px}</style>",
        "<h1>海尔 / 美的 · 两年主题追踪</h1><p>先核原文，再判断观点。所有审核意见由人填写，系统不自动标记人工通过。</p>",
        "<p><a href='#analysis-haier-overseas'>海尔模型结果</a> · <a href='#analysis-midea-overseas'>美的模型结果</a>。"
        "当前三期样例尚未覆盖两年全程；各阶段的失败或缺口在结果中保留。</p>",
        f"<p>材料版本：<small>{escape(view.get('selection_sha256') or view['plan_sha256'])}</small>。以下关键词命中均为候选，不能直接视为观点变化。</p>",
        "<label>复核人 <input id='reviewer' placeholder='填写姓名或组内编号'></label> <button onclick='downloadReview()'>下载本次审核意见</button>"]
    references = {}
    def quote_card(case_id, material_id, path, quote, label, *, kind="source", observation_id="", run_id=""):
        reference = {"case": case_id, "material": material_id, "quote": quote,
                     "kind": kind, "observation_id": observation_id, "run_id": run_id}
        key = digest(reference)
        if key in references:
            raise ValueError("审核对象重复，不能共用备注或决定")
        references[key] = reference
        source = _path(project, path)
        link = Path(os.path.relpath(source, output_path.parent)).as_posix() + "#page=" + str(quote["page"])
        anchor = "obs-" + observation_id if observation_id else "review-" + key
        return (f"<blockquote id='{escape(anchor)}'><small>{escape(label)} · 物理页{quote['page']}</small><p>{escape(quote['text'])}</p>"
                f"<a href='{escape(link)}' target='_blank'>打开原件对应页</a> <small>定位 {quote['start']}—{quote['end']}</small>"
                f"<p><select data-key='{key}'><option value='pending'>未审核</option><option value='accepted'>原文与主题确认</option>"
                "<option value='rejected'>存在错误</option><option value='needs_source'>需要补证据</option></select></p>"
                f"<textarea data-note='{key}' placeholder='说明口径、原文问题或补充依据'></textarea></blockquote>")
    for case in view["cases"]:
        counts = case["counts"]
        parts.append(f"<section><h2>{escape(case['company'])}：{escape(case['topic'])}</h2>"
                     f"<p>来源元数据通过 {counts.get('source_bound',0)}份，日期冲突 {counts.get('date_conflict',0)}份，"
                     f"需补核 {counts.get('blocked',0)}份。材料整理未调用模型，真实分析另列。</p>"
                     "<p>原始解析片段可能混入其他栏位或相关研报标题，请打开PDF核对。关键词命中仅供查找。</p>")
        if case.get("plan_sha256"):
            parts.append(f"<p>本案例冻结计划：<small>{escape(case['plan_sha256'])}</small></p>")
        selected = [m for m in case["materials"] if m["selected_for_pilot"]]
        for material in sorted(selected, key=lambda m: (m.get("metadata", {}).get("published_at") or "", m["id"])):
            parts.append(f"<article><h3>{escape(material['title'])}</h3><p>{escape(material['institution'])} · "
                f"原文标示日 {escape(material.get('metadata',{}).get('published_at'))} · 目录日 {escape(material.get('listed_at'))}</p>"
                f"<small>{escape(material['id'])} · SHA256 {escape(material['sha256'])}</small>")
            for quote in material["excerpts"]:
                parts.append(quote_card(case["id"], material["id"], material["path"], quote, "主题原句候选"))
            if not material["excerpts"]:
                parts.append("<p>未定位到主题候选原句，保留缺口。</p>")
            parts.append("</article>")
        parts.append("<details><summary>全部材料与未决状态</summary><table><tr><th>材料</th><th>状态</th><th>未决原因</th></tr>")
        for material in case["materials"]:
            parts.append(f"<tr><td>{escape(material['title'])}</td><td>{escape(status_label(material['state']))}</td><td>"
                f"{escape(material.get('error') or material.get('ledger_decision',{}).get('detail','内容质量及人工审核待完成'))}</td></tr>")
        parts.append("</table></details></section>")
    for analysis in analyses:
        company = next((c["company"] for c in view["cases"] if c["id"] == analysis["case_id"]), analysis["case_id"])
        parts.append(f"<section id='analysis-{escape(analysis['case_id'])}'><h2>模型分析：{escape(company)}</h2><p>"
                     f"状态 {escape(status_label(analysis['status']))} · "
                     f"新增尝试 {analysis.get('model_new_attempts', 0)}</p>")
        if analysis.get("stages"):
            names = {"financial": "财报分析", "research": "研报分析", "cross_validation": "综合核验"}
            parts.append("<p>" + "；".join(f"{escape(names.get(key, key))}：{escape(status_label(value))}"
                for key, value in analysis["stages"].items()) + "</p>")
        if analysis.get("errors"):
            parts.append("<h3>尚未通过的环节</h3><ul>" + "".join(
                f"<li>{escape(error)}</li>" for error in analysis["errors"]) + "</ul>"
                "<p>这些缺口不能用其他环节成功或模型文字说明代替。</p>")
        for branch in analysis.get("branches", []):
            parts.append(f"<h3>{escape(branch['institution'])} · {len(branch['days'])}个日期的主题候选</h3>")
            comparisons = branch.get("comparisons", [])
            if comparisons:
                by_id = {r["observation_id"]: r for r in branch["observations"]}
                parts.append(f"<details><summary>查看{len(comparisons)}组相邻期对照候选（需先核对主题及口径）</summary>"
                             "<p>相同指标可产生多组候选，尚未人工确认一对一对应或语义变化。</p>"
                             "<table><tr><th>较早观察</th><th>较晚观察</th><th>可比性检查</th></tr>")
                for comparison in comparisons:
                    left, right = by_id[comparison["old"]], by_id[comparison["new"]]
                    def observation_link(row):
                        return (f"<a href='#obs-{escape(row['observation_id'])}'>{escape(row['published_at'])}</a> "
                                + escape(row["statement"]))
                    parts.append(f"<tr><td>{observation_link(left)}</td><td>{observation_link(right)}</td>"
                                 f"<td>{escape(comparison.get('detail', '原文对照候选，语义变化待审。'))}"
                                 f"{'；精确差额：' + escape(comparison['numeric_revision']) if comparison.get('numeric_revision') is not None else ''}"
                                 "</td></tr>")
                parts.append("</table></details>")
            for row in branch["observations"]:
                parts.append(quote_card(analysis["case_id"], row["document_id"], row["path"], row["quote"],
                    f"{row['published_at']} · {row['statement']} · {status_label(row['evidence_status'])}（仍待人审）",
                    kind="model_observation", observation_id=row["observation_id"], run_id=row["run_id"]))
        parts.append(f"<p>后续披露候选 {len(analysis.get('followup', []))} 条；没有自动判为支持或反驳。</p>")
        for followup in analysis.get("followup", []):
            material = next(m for c in view["cases"] if c["id"] == analysis["case_id"]
                            for m in c["materials"] if m["id"] == followup["material_id"])
            parts.append(quote_card(analysis["case_id"], material["id"], material["path"], followup["quote"],
                                    "后续披露 " + followup["published_at"], kind="followup"))
        parts.append("</section>")
    parts.append("<section><h2>范围与缺口</h2><ul>" + "".join(f"<li>{escape(t)}</li>" for t in view["limitations"]) + "</ul></section>")
    payload = {"view_sha256": digest({"sources": view, "analyses": list(analyses)}), "plan_sha256": view["plan_sha256"],
               "allowed_review_keys": list(references), "references": references}
    if view.get("case_plans"):
        payload.update(case_plans=view["case_plans"], selection_sha256=view["selection_sha256"])
    # JSON is data; escape '<' so an untrusted document cannot terminate the script.
    parts.append("<script id='context' type='application/json'>" + json.dumps(payload).replace("<", "\\u003c") + "</script>")
    parts.append("""<script>
function downloadReview(){
 const context=JSON.parse(document.getElementById('context').textContent);
 const actor=document.getElementById('reviewer').value.trim();if(!actor){alert('请填写复核人');return;}
 const rows=Array.from(document.querySelectorAll('select[data-key]')).filter(e=>e.value!=='pending').map(e=>({
 key:e.dataset.key,reference:context.references[e.dataset.key],decision:e.value,note:e.closest('blockquote').querySelector('textarea').value.trim()}));
 if(!rows.length){alert('尚无已填写审核意见');return;}if(rows.some(r=>!r.note)){alert('请为每条审核填写理由');return;}
 const data={view_sha256:context.view_sha256,plan_sha256:context.plan_sha256,case_plans:context.case_plans,
 selection_sha256:context.selection_sha256,actor,reviewed_at:new Date().toISOString(),rows};
 const url=URL.createObjectURL(new Blob([JSON.stringify(data,null,2)],{type:'application/json'}));
 const a=document.createElement('a');a.href=url;a.download='人工审核意见.json';a.click();setTimeout(()=>URL.revokeObjectURL(url),1000);
}
</script></html>""")
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text("\n".join(parts), encoding="utf-8")
    return payload
