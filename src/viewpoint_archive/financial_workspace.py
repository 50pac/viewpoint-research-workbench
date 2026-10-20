"""Session-owned financial checks with original-file verification and revocable downloads."""

from __future__ import annotations

import hashlib
import io
import json
import os
import tempfile
import threading
import uuid
from collections import OrderedDict
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Literal

import pdfminer
import pdfplumber
import pypdfium2
from pydantic import Field

from viewpoint_archive._financial_continuations import ContinuationBatch
from viewpoint_archive._financial_values import (
    Arithmetic,
    BoundValue,
    Incomplete,
    Refusal,
    UnresolvedValue,
    compare_values,
    project_filing,
)
from viewpoint_archive._official_history import EvidenceRef, pin, read_ref
from viewpoint_archive.domain import Record
from viewpoint_archive.financial_facts import load_fact_bundle, replay_binding
from viewpoint_archive.publication_history import PublicationLedger, QualifiedMaterials

FinancialValue = BoundValue | UnresolvedValue
Artifact = Literal["pdf", "csv", "json", "prior_pdf", "current_pdf"]
_ENGINE_FILES = (
    "financial_analysis.py",
    "financial_interpretation.py", "financial_dimensions_annual.py", "financial_dimensions_annual_summary.py",
    "financial_dimensions_quarter.py",
    "financial_dimensions_halfyear.py", "financial_dimensions_summary.py", "financial_proof_codec.py",
    "financial_extended.py", "financial_dimensions.py", "financial_dimensions_words.py", "filing_intake.py",
    "research_coverage.py", "_research_financial.py",
    "domain.py", "corpus.py", "_pdf_reading.py", "pdf_reading.py",
    "financial_facts.py", "_financial_pdf.py", "_financial_words.py",
    "_financial_context.py", "_financial_periods.py", "_financial_table_facts.py",
    "_financial_continuations.py", "_official_history.py", "publication_history.py",
    "_financial_values.py", "financial_workspace.py", "_financial_exports.py",
)


def _encoded(value: Record, *, exclude: set[str] | None = None) -> bytes:
    return (json.dumps(value.model_dump(mode="json", exclude=exclude), ensure_ascii=False,
                       sort_keys=True, indent=2) + "\n").encode("utf-8")


def _sha(content: bytes) -> str:
    return hashlib.sha256(content).hexdigest()


def _relative(root: Path, name: str) -> Path:
    reference = EvidenceRef(path=name, sha256="0" * 64)
    result = (root / reference.path).resolve()
    if not result.is_relative_to(root.resolve()):
        raise ValueError("工作区路径越界")
    return result


def _engine_hashes() -> tuple[tuple[str, str], ...]:
    directory = Path(__file__).parent
    return tuple((name, _sha((directory / name).read_bytes())) for name in _ENGINE_FILES)


def _parser_identity() -> tuple[tuple[str, str], ...]:
    return (("pdfplumber", pdfplumber.__version__), ("pdfminer", pdfminer.__version__),
            ("pypdfium2", str(pypdfium2.PYPDFIUM_INFO)))


class WorkspaceConfig(Record):
    schema_version: Literal["financial-workspace-v1"]
    financial_root: str
    evidence_root: str
    facts: EvidenceRef
    ledger: EvidenceRef
    receipts_dir: str


class Pick(Record):
    filing_id: str = Field(pattern=r"^\d{6}-20\d{2}(?:Q1|Q3|H1|FY)$")
    observation_id: str | None = None


class Selection(Record):
    company: str = Field(min_length=1, max_length=100)
    cutoff: date
    prior: Pick | None = None
    current: Pick | None = None


class ReplayWitness(Record):
    filing_id: str
    facts_sha256: str
    filing_sha256: str
    pdf_sha256: str
    dependency_sha256: str
    engine_sha256: str
    parser_identity: tuple[tuple[str, str], ...]
    method: Literal["bounded-filing-replay"] = "bounded-filing-replay"


