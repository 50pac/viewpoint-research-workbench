"""Three analysis workflows over one append-only archive and one worker queue.

The selected source versions belong to the request. Intermediate financial and
research work never creates a second public task or a mutable current result.
"""
from __future__ import annotations

import copy
import hashlib
import json
import os
import re
import sqlite3
import time
import uuid
from datetime import date, datetime, timezone
from decimal import Decimal, InvalidOperation
from pathlib import Path

from .provider import CLI_PROVIDERS, ModelFailure, normalize_model_options, provider_for_spec

MODES = {"financial", "research", "comprehensive"}
MAX_RESEARCH_REPORTS = 6
MAX_FINANCIAL_REPORTS = 14


def model_attempt_limit(spec):
    """Bound a collection's workload while sharing the cap with its revisions."""
    reports = spec.get("report_document_ids") or []
    legacy = min(24, max(8, len(reports) * 4)) if spec.get("research_submode") == "synthesis" else 8
    if spec.get("model_budget_policy") == "deep-comprehensive-v2":
        return min(40, max(24, legacy, len(reports) * 10))
    if spec.get("model_budget_policy") == "chart-batches-v1":
        # Reserve bounded room for two chart pages per report. A task-wide
        # deadline still applies, and revisions keep the root's frozen policy.
        return min(32, max(legacy, len(reports) * 6))
    return legacy


def comparison_category(row):
    if row.get("status") != "calculated":
        return "possible_change"
    try:
        difference = Decimal(str(row.get("difference_cny")))
    except (InvalidOperation, ValueError):
        return "possible_change"
    if not difference.is_finite():
        return "possible_change"
    return "confirmed_change" if difference != 0 else "unchanged"


def _now():
    return datetime.now(timezone.utc).isoformat()


def _json(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True)


def _hash(path):
    digest = hashlib.sha256()
    with Path(path).open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def normalize_spec(archive, supplied):
    spec = copy.deepcopy(supplied)
    from .literal_income_review import POLICY as literal_policy
    from .literal_income_review import POLICY_FIELD as literal_field
    if literal_field in spec and spec[literal_field] != literal_policy:
        raise ValueError("\u539f\u6587\u6570\u5b57\u6838\u5bf9\u7b56\u7565\u65e0\u6cd5\u8bc6\u522b")
    from .research_source_identity import SCHEMA as source_identity_policy
    if spec.get("research_source_identity_policy") not in {None, source_identity_policy}:
        raise ValueError("研报页级身份检查策略无法识别")
    mode = spec.get("mode")
    if mode not in MODES:
        raise ValueError("请选择财报分析、研报分析或综合分析")
    request = str(spec.get("request_id", ""))
    if not request or len(request) > 128:
        raise ValueError("无效请求编号")
    from .workflow_compatibility import KEY as COMPATIBILITY_KEY
    from .workflow_compatibility import freeze_marker, frozen_retry, parent_context

    recorded = frozen_retry(archive, spec)
    if recorded is not None:
        return recorded
    compatibility = parent_context(archive, spec)
    company = spec.get("company")
    if isinstance(company, str):
        company = {"name": company, "code": "", "exchange": ""}
    if not isinstance(company, dict) or not str(company.get("name", "")).strip():
        raise ValueError("请先选定目标公司")
    company = {key: str(company.get(key, "")).strip() for key in ("name", "short_name", "code", "exchange")}
    aliases = {company["name"], company["short_name"]} - {""}
    if company["code"] and not re.fullmatch(r"\d{6}", company["code"]):
        raise ValueError("A股证券代码应为六位数字")
    cutoff = date.fromisoformat(str(spec.get("cutoff", date.today())))
    selection = {}
    policy = spec.get("financial_comparison_type", "auto")
    if policy not in {"auto", "same_annual", "same_interim", "annual_interim", "range_analysis"}:
        raise ValueError("请选择有效的财报对比类型")
    if "financial_comparison_type" in spec:
        selection["financial_comparison_type"] = policy
    if "research_selection" in spec:
        if spec["research_selection"] not in {"default", "latest_nearby"}:
            raise ValueError("请选择有效的研报选材方式")
        selection["research_selection"] = spec["research_selection"]
    for key in ("material_start", "material_end"):
        if spec.get(key):
            selection[key] = str(date.fromisoformat(str(spec[key])))
    material_end = date.fromisoformat(selection.get("material_end", str(cutoff)))
    material_start = date.fromisoformat(selection["material_start"]) if selection.get("material_start") else None
    if material_end > cutoff or material_start and material_start > material_end:
        raise ValueError("材料公开日期范围须从早到晚，且不晚于本次分析截止日")
    financial = list(spec.get("financial_document_ids", []))
    reports = list(spec.get("report_document_ids", []))
    supporting = list(spec.get("supporting_document_ids", []))
    financial_limit = MAX_FINANCIAL_REPORTS if policy == "range_analysis" else 2
    if mode == "financial" and (not 1 <= len(financial) <= financial_limit or reports):
        raise ValueError("财报分析请选择一至十四份财报" if policy == "range_analysis" else "财报分析需要一份主财报，可增加一份对比财报")
    if mode == "research" and (not 1 <= len(reports) <= MAX_RESEARCH_REPORTS or financial):
        raise ValueError("研报分析需要一至六份同公司研报，可来自不同机构")
    operating = mode == "comprehensive" and policy == "annual_interim"
    if policy == "annual_interim" and not operating:
        raise ValueError("年报结合当年季报请使用综合经营分析模式")
    if mode == "comprehensive" and (not 1 <= len(financial) <= financial_limit or
            not (0 if operating else 1) <= len(reports) <= MAX_RESEARCH_REPORTS):
        raise ValueError("综合分析需要一至十四份财报，以及一至六份同公司研报" if policy == "range_analysis"
                         else "综合分析需要一份或两份财报，以及一至六份同公司研报")
    if len(supporting) > 12 and compatibility is None:
        raise ValueError("单次最多选择12份辅助资料，请缩小范围后分别分析")
    selected = financial + reports + supporting
    if len(set(selected)) != len(selected):
        raise ValueError("同次分析不能重复选择同一份材料")
    docs = {d.id: d for d in archive.documents(ids=selected)}
    from .material_availability import source_available_dates
    available_dates = source_available_dates(archive, docs.values())
    for identifier in selected:
        if identifier not in docs:
            raise ValueError("所选材料不存在或尚未解析完成")
        doc = docs[identifier]
        if doc.meta.company not in aliases:
            raise ValueError("所选材料与目标公司不一致，请核实公司全称与证券代码")
        if doc.meta.published_at is None or doc.meta.date_conflict:
            raise ValueError("所选材料须有已确认且无冲突的公开日期")
        available_at = available_dates.get(identifier, doc.meta.published_at)
        if available_at > cutoff:
            raise ValueError("所选材料公开日晚于分析截止日")
        if available_at > material_end or material_start and available_at < material_start:
            raise ValueError("所选材料超出本次限定的公开日期范围，请调整范围或主动移除该材料")
        expected = "disclosure" if identifier in financial else "report"
        if identifier not in supporting and doc.meta.kind != expected:
            raise ValueError("所选财报与研报类型不匹配")
    if len({docs[key].sha256 for key in financial}) != len(financial):
        raise ValueError("选中了同一原文的不同登记版本，不能将重复文件当作两份财报比较")
    if financial:
        from .temporal_material_plan import filing_period
        known_periods = [filing_period(docs[key].meta.title) for key in financial]
        if (compatibility and policy == "auto" and len(known_periods) == 2
                and all(known_periods) and known_periods[0][1] != known_periods[1][1]):
            policy = "range_analysis"
            selection["financial_comparison_type"] = policy
    legacy_financial_limit = MAX_FINANCIAL_REPORTS
    if policy == "range_analysis":
        all_financial = financial + [key for key in supporting if docs[key].meta.kind == "disclosure"]
        if compatibility:
            legacy_financial_limit = max(MAX_FINANCIAL_REPORTS, len(all_financial))
        if len(all_financial) > legacy_financial_limit:
            raise ValueError("一次最多分析十四份财报，请缩小日期范围或分次分析")
        if len({docs[key].sha256 for key in all_financial}) != len(all_financial) and compatibility is None:
            raise ValueError("财报及参考材料中有相同原件，请移除重复文件")
    if financial:
        from .temporal_material_plan import filing_period
        periods = [filing_period(docs[key].meta.title) for key in financial]
        from .temporal_material_plan import period_end
        for identifier in financial + supporting:
            declared = filing_period(docs[identifier].meta.title)
            if declared and period_end(declared) > docs[identifier].meta.published_at:
                raise ValueError("财报公开日期早于报告期结束日，请核实日期与期别，不能用尚未结束期间的财报作依据")
        if policy not in {"auto", "range_analysis"} and any(period is None for period in periods):
            raise ValueError("无法确认所选财报的报告期，请核实原文标题和期别后再按类型比较")
        if policy == "same_annual" and any(p[1] != "FY" for p in periods):
            raise ValueError("年报对年报仅可选择完整年度报告")
        if policy == "same_interim" and (any(p[1] == "FY" for p in periods) or len({p[1] for p in periods}) != 1):
            raise ValueError("季报对季报须为同一累计期间，例如一季报对一季报、中报对中报")
        known = [p for p in periods if p]
        if len(known) == 2 and policy not in {"annual_interim", "range_analysis"} and known[0][1] != known[1][1]:
            raise ValueError("累计覆盖月份不同，不能直接同比；年报结合当年季报请改用综合经营分析")
        if policy == "annual_interim":
            annual = [p for p in known if p[1] == "FY"]
            interim = [p for p in known if p[1] != "FY"]
            if len(annual) != 1 or len(interim) != 1 or interim[0][0] != annual[0][0] + 1:
                raise ValueError("综合经营分析须选择一份完整年报和其下一会计年的一份季报或中报")
            focus_end = period_end(interim[0])
            for identifier in supporting:
                extra_period = filing_period(docs[identifier].meta.title)
                if extra_period and period_end(extra_period) > focus_end:
                    raise ValueError("辅助财报期末晚于所选主季报，不能替换本次经营分析期间；请把较新季报设为主财报另建分析")
    reports.sort(key=lambda identifier: (docs[identifier].meta.published_at, docs[identifier].meta.institution, identifier))
    if len(reports) > 1:
        if any(not docs[key].meta.institution.strip() for key in reports):
            raise ValueError("多篇研报分析须先登记每份原文的发布机构")
        if len({docs[key].sha256 for key in reports}) != len(reports):
            raise ValueError("选中了同一原文的不同登记版本，不能将重复文件当作独立研报")
    temporal_pair = len(reports) == 2 and docs[reports[0]].meta.institution == docs[reports[1]].meta.institution and (
        docs[reports[0]].meta.published_at < docs[reports[1]].meta.published_at)
    submode = "comparison" if temporal_pair else "synthesis" if len(reports) > 1 else "single" if reports else None
    parent = spec.get("parent")
    if parent:
        original = archive.read(parent)
        if original.get("status") in {"queued", "running"}:
            raise ValueError("请等待原任务结束后再重新核对")
        if original.get("mode") != mode or original.get("company") != company:
            raise ValueError("修订须属于同公司、同分析模式")
        reason = str(spec.get("revision_reason", "")).strip()
        if not 1 <= len(reason) <= 4000:
            raise ValueError("请填写 1–4000 字的复核原因")
        if spec.get("finding_id"):
            if not any(row["id"] == spec["finding_id"] for row in original["findings"]):
                raise ValueError("复核对象不存在")
            if not 1 <= len(str(spec.get("correction", "")).strip()) <= 4000:
                raise ValueError("请填写 1–4000 字的具体复核意见")
    else:
        reason = ""
    normalized = {"workflow_version": 2, "mode": mode, "company": company, "cutoff": str(cutoff),
            "financial_document_ids": financial, "report_document_ids": reports,
            "supporting_document_ids": supporting,
            "research_submode": submode,
            "request_id": request, "parent": parent, "revision_reason": reason,
            "finding_id": spec.get("finding_id"), "correction": spec.get("correction", ""),
            **selection,
            "source_versions": {key: {"sha256": docs[key].sha256, "text_sha256": docs[key].text_sha256,
                "parser": docs[key].parser} for key in selected}}
    normalized.update(normalize_model_options(spec))
    if "use_ai_modern_layers" in spec:
        if type(spec["use_ai_modern_layers"]) is not bool:
            raise ValueError("现代复盘层模型开关须为布尔值")
        normalized["use_ai_modern_layers"] = spec["use_ai_modern_layers"]
    if "fetch_valuation_market" in spec:
        if type(spec["fetch_valuation_market"]) is not bool:
            raise ValueError("估值行情联网开关须为布尔值")
        normalized["fetch_valuation_market"] = spec["fetch_valuation_market"]
    if "valuation_peer_codes" in spec:
        codes = spec["valuation_peer_codes"]
        if (
            not isinstance(codes, list)
            or len(codes) > 12
            or any(not isinstance(c, str) or not re.fullmatch(r"\d{6}", c.strip()) for c in codes)
        ):
            raise ValueError("可比同行证券代码须为最多12个六位数字代码")
        normalized["valuation_peer_codes"] = list(dict.fromkeys(c.strip() for c in codes))
    if "evidence_gap_confirmations" in spec:
        from .evidence_gap import normalize_confirmations
        # Display-only audit of user-confirmed gap-fill additions; never selects material.
        normalized["evidence_gap_confirmations"] = normalize_confirmations(spec["evidence_gap_confirmations"])
    if reports:
        normalized["research_source_identity_policy"] = source_identity_policy
        required_literal = literal_policy
        if parent and spec.get("finding_id"):
            required_literal = (original.get("analysis_spec") or {}).get(literal_field)
        else:
            with archive._db() as db:
                frozen_request = db.execute("SELECT spec FROM runs WHERE request_id=?", (request,)).fetchone()
            if frozen_request is not None:
                required_literal = json.loads(frozen_request[0]).get(literal_field)
        if required_literal is not None:
            if required_literal != literal_policy:
                raise ValueError("\u5df2\u51bb\u7ed3\u7684\u539f\u6587\u6570\u5b57\u6838\u5bf9\u7b56\u7565\u65e0\u6cd5\u8bc6\u522b")
            normalized[literal_field] = required_literal
    if compatibility and (policy == "range_analysis" or len(supporting) > 12):
        freeze_marker(compatibility, normalized, financial_limit=legacy_financial_limit,
            migrated=policy == "range_analysis")
    elif COMPATIBILITY_KEY in spec:
        raise ValueError("本次选材不需要旧任务兼容例外，不能自行保留兼容标记")
    if isinstance(getattr(archive, "provider", None), CLI_PROVIDERS) and reports:
        policy = "deep-comprehensive-v2" if mode == "comprehensive" else "chart-batches-v1"
        if parent and spec.get("finding_id"):
            with archive._db() as db:
                root = db.execute("SELECT budget_root FROM runs WHERE id=?", (parent,)).fetchone()
                root_spec = json.loads(db.execute("SELECT spec FROM runs WHERE id=?", (root[0],)).fetchone()[0])
            policy = root_spec.get("model_budget_policy")
        else:
            # An old in-flight request may be submitted again after an update.
            # Keep its recorded allowance so idempotency does not become an
            # accidental request to create a different task.
            with archive._db() as db:
                existing = db.execute("SELECT spec FROM runs WHERE request_id=?", (request,)).fetchone()
            if existing:
                policy = json.loads(existing[0]).get("model_budget_policy")
        if policy in {"chart-batches-v1", "deep-comprehensive-v2"}:
            normalized["model_budget_policy"] = policy
    acquisition = spec.get("online_acquisition")
    if acquisition is not None:
        if not isinstance(acquisition, dict) or not re.fullmatch(r"[0-9a-f]{32}", str(acquisition.get("job_id", ""))):
            raise ValueError("联网取材记录编号无效")
        notes = acquisition.get("notes", [])
        if (not isinstance(notes, list) or len(notes) > 40
                or any(not isinstance(note, str) or not 1 <= len(note) <= 4000 for note in notes)):
            raise ValueError("联网取材范围说明格式无效")
        counts = {}
        for key, maximum in (("requested_financial_count", financial_limit), ("requested_report_count", MAX_RESEARCH_REPORTS)):
            value = acquisition.get(key, 0)
            if type(value) is not int or not 0 <= value <= maximum:
                raise ValueError("联网取材计划数量无效")
            counts[key] = value
        normalized["online_acquisition"] = {"job_id": acquisition["job_id"], **counts, "notes": list(dict.fromkeys(notes))}
    return normalized


