"""Pure, source-fragment projections and same-disclosure listed-amount arithmetic."""

from __future__ import annotations

import math
from decimal import ROUND_HALF_UP, Context, Decimal, localcontext
from typing import Literal, TypeAlias

from pydantic import Field, model_validator

from viewpoint_archive._financial_context import ContextMetric, ContextScale
from viewpoint_archive._financial_continuations import ContinuationFiling, ContinuationView
from viewpoint_archive._financial_pdf import BBox
from viewpoint_archive._financial_periods import CalendarInterval, PeriodBoundMeaning
from viewpoint_archive._financial_table_facts import RecoveredObservation
from viewpoint_archive.domain import Record

Role = Literal["value", "label", "header", "unit", "period", "scope", "adjustment", "continuation"]
Adjustment = Literal["adjusted", "unadjusted", "restated", "not_stated"]
ValueState = Literal["numeric", "blank", "dash", "not_applicable", "invalid"]
Scope = Literal["consolidated", "company"]
_SHIFT = {"元": 0, "千元": 3, "万元": 4, "百万元": 6, "亿元": 8}


class EvidencePiece(Record):
    id: str = Field(min_length=1)
    role: Role
    kind: Literal["cell", "line", "word"]
    physical_page: int = Field(ge=1, strict=True)
    bbox: BBox
    exact_text: str

    @model_validator(mode="after")
    def location(self) -> EvidencePiece:
        if (not all(math.isfinite(x) for x in self.bbox)
                or self.bbox[0] > self.bbox[2] or self.bbox[1] > self.bbox[3]):
            raise ValueError("原文片段坐标无效")
        return self


class RowLocator(Record):
    kind: Literal["native_grid", "word_witness", "continuation"]
    table_id: str
    row_id: str
    slot: int = Field(ge=0, strict=True)
    value_id: str
    label_ids: tuple[str, ...]
    segment_id: str | None = None
    seeds: tuple[str, ...] = ()

    @model_validator(mode="after")
    def closed_shape(self) -> RowLocator:
        if not self.table_id or not self.row_id or not self.value_id or not self.label_ids:
            raise ValueError("金额行定位必须有表、行、值和原始标签")
        if (self.kind == "continuation") != (self.segment_id is not None and bool(self.seeds)):
            raise ValueError("续页定位必须有片段与种子，普通行不得附续页状态")
        if self.kind != "continuation" and (self.segment_id is not None or self.seeds):
            raise ValueError("普通行不能附续页状态")
        return self


class _Value(Record):
    filing_id: str
    observation_id: str
    pdf_sha256: str
    metric: ContextMetric
    value_state: ValueState
    raw_value: str
    original_decimal: Decimal | None
    evidence: tuple[EvidencePiece, ...]
    human_confirmation: Literal["pending"] = "pending"


def _scaled(value: Decimal, scale: ContextScale) -> Decimal:
    sign, digits, exponent = value.as_tuple()
    return Decimal((sign, digits, exponent + _SHIFT[scale]))


class BoundValue(_Value):
    state: Literal["mechanically_bound"] = "mechanically_bound"
    amount_cny: Decimal
    scope: Scope
    interval: CalendarInterval
    currency: Literal["CNY"] = "CNY"
    scale: ContextScale
    adjustment: Adjustment
    row: RowLocator

    @model_validator(mode="after")
    def complete_value(self) -> BoundValue:
        if (self.value_state != "numeric" or self.original_decimal is None
                or not self.original_decimal.is_finite() or not self.amount_cny.is_finite()
                or _scaled(self.original_decimal, self.scale) != self.amount_cny):
            raise ValueError("绑定金额必须为有限原值和一致的人民币金额")
        roles = {piece.role for piece in self.evidence}
        value_ids = {p.id for p in self.evidence if p.role == "value"}
        label_ids = {p.id for p in self.evidence if p.role == "label"}
        if (not {"value", "label", "header", "unit", "period", "scope"} <= roles
                or self.row.value_id not in value_ids or not set(self.row.label_ids) <= label_ids):
            raise ValueError("绑定金额必须保留完整原文和行定位依据")
        return self