class CheckStep(Record):
    name: str
    state: Literal["passed", "refused", "incomplete"]
    detail: str


class FinancialReview(Record):
    schema_version: Literal["financial-review-v1"] = "financial-review-v1"
    id: str = Field(pattern=r"^[0-9a-f]{64}$")
    selection: Selection
    facts_ref: EvidenceRef
    ledger_sha256: str
    history: QualifiedMaterials
    values: tuple[FinancialValue, ...]
    witnesses: tuple[ReplayWitness, ...]
    outcome: Arithmetic | Refusal | Incomplete
    steps: tuple[CheckStep, ...]
    human_confirmation: Literal["pending"] = "pending"


class FilingChoices(Record):
    filing_id: str
    values: tuple[FinancialValue, ...]


@dataclass(frozen=True)
class PagePreview:
    filing_id: str
    physical_page: int
    png: bytes


@dataclass(frozen=True)
class ReviewView:
    token: str
    receipt: FinancialReview
    choices: tuple[FilingChoices, ...]
    previews: tuple[PagePreview, ...] = ()


@dataclass(frozen=True)
class Download:
    filename: str
    mime: str
    content: bytes


class WorkspaceReplay(Record):
    status: Literal["matches", "mismatch", "unavailable"]
    detail: str


def _publish(path: Path, data: bytes) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(dir=path.parent, suffix=".tmp", delete=False) as stream:
            temporary = Path(stream.name)
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        try:
            os.link(temporary, path)
        except FileExistsError:
            if path.read_bytes() != data:
                raise ValueError("核对记录同名内容不同，不覆盖")
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)
    return path


