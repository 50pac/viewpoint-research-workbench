"""Two-stage automatic post-inspection review after first-pass PDF evidence indexing.

Stage 1 (deterministic, 0 model calls, always runs):
1. Original SHA256 & verifiable-date integrity check
2. Full replay verification of every clickable anchor (table cell & quote offsets)
3. Segment gross-margin coverage, misclassification guard & arithmetic cross-check
   (verifying printed 毛利率 against (营业收入 - 营业成本) / 营业收入)
4. Management-explanation / broker-quote prose quality check
5. Accounting basis, unclear-amount & pending Docling page summary

Stage 2 (automatic Review Sub-Agent, ``PdfReviewSubagent``):
Automatically invokes an independent structured-output sub-agent over a compact
evidence digest (using the project's ``ModelProvider`` / ``CodexProvider`` with
exact response caching so repeat opens cost 0 calls) to spot subtle misclassifications,
prose leaks, basis anomalies, or benign false-positive unclear-amount alerts.
"""
from __future__ import annotations

import hashlib
import os
import re
import tempfile
import time
from collections.abc import Callable
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any, Literal

from pydantic import Field

from .clickable_evidence import (
    DocumentEvidenceBundle,
    resolve_clickable_anchor,
)
from .domain import Document, Record
from .pdf_reading import ReadingReceipt
from .provider import ModelFailure, ModelProvider, _strict_schema, default_provider

_NUMBER_RE = re.compile(r"[-+]?(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?")
_GOODWILL_GUARD_RE = re.compile(r"可收回金额|减值金额|折现率|商誉")
_URL_GUARD_RE = re.compile(r"https?://|www\.", re.I)


class ReviewFinding(Record):
    """One concrete finding raised by either deterministic checks or the review sub-agent."""

    code: str = Field(min_length=1)
    severity: Literal["error", "warning", "info"]
    source: Literal["deterministic", "subagent"] = "deterministic"
    physical_page: int | None = Field(default=None, ge=1)
    field_or_anchor: str = ""
    message: str = Field(min_length=1)
    suggestion: str = ""
    auto_fixable: bool = False


class SubagentIssue(Record):
    """Strict structured issue emitted by the post-PDF review sub-agent."""

    code: str = Field(min_length=1)
    severity: Literal["error", "warning", "info"]
    physical_page: int | None
    field_or_anchor: str
    message: str = Field(min_length=1)
    suggestion: str
    auto_fixable: bool


class SubagentReviewOutput(Record):
    """Strict Pydantic schema returned by the ``pdf_review`` sub-agent."""

    verdict: Literal["approved", "minor_issues", "needs_fix"]
    summary: str = Field(min_length=1)
    issues: list[SubagentIssue] = Field(max_length=12)
    false_positive_alert_ids: list[str] = Field(max_length=30)


class PdfEvidenceReview(Record):
    """Structured first-pass review report combining deterministic checks & sub-agent review."""

    schema_version: Literal["pdf-evidence-review-v1"] = "pdf-evidence-review-v1"
    document_id: str = Field(min_length=1)
    source_sha256: str = Field(min_length=1)
    overall_status: Literal["passed", "passed_with_warnings", "needs_attention"]
    checked_anchors: int = Field(ge=0)
    replay_passed_anchors: int = Field(ge=0)
    arithmetic_checked_rows: int = Field(ge=0)
    arithmetic_mismatches: int = Field(ge=0)
    actionable_unclear_count: int = Field(ge=0)
    pending_docling_pages: tuple[int, ...] = ()
    findings: tuple[ReviewFinding, ...] = ()
    subagent_status: Literal["completed", "cached", "skipped_disabled", "unavailable", "failed"] = "skipped_disabled"
    subagent_model: str = ""
    subagent_verdict: Literal["approved", "minor_issues", "needs_fix", ""] = ""
    subagent_summary: str = ""
    subagent_model_calls: int = Field(default=0, ge=0)
    subagent_error: str = ""
    false_positive_alert_ids: tuple[str, ...] = ()