class UnresolvedValue(_Value):
    state: Literal["unresolved"] = "unresolved"
    amount_cny: Decimal | None
    scope: Scope | None
    interval: CalendarInterval | None
    currency: Literal["CNY"] | None
    scale: ContextScale | None
    adjustment: Adjustment
    row: RowLocator | None
    reasons: tuple[str, ...] = Field(min_length=1)


FinancialValue: TypeAlias = BoundValue | UnresolvedValue


class SameRowProof(Record):
    filing_id: str
    pdf_sha256: str
    prior: RowLocator
    current: RowLocator


class PositiveRatio(Record):
    kind: Literal["positive"] = "positive"
    percent: Decimal
    display_percent: str  # Numeric text rounded to two places; excludes the percent sign.


class NoRatio(Record):
    kind: Literal["unavailable"] = "unavailable"
    reason: Literal["zero_prior", "negative_prior"]


class Arithmetic(Record):
    kind: Literal["listed_arithmetic"] = "listed_arithmetic"
    proof: SameRowProof
    difference_cny: Decimal
    ratio: PositiveRatio | NoRatio
    formula: str
    precision: int
    rounding: str
    limitation: str
    economic_comparability: Literal["not_confirmed"] = "not_confirmed"


class Refusal(Record):
    kind: Literal["refused"] = "refused"
    code: str
    detail: str


class Incomplete(Record):
    kind: Literal["incomplete"] = "incomplete"
    detail: str


Outcome: TypeAlias = Arithmetic | Refusal | Incomplete


class _RowUnproven(ValueError):
    pass