def submit_analysis(archive, spec):
    from .research_review import analysis_revision
    spec = normalize_spec(archive, spec)
    with archive._guard, archive._db() as db:
        if archive._closed:
            raise RuntimeError("服务已关闭")
        previous = db.execute("SELECT id,spec FROM runs WHERE request_id=?", (spec["request_id"],)).fetchone()
        if previous:
            if previous[1] != _json(spec):
                raise ValueError("同一请求编号对应了不同输入")
            return previous[0]
        identifier = uuid.uuid4().hex
        budget_root = identifier
        if spec.get("finding_id"):
            budget_root = db.execute("SELECT budget_root FROM runs WHERE id=?", (spec["parent"],)).fetchone()[0]
        reports = spec["report_document_ids"]
        selected = spec["financial_document_ids"] + reports + spec["supporting_document_ids"]
        from .analysis_deadlines import execution_time_plan
        timeout_seconds, time_plan = execution_time_plan(spec, archive.documents(ids=selected), archive.timeout,
            parent=archive.read(spec["parent"]) if spec.get("finding_id") else None)
        version = archive.read(spec["parent"]).get("result_version", 1) + 1 if spec["parent"] else 1
        snapshot = {"id": identifier, "status": "queued", "stage": "等待分析", "mode": spec["mode"],
            "company": spec["company"], "cutoff": spec["cutoff"], "analysis_spec": spec,
            "research_submode": spec["research_submode"], "result_version": version,
            "parent": spec["parent"], "revision_reason": spec["revision_reason"],
            "old_document_id": reports[0] if spec["research_submode"] == "comparison" else None,
            "new_document_id": reports[-1] if reports and spec["research_submode"] != "synthesis" else None,
            "findings": [], "errors": [], "coverage": {}, "budget_used": 0,
            "model_new_attempts": 0, "model_cache_hits": 0, "model_cache_tasks": [],
            "budget_limit": model_attempt_limit(spec),
            "created_at": _now(), "model": provider_for_spec(archive.provider, spec).model,
            "timeout_seconds": timeout_seconds,
            "alignment_strategy": archive.alignment_strategy, "source_ids": selected,
            "schema_version": 4, "viewpoint_contract": "atomic-v2", "pairing_rejections": [],
            "source_checks": [], "limitations": [], "stages": {}, "supersedes": None,
            "analysis_revision": analysis_revision()}
        if time_plan is not None:
            snapshot["execution_time_plan"] = time_plan
        if spec.get("legacy_workflow_compatibility"):
            snapshot["limitations"].append("本次沿用旧任务的全部选材、原件版本和截止日；混合期间财报按期间分组，全年与中期金额不直接计算同比。")
        if spec.get("online_acquisition"):
            snapshot["online_acquisition"] = copy.deepcopy(spec["online_acquisition"])
            # Keep actual shortages in exports; successful selection counts are
            # metadata rather than additional research findings or review gaps.
            snapshot["limitations"].extend(note for note in spec["online_acquisition"]["notes"][1:]
                if any(term in note for term in ("实际可用", "当前仅有", "未取得", "待核验", "可比财报不足")))
        value = _json(snapshot)
        db.execute("INSERT INTO runs(id,request_id,spec,budget_root,status) VALUES(?,?,?,?,?)",
            (identifier, spec["request_id"], _json(spec), budget_root, "queued"))
        db.execute("INSERT INTO snapshots(run_id,value,sha256) VALUES(?,?,?)",
            (identifier, value, hashlib.sha256(value.encode()).hexdigest()))
    archive._pool.submit(work, archive, identifier, spec)
    return identifier


def _infer_filing_id(document, company):
    """Use an explicit identity/title period only; never infer an annual base from Q3."""
    text = document.meta.title + "\n" + "\n".join(p.text for p in document.pages[:3])
    explicit = re.findall(r"\b(\d{6}-20\d{2}(?:FY|H1|Q1|Q3))\b", text)
    if len(set(explicit)) == 1:
        return explicit[0]
    code = company.get("code", "")
    if not code:
        codes = re.findall(r"(?:证券代码|股票代码)\s*[：:]?\s*(\d{6})", text)
        if len(set(codes)) == 1:
            code = codes[0]
    if not code:
        return None
    pattern = r"(20\d{2})\s*年?\s*(年度报告|年报|半年度报告|半年报|第三季度报告|一至三季度报告|前三季度报告|第一季度报告|一季报|三季报)"
    periods = {(match[0], {"年度报告": "FY", "年报": "FY", "半年度报告": "H1", "半年报": "H1",
        "第三季度报告": "Q3", "一至三季度报告": "Q3", "前三季度报告": "Q3", "三季报": "Q3",
        "第一季度报告": "Q1", "一季报": "Q1"}[match[1]]) for match in re.findall(pattern, text)}
    # The declared document title outranks comparative years on following pages.
    title_periods = re.findall(pattern, document.meta.title)
    if title_periods:
        periods = {item for item in periods if item[0] == title_periods[0][0]}
    return f"{code}-{next(iter(periods))[0]}{next(iter(periods))[1]}" if len(periods) == 1 else None


def _history_for_selected_pdf(config):
    """A source-only installation has neither pinned history file. Never mask invalid history."""
    from ._official_history import pin, read_ref
    from .financial_workspace import FinancialWorkspace, WorkspaceConfig, _relative

    config = Path(config).resolve()
    root = config.parent
    parsed = WorkspaceConfig.model_validate_json(read_ref(root, pin(root, config)))
    for name in (parsed.financial_root, parsed.evidence_root, parsed.receipts_dir,
                 parsed.ledger.path, parsed.facts.path):
        _relative(root, name)

    def absent(reference):
        try:
            (root / reference.path).lstat()
        except FileNotFoundError:
            return True
        return False

    if absent(parsed.ledger) and absent(parsed.facts):
        return None
    return FinancialWorkspace.open(config)


def _financial_document(archive, document, spec, checkpoint):
    from .financial_applicability import build_financial_profile
    from .financial_notes import analyze_notes
    from .materials import source_path
    checkpoint()
    path = source_path(archive, document)
    result = {"document_id": document.id, "filing_id": None, "analysis": {}, "dimensions": {},
        "notes": analyze_notes(document), "reading": {}, "receipt": {}, "issues": [],
        "source_sha256": document.sha256}
    # Task-level issuer aliases are a lookup view; classification must replay
    # against the immutable imported Document, just like the reading packet.
    original = next(iter(archive.documents(ids=[document.id])), None)
    if original is None or (original.id, original.sha256, original.text_sha256) != (document.id, document.sha256, document.text_sha256):
        raise ValueError("行业适用性所用原件与本次选定文档版本不一致")
    result["analysis_profile"] = build_financial_profile(original)
    reading = archive.reading_record(document.id)
    if reading is not None:
        result["reading"] = reading.model_dump(mode="json")
    else:
        result["reading"] = {"blocks": len(document.pages), "readable_blocks": sum(p.status == "text" for p in document.pages),
            "gaps": [p.number for p in document.pages if p.status != "text"], "format": path.suffix.lstrip(".")}
    if path.suffix.lower() != ".pdf":
        result["issues"].append("已读取可识别正文与附注；该格式的财务期间、单位和主表原格自动绑定尚未覆盖，未编造比率。")
        return result
    if archive.financial_config is None:
        result["issues"].append("财务工作区未配置，已保留全文、附注和来源；主表计算未执行。")
        return result
    from .financial_workspace import Pick, Selection
    workspace = _history_for_selected_pdf(archive.financial_config)
    if workspace is None:
        result["historical_review_gap"] = (
            "本机未安装历史公告与事实库快照。本次仅按所选 PDF 核对原格，未独立核验首次公开日及历史版本。"
        )
        candidates = []
    else:
        candidates = [m for m in workspace.ledger.bundle.materials if m.company == document.meta.company
            and m.source.pdf_sha256 == document.sha256]
    filing_id = candidates[0].source.filing_id if len(candidates) == 1 else _infer_filing_id(document, spec["company"])
    result["filing_id"] = filing_id
    if reading is not None and filing_id:
        from .financial_segment_analysis import analyze_financial_segments
        try:
            result["business_segments"] = analyze_financial_segments(document, archive.root / "readings", reading,
                                                                     filing_id=filing_id)
        except (OSError, ValueError, KeyError) as error:
            result["business_segment_gap"] = "业务分类表原格分析尚未完成：" + str(error)
        checkpoint()
    from .filing_intake import list_intakes, prepare_intake, register_filing
    from .prepared_ledger import PreparationRulesChanged, load_latest_preparation
    matches = [r for r in list_intakes(archive.financial_config) if r.source_sha256 == document.sha256
        and r.metadata == document.meta and r.filing_id == filing_id]
    record = matches[0] if matches else register_filing(archive.financial_config, path, document.meta,
        filing_id=filing_id, document_id=document.id)
    result["intake_id"] = record.id
    checkpoint()
    try:
        loaded = load_latest_preparation(archive.financial_config, record.id)
    except PreparationRulesChanged:
        loaded = None
    except (OSError, ValueError, KeyError) as error:
        result["issues"].append("原格准备记录的完整性核验未通过，未改用其他记录；原件全文和附注已保留：" + str(error))
        return result
    request_id = spec["request_id"]
    if (loaded and loaded[0].state == "needs_source_binding"
            and loaded[0].preparation_request_id != request_id):
        # Explicit new analyses/revisions get one fresh source-binding attempt.
        # Ordinary result reads never enter this worker or rerun preparation.
        loaded = None
    try:
        preparation = loaded[0] if loaded else prepare_intake(archive.financial_config, record.id,
            progress=lambda *args, **kwargs: checkpoint(), request_id=request_id)
    except ModelFailure:
        raise
    except (OSError, ValueError, KeyError) as error:
        result["issues"].append("原格准备未完整完成，全文与附注已保留：" + str(error))
        return result
    result["preparation"] = preparation.model_dump(mode="json")
    from .filing_intake import _encode

    preparation_sha256 = loaded[1] if loaded else hashlib.sha256(_encode(result["preparation"])).hexdigest()
    result["preparation_proof"] = {"sha256": preparation_sha256,
        "path": f"outputs/filing-intake-v1/preparations/{record.id}-{preparation_sha256}.json",
        "reading_packet_sha256": preparation.reading_packet_sha256,
        "rules_sha256": (preparation.dimension_report or {}).get("rules_sha256", "")}
    result["dimensions"] = preparation.dimension_report or {}
    # The separate intake reading can have a different document ID. Keep note
    # quotes bound to the exact archive version selected by this task.
    result["coverage"] = preparation.coverage
    result["source_binding"] = _financial_binding_status(preparation, filing_id)
    if result["source_binding"]["status"] != "ready":
        result["issues"].append(result["source_binding"]["message"])
    if filing_id is None:
        result["issues"].append("原文身份和报告期间尚未唯一定位，保留全文与附注；没有把中期数据当年度基期。")
    if candidates and spec.get("financial_comparison_type") != "range_analysis":
        try:
            checkpoint()
            view = workspace.review(Selection(company=document.meta.company, cutoff=date.fromisoformat(spec["cutoff"]),
                prior=Pick(filing_id=filing_id), current=Pick(filing_id=filing_id)))
            result["receipt"] = view.receipt.model_dump(mode="json")
            result["analysis"] = workspace.analyze(view.token, filing_id).model_dump(mode="json")
        except (OSError, ValueError, KeyError) as error:
            result["historical_review_gap"] = "既有历史资格核验未完成：" + str(error)
    if not result["analysis"] and result["dimensions"] and filing_id:
        result["analysis"] = _analyze_prepared_dimensions(result, document)
    return result


