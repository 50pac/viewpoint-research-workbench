"""Source-only non-interest numeric checks, independent of model viewpoints.

This rule never adds a finding. It retains full original sentences, derives
their period from the existing three-anchor proof, and reuses the same typed
single-metric checks. Other numbers and causal prose remain unverified.
"""
from __future__ import annotations

import hashlib
import re

from .domain import VerifiedQuote, text_digest, verify_quote

POLICY = "literal-bank-noninterest-v1"
POLICY_FIELD = "literal_numeric_review_policy"
REVIEW_FIELD = "literal_numeric_review"
_END = re.compile(r"[。！？!?]")
_MODAL = re.compile(r"可能|或许|或将|或可|可达|如果|假如|假若|假定|假设|倘|若|一旦|不排除|大概率|有待|将|力争|争取")
_CANDIDATE = re.compile(r"非利息净收入(?:总额)?\s+[-+]?\d[\d,.]*\s+[-+]?\d")


def validate_empty_income_gap(components, document):
    """An empty result still retains every native candidate and source profile.

    This view deliberately does not assert a canonical issuer alias: no fact is
    registered. The preparation's own metadata must replay on the unchanged
    original text, and candidate/capture coverage cannot be erased to hide rows.
    """
    from .domain import DocumentMeta
    from .financial_income_components import validate_income_components
    candidates = [page.number for page in document.pages if page.status == "text" and _CANDIDATE.search(page.text)]
    captured = sorted(page["physical_page"] for page in components.get("capture", {}).get("pages", []))
    expected_capture = sorted({number for candidate in candidates for number in (candidate - 1, candidate) if number >= 1})
    if (not candidates or components.get("attempted_pages") != candidates or captured != expected_capture):
        raise ValueError("空非息原格缺口不能删除本次原件的候选页或捕获页")
    metadata = DocumentMeta.model_validate(components["metadata"])
    if metadata.model_dump(exclude={"company"}) != document.meta.model_dump(exclude={"company"}):
        raise ValueError("空非息原格缺口与冻结原件的非公司别名元数据不同")
    native = document.model_copy(update={"id": components["document_id"], "meta": metadata})
    if validate_income_components(components, native):
        raise ValueError("空非息原格缺口不能隐去实际原值")


def _local_subject_proved(quote, raw, binding):
    """Every semicolon clause must retain an explicitly proven issuer.

    An empty final prefix does not reset an issuer already changed in a prior
    clause. Sibling amounts/ratios still remain unverified; recognizing their
    metric labels here establishes only the absence of a new local subject.
    """
    names = {re.sub(r"[（(]\d{6}[）)]$", "", re.sub(r"\s+", "", binding["report_issuer_code_quote"]["text"])),
             re.sub(r"\s+", "", binding["financial_issuer_quote"]["text"])} - {""}
    subjects = "|".join(map(re.escape, sorted({"本集团", "本公司", "公司", *names}, key=len, reverse=True)))
    metrics = re.compile(r"非利息净收入(?:总额)?|净利息收入|利息净收入|净手续费及佣金收入|手续费及佣金净收入|"
                         r"营业收入|归母净利润|净利润|收入|利润|成本收入比|净息差|拨备覆盖率|不良率|占比")
    for clause in re.split(r"[；;]", quote["text"]):
        clause = re.sub(r"\s+", "", clause)
        if not clause:
            continue
        metric = metrics.search(clause)
        if metric is None:
            return False
        prefix = clause[:metric.start()]
        if re.fullmatch(r"(?:报告期)?(?:(?:" + subjects + r"))?(?:报告期)?(?:实现|录得|取得)?", prefix):
            continue
        # Frozen PDF text can interleave a chart axis tick and one vertical
        # marker into an otherwise empty clause. This narrow non-subject shape
        # cannot conceal a named issuer; the full original/offsets are retained.
        if not re.fullmatch(r"\d+(?:\.\d+)?%[\u4e00-\u9fff]", prefix):
            return False
    return True


def required_policy(snapshot):
    """Only an absent spec field is legacy; empty/unknown is never an opt-out."""
    spec = snapshot.get("analysis_spec") or {}
    if POLICY_FIELD not in spec:
        return None
    if spec[POLICY_FIELD] != POLICY:
        raise ValueError("任务冻结的独立原文数字核对策略无法校验")
    return POLICY