def _parse_decimal(raw: object) -> Decimal | None:
    text = str(raw or "").strip().replace(",", "").replace("%", "").replace("％", "")
    if not text:
        return None
    match = _NUMBER_RE.fullmatch(text)
    if not match:
        return None
    try:
        val = Decimal(text)
        return val if val.is_finite() else None
    except InvalidOperation:
        return None


def _compact(value: object) -> str:
    return re.sub(r"\s+", "", str(value or ""))


def _check_segment_table_arithmetic(
    cells: list[list[Any]],
    physical_page: int,
    table_index: int,
) -> tuple[int, list[ReviewFinding]]:
    """Verify printed 毛利率 ~= (营业收入 - 营业成本) / 营业收入 on segment tables."""
    if len(cells) < 2:
        return 0, []

    header_idx = 0
    rev_col = cost_col = margin_col = None
    for idx in range(min(2, len(cells))):
        headers = [_compact(c) for c in cells[idx]]
        r_c = next(
            (i for i, h in enumerate(headers) if h in {"营业收入", "主营业务收入"} or ("营业收入" in h and "比" not in h and len(h) <= 10)),
            None,
        )
        c_c = next(
            (i for i, h in enumerate(headers) if h in {"营业成本", "主营业务成本"} or ("营业成本" in h and "比" not in h and len(h) <= 10)),
            None,
        )
        m_c = next(
            (i for i, h in enumerate(headers) if "毛利率" in h and len(h) <= 18 and not any(k in h for k in ("增减", "变动", "同比", "差"))),
            None,
        )
        if r_c is not None and c_c is not None and m_c is not None:
            header_idx, rev_col, cost_col, margin_col = idx, r_c, c_c, m_c
            break

    if rev_col is None or cost_col is None or margin_col is None:
        return 0, []

    checked = 0
    findings: list[ReviewFinding] = []
    for r_idx, row in enumerate(cells[header_idx + 1:], start=header_idx + 1):
        if max(rev_col, cost_col, margin_col) >= len(row):
            continue
        row_label = " ".join(str(row[0] or "").split()).strip() or f"第{r_idx + 1}行"
        rev = _parse_decimal(row[rev_col])
        cost = _parse_decimal(row[cost_col])
        margin = _parse_decimal(row[margin_col])
        if rev is None or cost is None or margin is None or rev <= 0:
            continue
        checked += 1
        calc_pct = (rev - cost) / rev * Decimal(100)
        diff = min(abs(margin - calc_pct), abs(margin * Decimal(100) - calc_pct))
        if diff > Decimal("0.55"):
            findings.append(ReviewFinding(
                code="segment_margin_arithmetic_mismatch",
                severity="error",
                physical_page=physical_page,
                field_or_anchor=f"P{physical_page} 表{table_index + 1} · {row_label}",
                message=(
                    f"分业务毛利率算术复核偏差 {diff:.2f} 个百分点："
                    f"表列 {margin}% vs 按收入/成本重算 {calc_pct:.2f}%（可能错位读列或原格识别异常）。"
                ),
                suggestion="对照原页该行营业收入、营业成本与毛利率列头，核实是否发生错列或数字截断。",
            ))
    return checked, findings