class FinancialWorkspace:
    def __init__(self, root: Path, config_ref: EvidenceRef, config: WorkspaceConfig):
        self.root, self.config_ref, self.config = root, config_ref, config
        self.financial_root = _relative(root, config.financial_root)
        self.evidence_root = _relative(root, config.evidence_root)
        self.receipts_dir = _relative(root, config.receipts_dir)
        read_ref(root, config.ledger)
        self.ledger = PublicationLedger.load(_relative(root, config.ledger.path),
                                             financial_root=self.financial_root,
                                             evidence_root=self.evidence_root)
        self._engine = _engine_hashes()
        self._parser = _parser_identity()
        self._batch: ContinuationBatch | None = None
        self._verified: OrderedDict[str, ReplayWitness] = OrderedDict()
        self._lock = threading.RLock()
        self._token: str | None = None
        self._active: ReviewView | None = None
        self._errors: OrderedDict[str, str] = OrderedDict()
        self._research_cache: OrderedDict[tuple, object] = OrderedDict()

    @classmethod
    def open(cls, config: Path) -> FinancialWorkspace:
        config = Path(config).resolve()
        root = config.parent
        reference = pin(root, config)
        parsed = WorkspaceConfig.model_validate_json(read_ref(root, reference))
        return cls(root, reference, parsed)

    def clear(self) -> None:
        with self._lock:
            self._token = None
            self._active = None

    def _receipt_path(self, review_id: str) -> Path:
        return _relative(self.root, f"{self.config.receipts_dir}/review-{review_id}.json")

    def _fail(self, token: str | None, detail: str) -> None:
        with self._lock:
            if token is not None and self._token == token:
                self._active = None
                self._errors[token] = detail
                while len(self._errors) > 8:
                    self._errors.popitem(last=False)

    def current(self, token: str) -> ReviewView | None:
        with self._lock:
            if token in self._errors:
                raise ValueError(self._errors[token])
            return self._active if self._token == token else None

    def _inputs(self, company: str, cutoff: date) -> QualifiedMaterials:
        read_ref(self.root, self.config_ref)
        read_ref(self.root, self.config.facts)
        read_ref(self.root, self.config.ledger)
        if _engine_hashes() != self._engine:
            raise ValueError("核验程序已变化，请重新打开财务工作区")
        if _parser_identity() != self._parser:
            raise ValueError("PDF解析器运行时身份已变化，原件回放依据失效")
        return self.ledger.qualify(company=company, cutoff=cutoff)

    def catalog(self, *, company: str, cutoff: date) -> QualifiedMaterials:
        with self._lock:
            token = self._token
        try:
            return self._inputs(company, cutoff)
        except Exception as exc:
            self._fail(token, f"来源核验失败，已撤下当前结果：{exc}")
            raise

    def _facts(self) -> ContinuationBatch:
        if self._batch is None:
            loaded = load_fact_bundle(_relative(self.root, self.config.facts.path))
            if not isinstance(loaded, ContinuationBatch):
                raise ValueError("财务工作区需要指定最终v5证明包")
            self._batch = loaded
        return self._batch

    def _dependency(self, history: QualifiedMaterials) -> str:
        payload = {"config": self.config_ref.model_dump(), "facts": self.config.facts.model_dump(),
                   "ledger": self.config.ledger.model_dump(), "ledger_sha256": history.ledger_sha256,
                   "materials": [m.model_dump(mode="json") for m in history.materials],
                   "engine": self._engine, "parser": self._parser}
        return _sha(json.dumps(payload, sort_keys=True, ensure_ascii=False).encode("utf-8"))

    def _verify_filing(self, history: QualifiedMaterials, filing, *, force: bool) -> ReplayWitness:
        material = next(m for m in history.materials if m.source.filing_id == filing.filing_id)
        if filing.failure is not None or filing.source != material.source:
            raise ValueError("财务证明包与当前原件来源不一致")
        if not filing.observations:
            raise ValueError("当前财报没有可回放的观测，不能给出已核金额")
        witness = ReplayWitness(
            filing_id=filing.filing_id, facts_sha256=self.config.facts.sha256,
            filing_sha256=_sha(_encoded(filing)), pdf_sha256=material.source.pdf_sha256,
            dependency_sha256=self._dependency(history),
            engine_sha256=_sha(json.dumps(self._engine).encode("utf-8")),
            parser_identity=self._parser,
        )
        key = _sha(_encoded(witness))
        with self._lock:
            cached = key in self._verified
        if force or not cached:
            replayed = replay_binding(self.financial_root, self._facts(),
                                      observation_id=filing.observations[0].id)
            if replayed.status != "matches":
                raise ValueError(f"原财报完整有界页回放失败：{replayed.detail}")
            after = self._inputs(history.company, history.cutoff)
            if after != history or self._dependency(after) != witness.dependency_sha256:
                raise ValueError("原件回放期间来源发生变化，结果已丢弃")
            with self._lock:
                self._verified[key] = witness
                self._verified.move_to_end(key)
                while len(self._verified) > 16:
                    self._verified.popitem(last=False)
        return witness

    def _evaluate(self, selection: Selection, *, force: bool = False
                  ) -> tuple[FinancialReview, tuple[FilingChoices, ...]]:
        history = self._inputs(selection.company, selection.cutoff)
        decisions = {d.filing_id: d for d in history.decisions}
        picks = tuple(p for p in (selection.prior, selection.current) if p is not None)
        for pick in picks:
            if pick.filing_id not in decisions:
                raise ValueError("所选财报不在当前固定来源集合内")
        blocked = next((decisions[p.filing_id] for p in picks
                        if decisions[p.filing_id].code != "selected"), None)
        steps = [CheckStep(name="历史资格", state="refused" if blocked else "passed",
                           detail=blocked.detail if blocked else "已按本次公司和截止日重核全部材料")]
        witnesses, choices, selected = [], [], []
        if blocked:
            outcome = Refusal(code=blocked.code, detail=blocked.detail)
        else:
            batch = self._facts() if picks else None
            files = {f.filing_id: f for f in batch.filings} if batch else {}
            projected = {}
            for filing_id in dict.fromkeys(p.filing_id for p in picks):
                if filing_id not in files:
                    raise ValueError("所选财报不在固定财务证明包内")
                filing = files[filing_id]
                witnesses.append(self._verify_filing(history, filing, force=force))
                values = project_filing(filing)
                choices.append(FilingChoices(filing_id=filing_id, values=values))
                projected[filing_id] = {v.observation_id: v for v in values}
                steps.append(CheckStep(name=f"原件与有界证明：{filing_id}", state="passed",
                                       detail="完整财报有界原页、词页及派生证明与原件回放依据一致"))
            for pick in picks:
                if pick.observation_id is not None:
                    value = projected[pick.filing_id].get(pick.observation_id)
                    if value is None:
                        raise ValueError("所选观测不属于本次财报的最终观测槽")
                    selected.append(value)
            if (selection.prior is None or selection.current is None
                    or selection.prior.observation_id is None or selection.current.observation_id is None):
                outcome = Incomplete(detail="请选择两侧财报及各自的一列观测，再核对金额")
            else:
                outcome = compare_values(*selected)
        steps.append(CheckStep(name="列示金额比较",
                               state=("passed" if isinstance(outcome, Arithmetic) else
                                      "incomplete" if isinstance(outcome, Incomplete) else "refused"),
                               detail=(outcome.limitation if isinstance(outcome, Arithmetic) else outcome.detail)))
        after = self._inputs(selection.company, selection.cutoff)
        if after != history:
            raise ValueError("核验过程中来源或历史资格发生变化")
        receipt = FinancialReview(id="0" * 64, selection=selection, facts_ref=self.config.facts,
                                  ledger_sha256=history.ledger_sha256, history=history,
                                  values=tuple(selected), witnesses=tuple(witnesses), outcome=outcome,
                                  steps=tuple(steps))
        receipt = receipt.model_copy(update={"id": _sha(_encoded(receipt, exclude={"id"}))})
        return receipt, tuple(choices)

    def _pdf_bytes(self, receipt: FinancialReview, side: Literal["prior", "current"]) -> tuple[str, bytes]:
        pick = getattr(receipt.selection, side)
        if pick is None or not any(v.filing_id == pick.filing_id for v in receipt.values):
            raise ValueError("本侧尚无通过来源与历史核验的金额，不能下载原件")
        material = next(m for m in receipt.history.materials if m.source.filing_id == pick.filing_id)
        data = read_ref(self.financial_root,
                        EvidenceRef(path=material.source.pdf_object, sha256=material.source.pdf_sha256))
        return pick.filing_id, data

    def _previews(self, receipt: FinancialReview) -> tuple[PagePreview, ...]:
        previews, seen = [], set()
        for side, value in zip(("prior", "current"), receipt.values):
            if side not in {"prior", "current"}:
                continue
            filing_id, data = self._pdf_bytes(receipt, side)
            pages = {piece.physical_page for piece in value.evidence if piece.role == "value"}
            if value.row is not None and value.row.kind == "continuation":
                pages.update(piece.physical_page for piece in value.evidence if piece.role == "header")
            if len(pages) > 3:
                raise ValueError("原表预览页数超出本次选值范围")
            with pypdfium2.PdfDocument(data) as document:
                for number in sorted(pages):
                    if (filing_id, number) in seen:
                        continue
                    seen.add((filing_id, number))
                    page = document[number - 1]
                    bitmap = page.render(scale=1.4)
                    try:
                        stream = io.BytesIO()
                        bitmap.to_pil().save(stream, format="PNG")
                        previews.append(PagePreview(filing_id, number, stream.getvalue()))
                    finally:
                        bitmap.close()
                        page.close()
        return tuple(previews)

    def review(self, selection: Selection) -> ReviewView:
        with self._lock:
            token = uuid.uuid4().hex
            self._token, self._active = token, None
        try:
            selection = Selection.model_validate(selection.model_dump())
            receipt, choices = self._evaluate(selection)
            previews = self._previews(receipt) if not isinstance(receipt.outcome, Incomplete) else ()
            final_history = self._inputs(selection.company, selection.cutoff)
            if final_history != receipt.history:
                raise ValueError("生成原表预览期间来源发生变化")
            with self._lock:
                if self._token != token:
                    raise ValueError("选择已改变，已丢弃上一选择的结果")
                if not isinstance(receipt.outcome, Incomplete):
                    _publish(self._receipt_path(receipt.id), _encoded(receipt))
                view = ReviewView(token, receipt, choices, previews)
                self._active = view
                return view
        except Exception as exc:
            self._fail(token, f"本次核对失败，已撤下当前结果：{exc}")
            raise

    def analyze(self, token: str, filing_id: str):
        """Revalidate the prepared sources and publish a separate deterministic analysis."""
        from .financial_analysis import analyze_filing

        try:
            view = self.current(token)
            if view is None:
                raise ValueError("选择或工作区已改变，分析入口已失效")
            fresh, choices = self._evaluate(view.receipt.selection)
            if fresh != view.receipt or choices != view.choices:
                raise ValueError("当前来源或金额观测与准备记录不同")
            selected = next((c for c in choices if c.filing_id == filing_id), None)
            if selected is None:
                raise ValueError("没有通过本次来源核验的所选财报")
            values = selected.values
            dimensions = None
            source_review = fresh.model_dump(mode="json")
            reading = _relative(self.root, f"outputs/pdf-reading-v2/{filing_id}")
            if (reading / "latest.json").exists():
                from .pdf_reading import load_reading_record
                from .research_coverage import supplemental_financial_values

                material = next(m for m in fresh.history.materials if m.source.filing_id == filing_id)
                _, reading_receipt = load_reading_record(reading)
                if reading_receipt.source_sha256 != material.source.pdf_sha256:
                    raise ValueError("补充阅读包与已核验的财报来源不同")
                key = ("supplement", filing_id, material.source.pdf_sha256, reading_receipt.packet_sha256)
                with self._lock:
                    addition = self._research_cache.get(key)
                if addition is None:
                    addition = supplemental_financial_values(
                        _relative(self.financial_root, material.source.pdf_object), reading,
                        filing_id=filing_id, expected_sha256=material.source.pdf_sha256)
                    with self._lock:
                        self._research_cache[key] = addition
                        while len(self._research_cache) > 4:
                            self._research_cache.popitem(last=False)
                values = (*values, *addition.values)
                proof = _encoded(addition)
                proof_path = _publish(self.receipts_dir / f"supplement-{_sha(proof)}.json", proof)
                source_review["supplemental_proof"] = {
                    "path": str(proof_path.relative_to(self.root)), "sha256": _sha(proof),
                    "rules_sha256": addition.rules_sha256, "attempted_pages": addition.attempted_pages,
                    "omitted_candidate_pages": addition.omitted_candidate_pages,
                    "values": len(addition.values),
                    "refusals": [r.model_dump(mode="json") for r in addition.refusals],
                    "human_confirmation": "pending"}
                from .financial_dimensions import prepare_dimensions
                from .financial_dimensions import rules_digest as dimension_rules
                dimension_key = ("dimensions",filing_id,material.source.pdf_sha256,
                                 reading_receipt.packet_sha256,dimension_rules())
                with self._lock:
                    dimensions = self._research_cache.get(dimension_key)
                if dimensions is None:
                    dimensions = prepare_dimensions(_relative(self.financial_root,material.source.pdf_object),reading,
                        filing_id=filing_id,expected_sha256=material.source.pdf_sha256,bound_values=values)
                    with self._lock:
                        self._research_cache[dimension_key] = dimensions
                        while len(self._research_cache)>8:
                            self._research_cache.popitem(last=False)
                source_review["dimension_proof"] = {"source_sha256":dimensions.pdf_sha256,
                    "rules_sha256":dimensions.rules_sha256,"attempted_pages":dimensions.attempted_pages,
                    "omitted_candidate_pages":dimensions.omitted_candidate_pages,
                    "bound_values":len(dimensions.values),
                    "calculated_dimensions":sum(d.status=="calculated" for d in dimensions.dimensions)}
            else:
                source_review["supplemental_proof"] = {"state": "unavailable",
                    "reason": "当前财报尚无完整阅读包；仅使用既有v5观测。"}
            report = analyze_filing(values, filing_id, fresh.id, source_review,dimensions=dimensions)
            content = _encoded(report)
            _publish(self.receipts_dir / f"analysis-{_sha(content)}.json", content)
            after = self._inputs(fresh.selection.company, fresh.selection.cutoff)
            if after != fresh.history or self.current(token) is not view:
                raise ValueError("分析期间来源或选择发生变化")
            return report
        except Exception as exc:
            self._fail(token, f"分析核验失败，当前结果已撤下：{exc}")
            raise

    def structured_notes(self, token: str, filing_id: str):
        """Add note interpretation independently of frozen financial report fields."""
        from .financial_notes import analyze_notes
        from .pdf_reading import load_reading_record
        view = self.current(token)
        if view is None:
            raise ValueError("当前财报选择已失效")
        history = self._inputs(view.receipt.selection.company, view.receipt.selection.cutoff)
        if history != view.receipt.history:
            raise ValueError("附注所用历史来源已改变")
        material = next((m for m in history.materials if m.source.filing_id == filing_id), None)
        if material is None:
            raise ValueError("附注材料不在当前已核来源中")
        document, receipt = load_reading_record(_relative(self.root, f"outputs/pdf-reading-v2/{filing_id}"))
        if receipt.source_sha256 != material.source.pdf_sha256:
            raise ValueError("附注阅读包与原件来源不一致")
        result = analyze_notes(document)
        if self.current(token) is not view or self._inputs(history.company, history.cutoff) != history:
            raise ValueError("附注分析期间选择或来源改变")
        return result

    def research_coverage(self, token: str, filing_id: str):
        """Full reading coverage is available only for an active, qualified filing selection."""
        from .pdf_reading import load_reading_record
        from .research_coverage import build_research_coverage

        try:
            view = self.current(token)
            if view is None or not any(c.filing_id == filing_id for c in view.choices):
                raise ValueError("当前选择未授权这份财报的阅读索引")
            history = self._inputs(view.receipt.selection.company, view.receipt.selection.cutoff)
            if history != view.receipt.history:
                raise ValueError("阅读索引的历史资格已变化")
            material = next(m for m in history.materials if m.source.filing_id == filing_id)
            if not any(d.filing_id == filing_id and d.code == "selected" for d in history.decisions):
                raise ValueError("财报未通过当前历史资格核验")
            reading = _relative(self.root, f"outputs/pdf-reading-v2/{filing_id}")
            _, receipt = load_reading_record(reading)
            if receipt.source_sha256 != material.source.pdf_sha256:
                raise ValueError("完整阅读包与所选原PDF不符")
            key = ("coverage", filing_id, material.source.pdf_sha256, receipt.packet_sha256)
            with self._lock:
                coverage = self._research_cache.get(key)
            if coverage is None:
                coverage = build_research_coverage(_relative(self.financial_root, material.source.pdf_object),
                    reading, expected_sha256=material.source.pdf_sha256)
                with self._lock:
                    self._research_cache[key] = coverage
                    while len(self._research_cache) > 4:
                        self._research_cache.popitem(last=False)
            after = self._inputs(view.receipt.selection.company, view.receipt.selection.cutoff)
            if after != history or self.current(token) is not view:
                raise ValueError("读取完整索引期间来源或选择发生变化")
            return coverage
        except Exception as exc:
            self._fail(token, f"完整阅读索引核验失败，当前结果已撤下：{exc}")
            raise

    def coverage_preview(self, token: str, filing_id: str, item_id: str) -> bytes:
        from .research_coverage import preview_coverage_item

        try:
            coverage = self.research_coverage(token, filing_id)
            view = self.current(token)
            material = next(m for m in view.receipt.history.materials if m.source.filing_id == filing_id)
            content = preview_coverage_item(_relative(self.financial_root, material.source.pdf_object),
                                            coverage, item_id)
            if self.research_coverage(token, filing_id) != coverage or self.current(token) is not view:
                raise ValueError("生成原页预览期间来源或选择发生变化")
            return content
        except Exception as exc:
            self._fail(token, f"原页预览核验失败，当前结果已撤下：{exc}")
            raise

    def download_analysis(self, token: str, filing_id: str, artifact: str) -> bytes:
        from .financial_analysis import analysis_html

        if artifact not in {"html", "json"}:
            raise ValueError("分析下载格式无效")
        report = self.analyze(token, filing_id)
        return analysis_html(report) if artifact == "html" else _encoded(report)

    def download(self, token: str, artifact: Artifact) -> Download:
        try:
            view = self.current(token)
            if view is None:
                raise ValueError("选择或工作区已改变，这个下载入口已失效")
            if artifact not in {"pdf", "csv", "json", "prior_pdf", "current_pdf"}:
                raise ValueError("下载格式无效")
            if isinstance(view.receipt.outcome, Incomplete):
                raise ValueError("请先选择两列并完成核对")
            fresh, _ = self._evaluate(view.receipt.selection)
            if fresh != view.receipt:
                raise ValueError("当前来源重新核对结果与该记录不同")
            if artifact in {"prior_pdf", "current_pdf"}:
                side = "prior" if artifact == "prior_pdf" else "current"
                filing_id, content = self._pdf_bytes(fresh, side)
                result = Download(f"原财报-{filing_id}.pdf", "application/pdf", content)
            else:
                from viewpoint_archive._financial_exports import render_financial

                content = render_financial(fresh, artifact)
                mime = {"pdf": "application/pdf", "csv": "text/csv", "json": "application/json"}[artifact]
                result = Download(f"财务核对-{fresh.id[:12]}.{artifact}", mime, content)
            after = self._inputs(fresh.selection.company, fresh.selection.cutoff)
            if after != fresh.history:
                raise ValueError("下载生成期间来源发生变化")
            with self._lock:
                if self._token != token or self._active is not view:
                    raise ValueError("下载生成期间选择已改变，该下载已撤销")
            return result
        except Exception as exc:
            self._fail(token, f"下载核验失败，当前结果已撤下：{exc}")
            raise

    def replay(self, review_id: str) -> WorkspaceReplay:
        with self._lock:
            token = (self._token if self._active is not None
                     and self._active.receipt.id == review_id else None)
        try:
            if len(review_id) != 64 or any(c not in "0123456789abcdef" for c in review_id):
                raise ValueError("核对记录编号无效")
            data = self._receipt_path(review_id).read_bytes()
            receipt = FinancialReview.model_validate_json(data)
            if (receipt.id != review_id or _sha(_encoded(receipt, exclude={"id"})) != review_id
                    or _encoded(receipt) != data):
                raise ValueError("核对记录内容摘要不符")
            actual, _ = self._evaluate(receipt.selection, force=True)
            if actual != receipt:
                raise ValueError("原件重提、历史资格、完整证据或列示算术与保存记录不符")
            return WorkspaceReplay(status="matches", detail="原件有界页重新解析及核对结果回放一致，人工仍待核")
        except OSError as exc:
            self._fail(token, f"原件回放无法完成，当前结果已撤下：{exc}")
            return WorkspaceReplay(status="unavailable", detail=str(exc))
        except (ValueError, KeyError, TypeError, StopIteration) as exc:
            self._fail(token, f"原件回放不一致，当前结果已撤下：{exc}")
            return WorkspaceReplay(status="mismatch", detail=str(exc))