def validate_required_records(snapshot, *, allow_unbuilt=False):
    """A new task cannot become legacy by losing every derived policy field."""
    policy = required_policy(snapshot)
    if policy is None or allow_unbuilt and "shared_fact_ledger" not in snapshot:
        return policy
    ledger = snapshot.get("shared_fact_ledger") or {}
    review = snapshot.get(REVIEW_FIELD)
    if (snapshot.get(POLICY_FIELD) != policy or ledger.get(POLICY_FIELD) != policy
            or not isinstance(review, dict) or review.get("schema_version") != policy):
        raise ValueError("本任务冻结的独立原文数字核对记录必需且应与证据台账一致")
    return policy


def _unevaluated_review(snapshot, documents):
    """Record required-policy non-use without inventing an applicability fact."""
    spec = snapshot.get("analysis_spec") or {}
    identifiers = spec.get("report_document_ids") or []
    if (not identifiers or len(set(identifiers)) != len(identifiers)
            or any(key not in snapshot.get("source_ids", []) for key in identifiers)):
        raise ValueError("必需数字核对策略缺少本任务唯一选定研报原件")
    sources = []
    for key in sorted(identifiers):
        document = documents.get(key)
        if (document is None or document.id != key or document.meta.kind != "report"
                or text_digest(document.pages) != document.text_sha256):
            raise ValueError("必需数字核对策略的未应用记录与冻结研报不一致")
        version = {"sha256": document.sha256, "text_sha256": document.text_sha256, "parser": document.parser}
        if (spec.get("source_versions") or {}).get(key) != version:
            raise ValueError("必需数字核对策略的未应用记录缺少冻结原件版本")
        sources.append({"document_id": key, **version, "text_pages_scanned": [],
            "scan_status": "not_started_without_validated_income_components"})
    return {"schema_version": POLICY, "status": "not_evaluated",
        "reason_code": "validated_bank_income_components_unavailable", "sources": sources,
        "observations": [], "income_component_gaps": [],
        "summary": {"literal_sentences": 0, "checked_numeric_components": 0,
            "conflicting_numeric_components": 0, "blocked_sentences": 0},
        "scope": "本任务未具备本项规则所需的已验证银行非息原格，本规则未应用；不代表材料无披露或非银行，也未新增观点、经营变化或数字认证。"}


def eligible(snapshot, ledger=None):
    bundle = snapshot.get("financial_analysis") or {}
    reports = [*bundle.get("reports", []), *bundle.get("supplemental_reports", [])]
    return bool((snapshot.get("analysis_spec") or {}).get("report_document_ids") and any(
        (row.get("analysis", {}).get("dimensions") or {}).get("income_components") is not None
        for row in reports))


def _sentences(document):
    """Every literal-containing full original sentence; no page/count cap."""
    for page in document.pages:
        if page.status != "text":
            continue
        seen = set()
        for match in re.finditer("非利息净收入", page.text):
            preceding = list(_END.finditer(page.text, 0, match.start()))
            start = preceding[-1].end() if preceding else 0
            following = _END.search(page.text, match.end())
            end = following.end() if following else len(page.text)
            if (start, end) in seen:
                continue
            seen.add((start, end))
            quote = VerifiedQuote(document_id=document.id, page=page.number, text=page.text[start:end],
                start=start, end=end, source_sha256=document.sha256, text_sha256=document.text_sha256)
            yield verify_quote(quote, {document.id: document}).model_dump(mode="json")