def _financial_binding_status(preparation, filing_id):
    """Separate saved/full-text originals from usable current statement facts."""
    from .financial_dimensions import _filing

    dimensions = preparation.dimension_report or {}
    end = str(_filing(filing_id)[1]) if filing_id else ""
    values = [value for value in dimensions.get("values", [])
              if value.get("scope") == "consolidated" and value.get("end") == end]
    metrics = {value.get("metric") for value in values}
    missing = []
    if "total_assets" not in metrics:
        missing.append("合并资产负债表的期末资产总计")
    if not metrics & {"revenue", "total_revenue"} or not metrics & {"parent_profit", "consolidated_net_profit"}:
        missing.append("合并利润表的本期收入与净利润")
    if "operating_cash_flow" not in metrics:
        missing.append("合并现金流量表的本期经营现金流量净额")
    refusals = list(dict.fromkeys(str(reason) for reason in dimensions.get("refusals", []) if reason))
    omitted = dimensions.get("omitted_candidate_pages") or []
    failed = not values
    status = "failed" if failed else "partial" if missing or omitted else "ready"
    message = ""
    if status != "ready":
        message = ("财务原格取证失败" if failed else "财务原格取证部分完成") + "："
        message += f"已保存并读取{preparation.reading_pages}页原件，当前期间已绑定{len(values)}项合并财务原格；"
        if missing:
            message += "尚缺" + "、".join(missing) + "。"
        if omitted:
            message += "仍有候选主表页未完成原格捕获：" + "、".join(map(str, omitted)) + "。"
        if refusals:
            message += "具体原因：" + "；".join(refusals[:3])
            if len(refusals) > 3:
                message += f"；另有{len(refusals) - 3}条原格拒因保留在证据复核。"
        message += "原件、全文及已定位附注已保留；请在证据复核查看对应页，补充清晰原件或明确期间后创建新的复核修订。"
    return {"status": status, "current_bound_values": len(values), "missing_primary_facts": missing,
            "refusals": refusals, "omitted_candidate_pages": list(omitted), "message": message}


def verify_preparation_proofs(config, snapshot):
    """Replay fixed preparation versions only; legacy unpinned rows stay intact."""
    from .prepared_ledger import load_preparation

    financial = snapshot.get("financial_result") or {}
    count = 0
    for row in [*financial.get("reports", []), *financial.get("supporting_reports", [])]:
        pin = row.get("preparation_proof")
        if pin is None:
            continue
        try:
            if config is None:
                raise ValueError("本次财务工作区未配置，无法核验固定准备文件")
            if not isinstance(pin, dict):
                raise ValueError("准备引用结构无效")
            intake_id, sha256 = row["intake_id"], pin["sha256"]
            expected = f"outputs/filing-intake-v1/preparations/{intake_id}-{sha256}.json"
            if pin.get("path") != expected:
                raise ValueError("准备引用路径与材料编号和散列不一致")
            result, _, _ = load_preparation(config, intake_id, sha256)
            raw = result.model_dump(mode="json")
            if raw != row.get("preparation") or result.source_sha256 != row.get("source_sha256"):
                raise ValueError("准备原件、状态或数值与本次冻结结果不一致")
            if (result.reading_packet_sha256 != pin.get("reading_packet_sha256")
                    or (result.dimension_report or {}).get("rules_sha256", "") != pin.get("rules_sha256")):
                raise ValueError("准备引用的阅读包或规则版本指纹不一致")
            if (result.dimension_report or {}) != row.get("dimensions", {}):
                raise ValueError("本次主表原格与固定准备文件不一致")
        except (OSError, KeyError, TypeError, ValueError) as error:
            raise ValueError("本次原格准备证明核验失败，未替换历史结果：" + str(error)) from error
        count += 1
    return count


def verify_business_segment_proofs(archive, snapshot, docs):
    """Verify only the fixed packet selected by each stored task."""
    from .financial_segment_analysis import verify_financial_segments
    from .pdf_reading import ReadingReceipt
    count = 0
    financial = snapshot.get("financial_result") or {}
    reports = [*financial.get("reports", []), *financial.get("supporting_reports", [])]
    originals = {document.id: document for document in archive.documents(ids=[row["document_id"]
        for row in reports if row.get("business_segments") is not None or row.get("analysis_profile") is not None])}
    for report in reports:
        profile = report.get("analysis_profile")
        if profile is not None:
            original = originals.get(report.get("document_id"))
            if original is None or report.get("source_sha256") != original.sha256:
                raise ValueError("行业适用性证明没有匹配的不可变原件")
            _replay_financial_profile_v1(report, original)
        segments = report.get("business_segments")
        if segments is None:
            continue  # Historical tasks predate business-classification analysis.
        identifier = report.get("document_id")
        if identifier not in docs or report.get("source_sha256") != docs[identifier].sha256:
            raise ValueError("业务分类分析引用的原件不属于本次财报")
        original = originals.get(identifier)
        if original is None or (original.sha256, original.text_sha256) != (docs[identifier].sha256, docs[identifier].text_sha256):
            raise ValueError("业务分类分析的冻结原文版本与所选资料不一致")
        reading = ReadingReceipt.model_validate(report["reading"])
        # Replay uses original imported metadata; task-level full-name aliases
        # are a lookup view, not a reason to rewrite the stored source identity.
        verify_financial_segments(segments, original, archive.root / "readings", reading,
                                  filing_id=report["filing_id"])
        count += 1
    return count


def _replay_financial_profile_v1(report, original):
    """Replay saved V1 witnesses, without rerunning a newer classifier."""
    from .financial_applicability import resolve_financial_profile
    profile = report.get("analysis_profile")
    if not isinstance(profile, dict) or profile.get("schema_version") != "financial-applicability-v1":
        raise ValueError("行业适用性证明结构或版本无效")
    if profile.get("kind") == "unknown":
        if profile.get("status") != "unclassified" or profile.get("evidence") != []:
            raise ValueError("未分类行业适用性记录结构无效")
        return  # A later classifier must not upgrade or invalidate this history.
    if (original.meta.kind != "disclosure" or resolve_financial_profile(report).get("kind") != "bank"):
        raise ValueError("银行行业适用性证明与本次原件不一致")
    roles = {}
    for piece in profile["evidence"]:
        page_number = piece["physical_page"]
        if not 1 <= page_number <= len(original.pages) or piece["role"] in roles:
            raise ValueError("行业适用性原文物理页或角色重复")
        page = original.pages[page_number - 1]
        start, end = piece["start_offset"], piece["end_offset"]
        if (page.number != page_number or page.status != "text" or not 0 <= start < end <= len(page.text)
                or hashlib.sha256(page.text.encode()).hexdigest() != piece["page_text_sha256"]
                or page.text[start:end] != piece["exact_text"]):
            raise ValueError("行业适用性原文片段与固定页面不一致")
        roles[piece["role"]] = (piece, page)
    heading, heading_page = roles["bank_statement"]
    def compact(text):
        return re.sub(r"\s+", "", text)
    if not re.fullmatch(r"合并(?:及|和)?(?:本行|银行|公司)?(?:资产负债表|财务状况表)", compact(heading["exact_text"])):
        raise ValueError("行业适用性缺少明确合并资产负债表标题")
    for role in ("bank_loans", "bank_deposits"):
        piece, page = roles[role]
        # A liability continuation may repeat the consolidated heading. Its
        # saved witness may follow the loan row; validate the earlier row's
        # own local heading instead of rejecting a valid fixed V1 packet.
        local_heading = any(re.search(r"合并(?:及|和)?(?:本行|银行|公司)?(?:资产负债表|财务状况表)", compact(p.text))
                            for p in original.pages[max(0, page.number - 3):page.number])
        if (abs(page.number - heading_page.number) > 2 or not local_heading or not re.match(
                r"[\s（(]*(?:[\d一二三四五六七八九十]+[)）]?\s*)?[-−－(（]?\d",
                page.text[piece["end_offset"]:piece["end_offset"] + 80])):
            raise ValueError("行业适用性贷款或存款缺少同一合并表及数字原文")
    issuer = roles.get("bank_issuer")
    if issuer:
        if "银行" not in original.meta.company or compact(issuer[0]["exact_text"]) != compact(original.meta.company):
            raise ValueError("行业适用性发行人不能对应固定原件名称")
    else:
        for role in ("bank_net_interest", "bank_net_fee"):
            piece, page = roles[role]
            if (not re.search(r"(?:合并|本行|银行).{0,8}(?:利润表|损益表)", compact(page.text))
                    or not re.search(r"\d", page.text[piece["end_offset"]:piece["end_offset"] + 80])):
                raise ValueError("行业适用性缺少银行利润表的交叉原文")


def project_financial_dimensions(report):
    """A read-only applicability view; frozen dimensions and statuses stay intact."""
    from .financial_applicability import (
        BANK_NOT_APPLICABLE_DIMENSIONS,
        not_applicable,
        resolve_financial_profile,
    )
    dimensions = report.get("dimensions") or (report.get("analysis") or {}).get("dimensions") or {}
    rows = dimensions.get("dimensions", [])
    profile = resolve_financial_profile(report)
    applicable, excluded = [], []
    for row in rows:
        if profile.get("kind") == "bank" and row.get("key") in BANK_NOT_APPLICABLE_DIMENSIONS:
            excluded.append(not_applicable(profile, row["key"], row.get("name", row["key"]),
                "银行存贷款属于核心经营活动，工业流动性、贸易周转及经营现金质量指标不直接适用；按银行专属风险和盈利指标另行分析。",
                document_id=report.get("document_id"), filing_id=report.get("filing_id")))
        else:
            applicable.append(row)
    return {"profile": profile, "dimensions": applicable, "not_applicable": excluded,
            "original_count": len(rows)}


def financial_card_not_applicable(report, card):
    """Recognise only defined industrial projections, never blanket-filter facts."""
    from .financial_applicability import (
        BANK_CASH_QUALITY_INSIGHTS,
        BANK_NOT_APPLICABLE_DIMENSIONS,
        resolve_financial_profile,
    )
    if resolve_financial_profile(report).get("kind") != "bank":
        return False
    identifier = str(card.get("id") or "")
    if any(identifier.endswith("financial-insight-" + key) for key in BANK_CASH_QUALITY_INSIGHTS):
        return True
    return (card.get("fact_type") == "financial_level" and (
        card.get("dimension_key") in BANK_NOT_APPLICABLE_DIMENSIONS
        or any(identifier.endswith("-" + key) for key in BANK_NOT_APPLICABLE_DIMENSIONS)))


def _analyze_prepared_dimensions(row, document):
    """Reuse the existing same-row arithmetic engine for newly uploaded originals.

    A validated DimensionValue already binds period, currency, scope, unit, row
    and evidence. Only supported duration metrics are projected to BoundValue;
    stock balances and unknown periods never become annual revenue inputs.
    """
    from ._financial_values import BoundValue
    from .financial_analysis import METRICS, analyze_filing
    from .financial_dimensions import DimensionValue, FinancialDimensions
    values = []
    fields = ("filing_id", "observation_id", "pdf_sha256", "metric", "raw_value", "original_decimal",
              "amount_cny", "scale", "currency", "scope", "adjustment", "row", "evidence")
    dimensions = FinancialDimensions.model_validate(row["dimensions"])
    for raw in row["dimensions"]["values"]:
        value = DimensionValue.model_validate(raw).model_dump(mode="json")
        if value["metric"] not in METRICS or value["scope"] != "consolidated" or value["temporal"] != "duration":
            continue
        kind = "annual" if value["start"].endswith("01-01") and value["end"].endswith("12-31") else (
            "half_year" if value["start"].endswith("01-01") and value["end"].endswith("06-30") else "explicit_month_interval")
        values.append(BoundValue.model_validate({**{key: value[key] for key in fields}, "value_state": "numeric",
            "interval": {"start": value["start"], "end": value["end"], "kind": kind}}))
    review = {"kind": "selected_original_source_review", "source_sha256": document.sha256,
        "document_id": document.id, "preparation": row["intake_id"], "reading": row["reading"],
        "historical_eligibility": "not_verified", "historical_review_gap": row.get("historical_review_gap", ""),
        "scope": "本次原件中的合并表同行金额核对，不宣称已经完成全量历史公告版本资格审计。"}
    receipt_id = hashlib.sha256(_json(review).encode()).hexdigest()
    return analyze_filing(tuple(values), row["filing_id"], receipt_id, review, dimensions).model_dump(mode="json")