class _Index:
    def __init__(self, filing: ContinuationFiling):
        self.filing = filing
        self.regions = {r.id: r for page in filing.evidence.pages for r in page.regions}
        self.tables = {t.id: t for page in filing.evidence.pages for t in page.tables}
        self.words = {w.id: w for page in filing.baseline.words.pages for w in page.words}
        self.origins = {o.projected_region_id: o for o in filing.baseline.recovery.origins}

    def pieces(self, role: Role, identifiers: tuple[str, ...]) -> tuple[EvidencePiece, ...]:
        output = []
        for identifier in identifiers:
            if identifier in self.regions:
                source = self.regions[identifier]
                output.append(EvidencePiece(id=source.id, role=role, kind=source.kind,
                                            physical_page=source.physical_page, bbox=source.bbox,
                                            exact_text=source.exact_text))
            else:
                word_ids = ((identifier,) if identifier in self.words else
                            self.origins[identifier].word_ids if identifier in self.origins else ())
                if not word_ids:
                    raise ValueError(f"财务证据未对应原始格或词：{identifier}")
                for word_id in word_ids:
                    word = self.words[word_id]
                    output.append(EvidencePiece(id=word.id, role=role, kind="word", physical_page=word.page,
                                                bbox=word.bbox, exact_text=word.text))
        return tuple(output)

    def native_row(self, base) -> RowLocator:
        table_id = base.meaning.presentation.table_id
        table = self.tables.get(table_id)
        if table is None:
            raise _RowUnproven("原生表不存在")
        matches = [(n, c) for n, row in enumerate(table.grid) for c, value in enumerate(row)
                   if value == base.value_evidence]
        if len(matches) != 1:
            raise _RowUnproven("金额格未唯一对应原生表行列")
        n, column = matches[0]
        if not base.row_label_evidence or not set(base.row_label_evidence) <= set(table.grid[n]):
            raise _RowUnproven("行标签与金额不在同一原生行")
        return RowLocator(kind="native_grid", table_id=table.id, row_id=f"{table.id}:row:{n}",
                          slot=column, value_id=base.value_evidence, label_ids=base.row_label_evidence)

    def word_row(self, observation: RecoveredObservation) -> RowLocator:
        base = observation.base
        statements = [s for s in self.filing.baseline.recovery.statements if s.id == observation.statement_id]
        if len(statements) != 1 or base.meaning.presentation.table_id != observation.statement_id:
            raise _RowUnproven("恢复观测与唯一原词报表不符")
        statement = statements[0]
        origin = self.origins.get(base.value_evidence)
        if origin is None or origin.operation != "value-lane" or len(origin.word_ids) != 1:
            raise _RowUnproven("恢复金额不是单个原词金额槽")
        rows = [row for row in statement.rows if row.id == origin.witness_id]
        if len(rows) != 1:
            raise _RowUnproven("恢复金额未唯一对应原词行")
        row = rows[0]
        slots = [n for n, word_id in enumerate(row.value_word_ids) if word_id == origin.word_ids[0]]
        if len(slots) != 1 or len(row.value_word_ids) != len(statement.columns):
            raise _RowUnproven("恢复金额列不唯一或列数不一致")
        slot = slots[0]
        column = statement.columns[slot]
        header_words = {p.id for p in self.pieces("header", base.header_path)}
        expected_headers = {column.annual_header_word_id, column.scope_header_word_id,
                            *column.adjustment_word_ids}
        if not expected_headers <= header_words:
            raise _RowUnproven("恢复金额的年份、主体或调整列未证明")
        labels = tuple(p.id for p in self.pieces("label", base.row_label_evidence))
        if labels != row.label_word_ids:
            raise _RowUnproven("恢复金额的原词行标签不一致")
        value = self.words[origin.word_ids[0]]
        if value.page != statement.physical_page or not column.logical_lane[0] <= value.bbox[2] <= column.logical_lane[1]:
            raise _RowUnproven("原词金额不属于报表列")
        return RowLocator(kind="word_witness", table_id=statement.id, row_id=row.id, slot=slot,
                          value_id=value.id, label_ids=labels)

    def continued_row(self, observation: ContinuationView) -> RowLocator:
        row = self.native_row(observation.original.base)
        segments = [s for s in self.filing.segments if s.id == observation.meaning.segment_id]
        if len(segments) != 1:
            raise _RowUnproven("续页金额缺少唯一闭合片段")
        segment = segments[0]
        targets = [t for t in segment.targets if t.original_observation_id == observation.original_observation_id]
        if len(targets) != 1 or segment.target_table_id != row.table_id:
            raise _RowUnproven("续页目标格与闭合片段不符")
        lane_index = targets[0].lane_index
        if not 0 <= lane_index < len(segment.lanes):
            raise _RowUnproven("续页列索引无效")
        lane = segment.lanes[lane_index]
        if (lane.role != "value" or lane.target_index != row.slot or row.value_id not in lane.target_slots
                or lane.seed_observation_ids != observation.meaning.seed_observation_ids):
            raise _RowUnproven("续页值、列或种子不一致")
        source_table = self.tables[segment.source_table_id]
        target_table = self.tables[segment.target_table_id]
        if source_table.physical_page + 1 != target_table.physical_page:
            raise _RowUnproven("续页种子不是相邻前页")
        if (not 0 <= lane.source_index < len(source_table.grid[0])
                or lane.source_slots != tuple(cells[lane.source_index] for cells in source_table.grid)
                or lane.target_slots != tuple(cells[row.slot] for cells in target_table.grid)):
            raise _RowUnproven("续页列证明与实际源表或目标表格槽不符")
        seeds = {o.id: o for o in self.filing.baseline.baseline.observations}
        if not lane.seed_observation_ids:
            raise _RowUnproven("续页缺少种子")
        for identifier in lane.seed_observation_ids:
            seed = seeds[identifier]
            context = seed.base.meaning
            if (not isinstance(seed.meaning, PeriodBoundMeaning)
                    or seed.base.value_evidence not in lane.source_slots
                    or context.presentation.table_id != source_table.id
                    or not set(seed.base.header_path) <= set(lane.source_slots)
                    or seed.meaning.interval != observation.meaning.interval
                    or context.scope.value != observation.meaning.scope
                    or context.unit.scale != observation.meaning.scale
                    or context.presentation.adjustment != observation.meaning.adjustment):
                raise _RowUnproven("续页继承口径与原始种子不一致")
        return row.model_copy(update={"kind": "continuation", "segment_id": segment.id,
                                      "seeds": lane.seed_observation_ids})