def build_literal_income_review(snapshot, ledger, documents):
    """Return independently checked source observations, or no new policy."""
    if not eligible(snapshot, ledger):
        return _unevaluated_review(snapshot, documents) if required_policy(snapshot) else None
    from .research_identity_view import validate_task_source_identity_review
    from .research_period_context import POLICY as CONTEXT_POLICY
    from .research_period_context import bind_current_report_period
    from .research_source_identity import identity_risks
    from .shared_evidence import RULES_VERSION, _report_review

    if (ledger.get("rules_version") != RULES_VERSION
            or ledger.get("report_period_context_policy") != CONTEXT_POLICY):
        raise ValueError("独立原文数字核对缺少同版本的期间及非息原格规则")
    spec = snapshot.get("analysis_spec") or {}
    identifiers = spec["report_document_ids"]
    source_ids = set(snapshot.get("source_ids") or [])
    if len(set(identifiers)) != len(identifiers) or any(identifier not in source_ids for identifier in identifiers):
        raise ValueError("独立原文数字核对必须对应本任务唯一选定研报原件")
    identity_review = validate_task_source_identity_review(snapshot, documents)
    observations, sources = [], []
    for identifier in sorted(identifiers):
        document = documents.get(identifier)
        if (document is None or document.id != identifier or document.meta.kind != "report"
                or text_digest(document.pages) != document.text_sha256):
            raise ValueError("独立原文数字核对的来源身份或冻结文字不一致")
        expected = (spec.get("source_versions") or {}).get(identifier)
        version = {"sha256": document.sha256, "text_sha256": document.text_sha256, "parser": document.parser}
        if expected is not None and expected != version:
            raise ValueError("独立原文数字核对的选定版本已改变")
        sources.append({"document_id": identifier, **version,
            "text_pages_scanned": [page.number for page in document.pages if page.status == "text"],
            "unreadable_pages": [page.number for page in document.pages if page.status != "text"]})
        for quote in _sentences(document):
            raw = "非利息净收入总额" if "非利息净收入总额" in quote["text"] else "非利息净收入"
            key = f"{document.sha256}:{quote['page']}:{quote['start']}:{quote['end']}:{raw}"
            observation = {"id": "literal-income-" + hashlib.sha256(key.encode()).hexdigest()[:24],
                "origin": "source_literal_numeric_check", "raw_metric": raw, "quote": quote,
                "period": None, "checks": [], "blocks": [],
                "scope": "独立原文数字核对，不属于模型观点或独立经营变化；仅核验所列金额及同比，不认证同句其他指标、比重、预测、原因或整段文字。"}
            observations.append(observation)
            def block(code, reason):
                observation["blocks"].append({"reason_code": code, "reason": reason, "hard_rejection": True})
            if document.format != "pdf":
                block("original_format_unproved", "本规则仅覆盖有物理页证明的PDF原件，其他格式未据此自动认证。")
                continue
            if expected is None:
                block("selected_source_version_missing", "本任务未冻结该研报原件版本，不能自动认证。")
                continue
            if identity_review is None:
                block("source_identity_review_missing", "缺少冻结的页级原件身份检查，不能自动认证。")
                continue
            risks = identity_risks(snapshot, quote)
            if risks:
                observation["source_identity"] = {"status": "page_identity_unresolved", "pages": risks}
                block("source_page_identity_unresolved", "原句所在页出现其他公司标题，保留原文并暂停自动数字认证。")
                continue
            # A scope stated before a semicolon still governs the original
            # sentence. Do not inherit a group fact from a parent-only clause.
            if re.search(r"母公司|母行|本行", quote["text"]):
                block("business_scope_mismatch", "原句涉及母公司或本行口径，不能用本集团非息原格认证。")
                continue
            if _MODAL.search(quote["text"]):
                block("literal_modality_unproved", "原句含可能或条件限定，不能按已发生集团数据自动认证。")
                continue
            binding = bind_current_report_period(quote, raw, ledger, documents)
            if not binding or not binding["period"].endswith("H1"):
                block("literal_current_period_unproved", "原句未取得同页公司代码、当前报告标题及披露事件的唯一期间证明；不采用模型期间或最近年份补齐。")
                continue
            if not _local_subject_proved(quote, raw, binding):
                block("literal_subject_switch_unproved", "非息指标所在分句出现未经原件证明的主体或范围，不能继承前半句的公司口径。")
                continue
            observation["period"] = binding["period"]
            observation["period_binding"] = binding
            # Ephemeral typed input for the existing numerical checker only.
            # It is never stored in findings/extractions or counted as a model
            # viewpoint, and its period comes exclusively from original proof.
            typed = {"statement": quote["text"], "verified_quote": quote,
                "claim": {"kind": "fact", "subject": "公司整体", "raw_metric": raw,
                          "metric": raw, "period": binding["period"], "measure": "amount"}}
            checks, blocks = _report_review(typed, "literal", ledger, documents)
            observation["checks"], observation["blocks"] = checks, blocks
            observation["unproven_components"] = list(dict.fromkeys(
                item for check in checks for item in check.get("unproven_components", [])))
    return {"schema_version": POLICY, "sources": sources, "observations": observations,
        "income_component_gaps": ledger.get("income_component_gaps", []),
        "summary": {"literal_sentences": len(observations),
            "checked_numeric_components": sum(len(row["checks"]) for row in observations),
            "conflicting_numeric_components": sum(check["status"] == "conflict" for row in observations for check in row["checks"]),
            "blocked_sentences": sum(not row["checks"] for row in observations)},
        "scope": "逐页检查本次选定研报中明确出现的非利息净收入原句，并复用已验证H1财报原格；不依赖模型抽中，不新增模型观点，不证明其他指标、原因或全篇研究正确。未命中不代表材料没有披露，识别缺口不标为材料本身无数据。"}