def _financial_range_comparisons(archive, result, spec, docs, checkpoint):
    from .financial_range_analysis import build_comparison_card, build_range_plan
    from .prepared_ledger import compare_prepared_filings

    reports = result["reports"] + result.get("supporting_reports", [])
    from .workflow_compatibility import financial_limit

    plan = build_range_plan(reports, max_reports=financial_limit(spec))
    by_id = {row["document_id"]: row for row in reports}
    groups = []
    result["range_analysis"] = {**plan, "comparison_groups": groups}
    for group_index, pair in enumerate(plan["pairs"]):
        checkpoint()
        group = {**pair, "status": "unavailable"}
        groups.append(group)
        old, new = by_id[pair["old_document_id"]], by_id[pair["new_document_id"]]
        if not old.get("intake_id") or not new.get("intake_id"):
            group["error"] = "部分原件尚未具备完整原格，保留逐份阅读结果。"
            continue
        try:
            comparison = compare_prepared_filings(archive.financial_config, old["intake_id"], new["intake_id"],
                cutoff=date.fromisoformat(spec["cutoff"]))
        except ValueError as error:
            group["error"] = str(error)
            continue
        group.update(status="completed", comparison=comparison)
        for index, row in enumerate(comparison["comparisons"]):
            result["conclusions"].append(build_comparison_card(pair, comparison, row, group_index, index,
                source_sha256=docs[new["document_id"]].sha256, cutoff=spec["cutoff"]))
    for group in groups:
        if group.get("error"):
            issue = group["label"] + "：" + group["error"]
            result["range_analysis"]["gaps"].append(issue)
            result["issues"].append("期间对照未完成：" + issue)


def _is_non_financial_supporting(doc) -> bool:
    """Distinguish industry reports & IR Q&A logs from financial statements."""
    title = (getattr(getattr(doc, "meta", None), "title", "") or "").strip()
    return (
        title.startswith("〔行业研报〕")
        or "投资者关系活动记录" in title
        or "调研活动信息" in title
        or "业绩说明会" in title
    )


def financial_analysis(archive, snapshot, spec, docs, checkpoint):
    result = snapshot.setdefault("financial_result", {"schema_version": "workflow-financial-v1", "reports": [],
        "conclusions": [], "comparison": {}, "issues": []})
    range_mode = spec.get("financial_comparison_type") == "range_analysis"
    operating = range_mode or spec.get("financial_comparison_type") == "annual_interim"
    primary = spec["financial_document_ids"]
    auxiliary = [
        identifier for identifier in spec.get("supporting_document_ids", [])
        if operating and docs[identifier].meta.kind == "disclosure"
        and not _is_non_financial_supporting(docs[identifier])
    ]
    if operating:
        result["supporting_reports"] = []
    execution_order = primary + auxiliary
    if range_mode:
        from .financial_dimensions import _filing

        def by_report_period(identifier):
            filing_id = _infer_filing_id(docs[identifier], spec["company"])
            if filing_id:
                return (0 if filing_id.endswith("FY") else 1, _filing(filing_id)[1],
                        docs[identifier].meta.published_at, identifier)
            return (2, docs[identifier].meta.published_at, docs[identifier].meta.published_at, identifier)

        execution_order = sorted(execution_order, key=by_report_period)
    for identifier in execution_order:
        checkpoint()
        snapshot["stage"] = "财报阅读、原格核对、财务指标与附注分析：" + docs[identifier].meta.title
        archive._save(snapshot)
        try:
            row = _financial_document(archive, docs[identifier], spec, checkpoint)
            row.update(published_at=str(docs[identifier].meta.published_at), company=spec["company"]["name"])
            result["reports" if identifier in primary else "supporting_reports"].append(row)
            result["issues"].extend(row["issues"])
            if row.get("historical_review_gap") and row["historical_review_gap"] not in snapshot["limitations"]:
                snapshot["limitations"].append(row["historical_review_gap"])
            if identifier not in primary:
                archive._save(snapshot)
                continue
            from .research_financial_bridge import financial_cards
            cards = financial_cards(row["analysis"]) if row["analysis"] else []
            cards = [card for card in cards if not financial_card_not_applicable(row, card)]
            for dimension in project_financial_dimensions(row)["dimensions"]:
                cards.append({"id": f"dimension-{identifier}-{dimension['key']}", "title": dimension["name"],
                    "category": "possible_change", "conclusion": dimension["conclusion"],
                    "business_meaning": dimension.get("business_meaning", "按已绑定期间与原格评价财务关系，单期比率不等于跨期变化。"),
                    "status": dimension["status"], "inputs": dimension.get("inputs", []),
                    "formula": dimension.get("substituted_formula"), "gaps": dimension.get("gaps", []),
                    "fact_type": "financial_level", "dimension_key": dimension["key"]})
            for card in cards:
                card.update(document_id=identifier, filing_id=row["filing_id"], cutoff=spec["cutoff"],
                    pdf_sha256=docs[identifier].sha256)
                if len(result["reports"]) > 1:
                    card["id"] = identifier + ":" + card["id"]
                card.setdefault("scope", "列示原格与同期间算术证明；经营原因及历史版本资格分别保留边界。")
            result["conclusions"].extend(cards)
        except ModelFailure:
            raise
        except Exception as error:
            result["issues"].append(f"{docs[identifier].meta.title}：{type(error).__name__}: {error}")
        archive._save(snapshot)
    if not operating and len(result["reports"]) == 2 and all(r.get("intake_id") for r in result["reports"]):
        from .prepared_ledger import compare_prepared_filings
        a, b = sorted(result["reports"], key=lambda row: (row.get("filing_id") or "", docs[row["document_id"]].meta.published_at))
        try:
            result["comparison"] = compare_prepared_filings(archive.financial_config, a["intake_id"], b["intake_id"],
                cutoff=date.fromisoformat(spec["cutoff"]))
            for index, row in enumerate(result["comparison"]["comparisons"]):
                result["conclusions"].append({"id": "selected-comparison-" + str(index), "title": row["metric"],
                    "category": comparison_category(row),
                    "conclusion": row["conclusion"], "business_meaning": row["economic_comparability"],
                    "comparison": row, "fact_type": "selected_financial_comparison", "status": row["status"],
                    "filing_id": b["filing_id"], "document_id": b["document_id"], "cutoff": spec["cutoff"],
                    "pdf_sha256": docs[b["document_id"]].sha256, "scope": result["comparison"]["scope"],
                    "values": [row[side] for side in ("old", "new") if row.get(side)],
                    "calculations": [{"formula": row.get("formula"), "difference_cny": row.get("difference_cny"),
                        "change_pct": row.get("change_pct")}], "limitations": [row["economic_comparability"]]})
        except ValueError as error:
            result["issues"].append("所选双财报无法直接比较：" + str(error))
    if range_mode:
        _financial_range_comparisons(archive, result, spec, docs, checkpoint)
    if operating:
        from .financial_operating_trends import analyze_operating_trends
        result["period_analysis"] = analyze_operating_trends(
            result["reports"] + result["supporting_reports"], spec["cutoff"],
            policy="range_analysis" if range_mode else "annual_interim")
        result["conclusions"].extend(result["period_analysis"]["cards"])
        if not result["period_analysis"]["cards"] and not range_mode:
            result["issues"].append("年度与季度原件已读取，但尚无足够的同口径原格形成经营结论；请查看具体期间与指标缺口。")
        snapshot["limitations"].append("按已选日期范围组织财报分析：全年金额与季度累计金额不直接计算同比；季节性只按实际取得的完整年度样本判断。"
            if range_mode else "年度与季度综合经营分析：全年金额与季度累计金额不直接计算同比；季节性只按实际取得的完整年度样本判断。")
    snapshot["stages"]["financial"] = "partial" if result["issues"] else "completed"
    snapshot["errors"].extend("财报分析：" + issue for issue in result["issues"])
    # Use the same immutable financial proof and existing fact registry downstream.
    from .research_financial_bridge import _encoded, _publish
    bundle = {"schema_version": "research-financial-v1", "reports": [], "conclusions": result["conclusions"],
        "issues": result["issues"], "status": snapshot["stages"]["financial"], "supplemental_reports": [], "quarterly_facts": []}
    for row in result["reports"] + result.get("supporting_reports", []):
        analysis = copy.deepcopy(row["analysis"] or {"comparisons": []})
        if row["dimensions"]:
            analysis["dimensions"] = row["dimensions"]
        document = docs[row["document_id"]]
        bundle["reports"].append({"filing_document_id": document.id, "filing_id": row["filing_id"],
            "pdf_sha256": document.sha256, "analysis": analysis, "extended": {}, "attachments": [],
            "available_before": [identifier for identifier in spec["report_document_ids"]
                if document.meta.published_at < docs[identifier].meta.published_at],
            "cutoff": spec["cutoff"], "side": "selected"})
    bundle["proof"] = _publish(archive.root, _encoded(bundle))
    snapshot["financial_analysis"] = bundle


def task_documents(snapshot, docs):
    """Canonicalize an explicitly selected issuer identity in memory only.

    Stored metadata/source versions are untouched; replay applies the same exact
    full-name/short-name mapping. No substring or fuzzy company match is used.
    """
    from .workflow_compatibility import validate_marker

    validate_marker(snapshot.get("analysis_spec") or {})
    company = snapshot.get("company") or {}
    if not snapshot.get("analysis_spec") or not isinstance(company, dict):
        return docs
    aliases = {company.get("name"), company.get("short_name")} - {None, ""}
    return {key: doc.model_copy(update={"meta": doc.meta.model_copy(update={"company": company["name"]})})
            if doc.meta.company in aliases else doc for key, doc in docs.items()}


def _eligible_documents(archive, spec, selected):
    """Freeze evidence candidates on submission cutoff and per-report publication dates."""
    reports = [selected[key] for key in spec["report_document_ids"]]
    if not reports:
        return selected
    # Only explicitly selected originals participate. Later financial reports may
    # be read on their own, but search/registry still exclude them per report date.
    return dict(selected)


def single_research(archive, snapshot, spec, docs, deadline):
    from .critical_topics import build_critical_disclosure_review, observe_current_topics
    from .fact_registry import attach_fact_checks
    from .shared_evidence import attach_shared_evidence
    document = docs[spec["report_document_ids"][0]]
    snapshot["critical_topic_review"] = build_critical_disclosure_review([document])
    snapshot["stage"] = "单篇研报：抽取观点、依据及重要主题"
    snapshot.setdefault("single_report_result", {"document_id": document.id, "findings": [],
        "important_topics": observe_current_topics(document), "groups": {"verified_fact": [], "possible_judgment": []},
        "scope": "单篇解读仅区分已核实事实与可能判断；没有第二份报告，不生成观点前后变化。"})
    archive._save(snapshot)
    if spec.get("finding_id"):
        return _revise_single(archive, snapshot, spec, docs, document, deadline)
    points = archive._extract(document, snapshot, deadline)
    snapshot["extractions"] = {document.id: points}
    for index, point in enumerate(points):
        snapshot["findings"].append({"id": f"f{index+1}", "kind": "single", "old": None, "new": point,
            "quotes": [point["verified_quote"]], "number": {}, "questions": [], "evidence": [],
            "explanation": point["statement"], "verification": "quoted", "review_status": "unreviewed"})
    archive._save(snapshot)
    archive._assess(snapshot["findings"], document, document, docs, snapshot, deadline)
    if isinstance(archive.provider, CLI_PROVIDERS):
        archive._review_charts(document, document, snapshot, deadline, docs)
    attach_fact_checks(snapshot, docs)
    attach_shared_evidence(snapshot, docs)
    finalize_single(snapshot)


def _revise_single(archive, snapshot, spec, docs, document, deadline):
    from .domain import Revision, verify_quote
    from .fact_registry import attach_fact_checks
    from .shared_evidence import attach_shared_evidence
    parent = archive.replay(spec["parent"])
    snapshot["findings"] = copy.deepcopy(parent["findings"])
    snapshot["coverage"] = copy.deepcopy(parent["coverage"])
    snapshot["chart_review"] = copy.deepcopy(parent.get("chart_review", {}))
    snapshot["parent_errors"] = list(parent.get("errors", []))
    snapshot["errors"] = list(dict.fromkeys([*snapshot.get("errors", []), *[error for error in parent.get("errors", [])
        if not error.startswith(spec["finding_id"] + " ") and not error.startswith(spec["finding_id"] + "/")]]))
    snapshot["limitations"] = list(dict.fromkeys([*snapshot.get("limitations", []), *parent.get("limitations", []),
        "本修订仅重新核验所选观点；其他材料的读取、图表及证据缺口继续保留，完整重试可另建分析。 "]))
    selected = next(row for row in snapshot["findings"] if row["id"] == spec["finding_id"])
    previous = copy.deepcopy(selected)
    pages = {document.id: [{"page": p.number, "text": p.text, "location": p.location}
        for p in document.pages if p.status == "text" and (p.number in snapshot["coverage"][document.id]["pages_sent"]
            or p.number == previous["new"]["quote"]["page"])]}
    revised = archive._call(snapshot, "revise", {"current": previous, "correction": spec["correction"],
        "old_document_id": None, "new_document_id": document.id, "pages": pages, "coverage": snapshot["coverage"],
        "analysis_mode": "single_report", "instruction": "仅复核单篇观点；old必须为null，不得制造前后变化。"}, Revision, deadline)
    if revised.old is not None or revised.new is None or revised.new.quote.document_id != document.id:
        raise ValueError("单篇纠正必须仅保留该篇研报的观点，不能制造旧研报或前后变化")
    supplied = next((p["text"] for p in pages[document.id] if p["page"] == revised.new.quote.page), "")
    if revised.new.quote.text not in supplied:
        raise ValueError("纠正引文不在本次提供的原文中")
    point = archive._ground(revised.new, document, snapshot)
    value = point.model_dump(mode="json")
    value["verified_quote"] = verify_quote(point.quote, docs).model_dump(mode="json")
    selected.update(previous_version=previous, correction=spec["correction"], old=None, new=value, kind="single",
        quotes=[value["verified_quote"]], evidence=[], questions=revised.questions, explanation=revised.explanation,
        review_status="evidence_pending")
    archive._assess([selected], document, document, docs, snapshot, deadline)
    attach_fact_checks(snapshot, docs)
    attach_shared_evidence(snapshot, docs)
    selected["review_status"] = "reassessed"
    finalize_single(snapshot)