def review_document_evidence(
    bundle: DocumentEvidenceBundle,
    document: Document,
    *,
    reading_dir: Path | None = None,
    receipt: ReadingReceipt | None = None,
    packet_pages: dict[int, dict[str, Any]] | None = None,
) -> PdfEvidenceReview:
    """Stage 1: deterministic self-review over a freshly indexed PDF evidence bundle (0 model calls)."""
    findings: list[ReviewFinding] = []

    if bundle.original.source_sha256 != document.sha256 or bundle.original.document_id != document.id:
        findings.append(ReviewFinding(
            code="original_fingerprint_mismatch",
            severity="error",
            field_or_anchor=bundle.original.document_id,
            message="证据包的原件指纹或文档编号与当前归档文档不一致。",
            suggestion="重新对当前 PDF 运行完整解析，不要复用旧证据包。",
        ))
    if bundle.original.date_conflict:
        findings.append(ReviewFinding(
            code="publish_date_conflict",
            severity="error",
            field_or_anchor=bundle.original.title,
            message="原件存在公开日期冲突，不能作为已核实时点进入历史回看。",
            suggestion="对照巨潮官方披露页或研报封面核实可证实公开日后再纳入分析。",
        ))
    elif not bundle.original.verifiable_published_at:
        findings.append(ReviewFinding(
            code="missing_verifiable_date",
            severity="warning",
            field_or_anchor=bundle.original.title,
            message="原件缺少可证实公开日，时间窗口过滤和事后验证将受限。",
            suggestion="补充并核对官方披露日期或研报原文落款日期。",
        ))
    if bundle.original.kind == "disclosure" and not bundle.original.report_period:
        findings.append(ReviewFinding(
            code="missing_report_period",
            severity="warning",
            field_or_anchor=bundle.original.title,
            message="财报／披露类原件未能从标题识别出标准报告期（如 2025FY / 2026H1）。",
            suggestion="确认该文件是否为完整定期报告或仅属于临时公告。",
        ))

    replay_passed = 0
    seen_targets: set[str] = set()
    arithmetic_checked = 0
    arithmetic_mismatches = 0
    checked_table_keys: set[tuple[int, int]] = set()

    for anchor in bundle.anchors:
        if anchor.click_target in seen_targets:
            findings.append(ReviewFinding(
                code="duplicate_anchor_target",
                severity="warning",
                physical_page=anchor.physical_page,
                field_or_anchor=anchor.label,
                message=f"存在重复指向同一位置的证据锚点：{anchor.click_target}。",
                suggestion="去重同一原格或同一引句锚点，避免正文重复挂载。",
                auto_fixable=True,
            ))
        seen_targets.add(anchor.click_target)

        try:
            resolved = resolve_clickable_anchor(
                anchor,
                document,
                reading_dir=reading_dir if packet_pages is None else None,
                receipt=receipt if packet_pages is None else None,
            )
            if anchor.table_coord is not None:
                t_idx = anchor.table_coord.table_index
                page_rec = (packet_pages or {}).get(anchor.physical_page)
                tables = (page_rec or {}).get("tables") or []
                if page_rec is not None and 0 <= t_idx < len(tables):
                    cells = tables[t_idx].get("cells") or []
                    r, c = anchor.table_coord.row, anchor.table_coord.col
                    if r is not None and c is not None:
                        if r >= len(cells) or c >= len(cells[r]) or not str(cells[r][c] or "").strip():
                            raise ValueError(f"原表坐标 R{r + 1}C{c + 1} 为空或越界")
                    if anchor.anchor_kind == "segment_margin_table" and (anchor.physical_page, t_idx) not in checked_table_keys:
                        checked_table_keys.add((anchor.physical_page, t_idx))
                        rows_ok, arith_findings = _check_segment_table_arithmetic(cells, anchor.physical_page, t_idx)
                        arithmetic_checked += rows_ok
                        arithmetic_mismatches += len(arith_findings)
                        findings.extend(arith_findings)
                elif resolved.get("table_cells") and anchor.anchor_kind == "segment_margin_table":
                    if (anchor.physical_page, t_idx) not in checked_table_keys:
                        checked_table_keys.add((anchor.physical_page, t_idx))
                        rows_ok, arith_findings = _check_segment_table_arithmetic(
                            resolved["table_cells"], anchor.physical_page, t_idx
                        )
                        arithmetic_checked += rows_ok
                        arithmetic_mismatches += len(arith_findings)
                        findings.extend(arith_findings)
            replay_passed += 1
        except Exception as exc:
            findings.append(ReviewFinding(
                code="anchor_replay_failed",
                severity="error",
                physical_page=anchor.physical_page,
                field_or_anchor=anchor.label,
                message=f"证据锚点回放核验失败：{exc}",
                suggestion="检查该页原文偏移或表格坐标是否与当前阅读包版本一致。",
            ))

        if anchor.anchor_kind == "segment_margin_table" and _GOODWILL_GUARD_RE.search(anchor.exact_text):
            findings.append(ReviewFinding(
                code="suspected_misclassified_segment_table",
                severity="warning",
                physical_page=anchor.physical_page,
                field_or_anchor=anchor.label,
                message="该分业务毛利锚点表头包含商誉／减值／折现率等关键词，疑似误匹配非主营分部表。",
                suggestion="复核该页原表是否属于商誉减值假设而非主营业务分部毛利表。",
                auto_fixable=True,
            ))
        if anchor.anchor_kind in {"management_explanation", "quote_sentence"}:
            if bundle.original.kind == "report" and anchor.anchor_kind == "management_explanation":
                findings.append(ReviewFinding(
                    code="quote_role_mismatch",
                    severity="warning",
                    physical_page=anchor.physical_page,
                    field_or_anchor=anchor.label,
                    message="研报原件中的引句被标为“管理层解释”，应标为“研报原句”。",
                    suggestion="按文档类型区分披露原文与券商观点角色。",
                    auto_fixable=True,
                ))
            text = anchor.exact_text.strip()
            if (
                text
                and not anchor.label.startswith("看研报预测")
                and sum(ch.isdigit() for ch in text) / len(text) > 0.25
            ):
                findings.append(ReviewFinding(
                    code="numeric_dense_explanation_quote",
                    severity="warning",
                    physical_page=anchor.physical_page,
                    field_or_anchor=anchor.label,
                    message="管理层解释／研报引句数字密度超过 25%，疑似混入原始财务表格行。",
                    suggestion="缩小或调整检索词，确保引句指向文字说明段落而非纯数字表格行。",
                    auto_fixable=True,
                ))

    seg_tables = [a for a in bundle.anchors if a.anchor_kind == "segment_margin_table"]
    quote_anchors = [a for a in bundle.anchors if a.anchor_kind in {"management_explanation", "quote_sentence"}]
    if bundle.original.kind == "disclosure" and bundle.original.report_period.endswith(("FY", "H1")):
        if not seg_tables:
            findings.append(ReviewFinding(
                code="missing_segment_margin_anchor",
                severity="warning",
                field_or_anchor="看分业务毛利",
                message=f"{bundle.original.report_period} 定期报告未定位到分业务毛利／收入成本原表。",
                suggestion="检查该报告是否为非标准行业（如金融/银行业）或分部表位于扫描页需 Docling 补识别。",
            ))
        if not quote_anchors:
            findings.append(ReviewFinding(
                code="missing_management_explanation_anchor",
                severity="info",
                field_or_anchor="看管理层解释",
                message=f"{bundle.original.report_period} 定期报告按当前关键词未命中管理层讨论与分析原句。",
                suggestion="可调整查询关键词（如主营产品名或毛利率变动）再次定位。",
            ))

    foreign_basis = [b for b in bundle.basis_checks if b.currency not in {"CNY", "unknown"}]
    if foreign_basis:
        findings.append(ReviewFinding(
            code="non_rmb_table_detected",
            severity="warning",
            field_or_anchor="币种口径",
            message=f"检测到 {len(foreign_basis)} 处非人民币币种表（{', '.join(sorted({b.currency for b in foreign_basis}))}），不可直接按人民币元汇总。",
            suggestion="引用相关数字时保留原币种并核对披露折算汇率。",
        ))

    actionable_unclear = 0
    for alert in bundle.unclear_amounts:
        if _URL_GUARD_RE.search(alert.raw_text):
            findings.append(ReviewFinding(
                code="suspected_url_false_positive_alert",
                severity="info",
                physical_page=alert.physical_page,
                field_or_anchor=alert.field_name,
                message=f"疑似将网址文本（{alert.raw_text[:40]}）误报为模糊金额。",
                suggestion="复查非金额字段过滤规则，该单元格无需人工核对金额。",
                auto_fixable=True,
            ))
        else:
            actionable_unclear += 1

    if actionable_unclear:
        pages_str = "、".join(
            f"P{p}" for p in sorted({a.physical_page for a in bundle.unclear_amounts if not _URL_GUARD_RE.search(a.raw_text)})[:8]
        )
        findings.append(ReviewFinding(
            code="unclear_amounts_require_review",
            severity="warning",
            field_or_anchor=f"共 {actionable_unclear} 处金额待核",
            message=f"首检发现 {actionable_unclear} 处识别不清或缺少单位的金额字段（涉及 {pages_str}）。",
            suggestion="逐项查看 unclear_amounts 中的具体页码与字段名，必要时启用 Docling 补识别或人工核对原页。",
        ))

    pending_docling = bundle.docling_report.pending_pages
    if pending_docling:
        findings.append(ReviewFinding(
            code="pending_docling_difficult_pages",
            severity="warning",
            physical_page=pending_docling[0],
            field_or_anchor=f"待补识别页 {len(pending_docling)} 页",
            message=f"共有 {len(pending_docling)} 个困难页尚未完成 Docling 补识别（{', '.join(f'P{p}' for p in pending_docling[:8])}）。",
            suggestion="如需提取这些页的扫描表格或窄列数字，请安装 docling（pip install -e '.[ocr]'）或人工对照原页。",
        ))

    has_error = any(f.severity == "error" for f in findings)
    has_warning = any(f.severity == "warning" for f in findings)
    overall: Literal["passed", "passed_with_warnings", "needs_attention"] = (
        "needs_attention" if has_error else "passed_with_warnings" if has_warning else "passed"
    )
    return PdfEvidenceReview(
        document_id=document.id,
        source_sha256=document.sha256,
        overall_status=overall,
        checked_anchors=len(bundle.anchors),
        replay_passed_anchors=replay_passed,
        arithmetic_checked_rows=arithmetic_checked,
        arithmetic_mismatches=arithmetic_mismatches,
        actionable_unclear_count=actionable_unclear,
        pending_docling_pages=pending_docling,
        findings=tuple(findings),
    )