def _period_references(meaning) -> tuple[str, ...]:
    proofs = (meaning.agreeing_proofs if isinstance(meaning, PeriodBoundMeaning)
              else meaning.applicable_proofs)
    identifiers = []
    for proof in proofs:
        for name in ("target_headers", "source_regions", "title_regions", "caption_regions",
                     "definition_row_regions", "target_annual_headers", "accounting_section_regions",
                     "recurring_calendar_regions"):
            identifiers.extend(getattr(proof, name, ()))
    return tuple(dict.fromkeys(identifiers))


def _context_evidence(index: _Index, base, meaning) -> tuple[EvidencePiece, ...]:
    context = base.meaning
    pieces = [*index.pieces("value", (base.value_evidence,)),
              *index.pieces("label", base.row_label_evidence),
              *index.pieces("header", (*base.header_path, *context.title_regions)),
              *index.pieces("adjustment", context.presentation.marker_regions),
              *index.pieces("period", _period_references(meaning))]
    if context.scope is not None:
        pieces.extend(index.pieces("scope", context.scope.source_regions))
    if context.unit is not None:
        unit = context.unit
        pieces.extend(index.pieces("unit", (*unit.declaration_regions, *unit.section_regions,
                                           *unit.structure_regions, *unit.declaring_page_suffix,
                                           *unit.target_page_prefix)))
    return tuple(pieces)


def _unique_pieces(pieces: tuple[EvidencePiece, ...]) -> tuple[EvidencePiece, ...]:
    return tuple({(piece.role, piece.id): piece for piece in pieces}.values())


def project_filing(filing: ContinuationFiling) -> tuple[FinancialValue, ...]:
    """Project a source-replayed filing, preserving each final slot and original fragment."""
    if filing.failure is not None:
        return ()
    if filing.source is None or filing.evidence is None:
        raise ValueError("成功财报缺少原件来源")
    index = _Index(filing)
    projected = []
    for observation in filing.observations:
        continuation = isinstance(observation, ContinuationView)
        base = observation.original.base if continuation else observation.base
        interpretation = observation.original.meaning if continuation else observation.meaning
        context = base.meaning
        pieces = _context_evidence(index, base, interpretation)
        row = None
        row_reason = None
        try:
            row = (index.continued_row(observation) if continuation else index.word_row(observation)
                   if isinstance(observation, RecoveredObservation) else index.native_row(base))
        except _RowUnproven as exc:
            row_reason = str(exc)
        if continuation:
            segments = [s for s in filing.segments if s.id == observation.meaning.segment_id]
            if len(segments) != 1:
                raise ValueError("续页金额缺少唯一片段")
            segment = segments[0]
            seeds = {o.id: o for o in filing.baseline.baseline.observations}
            for identifier in observation.meaning.seed_observation_ids:
                seed = seeds[identifier]
                pieces += tuple(p for p in _context_evidence(index, seed.base, seed.meaning)
                                if p.role not in {"value", "label"})
            boundary = segment.boundary
            references = (*boundary.source_context, *boundary.source_suffix, *boundary.target_prefix,
                          *boundary.target_suffix, *segment.row_order.source_tail_labels,
                          *segment.row_order.target_head_labels)
            pieces += index.pieces("continuation", references)
            amount, scope, interval = observation.amount_cny, observation.meaning.scope, observation.meaning.interval
            currency, scale = observation.meaning.currency, observation.meaning.scale
            adjustment = observation.meaning.adjustment
        else:
            amount = base.amount_cny
            scope = context.scope.value if context.scope is not None else None
            interval = observation.meaning.interval
            currency = context.unit.currency if context.unit is not None else None
            scale = context.unit.scale if context.unit is not None else None
            adjustment = context.presentation.adjustment
        value_pieces = tuple(p for p in pieces if p.role == "value")
        if len(value_pieces) != 1:
            raise ValueError("每个金额槽必须唯一对应一个原始格或完整金额词")
        common = dict(filing_id=filing.filing_id, observation_id=observation.id,
                      pdf_sha256=filing.source.pdf_sha256, metric=base.metric_candidate,
                      value_state=base.value_state, raw_value=value_pieces[0].exact_text,
                      original_decimal=base.original_decimal, evidence=_unique_pieces(pieces),
                      amount_cny=amount, scope=scope, interval=interval, currency=currency,
                      scale=scale, adjustment=adjustment, row=row)
        if observation.meaning.state == "mechanically_bound" and row is not None:
            projected.append(BoundValue(**common))
        else:
            reasons = list(getattr(context, "reasons", ()))
            reasons.extend(getattr(interpretation, "period_reasons", ()))
            reasons.extend(getattr(interpretation, "retained_base_reasons", ()))
            if row_reason is not None:
                reasons.append(f"row_structure_unproven: {row_reason}")
            projected.append(UnresolvedValue(**common, reasons=tuple(dict.fromkeys(reasons)) or ("含义待核",)))
    if len({v.observation_id for v in projected}) != len(projected):
        raise ValueError("最终财务观测编号重复")
    return tuple(projected)