def finalize_single(snapshot):
    result = snapshot.get("single_report_result")
    if result is None:
        return
    _finalize_report_findings(snapshot, result, "单篇研报，无前后比较。")


def _finalize_report_findings(snapshot, result, comparison_note):
    result["groups"] = {"verified_fact": [], "possible_judgment": []}
    result["findings"] = snapshot["findings"]
    for finding in snapshot["findings"]:
        point = finding.get("new") or {}
        claim = point.get("claim", {})
        evidence = finding["evidence"]
        if not evidence:
            evidence.append({"side": "new", "status": "insufficient", "explanation": "本条依据核查未完成。",
                "citations": [], "follow_up": []})
        supported = claim.get("kind") == "fact" and all(e["status"] == "supports" for e in evidence)
        # A numeric component does not prove the forecast, cause, or remaining sentence.
        if any(e.get("fact_reuse", {}).get("unproven_components") for e in evidence):
            supported = False
        if finding.get("source_identity", {}).get("status") == "page_identity_unresolved":
            supported = False
        finding["category"] = "verified_fact" if supported else "possible_judgment"
        finding["conclusion"] = {"comparison": comparison_note, "statement": point.get("statement", ""),
            "evidence": "已取得本条事实依据。" if supported else "保留原文判断及其尚未闭合的依据。"}
        result["groups"][finding["category"]].append(finding["id"])


def finalize_collection(snapshot):
    result = snapshot.get("research_collection_result")
    if result is not None:
        _finalize_report_findings(snapshot, result, "多篇研报分别保留观点身份；机构间差异不称为前后变化。")


def collection_research(archive, snapshot, spec, docs, deadline):
    """Extract each original first, then assess with that report's own cutoff."""
    from .critical_topics import build_critical_disclosure_review, observe_current_topics
    from .fact_registry import attach_fact_checks
    from .shared_evidence import attach_shared_evidence
    reports = [docs[key] for key in spec["report_document_ids"]]
    snapshot["critical_topic_review"] = build_critical_disclosure_review(reports)
    result = snapshot.setdefault("research_collection_result", {"document_ids": spec["report_document_ids"],
        "findings": [], "groups": {}, "important_topics": {}, "reports": [],
        "scope": "按每篇研报的机构、发表日及原文分别分析，再综合同口径认识与分歧；所选机构不代表全市场。"})
    result["reports"] = [{"document_id": document.id, "institution": document.meta.institution,
        "title": document.meta.title, "published_at": str(document.meta.published_at)} for document in reports]
    result["important_topics"] = {document.id: observe_current_topics(document) for document in reports}
    archive._save(snapshot)
    if spec.get("finding_id"):
        parent = archive.replay(spec["parent"])
        selected = next(finding for finding in parent["findings"] if finding["id"] == spec["finding_id"])
        source_id = (selected.get("new") or {}).get("verified_quote", {}).get("document_id") or (
            (selected.get("new") or {}).get("quote") or {}).get("document_id")
        if source_id not in spec["report_document_ids"]:
            raise ValueError("纠正对象不属于本次所选研报")
        snapshot["extractions"] = copy.deepcopy(parent.get("extractions", {}))
        _revise_single(archive, snapshot, spec, docs, docs[source_id], deadline)
        finalize_collection(snapshot)
        return
    snapshot.setdefault("extractions", {})
    report_by_finding = {}
    for report_index, document in enumerate(reports, 1):
        archive._checkpoint(snapshot, deadline)
        snapshot["stage"] = f"多篇研报：读取第{report_index}/{len(reports)}份 · {document.meta.institution}"
        archive._save(snapshot)
        try:
            points = archive._extract(document, snapshot, deadline)
        except ModelFailure as error:
            if error.status == "cancelled" or time.monotonic() >= deadline:
                raise
            snapshot["errors"].append(f"{document.meta.institution}《{document.meta.title}》观点抽取未完成：{error}")
            continue
        except ValueError as error:
            snapshot["errors"].append(f"{document.meta.institution}《{document.meta.title}》：{error}")
            continue
        snapshot["extractions"][document.id] = points
        for point_index, point in enumerate(points, 1):
            finding = {"id": f"r{report_index}-f{point_index}", "kind": "single", "old": None, "new": point,
                "origin_document_id": document.id, "quotes": [point["verified_quote"]], "number": {},
                "questions": [], "evidence": [], "explanation": point["statement"],
                "verification": "quoted", "review_status": "unreviewed"}
            snapshot["findings"].append(finding)
            report_by_finding[finding["id"]] = document
        archive._save(snapshot)
    if not snapshot["findings"]:
        raise ValueError("本次所选研报尚无通过原文校验的观点，已保留逐篇读取范围")
    # Round-robin claims so an early report cannot consume every assessment slot.
    groups = [[finding for finding in snapshot["findings"] if finding["origin_document_id"] == document.id] for document in reports]
    assessment_order = [group[index] for index in range(max(map(len, groups), default=0)) for group in groups if len(group) > index]
    if isinstance(archive.provider, CLI_PROVIDERS):
        ordered = sorted(reports, key=lambda document: document.meta.published_at, reverse=True)
        archive._review_charts(ordered[0], ordered[0], snapshot, deadline, docs, report_documents=ordered)
    archive._assess(assessment_order, reports[0], reports[0], docs, snapshot, deadline,
        report_documents=report_by_finding)
    attach_fact_checks(snapshot, docs)
    attach_shared_evidence(snapshot, docs)
    finalize_collection(snapshot)


def enrich_analysis(snapshot, docs):
    """Publish versioned, source-derived interpretations inside this new task."""
    from .research_source_identity import restrict_research_findings
    restrict_research_findings(snapshot)
    if snapshot.get("financial_result"):
        from .financial_interpretation import build_financial_interpretation
        snapshot["financial_interpretation"] = build_financial_interpretation(snapshot["financial_result"])
    if (snapshot.get("analysis_spec") or {}).get("report_document_ids"):
        from .research_synthesis import build_research_synthesis
        snapshot["research_synthesis"] = build_research_synthesis(snapshot, docs)


def cross_validation(snapshot, docs):
    rows = []
    for finding in snapshot.get("findings", []):
        for assessment in finding.get("evidence", []):
            side = assessment["side"]
            point = finding.get(side)
            if not point:
                continue
            claim = point.get("claim", {})
            reused = assessment.get("fact_reuse", {})
            status = {"supports": "consistent", "conflicts": "conflict"}.get(assessment["status"], "insufficient")
            component_status = status
            if status == "consistent" and reused.get("unproven_components"):
                status = "insufficient"
            if claim.get("kind") in {"forecast", "rating", "business_judgment", "risk"}:
                # An actual amount can support an assumption, never future realization.
                meaning = "评价的是既有事实对原文判断的支撑；预测实现、原因及投资收益不能由历史金额直接证明。"
            else:
                meaning = "一致仅限引文及已核对期间、口径与数值；经营原因仍需相应事实。"
            report_id = ((point.get("verified_quote") or point.get("quote")) or {}).get("document_id")
            report = docs.get(report_id)
            rows.append({"finding_id": finding["id"], "side": side, "status": status,
                "report_document_id": report_id, "institution": getattr(report.meta, "institution", "") if report else "",
                "report_title": getattr(report.meta, "title", "") if report else "", "claim_kind": claim.get("kind"),
                "claim_metric": claim.get("metric"), "claim_period": claim.get("period"),
                "claim_measure": claim.get("measure"), "report_quote": point.get("verified_quote") or point.get("quote"),
                "component_status": component_status,
                "conclusion": assessment["explanation"], "business_meaning": meaning,
                "statement": point.get("statement", ""), "fact_ids": reused.get("fact_ids", []),
                "citations": assessment.get("citations", []), "remaining": reused.get("unproven_components", []),
                "report_cutoff": str(report.meta.published_at) if report else "未记录"})
    return {"schema_version": "workflow-cross-validation-v1", "rows": rows,
        "counts": {status: sum(row["status"] == status for row in rows) for status in ("consistent", "conflict", "insufficient")},
        "scope": "每条证据遵守该篇研报发表日前的历史边界；一致、冲突与未决按条列示，不将零冲突解释为全部准确。"}


def work(archive, identifier, spec):
    snapshot = archive.read(identifier)
    started = time.monotonic()
    # Freeze one task-wide deadline; later financial/research steps share its
    # remaining time rather than starting a new allowance at every stage.
    deadline = started + snapshot.get("timeout_seconds", archive.timeout)
    docs = {}
    rebuilt_legacy_financial = False
    def checkpoint():
        return archive._checkpoint(snapshot, deadline)
    try:
        checkpoint()
        all_docs = {d.id: d for d in archive.documents(ids=spec["source_versions"])}
        selected = {key: all_docs[key] for key in spec["source_versions"]}
        for key, document in selected.items():
            if spec["source_versions"][key] != {"sha256": document.sha256, "text_sha256": document.text_sha256, "parser": document.parser}:
                raise ValueError("所选材料版本与提交时不符")
        docs = _eligible_documents(archive, spec, selected)
        snapshot["source_ids"] = list(docs)
        for document in docs.values():
            archive._check_source(document, identifier)
        if spec["report_document_ids"]:
            from .research_source_identity import build_source_identity_review
            snapshot["research_source_identity_review"] = build_source_identity_review(docs, spec["report_document_ids"])
        snapshot["status"] = "running"
        archive._save(snapshot)
        if spec.get("finding_id"):
            parent = archive.replay(spec["parent"])
            snapshot["stages"] = copy.deepcopy(parent.get("stages", {}))
            from .workflow_compatibility import needs_financial_rebuild
            rebuilt_legacy_financial = needs_financial_rebuild(spec, parent)
            if rebuilt_legacy_financial:
                # A legacy auto task did not have a range/quarter proof. Rebuild
                # deterministic financial evidence in this new child instead of
                # relabelling its parent's result or weakening replay checks.
                financial_analysis(archive, snapshot, spec, docs, checkpoint)
                snapshot["limitations"].append("本次修订按冻结原选材重新生成财务期间与分组证明；未新增资料或扩大模型调用额度。")
            else:
                for key in ("financial_result", "financial_analysis"):
                    if key in parent:
                        snapshot[key] = copy.deepcopy(parent[key])
            archive._save(snapshot)
        elif spec["financial_document_ids"]:
            financial_analysis(archive, snapshot, spec, docs, checkpoint)
            archive._save(snapshot)
        if spec["report_document_ids"]:
            if not spec.get("finding_id") or rebuilt_legacy_financial:
                from .chart_financial_sources import prepare_chart_financial_sources
                prepare_chart_financial_sources(archive, snapshot, spec, docs, checkpoint)
            docs = task_documents(snapshot, docs)
            archive._save(snapshot)
            checkpoint()
            if spec.get("research_submode") == "synthesis":
                collection_research(archive, snapshot, spec, docs, deadline)
                snapshot["stages"]["research"] = "partial" if snapshot["errors"] else "completed"
            elif len(spec["report_document_ids"]) == 2:
                stage_spec = {"old_id": spec["report_document_ids"][0], "new_id": spec["report_document_ids"][1],
                    "workflow": True, "skip_financial": True, "evidence_ids": list(docs), "deadline": deadline}
                if spec.get("finding_id"):
                    stage_spec.update(parent=spec["parent"], finding_id=spec["finding_id"], correction=spec["correction"])
                archive._work(identifier, stage_spec)
                snapshot = archive.read(identifier)
                snapshot["stages"]["research"] = snapshot.get("research_stage_status", snapshot["status"])
                if snapshot["stages"]["research"] == "cancelled":
                    raise ModelFailure("cancelled", "用户取消了任务")
                snapshot["status"] = "running"
                archive._save(snapshot)
            else:
                single_research(archive, snapshot, spec, docs, deadline)
                snapshot["stages"]["research"] = "partial" if snapshot["errors"] else "completed"
        if rebuilt_legacy_financial:
            # Keep the parent's visual observations, then recalculate only their
            # deterministic ties to the child's freshly frozen financial proof.
            review = snapshot.get("chart_review", {})
            if review.get("grounding", {}).get("schema_version") == "chart-grounding-v1":
                from .chart_grounding import ground_chart_review
                from .chart_value_inference import build_chart_value_readouts
                snapshot["chart_review"] = ground_chart_review(review, snapshot["financial_analysis"], docs)
                snapshot["chart_review"]["value_readouts"] = build_chart_value_readouts(snapshot["financial_analysis"], docs)
            from .fact_registry import attach_fact_checks
            from .shared_evidence import attach_shared_evidence
            attach_fact_checks(snapshot, docs)
            attach_shared_evidence(snapshot, docs)
        enrich_analysis(snapshot, docs)
        if spec["mode"] == "comprehensive":
            snapshot["stage"] = "汇总财报事实与研报观点的交叉验证"
            snapshot["cross_validation"] = cross_validation(snapshot, docs)
            from .comprehensive_interpretation import build_comprehensive_interpretation
            snapshot["comprehensive_interpretation"] = build_comprehensive_interpretation(snapshot, docs)
            snapshot["stages"]["cross_validation"] = "completed"
        snapshot["status"] = "partial" if snapshot["errors"] else "completed"
        snapshot["stage"] = "本次分析完成，结果与复核已独立归档"
    except ModelFailure as error:
        snapshot["status"] = "cancelled" if error.status == "cancelled" else "partial" if (
            snapshot.get("financial_result") or snapshot.get("findings") or snapshot.get("single_report_result")) else "failed"
        snapshot["errors"].append(f"{error.status}: {error}")
        snapshot["stage"] = "已保留完成部分，可从当前记录重新核对"
    except Exception as error:
        snapshot["status"] = "partial" if snapshot.get("financial_result") or snapshot.get("findings") else "failed"
        snapshot["errors"].append(f"{type(error).__name__}: {error}")
        snapshot["stage"] = "流程部分未完成，已有结果仍保留"
    finally:
        from .research_source_identity import restrict_research_findings
        restrict_research_findings(snapshot)
        finalize_single(snapshot)
        finalize_collection(snapshot)
        try:
            if (snapshot.get("financial_result") and not snapshot.get("financial_interpretation")) or (
                    spec.get("report_document_ids") and not snapshot.get("research_synthesis") and docs):
                enrich_analysis(snapshot, docs)
        except Exception as error:
            snapshot["errors"].append("综合关系整理未完成：" + str(error))
            if snapshot["status"] == "completed":
                snapshot["status"] = "partial"
        from .chart_coverage import build_chart_coverage
        snapshot["chart_coverage"] = build_chart_coverage(snapshot.get("chart_review", {}))
        if spec["mode"] == "comprehensive" and not snapshot.get("cross_validation") and docs:
            snapshot["cross_validation"] = cross_validation(snapshot, docs)
        if spec["mode"] == "comprehensive" and not snapshot.get("comprehensive_interpretation"):
            try:
                from .comprehensive_interpretation import build_comprehensive_interpretation
                snapshot["comprehensive_interpretation"] = build_comprehensive_interpretation(snapshot, docs)
            except Exception as error:
                snapshot["errors"].append("综合结论整理未完成：" + str(error))
                if snapshot["status"] == "completed":
                    snapshot["status"] = "partial"
        if snapshot.get("financial_result") and not snapshot.get("result_groups"):
            cards = snapshot["financial_result"]["conclusions"]
            snapshot["result_groups"] = {key: [row for row in cards if row.get("category") == key]
                for key in ("confirmed_change", "possible_change", "unchanged")}
        try:
            attach_modern_research_layers(archive, snapshot, docs)
        except Exception as error:
            snapshot.setdefault("limitations", []).append(f"新版两年复盘／机构回看层生成跳过：{error}")
        snapshot.pop("investment_research", None)
        snapshot["elapsed_seconds"] = round(time.monotonic() - started, 3)
        snapshot["finished_at"] = _now()
        archive._save(snapshot)