def build_subagent_review_payload(
    bundle: DocumentEvidenceBundle,
    stage1: PdfEvidenceReview,
) -> dict[str, Any]:
    """Build a compact, bounded evidence digest for the post-PDF review sub-agent."""
    return {
        "original": bundle.original.model_dump(mode="json"),
        "stage1_summary": {
            "overall_status": stage1.overall_status,
            "checked_anchors": stage1.checked_anchors,
            "replay_passed_anchors": stage1.replay_passed_anchors,
            "arithmetic_checked_rows": stage1.arithmetic_checked_rows,
            "arithmetic_mismatches": stage1.arithmetic_mismatches,
            "actionable_unclear_count": stage1.actionable_unclear_count,
            "difficult_pages": list(bundle.difficult_pages[:20]),
            "docling_report": bundle.docling_report.model_dump(mode="json"),
            "stage1_findings": [f.model_dump(mode="json") for f in stage1.findings[:20]],
        },
        "anchors_sample": [
            {
                "label": a.label,
                "anchor_kind": a.anchor_kind,
                "physical_page": a.physical_page,
                "exact_text": a.exact_text[:180],
                "parser_engine": a.parser_engine,
                "basis": a.basis.model_dump(mode="json") if a.basis else None,
            }
            for a in bundle.anchors[:25]
        ],
        "unclear_amounts_sample": [
            {
                "alert_id": u.alert_id,
                "physical_page": u.physical_page,
                "field_name": u.field_name,
                "raw_text": u.raw_text[:80],
                "reason": u.reason,
                "needs_docling_fallback": u.needs_docling_fallback,
            }
            for u in bundle.unclear_amounts[:20]
        ],
        "basis_checks_sample": [
            b.model_dump(mode="json")
            for b in bundle.basis_checks[:12]
        ],
    }