def compare_values(left: FinancialValue, right: FinancialValue) -> Arithmetic | Refusal:
    """Compute only an ordered same-disclosure, same-row pair of listed amounts."""
    if not isinstance(left, BoundValue) or not isinstance(right, BoundValue):
        return Refusal(code="unresolved_value", detail="至少一侧的金额、期间或行结构尚未证明")
    left = BoundValue.model_validate(left.model_dump())
    right = BoundValue.model_validate(right.model_dump())
    if left.filing_id != right.filing_id or left.pdf_sha256 != right.pdf_sha256:
        return Refusal(code="different_disclosures", detail="不同披露的金额不自动认定为同口径可比")
    dimensions = ("metric", "scope", "currency", "scale", "adjustment")
    differences = [name for name in dimensions if getattr(left, name) != getattr(right, name)]
    if differences:
        return Refusal(code="presentation_mismatch", detail="指标、主体、币种、尺度或调整状态不同：" + ", ".join(differences))
    a, b = left.row, right.row
    if ((a.kind, a.table_id, a.row_id, a.label_ids, a.segment_id)
            != (b.kind, b.table_id, b.row_id, b.label_ids, b.segment_id)
            or a.slot == b.slot or a.value_id == b.value_id):
        return Refusal(code="different_rows", detail="未证明两侧是同一披露、同一行的不同金额列")
    old, new = left.interval, right.interval
    if (new.start.year != old.start.year + 1 or new.end.year != old.end.year + 1
            or (old.start.month, old.start.day, old.end.month, old.end.day)
            != (new.start.month, new.start.day, new.end.month, new.end.day)):
        return Refusal(code="noncorresponding_intervals", detail="期间并非按旧到新对应的相邻年度区间，不能混用单季与累计")
    amounts = (left.amount_cny, right.amount_cny)
    minimum_exponent = min(value.as_tuple().exponent for value in amounts)
    maximum_adjusted = max(value.adjusted() for value in amounts)
    precision = max(50, maximum_adjusted - minimum_exponent + 32,
                    *(len(value.as_tuple().digits) + 32 for value in amounts))
    with localcontext(Context(prec=precision, rounding=ROUND_HALF_UP)):
        difference = right.amount_cny - left.amount_cny
        if left.amount_cny > 0:
            percent = difference / left.amount_cny * 100
            ratio = PositiveRatio(percent=percent, display_percent=format(
                percent.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP), "f"))
        else:
            ratio = NoRatio(reason="zero_prior" if left.amount_cny == 0 else "negative_prior")
    return Arithmetic(proof=SameRowProof(filing_id=left.filing_id, pdf_sha256=left.pdf_sha256,
                                        prior=left.row, current=right.row),
                      difference_cny=difference, ratio=ratio,
                      formula="difference_cny = current - prior; percent = (current - prior) / prior * 100 (prior > 0)",
                      precision=precision, rounding="ROUND_HALF_UP; display_percent: 2 decimal places",
                      limitation="仅为同一披露同表同行列示金额的算术变化；调整未声明不等于未调整，经济口径可比性及人工确认仍待核。")