def _parent_period_snapshots(parent_snapshot: dict) -> list:
    """Reconstruct prior PeriodFinancialSnapshot descriptors from a parent snapshot for incremental diffing."""
    from .two_year_financial_review import (
        PeriodFinancialSnapshot,
        period_snapshots_from_financial_result,
    )

    by_period: dict[str, PeriodFinancialSnapshot] = {}
    for ps in period_snapshots_from_financial_result(parent_snapshot):
        by_period[ps.period] = ps

    sources_meta = parent_snapshot.get("sources") or {}
    spec = parent_snapshot.get("analysis_spec") or {}
    disclosure_ids = set(spec.get("financial_document_ids") or []) | set(spec.get("supporting_document_ids") or [])
    for anchor in (parent_snapshot.get("evidence_anchors_index") or {}).values():
        if not isinstance(anchor, dict):
            continue
        period = str(anchor.get("report_period") or "").strip()
        doc_id = str(anchor.get("document_id") or "").strip()
        if not period or period == "未知期" or period in by_period:
            continue
        if disclosure_ids and doc_id and doc_id not in disclosure_ids:
            continue
        sha = str(anchor.get("source_sha256") or (sources_meta.get(doc_id) or {}).get("sha256") or "")
        pub = str((sources_meta.get(doc_id) or {}).get("published_at") or "")
        by_period[period] = PeriodFinancialSnapshot(
            period=period,
            published_at=pub,
            document_id=doc_id,
            source_sha256=sha,
        )

    prior_review = parent_snapshot.get("two_year_financial_review") or {}
    for period in prior_review.get("periods_covered") or []:
        if period and period not in by_period:
            by_period[str(period)] = PeriodFinancialSnapshot(period=str(period))

    return list(by_period.values())


def _review_generator(generator_type, *, provider, cache, spec):
    """Give the run's private router the same override for full and incremental writing."""
    generator = generator_type(cache=cache, provider=provider)
    effort = spec.get("reasoning_effort")
    if cache is not None and effort in {"low", "medium", "high"}:
        from .model_optimization import TieredModelRouter
        generator.router = TieredModelRouter(cache, light_effort=effort, strong_effort=effort)
    return generator