class PdfReviewSubagent:
    """Automatic independent sub-agent invoked after first-pass PDF inspection."""

    def __init__(
        self,
        provider: ModelProvider | None = None,
        *,
        auto_resolve_provider: bool = True,
        reasoning_effort: str = "low",
        timeout: float = 60.0,
    ):
        self._provider = provider
        self._auto_resolve = auto_resolve_provider
        self._reasoning_effort = reasoning_effort
        self._timeout = timeout

    def _resolve_provider(self) -> ModelProvider | None:
        if self._provider is not None:
            return self._provider
        if not self._auto_resolve:
            return None
        if os.environ.get("PYTEST_CURRENT_TEST") and not os.environ.get("VIEWPOINT_ENABLE_LIVE_SUBAGENT_IN_TEST"):
            return None
        candidate = default_provider(reasoning_effort=self._reasoning_effort, call_timeout=min(self._timeout, 300.0))
        return candidate if getattr(candidate, "executable", None) else None

    def review(
        self,
        bundle: DocumentEvidenceBundle,
        stage1: PdfEvidenceReview,
        *,
        calls_dir: Path | None = None,
        cancelled: Callable[[], bool] | None = None,
    ) -> PdfEvidenceReview:
        provider = self._resolve_provider()
        if provider is None:
            return stage1.model_copy(update={
                "subagent_status": "unavailable",
                "subagent_summary": "未检测到可用复查子 Agent 模型服务，已保留全部一阶确定性复查结果。",
            })

        payload = build_subagent_review_payload(bundle, stage1)
        schema = _strict_schema(SubagentReviewOutput.model_json_schema())
        check_cancel = cancelled or (lambda: False)

        from .model_optimization import ModelCallCacheStore, build_exact_cache_key, task_prompt_version

        model_name = str(getattr(provider, "model", "") or "unknown")
        cache_store = ModelCallCacheStore(Path(calls_dir) / "model-cache.sqlite3") if calls_dir is not None else None
        cache_key = build_exact_cache_key(
            model=model_name,
            reasoning_effort=self._reasoning_effort,  # type: ignore[arg-type]
            task="pdf_review",
            prompt_version=task_prompt_version("pdf_review"),
            input_evidence=payload,
            output_schema=schema,
        )

        # 1. O(1) SQLite exact cache lookup (0 model calls)
        if cache_store is not None:
            sqlite_hit = cache_store.get(cache_key)
            if sqlite_hit is not None:
                try:
                    parsed = SubagentReviewOutput.model_validate(sqlite_hit)
                    return _merge_subagent_result(
                        stage1, parsed, model_name=model_name, status="cached", model_calls=0
                    )
                except Exception:
                    pass

        # 2. Legacy folder cache fallback with automatic SQLite backfill
        if calls_dir is not None and hasattr(provider, "cached_response"):
            cached = provider.cached_response("pdf_review", payload, schema, Path(calls_dir))
            if cached is not None:
                raw_cached, _ = cached
                try:
                    parsed = SubagentReviewOutput.model_validate(raw_cached)
                    if cache_store is not None:
                        cache_store.put(cache_key, raw_cached, elapsed_ms=0)
                    return _merge_subagent_result(
                        stage1, parsed, model_name=model_name, status="cached", model_calls=0
                    )
                except Exception:
                    pass

        cleanup_dir: tempfile.TemporaryDirectory[str] | None = None
        if calls_dir is None:
            cleanup_dir = tempfile.TemporaryDirectory(prefix="vp-pdf-review-")
            call_root = Path(cleanup_dir.name)
        else:
            call_root = Path(calls_dir)
            call_root.mkdir(parents=True, exist_ok=True)

        call_key = hashlib.sha256(f"{bundle.original.source_sha256}|{time.time_ns()}".encode()).hexdigest()[:16]
        call_dir = call_root / f"pdf-review-{call_key}"
        call_dir.mkdir(parents=True, exist_ok=True)

        started = time.perf_counter()
        try:
            raw = provider.propose(
                "pdf_review",
                payload,
                schema,
                call_dir,
                time.monotonic() + self._timeout,
                check_cancel,
            )
            parsed = SubagentReviewOutput.model_validate(raw)
            if cache_store is not None:
                cache_store.put(cache_key, raw, elapsed_ms=int((time.perf_counter() - started) * 1000))
            return _merge_subagent_result(
                stage1,
                parsed,
                model_name=model_name,
                status="completed",
                model_calls=1,
            )
        except (ModelFailure, ValueError, OSError, RuntimeError) as exc:
            return stage1.model_copy(update={
                "subagent_status": "failed",
                "subagent_model": str(getattr(provider, "model", "")),
                "subagent_error": f"{type(exc).__name__}: {exc}",
                "subagent_summary": "复查子 Agent 本次调用未完成，已保留一阶确定性复查结果。",
                "subagent_model_calls": 1,
            })
        finally:
            if cleanup_dir is not None:
                cleanup_dir.cleanup()