def attach_modern_research_layers(
    archive,
    snapshot: dict,
    docs: dict | None = None,
    *,
    use_ai: bool | None = None,
) -> None:
    """Persist Step-3 evidence anchors, Step-5 two-year review, and Step-6 broker lookback into snapshot.

    Uses already-frozen reading packets (0 extra PDF parsing). When ``use_ai`` is False
    (the default unless opted in via ``spec['use_ai_modern_layers']`` or argument), incurs
    0 extra model calls. When ``parent`` is present on the snapshot/spec, reuses unaffected
    prior periods and judgments via Step 4's incremental update engines.
    """
    from .broker_thesis_tracker import (
        BrokerThesisLookbackReport,
        BrokerThesisTracker,
        broker_claims_from_evidence_bundle,
        broker_claims_from_snapshot,
        extract_broker_risks_from_document,
    )
    from .pdf_evidence_pipeline import build_evidence_bundle_from_reading
    from .two_year_financial_review import (
        PeriodFinancialSnapshot,
        TwoYearFinancialReview,
        TwoYearFinancialReviewGenerator,
        period_snapshot_from_evidence_bundle,
        period_snapshots_from_financial_result,
    )

    spec = snapshot.get("analysis_spec") or {}
    mode = spec.get("mode") or snapshot.get("mode") or ""
    raw_provider = provider_for_spec(getattr(archive, "provider", None), spec)
    if use_ai is not None:
        effective_use_ai = bool(use_ai)
    elif "use_ai_modern_layers" in spec:
        effective_use_ai = bool(spec["use_ai_modern_layers"])
    else:
        effective_use_ai = isinstance(raw_provider, CLI_PROVIDERS) and not bool(
            os.environ.get("PYTEST_CURRENT_TEST")
        )
    company_info = spec.get("company") or snapshot.get("company") or {}
    company_name = (
        company_info.get("name") or company_info.get("short_name")
        if isinstance(company_info, dict) else str(company_info or "目标公司")
    ) or "目标公司"
    stock_code = str(company_info.get("code") or "") if isinstance(company_info, dict) else ""
    cutoff = str(spec.get("cutoff") or snapshot.get("cutoff") or "")

    cache = None
    if archive is not None and hasattr(archive, "_model_cache"):
        try:
            cache = archive._model_cache()
        except Exception:
            cache = None
    provider = raw_provider if effective_use_ai else None
    calls_dir = (
        Path(archive.root) / "modern-review-calls"
        if archive is not None and hasattr(archive, "root")
        else None
    )

    parent_snapshot: dict | None = None
    parent_id = spec.get("parent") or snapshot.get("parent")
    if parent_id and archive is not None and hasattr(archive, "read"):
        try:
            candidate_parent = archive.read(parent_id)
            if isinstance(candidate_parent, dict):
                parent_snapshot = candidate_parent
        except Exception:
            parent_snapshot = None
    parent_periods = _parent_period_snapshots(parent_snapshot) if parent_snapshot is not None else []
    run_id = str(snapshot.get("id") or "modern-run")

    docs_map = docs or {}
    reading_dir = Path(archive.root) / "readings" if archive is not None and hasattr(archive, "root") else None
    doc_ids = list(dict.fromkeys([
        *(spec.get("financial_document_ids") or []),
        *(spec.get("supporting_document_ids") or []),
        *(spec.get("report_document_ids") or []),
    ]))

    anchor_index: dict[str, dict] = dict(snapshot.get("evidence_anchors_index") or {})
    bundle_periods: dict[str, PeriodFinancialSnapshot] = {}
    bundle_claims = []
    bundle_risks: list[tuple[str, str]] = []

    report_id_set = set(spec.get("report_document_ids") or [])
    aliases = (company_info.get("short_name") or "",) if isinstance(company_info, dict) else ()
    cover_texts = {
        key: str(doc.pages[0].text or "")[:250]
        for key, doc in docs_map.items() if key in report_id_set and getattr(doc, "pages", ())
    }
    if archive is not None and reading_dir is not None and reading_dir.is_dir():
        for doc_id in doc_ids:
            doc = docs_map.get(doc_id)
            if doc is None or getattr(doc, "format", "pdf") != "pdf":
                continue
            try:
                receipt = archive.reading_record(doc_id)
            except Exception:
                receipt = None
            if receipt is None:
                continue
            try:
                bundle = build_evidence_bundle_from_reading(
                    doc,
                    receipt,
                    reading_dir,
                    stock_code=stock_code,
                    use_docling=False,
                    auto_review=True,
                    use_review_subagent=False,
                )
            except Exception:
                continue
            for anchor in bundle.anchors:
                bbox = (
                    list(anchor.table_coord.bbox)
                    if anchor.table_coord is not None
                    else list(anchor.text_span.bbox)
                    if anchor.text_span is not None and anchor.text_span.bbox is not None
                    else None
                )
                anchor_index[anchor.click_target] = {
                    "anchor_id": anchor.anchor_id,
                    "document_id": anchor.original.document_id,
                    "source_sha256": anchor.original.source_sha256,
                    "title": anchor.original.title,
                    "report_period": anchor.original.report_period,
                    "physical_page": anchor.physical_page,
                    "label": anchor.label,
                    "anchor_kind": anchor.anchor_kind,
                    "exact_text": anchor.exact_text[:400],
                    "bbox": bbox,
                    "table_index": anchor.table_coord.table_index if anchor.table_coord is not None else None,
                    "row": anchor.table_coord.row if anchor.table_coord is not None else None,
                    "col": anchor.table_coord.col if anchor.table_coord is not None else None,
                    "start": anchor.text_span.start if anchor.text_span is not None else None,
                    "end": anchor.text_span.end if anchor.text_span is not None else None,
                }
            if doc.meta.kind == "disclosure" and not _is_non_financial_supporting(doc):
                psnap = period_snapshot_from_evidence_bundle(bundle)
                if psnap.period and psnap.period != "未知期":
                    bundle_periods[psnap.period] = psnap
            elif doc.meta.kind == "report" and doc_id in report_id_set:
                from .company_claim_scope import classify_claim_scope

                if getattr(doc.meta, "date_conflict", False) or (cutoff and str(doc.meta.published_at)[:10] > cutoff):
                    continue
                inst = doc.meta.institution or ""
                cover = cover_texts.get(doc_id, "")
                bundle_claims.extend(broker_claims_from_evidence_bundle(
                    bundle, institution=inst, cover_text=cover, aliases=aliases,
                ))
                for issuer, risk in extract_broker_risks_from_document(doc, institution=inst):
                    scope, _ = classify_claim_scope(
                        company_name, stock_code, title=doc.meta.title, cover_text=cover, quote_text=risk, aliases=aliases,
                    )
                    if scope == "target":
                        bundle_risks.append((issuer, risk))

    if anchor_index:
        snapshot["evidence_anchors_index"] = anchor_index

    # Merge financial_result periods with Step-3 bundle periods (preserving all verified numbers & anchors)
    merged_by_period: dict[str, PeriodFinancialSnapshot] = {}
    for ps in period_snapshots_from_financial_result(snapshot):
        merged_by_period[ps.period] = ps
    for per, bs in bundle_periods.items():
        prev = merged_by_period.get(per)
        if prev is None:
            merged_by_period[per] = bs
        elif ((prev.document_id and bs.document_id and prev.document_id != bs.document_id)
              or (prev.source_sha256 and bs.source_sha256 and prev.source_sha256 != bs.source_sha256)):
            # A later correction must never be backdated to the first filing.
            continue
        else:
            merged_by_period[per] = prev.model_copy(update={
                "published_at": prev.published_at or bs.published_at,
                "document_id": prev.document_id or bs.document_id,
                "source_sha256": prev.source_sha256 or bs.source_sha256,
                "revenue_cny": prev.revenue_cny if prev.revenue_cny is not None else bs.revenue_cny,
                "cost_of_sales_cny": (
                    prev.cost_of_sales_cny if prev.cost_of_sales_cny is not None else bs.cost_of_sales_cny
                ),
                "parent_profit_cny": prev.parent_profit_cny if prev.parent_profit_cny is not None else bs.parent_profit_cny,
                "parent_profit_ex_nonrecurring_cny": (
                    prev.parent_profit_ex_nonrecurring_cny
                    if prev.parent_profit_ex_nonrecurring_cny is not None
                    else bs.parent_profit_ex_nonrecurring_cny
                ),
                "operating_cash_flow_cny": (
                    prev.operating_cash_flow_cny
                    if prev.operating_cash_flow_cny is not None
                    else bs.operating_cash_flow_cny
                ),
                "capex_cny": prev.capex_cny if prev.capex_cny is not None else bs.capex_cny,
                "shareholders_equity_cny": (
                    prev.shareholders_equity_cny
                    if prev.shareholders_equity_cny is not None
                    else bs.shareholders_equity_cny
                ),
                "total_shares": prev.total_shares if prev.total_shares is not None else bs.total_shares,
                "gross_margin_pct": prev.gross_margin_pct if prev.gross_margin_pct is not None else bs.gross_margin_pct,
                "segments": prev.segments or bs.segments,
                "management_quotes": prev.management_quotes or bs.management_quotes,
                "evidence_anchors": prev.evidence_anchors or bs.evidence_anchors,
            })
    merged_periods = list(merged_by_period.values())

    if mode in {"financial", "comprehensive"} and merged_periods:
        review_gen = _review_generator(TwoYearFinancialReviewGenerator, cache=cache, provider=provider, spec=spec)
        parent_review = None
        if parent_snapshot is not None and isinstance(parent_snapshot.get("two_year_financial_review"), dict):
            try:
                parent_review = TwoYearFinancialReview.model_validate(parent_snapshot["two_year_financial_review"])
            except Exception:
                parent_review = None

        def _run_two_year(ai_flag: bool):
            if parent_review is not None and parent_periods:
                return review_gen.update_with_new_quarter(
                    f"{run_id}:two_year_review",
                    company_name,
                    parent_periods,
                    merged_periods,
                    parent_review,
                    stock_code=stock_code,
                    use_ai=ai_flag,
                    output_dir=calls_dir,
                )
            return review_gen.generate(
                company_name,
                merged_periods,
                stock_code=stock_code,
                use_ai=ai_flag,
                output_dir=calls_dir,
            )

        try:
            review = _run_two_year(effective_use_ai)
        except Exception as exc:
            if not effective_use_ai:
                raise
            review = _run_two_year(False)
            review = review.model_copy(
                update={"uncertainties": (*review.uncertainties, f"AI 经营复盘润色已回退为确定性基线：{exc}")}
            )
        snapshot["two_year_financial_review"] = review.model_dump(mode="json")

    if mode in {"research", "comprehensive"}:
        from .company_claim_scope import classify_claim_scope

        snap_claims = [
            c for c in broker_claims_from_snapshot(snapshot, cover_texts=cover_texts)
            if not report_id_set or c.document_id in report_id_set
        ]
        dedup_claims = {c.claim_id: c for c in snap_claims}
        for c in bundle_claims:
            # Merge the same forecast extracted twice, never collapse two reports
            # from one institution on the same day before issuer screening.
            exists_same = any(
                ex.document_id == c.document_id
                and ex.subject == c.subject
                and ex.institution == c.institution
                and ex.published_at == c.published_at
                and ex.target_period == c.target_period
                and ex.metric == c.metric
                and ex.measure == c.measure
                for ex in dedup_claims.values()
            )
            if not exists_same:
                dedup_claims[c.claim_id] = c
        all_risks = list(bundle_risks)
        for obs in (snapshot.get("research_synthesis") or {}).get("observations") or []:
            if isinstance(obs, dict) and obs.get("nature") == "risk" and obs.get("metric") == "风险事项":
                inst = str(obs.get("institution") or "").strip()
                stmt = str(obs.get("statement") or "").strip()
                doc_id = str(obs.get("document_id") or "")
                if ((report_id_set and doc_id not in report_id_set) or obs.get("date_conflict")
                        or (cutoff and str(obs.get("published_at") or "")[:10] > cutoff)):
                    continue
                meta = getattr(docs_map.get(doc_id), "meta", None)
                scope, _ = classify_claim_scope(
                    company_name, stock_code,
                    title=str(obs.get("title") or getattr(meta, "title", "")),
                    cover_text=cover_texts.get(doc_id, ""), aliases=aliases,
                    quote_text=str((obs.get("quote") or {}).get("text") or stmt),
                    subject=str(obs.get("subject") or ""),
                )
                if scope == "target" and inst and len(stmt) >= 5:
                    all_risks.append((inst, stmt))
        if dedup_claims or all_risks:
            tracker = _review_generator(BrokerThesisTracker, cache=cache, provider=provider, spec=spec)
            parent_lookback = None
            if parent_snapshot is not None and isinstance(parent_snapshot.get("broker_thesis_lookback"), dict):
                try:
                    parent_lookback = BrokerThesisLookbackReport.model_validate(
                        parent_snapshot["broker_thesis_lookback"]
                    )
                except Exception:
                    parent_lookback = None
            def _run_lookback(ai_flag: bool):
                if parent_lookback is not None and parent_periods:
                    return tracker.update_with_new_disclosure(
                        f"{run_id}:broker_lookback",
                        company_name,
                        parent_lookback,
                        list(dedup_claims.values()),
                        parent_periods,
                        merged_periods,
                        broker_risks=all_risks,
                        stock_code=stock_code,
                        cutoff=cutoff,
                        use_ai=ai_flag,
                        output_dir=calls_dir,
                    )
                return tracker.generate(
                    company_name,
                    list(dedup_claims.values()),
                    merged_periods,
                    stock_code=stock_code,
                    cutoff=cutoff,
                    broker_risks=all_risks,
                    use_ai=ai_flag,
                    output_dir=calls_dir,
                )

            try:
                lookback = _run_lookback(effective_use_ai)
            except Exception as exc:
                if not effective_use_ai:
                    raise
                lookback = _run_lookback(False)
                lookback = lookback.model_copy(
                    update={"limitations": (*lookback.limitations, f"AI 机构回看综合润色已回退为确定性基线：{exc}")}
                )
            snapshot["broker_thesis_lookback"] = lookback.model_dump(mode="json")

    if mode in {"financial", "comprehensive"} and merged_periods:
        from .buy_side_bridge import dated_for_valuation
        from .valuation_context import (
            DailyMarketPoint,
            PeerValuationSnapshot,
            ValuationContextGenerator,
            _extract_consensus_profit_from_snapshot,
            fetch_eastmoney_auto_peers,
            fetch_eastmoney_market_history,
            fetch_eastmoney_peer_snapshots,
            pit_financials_from_periods,
        )

        pit_fin = pit_financials_from_periods(dated_for_valuation(merged_periods, archive, docs_map), snapshot=snapshot)
        raw_market = snapshot.get("valuation_market_points") or []
        market_points = [
            p if isinstance(p, DailyMarketPoint) else DailyMarketPoint.model_validate(p)
            for p in raw_market
            if isinstance(p, (dict, DailyMarketPoint))
        ]
        raw_peers = snapshot.get("valuation_peer_snapshots") or []
        peer_snaps = [
            p if isinstance(p, PeerValuationSnapshot) else PeerValuationSnapshot.model_validate(p)
            for p in raw_peers
            if isinstance(p, (dict, PeerValuationSnapshot))
        ]
        val_warnings: list[str] = []
        val_cache_dir = (
            Path(archive.root) / "online-cache" / "valuation"
            if archive is not None and hasattr(archive, "root")
            else None
        )
        if "fetch_valuation_market" in spec:
            fetch_market = bool(spec["fetch_valuation_market"])
        else:
            # 生产运行（Antigravity/Codex CLI）默认自动联网拉取两年行情与同行业可比龙头，
            # 离线/测试桩 provider 保持默认 False 以避免测试触发外网请求。
            fetch_market = isinstance(raw_provider, CLI_PROVIDERS) and not bool(
                getattr(raw_provider, "offline_stub", False)
            )
        end_d = date.fromisoformat(cutoff) if re.fullmatch(r"\d{4}-\d{2}-\d{2}", cutoff) else date.today()
        two_years_ago = end_d.replace(
            year=end_d.year - 2,
            day=28 if (end_d.month, end_d.day) == (2, 29) else end_d.day,
        )
        start_raw = str(spec.get("material_start") or "")
        mat_start = date.fromisoformat(start_raw) if re.fullmatch(r"\d{4}-\d{2}-\d{2}", start_raw) else two_years_ago
        start_d = min(two_years_ago, mat_start)
        if not market_points and fetch_market and stock_code:
            market_points, w = fetch_eastmoney_market_history(
                stock_code, start_d, end_d, cache_dir=val_cache_dir
            )
            val_warnings.extend(w)
        peer_codes = spec.get("valuation_peer_codes") or []
        if not peer_snaps and fetch_market:
            if peer_codes:
                peer_snaps, pw = fetch_eastmoney_peer_snapshots(peer_codes, cache_dir=val_cache_dir)
                val_warnings.extend(pw)
            elif stock_code:
                peer_snaps, pw = fetch_eastmoney_auto_peers(stock_code, cache_dir=val_cache_dir)
                val_warnings.extend(pw)

        if pit_fin or market_points:
            cons_profit, cons_label = _extract_consensus_profit_from_snapshot(snapshot)
            op_review_raw = snapshot.get("two_year_financial_review")
            op_review_summary = None
            if isinstance(op_review_raw, dict):
                op_review_summary = {
                    "headline": op_review_raw.get("headline", ""),
                    "how_it_makes_money": (op_review_raw.get("how_it_makes_money") or {}).get("summary", ""),
                    "periods_covered": op_review_raw.get("periods_covered") or [],
                    "disclosed_facts": [
                        {"topic": f.get("topic", ""), "statement": f.get("statement", "")}
                        for f in (op_review_raw.get("disclosed_facts") or [])[:6]
                        if isinstance(f, dict)
                    ],
                    "what_changed": [
                        {"title": w.get("title", ""), "summary": w.get("disclosed_fact") or w.get("summary", ""),
                         "period_span": w.get("period_span", ""), "direction": w.get("direction", "")}
                        for w in (op_review_raw.get("what_changed") or [])[:6]
                        if isinstance(w, dict)
                    ],
                }
            val_gen = _review_generator(ValuationContextGenerator, cache=cache, provider=provider, spec=spec)
            try:
                valuation = val_gen.generate(
                    company_name,
                    pit_fin,
                    market_points,
                    stock_code=stock_code,
                    peers=peer_snaps,
                    consensus_profit_cny=cons_profit,
                    consensus_label=cons_label,
                    window_start=start_d.isoformat(),
                    window_end=end_d.isoformat(),
                    extra_limitations=val_warnings,
                    use_ai=effective_use_ai,
                    operational_review_summary=op_review_summary,
                    output_dir=calls_dir,
                )
            except Exception as exc:
                if not effective_use_ai:
                    raise
                valuation = val_gen.generate(
                    company_name,
                    pit_fin,
                    market_points,
                    stock_code=stock_code,
                    peers=peer_snaps,
                    consensus_profit_cny=cons_profit,
                    consensus_label=cons_label,
                    window_start=start_d.isoformat(),
                    window_end=end_d.isoformat(),
                    extra_limitations=[*val_warnings, f"AI 估值溢折价归因短评已回退为确定性基线：{exc}"],
                    use_ai=False,
                    output_dir=calls_dir,
                )
            snapshot["valuation_context"] = valuation.model_dump(mode="json")

    # Step 8: Synthesize official IR Q&A records & industry report price/supply-demand signals (strictly isolated)
    # 扫描本次已选的全部资料（不限于 supporting_document_ids），避免调研纪要/行业研报放错栏位被漏掉
    step8_doc_ids = list(
        dict.fromkeys(
            [
                *(spec.get("supporting_document_ids") or []),
                *(spec.get("report_document_ids") or []),
                *(spec.get("financial_document_ids") or []),
            ]
        )
    )
    supporting_docs = [docs_map[doc_id] for doc_id in step8_doc_ids if doc_id in docs_map]
    if supporting_docs:
        from .industry_ir_insights import (
            IndustryIrInsightsGenerator,
            is_industry_report_document,
            is_ir_document,
        )

        relevant_supporting = [
            d for d in supporting_docs if is_ir_document(d) or is_industry_report_document(d)
        ]
        if relevant_supporting:
            ir_gen = _review_generator(IndustryIrInsightsGenerator, cache=cache, provider=provider, spec=spec)
            op_raw = snapshot.get("two_year_financial_review") or {}
            op_ctx = {
                "headline": op_raw.get("headline", ""),
                "how_it_makes_money": (op_raw.get("how_it_makes_money") or {}).get("summary", ""),
                "quarterly_metrics": (op_raw.get("quarterly_metrics") or [])[-4:],
            }
            try:
                ir_report = ir_gen.generate(
                    company_name,
                    relevant_supporting,
                    stock_code=stock_code,
                    operational_summary=op_ctx,
                    use_ai=effective_use_ai,
                    reasoning_effort="low",
                    output_dir=calls_dir,
                )
            except Exception as exc:
                if not effective_use_ai:
                    raise
                ir_report = ir_gen.generate(
                    company_name,
                    relevant_supporting,
                    stock_code=stock_code,
                    operational_summary=op_ctx,
                    use_ai=False,
                    output_dir=calls_dir,
                )
                ir_report = ir_report.model_copy(
                    update={"limitations": (*ir_report.limitations, f"AI 调研与行业提炼已回退为确定性基线：{exc}")}
                )
            if ir_report.ir_qa_highlights or ir_report.industry_trends:
                snapshot["industry_ir_insights"] = ir_report.model_dump(mode="json")

    # Step 9: Run 3-statement audit, next-quarter earnings preview, catalyst calendar & 7-skill execution ledger
    from .financial_skills_engine import build_financial_skills_execution_report

    skills_report = build_financial_skills_execution_report(snapshot)
    snapshot["financial_skills_execution"] = skills_report.model_dump(mode="json")


def _history_revision(archive, db):
    # Snapshots and source identities are append-only. UI draft writes must not
    # invalidate the expensive projection of multi-megabyte result payloads.
    snapshots = db.execute("SELECT COUNT(*),MAX(seq) FROM snapshots").fetchone()
    runs = tuple(db.execute("SELECT id,status FROM runs ORDER BY rowid DESC"))
    documents = db.execute("SELECT COUNT(*),MAX(rowid) FROM documents").fetchone()
    database = Path(archive.root) / "archive.sqlite3"
    try:
        stat = database.stat()
        database_identity = (str(database.resolve()), stat.st_dev, stat.st_ino,
                             getattr(stat, "st_birthtime_ns", None))
    except OSError:
        database_identity = str(database.resolve())
    config = getattr(archive, "financial_config", None)
    if config is not None:
        try:
            stat = Path(config).stat()
            config = (str(Path(config).resolve()), stat.st_mtime_ns, stat.st_size)
        except OSError:
            config = None
    return database_identity, snapshots, runs, documents, config


_HISTORY_MEMO_KEY = "history_projection_v1"


def _history_memo(archive, db, fields):
    """Small per-run projections keyed by the immutable checkpoint sequence."""
    memo = getattr(archive, "_history_memo", None)
    if memo is not None:
        return memo
    memo = {}
    try:
        if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='workflow_index_state'").fetchone():
            saved = db.execute("SELECT value FROM workflow_index_state WHERE key=?", (_HISTORY_MEMO_KEY,)).fetchone()
            saved = json.loads(saved[0]) if saved else {}
            if saved.get("fields") == list(fields):
                for identifier, (seq, projected) in saved["rows"].items():
                    if type(seq) is int and isinstance(projected, list) and len(projected) == len(fields):
                        memo[identifier] = (seq, projected)
    except (sqlite3.Error, ValueError, TypeError, KeyError, AttributeError):
        # The saved index is only a shortcut; an unreadable one is rebuilt.
        memo = {}
    return memo


def _store_history_memo(archive, fields, memo):
    """Keep the shortcut across restarts. Read-only archives stay untouched."""
    if getattr(archive, "read_only", False) or getattr(archive, "readonly", False):
        return
    try:
        with archive._db() as db:
            if db.execute("PRAGMA query_only").fetchone()[0]:
                return
            db.execute("CREATE TABLE IF NOT EXISTS workflow_index_state (key TEXT PRIMARY KEY,value TEXT NOT NULL)")
            db.execute("INSERT OR REPLACE INTO workflow_index_state VALUES(?,?)", (_HISTORY_MEMO_KEY, json.dumps(
                {"fields": list(fields), "rows": {key: [seq, projected] for key, (seq, projected) in memo.items()}},
                ensure_ascii=False)))
    except sqlite3.Error:
        pass


def _history_summaries(archive):
    with archive._db() as db:
        revision = _history_revision(archive, db)
        cached = getattr(archive, "_history_summaries_cache", None)
        if cached is not None and cached[0] == revision:
            return copy.deepcopy(cached[1])
        fields = ("mode", "company", "created_at", "parent", "supersedes", "result_version", "research_submode",
                  "old_document_id", "new_document_id", "stage", "revision_reason", "cutoff")
        # One multi-path call returns only a small JSON array. Separate calls
        # repeatedly walk the same potentially very large snapshot on a cold read.
        paths = ",".join(f"'$.{field}'" for field in fields)
        projection = "json_extract(s.value," + paths + ")"
        # A checkpoint never changes after it is stored, so a projection taken
        # from (run, seq) stays valid. Only checkpoints not seen before are
        # walked again; a service start or one new stage no longer re-parses
        # every large result in the archive.
        memo = _history_memo(archive, db, fields)
        known = sorted({seq for seq, _ in memo.values()})
        if known:
            projection = ("CASE WHEN s.seq IN (" + ",".join(str(seq) for seq in known)
                          + ") THEN NULL ELSE " + projection + " END")
        records = db.execute("SELECT r.id,r.status," + projection + ",s.seq "
            "FROM runs r JOIN snapshots s ON s.seq=(SELECT MAX(seq) FROM snapshots WHERE run_id=r.id) "
            "ORDER BY r.rowid DESC").fetchall()
        summaries, current = [], {}
        for identifier, status, raw, seq in records:
            if raw is not None:
                projected = json.loads(raw)
            elif memo.get(identifier, (None, None))[0] == seq:
                projected = memo[identifier][1]
            else:
                projected = json.loads(db.execute("SELECT json_extract(value," + paths + ") FROM snapshots "
                                                  "WHERE seq=?", (seq,)).fetchone()[0])
            current[identifier] = (seq, projected)
            row = {"id": identifier, "status": status, **dict(zip(fields, copy.deepcopy(projected), strict=True))}
            # JSON objects are already decoded by the multi-path array. Preserve
            # older explicitly encoded company JSON without decoding objects twice.
            if row.get("company") and isinstance(row["company"], str):
                row["company"] = json.loads(row["company"])
            row["legacy_company"] = None
            summaries.append(row)
        # Only pre-workflow results need their company from the source metadata.
        # Looking it up after projection avoids a second snapshot JSON walk for
        # every modern task; batches retain all history without a SQL limit.
        legacy_ids = list(dict.fromkeys(row["new_document_id"] for row in summaries
            if not row.get("mode") and row.get("new_document_id")))
        legacy_companies = {}
        for offset in range(0, len(legacy_ids), 900):
            batch = legacy_ids[offset:offset + 900]
            marks = ",".join("?" for _ in batch)
            legacy_companies.update(db.execute("SELECT id,json_extract(value,'$.meta.company') "
                "FROM documents WHERE id IN (" + marks + ")", batch))
        for row in summaries:
            if not row.get("mode"):
                row["legacy_company"] = legacy_companies.get(row.get("new_document_id"))
    if current != memo:
        archive._history_memo = current
        _store_history_memo(archive, fields, current)
    summaries.extend(legacy_financial_runs(archive))
    # A fresh check avoids retaining a projection if a background stage was
    # saved while the slow query ran. The next read will retry against that stage.
    with archive._db() as db:
        if _history_revision(archive, db) == revision:
            archive._history_summaries_cache = (revision, copy.deepcopy(summaries))
    return summaries


def analysis_runs(archive, *, company=None, mode=None):
    rows = []
    with archive._db() as db:
        retention = db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='history_retention_hidden'").fetchone()
        hidden = {row[0] for row in db.execute("SELECT id FROM history_retention_hidden")} if retention else set()
    company_keys = ({company.get("code"), company.get("name"), company.get("short_name")} - {None, ""}
        if isinstance(company, dict) else {company} if company else set())
    for row in _history_summaries(archive):
        if row["id"] in hidden:
            continue
        if not row.get("mode"):
            row.update(mode="research", research_submode="comparison", legacy=True, result_version=1,
                company={"name": row.get("legacy_company") or "未知公司", "code": "", "exchange": ""})
        row.pop("legacy_company", None)
        names = {row["company"].get("name"), row["company"].get("short_name"), row["company"].get("code")} - {None, ""}
        if (mode is None or row["mode"] == mode) and (not company_keys or company_keys & names):
            rows.append(row)
    return rows


def legacy_financial_runs(archive):
    """Index content-addressed old receipts without rewriting those artifacts."""
    if archive.financial_config is None or not Path(archive.financial_config).is_file():
        return []
    config = json.loads(Path(archive.financial_config).read_text(encoding="utf-8"))
    root = Path(archive.financial_config).resolve().parent
    if not config.get("receipts_dir"):
        return []
    folder = (root / config["receipts_dir"]).resolve()
    folder.relative_to(root)
    with archive._db() as db:
        db.execute("CREATE TABLE IF NOT EXISTS legacy_analysis_index (id TEXT PRIMARY KEY,path TEXT NOT NULL,sha256 TEXT NOT NULL,value TEXT NOT NULL)")
        db.execute("CREATE TABLE IF NOT EXISTS workflow_index_state (key TEXT PRIMARY KEY,value TEXT NOT NULL)")
        initialized = db.execute("SELECT value FROM workflow_index_state WHERE key='legacy_financial_initialized'").fetchone()
        if initialized:
            return _legacy_summaries(db)
        indexed = {row[0] for row in db.execute("SELECT path FROM legacy_analysis_index")}
    candidates = [*folder.glob("analysis-*.json"), *folder.glob("review-*.json")]
    candidates.extend((root / "outputs" / "pdf-reading-v2").glob("*/record-*.json"))
    for path in candidates:
        if str(path) in indexed:
            continue
        try:
            raw = path.read_bytes()
            data = json.loads(raw)
            digest = hashlib.sha256(raw).hexdigest()
            if path.stem.startswith("analysis-") and path.stem[9:] != digest:
                continue
            kind = "analysis" if path.stem.startswith("analysis-") else "review" if path.stem.startswith("review-") else "reading"
            source = data.get("source_review", {}) if kind == "analysis" else data
            selection = source.get("selection", {})
            company = selection.get("company", "")
            filing_id = data.get("filing_id")
            if kind == "reading":
                from .domain import Document
                from .pdf_reading import ReadingReceipt
                if path.stem != "record-" + digest:
                    continue
                document = Document.model_validate(data["document"])
                receipt = ReadingReceipt.model_validate(data["receipt"])
                company = document.meta.company
                row = {"document_id": document.id, "filing_id": path.parent.name, "analysis": {},
                    "dimensions": {}, "notes": {}, "reading": receipt.model_dump(mode="json"), "receipt": {}, "issues": []}
            else:
                row = {"document_id": "", "filing_id": filing_id, "analysis": data if kind == "analysis" else {},
                    "dimensions": data.get("dimensions") or {}, "notes": {}, "reading": {},
                    "receipt": source, "issues": []}
            if not company:
                continue
            identifier = "legacy-financial-" + hashlib.sha256((str(path)+digest).encode()).hexdigest()[:32]
            created = datetime.fromtimestamp(path.stat().st_mtime, timezone.utc).isoformat()
            snapshot = {"id": identifier, "mode": "financial", "company": {"name": company, "code": "", "exchange": ""},
                "status": "completed", "stage": "旧财务记录（只读兼容）", "legacy": True, "legacy_kind": kind,
                "legacy_reference": {"path": str(path), "sha256": digest}, "result_version": 1,
                "created_at": created, "findings": [], "errors": [], "source_ids": [], "parent": None,
                "financial_result": {"reports": [row], "conclusions": [], "comparison": {},
                    "issues": ["此为原有财务回执或阅读记录，未伪装成新版完整三阶段分析。"]}}
            with archive._db() as db:
                db.execute("INSERT OR IGNORE INTO legacy_analysis_index VALUES(?,?,?,?)",
                    (identifier, str(path), digest, _json(snapshot)))
        except (OSError, ValueError, KeyError, TypeError):
            continue
    with archive._db() as db:
        db.execute("INSERT OR IGNORE INTO workflow_index_state VALUES('legacy_financial_initialized',?)", (_now(),))
        return _legacy_summaries(db)


def _legacy_summaries(db):
    fields = ("mode", "company", "created_at", "parent", "result_version", "legacy_kind", "stage")
    query = "SELECT id," + ",".join(f"json_extract(value,'$.{field}')" for field in fields)
    query += " FROM legacy_analysis_index ORDER BY rowid DESC"
    results = []
    for record in db.execute(query):
        row = {"id": record[0], **dict(zip(fields, record[1:], strict=True)), "status": "completed", "legacy": True}
        row["company"] = json.loads(row["company"])
        results.append(row)
    return results


def _legacy_artifact_path(archive, stored_path):
    """Resolve restored project outputs without consulting an old workspace."""
    parts = re.split(r"[\\/]+", str(stored_path))
    if ".." in parts:
        raise ValueError("旧财务记录路径不能越出项目目录")
    config = getattr(archive, "financial_config", None)
    path = Path(stored_path)
    if config is None:
        return path
    root = Path(config).resolve().parent
    output = next((index for index in range(len(parts) - 1, -1, -1)
                   if parts[index].casefold() == "outputs"), None)
    if path.is_absolute() and path.is_relative_to(root):
        path = path.resolve()
    elif output is not None:
        path = root.joinpath(*parts[output:]).resolve()
    elif not path.is_absolute():
        path = (root / path).resolve()
    else:
        return path
    # A copied output that is a symlink outside this project is not its original.
    path.relative_to(root)
    return path


def read_legacy(archive, run_id):
    legacy_financial_runs(archive)
    with archive._db() as db:
        row = db.execute("SELECT value,path,sha256 FROM legacy_analysis_index WHERE id=?", (run_id,)).fetchone()
    if row is None:
        raise ValueError("旧财务记录不存在")
    if _hash(_legacy_artifact_path(archive, row[1])) != row[2]:
        raise ValueError("旧财务记录内容与历史索引不一致，未显示可能被改变的结果")
    return json.loads(row[0])


def revise_analysis(archive, run_id, reason, request_id):
    parent = archive.read(run_id)
    if not parent.get("analysis_spec"):
        return archive.reanalyze(run_id, request_id)
    spec = copy.deepcopy(parent["analysis_spec"])
    spec.pop("finding_id", None)
    spec.pop("correction", None)
    spec.update(parent=run_id, revision_reason=reason, request_id=request_id)
    return submit_analysis(archive, spec)


def fork_analysis(archive, run_id, finding_id, correction, request_id):
    parent = archive.read(run_id)
    spec = copy.deepcopy(parent["analysis_spec"])
    spec.update(parent=run_id, finding_id=finding_id, correction=correction, revision_reason=correction,
        request_id=request_id)
    return submit_analysis(archive, spec)