def _merge_subagent_result(
    stage1: PdfEvidenceReview,
    output: SubagentReviewOutput,
    *,
    model_name: str,
    status: Literal["completed", "cached"],
    model_calls: int,
) -> PdfEvidenceReview:
    sub_findings = [
        ReviewFinding(
            code=issue.code,
            severity=issue.severity,
            source="subagent",
            physical_page=issue.physical_page,
            field_or_anchor=issue.field_or_anchor,
            message=issue.message,
            suggestion=issue.suggestion,
            auto_fixable=issue.auto_fixable,
        )
        for issue in output.issues
    ]
    merged_findings = (*stage1.findings, *sub_findings)
    has_error = output.verdict == "needs_fix" or any(f.severity == "error" for f in merged_findings)
    has_warning = output.verdict == "minor_issues" or any(f.severity == "warning" for f in merged_findings)
    overall: Literal["passed", "passed_with_warnings", "needs_attention"] = (
        "needs_attention" if has_error else "passed_with_warnings" if has_warning else "passed"
    )
    fp_ids = tuple(dict.fromkeys(output.false_positive_alert_ids))
    adjusted_unclear = max(0, stage1.actionable_unclear_count - len(fp_ids))
    return stage1.model_copy(update={
        "overall_status": overall,
        "actionable_unclear_count": adjusted_unclear,
        "findings": merged_findings,
        "subagent_status": status,
        "subagent_model": model_name,
        "subagent_verdict": output.verdict,
        "subagent_summary": output.summary,
        "subagent_model_calls": model_calls,
        "false_positive_alert_ids": fp_ids,
    })


def run_post_pdf_review(
    bundle: DocumentEvidenceBundle,
    document: Document,
    *,
    reading_dir: Path | None = None,
    receipt: ReadingReceipt | None = None,
    packet_pages: dict[int, dict[str, Any]] | None = None,
    use_subagent: bool = True,
    review_provider: ModelProvider | None = None,
    review_subagent: PdfReviewSubagent | None = None,
    calls_dir: Path | None = None,
    timeout: float = 60.0,
    cancelled: Callable[[], bool] | None = None,
) -> PdfEvidenceReview:
    """Run Stage-1 deterministic review and automatically invoke the Review Sub-Agent."""
    stage1 = review_document_evidence(
        bundle,
        document,
        reading_dir=reading_dir,
        receipt=receipt,
        packet_pages=packet_pages,
    )
    if not use_subagent:
        return stage1.model_copy(update={"subagent_status": "skipped_disabled"})
    subagent = review_subagent or PdfReviewSubagent(provider=review_provider, timeout=timeout)
    return subagent.review(bundle, stage1, calls_dir=calls_dir, cancelled=cancelled)
