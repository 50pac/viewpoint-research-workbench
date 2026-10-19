"""One-hop native income-statement proofs over the unchanged v4 baseline."""

from __future__ import annotations

import hashlib
import json
import re
from collections import Counter
from decimal import Decimal
from typing import Literal

from pydantic import model_validator

from viewpoint_archive._financial_context import ContextScale, _numeric, _scale
from viewpoint_archive._financial_pdf import CapturedPage, Region, Table, _validate_evidence
from viewpoint_archive._financial_periods import CalendarInterval, PeriodBoundMeaning, PeriodObservation
from viewpoint_archive._financial_table_facts import RecoveredObservation, TableBatch, TableFiling
from viewpoint_archive.domain import Record


class LaneProof(Record):
    source_index: int
    target_index: int
    role: Literal["label", "notes", "value"]
    source_slots: tuple[str | None, ...]
    target_slots: tuple[str | None, ...]
    seed_observation_ids: tuple[str, ...]


class BalanceTailProof(Record):
    rule: Literal["closed-balance-sheet-tail-v5"] = "closed-balance-sheet-tail-v5"
    table_id: str
    label_regions: tuple[str, ...]
    landmark_regions: tuple[str, ...]
    inspected_cells: tuple[str, ...]


class BoundaryInspection(Record):
    complete_source_lines: tuple[str, ...]
    complete_target_lines: tuple[str, ...]
    source_context: tuple[str, ...]
    source_table_regions: tuple[str, ...]
    source_suffix: tuple[str, ...]
    target_prefix: tuple[str, ...]
    target_table_regions: tuple[str, ...]
    target_suffix: tuple[str, ...]
    furniture_pairs: tuple[tuple[str, str], ...]
    footer_regions: tuple[str, ...]
    prior_statement_regions: tuple[str, ...]
    prior_table_ids: tuple[str, ...]
    prior_closure_regions: tuple[str, ...]
    prior_balance_tails: tuple[BalanceTailProof, ...]


class IncomeRowOrder(Record):
    rule: Literal["insurance-expense-seam-v5", "investment-associate-detail-seam-v5"]
    source_tail_labels: tuple[str, ...]
    target_head_labels: tuple[str, ...]
    attribution_anchor_labels: tuple[tuple[str, ...], ...]
    inspected_label_regions: tuple[str, ...]


class TargetSlot(Record):
    original_observation_id: str
    lane_index: int


class ClosedIncomeSegment(Record):
    id: str
    rule: Literal["closed-adjacent-native-income-v5"] = "closed-adjacent-native-income-v5"
    source_table_id: str
    target_table_id: str
    lanes: tuple[LaneProof, ...]
    boundary: BoundaryInspection
    row_order: IncomeRowOrder
    targets: tuple[TargetSlot, ...]
    inspected_source_observation_ids: tuple[str, ...]


class ContinuationRefusal(Record):
    target_observation_id: str
    reasons: tuple[str, ...]
    inspected_regions: tuple[str, ...]
    source_table_candidates: tuple[str, ...]


class InheritedIncomeMeaning(Record):
    state: Literal["mechanically_bound"] = "mechanically_bound"
    table_role: Literal["income_statement"] = "income_statement"
    interval: CalendarInterval
    scope: Literal["consolidated", "company"]
    currency: Literal["CNY"] = "CNY"
    scale: ContextScale
    adjustment: Literal["adjusted", "unadjusted", "restated", "not_stated"]
    segment_id: str
    seed_observation_ids: tuple[str, ...]
    discharged_reasons: tuple[str, ...]


class ContinuationView(Record):
    id: str
    original_observation_id: str
    original: PeriodObservation
    meaning: InheritedIncomeMeaning
    amount_cny: Decimal


class ContinuationFiling(Record):
    baseline: TableFiling
    segments: tuple[ClosedIncomeSegment, ...]
    refusals: tuple[ContinuationRefusal, ...]

    @model_validator(mode="after")
    def _state(self) -> ContinuationFiling:
        if self.baseline.failure is not None and (self.segments or self.refusals):
            raise ValueError("失败材料不能附续页证明或拒绝记录")
        return self

    @property
    def filing_id(self) -> str:
        return self.baseline.filing_id

    @property
    def source(self):
        return self.baseline.source

    @property
    def evidence(self):
        return self.baseline.evidence

    @property
    def failure(self) -> str | None:
        return self.baseline.failure

    @property
    def observations(self) -> tuple[PeriodObservation | RecoveredObservation | ContinuationView, ...]:
        replacements = {target.original_observation_id: _view(self.baseline, segment, target)
                        for segment in self.segments for target in segment.targets}
        if len(replacements) != sum(len(s.targets) for s in self.segments):
            raise ValueError("同一原始观测不能有多份续页解释")
        return tuple(replacements.get(o.id, o) for o in self.baseline.observations)


class ContinuationBatch(Record):
    schema_version: Literal["financial-facts-v5"] = "financial-facts-v5"
    binding_version: Literal["closed-native-income-v5"] = "closed-native-income-v5"
    base_interpreter: Literal["source-word-rows-v4"] = "source-word-rows-v4"
    filings: tuple[ContinuationFiling, ...]
    project_model_calls: Literal[0] = 0


_MISSING = {"header_unresolved", "period_endpoints_unresolved", "scope_unresolved",
            "table_role_unresolved", "unit_currency_unresolved", "unit_missing"}
_PERIOD_MISSING = {"period_endpoints_unresolved", "period_statement_context_unproven"}
_QUALIFIED = re.compile(r"预测|示例|模拟|仅供|适用于|适用范围|仅适用|不适用|仅限|限于|仅针对|只针对|假设情景|测算情景")
_SWITCH = re.compile(r"利润表|现金流量表|资产负债表|单位[：:]|金额单位|20\d{2}年|调整前|调整后|重列|重述|负责人|签字|签名")
_HEADER = re.compile(r"20\d{2}年(?:度|(?:前[一二三四]季度)?[（(]?\d{1,2}[-—–－至~]\d{1,2}月[）)]?)"
                     r"(?:[（(]?(?:调整前|调整后|未重列|未重述|重列前|重列后|重述前|重述后|经重列|经重述|重列|重述)[）)]?)?$")
_UNIT_LINE = re.compile(r"单位[：:](?:人民币)?(?:亿元|万元|千元|元)(?:币种[：:]人民币)?"
                        r"(?:审计类型[：:](?:未经审计|经审计))?$")
_CLOSURE = re.compile(r"公司负责人[：:][A-Za-z\u4e00-\u9fff·]{1,30}"
                      r"主管会计工作负责人[：:][A-Za-z\u4e00-\u9fff·]{1,30}"
                      r"会计机构负责人[：:][A-Za-z\u4e00-\u9fff·]{1,30}$")
_NOTE = re.compile(r"(?:[一二三四五六七八九十百]+[、.．]\d+(?:[（(]\d+[）)])?|\d+[（(]\d+[）)])$")
_PARENT = {"归属于母公司股东的净利润", "归属于母公司所有者的净利润", "归属于上市公司股东的净利润"}
_CLASSIFICATION = {"按经营持续性分类", "按所有权归属分类"}
_ROWS = {
    "营业总收入", "营业收入", "利息收入", "已赚保费", "手续费及佣金收入", "营业总成本",
    "营业成本", "利息支出", "手续费及佣金支出", "退保金", "赔付支出净额", "提取保险责任准备金净额",
    "保单红利支出", "分保费用", "税金及附加", "销售费用", "管理费用", "研发费用", "财务费用",
    "利息费用", "其他收益", "投资收益", "对联营企业和合营企业的投资收益",
    "以摊余成本计量的金融资产终止确认收益", "汇兑收益", "净敞口套期收益", "公允价值变动收益",
    "信用减值损失", "资产减值损失", "资产处置收益", "营业利润", "营业外收入", "营业外支出",
    "利润总额", "所得税费用", "净利润", "持续经营净利润", "终止经营净利润", "少数股东损益",
    "其他综合收益的税后净额", "归属母公司所有者的其他综合收益的税后净额",
    "不能重分类进损益的其他综合收益", "重新计量设定受益计划变动额",
    "权益法下不能转损益的其他综合收益", "其他权益工具投资公允价值变动",
    "企业自身信用风险公允价值变动", "将重分类进损益的其他综合收益",
    "权益法下可转损益的其他综合收益", "其他债权投资公允价值变动",
} | _PARENT | _CLASSIFICATION
_DETAIL_PARENTS = {"营业收入": "营业总收入", "营业成本": "营业总成本", "利息费用": "财务费用",
                   "对联营企业和合营企业的投资收益": "投资收益"}
_LANDMARKS = ["营业总收入", "营业总成本", "营业利润", "利润总额", "净利润",
              "按所有权归属分类", "parent_profit", "其他综合收益的税后净额"]
_BS_ROWS = ["长期借款", "应付债券", "租赁负债", "长期应付款", "长期应付职工薪酬", "预计负债", "递延收益",
            "递延所得税负债", "其他非流动负债", "非流动负债合计", "负债合计", "所有者权益（或股东权益）：",
            "实收资本（或股本）", "其他权益工具", "其中：优先股", "永续债", "资本公积", "减：库存股",
            "其他综合收益", "专项储备", "盈余公积", "一般风险准备", "未分配利润",
            "归属于母公司所有者权益（或股东权益）合计", "少数股东权益", "所有者权益（或股东权益）合计",
            "负债和所有者权益（或股东权益）总计"]
_BS_LANDMARKS = ("负债合计", "所有者权益（或股东权益）合计", "负债和所有者权益（或股东权益）总计")


class _Refuse(Exception):
    pass


def _require(condition: bool, reason: str) -> None:
    if not condition:
        raise _Refuse(reason)


def _compact(text: str) -> str:
    return re.sub(r"\s+", "", text)


def _identity(kind: str, fields: dict) -> str:
    raw = json.dumps(fields, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return kind + "-" + hashlib.sha256(raw.encode()).hexdigest()


def _label(raw: str) -> str:
    text = _compact(raw)
    text = re.sub(r"^(?:[一二三四五六七八九十\d]+[、.．]|[（(][一二三四五六七八九十\d]+[）)])", "", text)
    text = re.sub(r"^(?:其中|加|减)[：:]", "", text)
    return re.sub(r"[（(](?:净亏损|亏损总额|亏损|损失)以[“\"‘']?[-－—][”\"’']?号填列[）)]$", "", text)


def _all_lines(page: CapturedPage) -> tuple[Region, ...]:
    return tuple(sorted((r for r in page.regions if r.kind == "line"), key=lambda r: (r.bbox[1], r.bbox[0], r.id)))


def _cells(table: Table, regions: dict[str, Region]) -> tuple[Region, ...]:
    return tuple(regions[i] for row in table.grid for i in row if i is not None)


def _inside(region: Region, table: Table, tolerance: float) -> bool:
    return (region.bbox[0] >= table.bbox[0] - tolerance and region.bbox[2] <= table.bbox[2] + tolerance
            and region.bbox[1] >= table.bbox[1] - tolerance and region.bbox[3] <= table.bbox[3] + tolerance)


def _geometry(table: Table, regions: dict[str, Region], edges: tuple[tuple[float, float], ...],
              tolerance: float, *, header: bool) -> tuple[tuple[str, ...], ...]:
    labels = []
    _require(all(len(row) == len(edges) for row in table.grid), "geometry_unproven")
    for row_index, row in enumerate(table.grid):
        first = regions[row[0]] if row[0] is not None else None
        _require(first is not None, "geometry_unproven")
        key = _label(first.exact_text)
        merged = (key in _CLASSIFICATION and all(i is None for i in row[1:])
                  and abs(first.bbox[0] - edges[0][0]) <= tolerance
                  and abs(first.bbox[2] - edges[-1][1]) <= tolerance)
        if merged:
            labels.append((first.id,))
            continue
        _require(all(identifier is not None for identifier in row), "geometry_unproven")
        for identifier, (left, right) in zip(row, edges, strict=True):
            cell = regions[identifier]
            _require(abs(cell.bbox[0] - left) <= tolerance and abs(cell.bbox[2] - right) <= tolerance,
                     "geometry_unproven")
            _require(abs(cell.bbox[1] - first.bbox[1]) <= tolerance
                     and abs(cell.bbox[3] - first.bbox[3]) <= tolerance, "geometry_unproven")
        if not (header and row_index == 0):
            _require(key in _ROWS, "unsupported_financial_row")
        labels.append((first.id,))
    return tuple(labels)


def _row_order(source: Table, target: Table, regions: dict[str, Region]) -> IncomeRowOrder:
    source_labels = [regions[row[0]] for row in source.grid[1:]]
    target_labels = [regions[row[0]] for row in target.grid]
    tail, head = _label(source_labels[-1].exact_text), _label(target_labels[0].exact_text)
    if (tail, head) == ("保单红利支出", "分保费用"):
        rule = "insurance-expense-seam-v5"
    elif (tail, head) == ("投资收益", "对联营企业和合营企业的投资收益"):
        _require(_compact(target_labels[0].exact_text).startswith(("其中：", "其中:")), "unsupported_seam")
        rule = "investment-associate-detail-seam-v5"
    else:
        raise _Refuse("unsupported_seam")
    seen, last = set(), -1
    for cell in (*source_labels, *target_labels):
        key = _label(cell.exact_text)
        _require(key in _ROWS, "unsupported_financial_row")
        if _compact(cell.exact_text).startswith(("其中：", "其中:")):
            _require(key in _DETAIL_PARENTS and _DETAIL_PARENTS[key] in seen, "orphan_financial_detail")
        landmark = "parent_profit" if key in _PARENT else key
        if landmark in _LANDMARKS:
            rank = _LANDMARKS.index(landmark)
            _require(rank > last, "financial_row_order")
            last = rank
        seen.add(key)
    positions = [[i for i, r in enumerate(target_labels) if _label(r.exact_text) in names]
                 for names in ({"净利润"}, {"按所有权归属分类"}, _PARENT)]
    _require(all(len(p) == 1 for p in positions) and positions[0][0] < positions[1][0] < positions[2][0],
             "attribution_order")
    return IncomeRowOrder(rule=rule, source_tail_labels=(source_labels[-1].id,),
                          target_head_labels=(target_labels[0].id,),
                          attribution_anchor_labels=tuple((target_labels[p[0]].id,) for p in positions),
                          inspected_label_regions=tuple(r.id for r in (*source_labels, *target_labels)))


def _seed_key(observation: PeriodObservation) -> tuple:
    meaning = observation.base.meaning
    return (observation.meaning.interval, meaning.scope.value, meaning.unit.currency,
            meaning.unit.scale, meaning.presentation.adjustment)


def _balance_tail(table: Table, regions: dict[str, Region], tolerance: float) -> BalanceTailProof:
    _require(len(table.grid[0]) in {3, 4} and all(i is not None for i in table.grid[0]),
             "prior_balance_tail_unproven")
    edges = tuple((regions[i].bbox[0], regions[i].bbox[2]) for i in table.grid[0])
    labels, keys, last = [], [], -1
    for row in table.grid:
        _require(row[0] is not None and len(row) == len(edges), "prior_balance_tail_unproven")
        label = regions[row[0]]
        key = _compact(label.exact_text).replace("(", "（").replace(")", "）").replace(":", "：")
        _require(key in _BS_ROWS and _BS_ROWS.index(key) > last, "prior_balance_tail_unproven")
        last = _BS_ROWS.index(key)
        labels.append(label.id)
        keys.append(key)
        merged = key == "所有者权益（或股东权益）：" and all(i is None for i in row[1:])
        if merged:
            _require(abs(label.bbox[0] - edges[0][0]) <= tolerance
                     and abs(label.bbox[2] - edges[-1][1]) <= tolerance, "prior_balance_tail_unproven")
            continue
        _require(all(i is not None for i in row), "prior_balance_tail_unproven")
        for column, identifier in enumerate(row):
            cell = regions[identifier]
            _require(abs(cell.bbox[0] - edges[column][0]) <= tolerance
                     and abs(cell.bbox[2] - edges[column][1]) <= tolerance
                     and abs(cell.bbox[1] - label.bbox[1]) <= tolerance
                     and abs(cell.bbox[3] - label.bbox[3]) <= tolerance, "prior_balance_tail_unproven")
            if column:
                text = _compact(cell.exact_text)
                if len(edges) == 4 and column == 1:
                    _require(not text or bool(_NOTE.fullmatch(text)), "prior_balance_tail_unproven")
                else:
                    state = _numeric(text)[0]
                    _require(state in {"numeric", "blank"} and (key not in _BS_LANDMARKS or state == "numeric"),
                             "prior_balance_tail_unproven")
    _require(all(key in keys for key in (*_BS_LANDMARKS, "所有者权益（或股东权益）："))
             and keys[-1] == _BS_LANDMARKS[-1], "prior_balance_tail_unproven")
    _require("其中：优先股" not in keys or "其他权益工具" in keys, "prior_balance_tail_unproven")
    return BalanceTailProof(table_id=table.id, label_regions=tuple(labels),
        landmark_regions=tuple(labels[keys.index(key)] for key in _BS_LANDMARKS),
        inspected_cells=tuple(r.id for r in _cells(table, regions)))


def _prior_tables(page: CapturedPage, source: Table, title: Region, regions: dict[str, Region],
                  tolerance: float) -> tuple[tuple[Table, ...], set[str], tuple[BalanceTailProof, ...]]:
    tables = tuple(t for t in page.tables if t.id != source.id)
    accounted, proofs = set(), []
    for table in tables:
        _require(table.bbox[3] <= title.bbox[1], "prior_statement_unaccounted")
        proofs.append(_balance_tail(table, regions, tolerance))
        lines = tuple(r for r in _all_lines(page) if _inside(r, table, tolerance))
        _require(Counter("".join(_compact(r.exact_text) for r in lines))
                 == Counter("".join(_compact(r.exact_text) for r in _cells(table, regions))),
                 "prior_statement_unaccounted")
        accounted.update(r.id for r in lines)
    return tables, accounted, tuple(proofs)


def _boundary(source_page: CapturedPage, target_page: CapturedPage, source: Table, target: Table,
              regions: dict[str, Region], seeds: tuple[PeriodObservation, ...], tolerance: float) -> BoundaryInspection:
    source_lines, target_lines = _all_lines(source_page), _all_lines(target_page)
    _require(not any(_QUALIFIED.search(_compact(r.exact_text)) for r in (*source_lines, *target_lines)),
             "qualified_page")
    titles = {i for o in seeds for i in o.base.meaning.title_regions}
    _require(len(titles) == 1, "source_context_conflict")
    title = regions[next(iter(titles))]
    _require(title.physical_page == source_page.physical_page and "利润表" in title.exact_text
             and title.bbox[3] <= source.bbox[1] + tolerance, "source_context_unproven")
    header_pairs, furniture, footers = [], set(), []
    for a in source_lines:
        if (a.bbox[3] < source_page.height * 0.1 and re.fullmatch(r".+20\d{2}年.+报告", _compact(a.exact_text))):
            matches = [b for b in target_lines if _compact(b.exact_text) == _compact(a.exact_text)
                       and b.bbox[3] < target_page.height * 0.1
                       and max(abs(x - y) for x, y in zip(a.bbox, b.bbox, strict=True)) <= tolerance]
            _require(len(matches) == 1, "running_header_unproven")
            header_pairs.append((a.id, matches[0].id))
            furniture.update((a.id, matches[0].id))
    footer_matches = []
    for page, lines in ((source_page, source_lines), (target_page, target_lines)):
        matches = [(r, re.fullmatch(r"(\d+)/(\d+)", _compact(r.exact_text))) for r in lines
                   if r.bbox[1] > page.height * 0.9]
        matches = [(r, m) for r, m in matches if m and int(m[1]) == page.physical_page and int(m[2]) >= int(m[1])]
        _require(len(matches) == 1, "footer_unproven")
        footer_matches.append(matches[0])
    _require(footer_matches[0][1][2] == footer_matches[1][1][2], "footer_unproven")
    for region, _ in footer_matches:
        footers.append(region.id)
        furniture.add(region.id)
    declared = titles | {i for o in seeds for i in o.base.meaning.unit.declaration_regions}
    intervals = {o.meaning.interval for o in seeds}
    captions = {f"{i.start.year}年{i.start.month}-{i.end.month}月" for i in intervals}
    prior_tables, prior_lines, prior_proofs = _prior_tables(source_page, source, title, regions, tolerance)
    source_context, suffix, prefix, target_suffix, prior, closures = [], [], [], [], [], []
    closed_tables = []
    for page, table, lines in ((source_page, source, source_lines), (target_page, target, target_lines)):
        table_lines = [r for r in lines if _inside(r, table, tolerance)]
        _require(Counter("".join(_compact(r.exact_text) for r in table_lines))
                 == Counter("".join(_compact(r.exact_text) for r in _cells(table, regions))), "table_text_unaccounted")
        for line in lines:
            if line.id in furniture or line in table_lines:
                continue
            text = _compact(line.exact_text)
            if page is source_page and line.bbox[3] <= title.bbox[1]:
                if line.id not in prior_lines:
                    owners = [t for t in prior_tables if line.bbox[1] >= t.bbox[3]
                              and line.bbox[3] <= min((n.bbox[1] for n in prior_tables if n.bbox[1] > t.bbox[3]),
                                                     default=title.bbox[1])]
                    _require(len(owners) == 1 and _CLOSURE.fullmatch(text), "prior_statement_unaccounted")
                    closures.append(line.id)
                    closed_tables.append(owners[0].id)
                prior.append(line.id)
                continue
            if page is source_page and line.bbox[3] <= source.bbox[1] + tolerance:
                normalized = re.sub(r"[—–－至~]", "-", text)
                company_line = re.fullmatch(r"编制单位[：:]([^：:]+公司)", text)
                _require((line.id == title.id or line.id in declared and _UNIT_LINE.fullmatch(text))
                         or normalized in captions or (company_line and not _SWITCH.search(company_line[1])),
                         "source_context_unaccounted")
                _require(not re.search(r"负责人|签字|签名|预测|示例|模拟", text), "source_context_unaccounted")
                source_context.append(line.id)
                continue
            if page is source_page:
                suffix.append(line.id)
            elif line.bbox[3] <= target.bbox[1] + tolerance:
                prefix.append(line.id)
            else:
                target_suffix.append(line.id)
            raise _Refuse("boundary_unaccounted")
    _require(Counter(closed_tables) == Counter(t.id for t in prior_tables), "prior_statement_unaccounted")
    return BoundaryInspection(complete_source_lines=tuple(r.id for r in source_lines),
        complete_target_lines=tuple(r.id for r in target_lines), source_context=tuple(source_context),
        source_table_regions=tuple(r.id for r in _cells(source, regions)), source_suffix=tuple(suffix),
        target_prefix=tuple(prefix), target_table_regions=tuple(r.id for r in _cells(target, regions)),
        target_suffix=tuple(target_suffix), furniture_pairs=tuple(header_pairs), footer_regions=tuple(footers),
        prior_statement_regions=tuple(prior), prior_table_ids=tuple(t.id for t in prior_tables),
        prior_closure_regions=tuple(closures), prior_balance_tails=prior_proofs)


def _close(baseline: TableFiling, source_page: CapturedPage, target_page: CapturedPage,
           source: Table, target: Table, targets: tuple[PeriodObservation, ...], regions: dict[str, Region]) -> ClosedIncomeSegment:
    tolerance = baseline.evidence.recipe.geometry_tolerance_pt
    _require(source_page.physical_page + 1 == target_page.physical_page and source_page.state == target_page.state == "text"
             and (source_page.width, source_page.height, source_page.rotation)
             == (target_page.width, target_page.height, target_page.rotation), "page_geometry_unproven")
    _require(source.id == source_page.tables[-1].id and target.id == target_page.tables[0].id, "table_boundary_unproven")
    for o in targets:
        _require(set(o.base.meaning.reasons) <= _MISSING
                 and set(o.meaning.period_reasons) <= _PERIOD_MISSING
                 and set(o.meaning.retained_base_reasons) <= _MISSING, "unsupported_target_reasons")
    header = source.grid[0]
    _require(len(header) in {3, 4} and all(i is not None for i in header)
             and _compact(regions[header[0]].exact_text) == "项目", "source_header_unproven")
    notes = len(header) == 4
    _require(not notes or _compact(regions[header[1]].exact_text) == "附注", "notes_lane_unproven")
    edges = tuple((regions[i].bbox[0], regions[i].bbox[2]) for i in header)
    _geometry(source, regions, edges, tolerance, header=True)
    _geometry(target, regions, edges, tolerance, header=False)
    source_observations = tuple(o for o in baseline.baseline.observations
                                if regions[o.base.value_evidence].table_id == source.id)
    lanes, all_seeds = [], []
    for column in range(len(edges)):
        role = "label" if column == 0 else "notes" if notes and column == 1 else "value"
        source_ids = tuple(row[column] for row in source.grid)
        target_ids = tuple(row[column] for row in target.grid)
        relevant = tuple(o for o in source_observations if o.base.value_evidence in source_ids)
        if role == "value":
            _require(bool(relevant) and all(isinstance(o.meaning, PeriodBoundMeaning) for o in relevant),
                     "source_context_unproven")
            _require(all(o.base.meaning.table_role == "income_statement" and o.base.meaning.unit is not None
                         and o.base.meaning.unit.rule == "local_presentation_v2" and o.base.meaning.scope is not None
                         and o.base.header_path and all(i in source_ids for i in o.base.header_path)
                         for o in relevant), "source_context_unproven")
            _require(all(_seed_key(o) == _seed_key(relevant[0]) and o.base.header_path == relevant[0].base.header_path
                         and o.base.meaning.title_regions == relevant[0].base.meaning.title_regions
                         and o.base.meaning.unit == relevant[0].base.meaning.unit for o in relevant), "source_context_conflict")
            _require(regions[header[column]].id in relevant[0].base.header_path, "source_header_unproven")
            _require(bool(_HEADER.fullmatch(_compact(regions[header[column]].exact_text))), "source_header_unproven")
            _require(not re.search(r"调整|重列|重述", regions[header[column]].exact_text)
                     or relevant[0].base.meaning.presentation.marker_regions, "source_header_unproven")
            all_seeds.extend(relevant)
        for table, start in ((source, 1), (target, 0)):
            for row in table.grid[start:]:
                identifier = row[column]
                if identifier is None or role == "label":
                    continue
                text = _compact(regions[identifier].exact_text)
                _require(not text or (_NOTE.fullmatch(text) if role == "notes" else _numeric(text)[0] != "invalid"),
                         "notes_lane_unproven" if role == "notes" else "numeric_slot_unproven")
        lanes.append(LaneProof(source_index=column, target_index=column, role=role,
                               source_slots=source_ids, target_slots=target_ids,
                               seed_observation_ids=tuple(o.id for o in relevant) if role == "value" else ()))
    seeds = tuple(all_seeds)
    representatives = [next(o for o in seeds if o.id == lane.seed_observation_ids[0]) for lane in lanes if lane.role == "value"]
    a, b = representatives
    _require(_seed_key(a)[1:] == _seed_key(b)[1:] and a.meaning.interval != b.meaning.interval
             and abs(a.meaning.interval.start.year - b.meaning.interval.start.year) == 1
             and (a.meaning.interval.start.month, a.meaning.interval.start.day, a.meaning.interval.end.month, a.meaning.interval.end.day)
             == (b.meaning.interval.start.month, b.meaning.interval.start.day, b.meaning.interval.end.month, b.meaning.interval.end.day),
             "source_columns_conflict")
    row_order = _row_order(source, target, regions)
    boundary = _boundary(source_page, target_page, source, target, regions, seeds, tolerance)
    slots = []
    for observation in targets:
        matches = [i for i, lane in enumerate(lanes) if lane.role == "value" and observation.base.value_evidence in lane.target_slots]
        _require(len(matches) == 1 and observation.base.row_label_evidence == row_order.attribution_anchor_labels[-1],
                 "target_slot_unproven")
        slots.append(TargetSlot(original_observation_id=observation.id, lane_index=matches[0]))
    fields = dict(source_table_id=source.id, target_table_id=target.id, lanes=tuple(lanes), boundary=boundary,
                  row_order=row_order, targets=tuple(slots), inspected_source_observation_ids=tuple(o.id for o in source_observations))
    provisional = ClosedIncomeSegment(id="pending", **fields)
    return provisional.model_copy(update={"id": _identity("segment-v5", provisional.model_dump(mode="json", exclude={"id"}))})


def derive_continuations(baseline: TableFiling) -> ContinuationFiling:
    """Return complete accepted segments and explicit refusals without reading files."""
    if baseline.failure is not None:
        return ContinuationFiling(baseline=baseline, segments=(), refusals=())
    _validate_evidence(baseline.evidence)
    pages = {p.physical_page: p for p in baseline.evidence.pages}
    regions = {r.id: r for p in pages.values() for r in p.regions}
    tables = {t.id: (p, t) for p in pages.values() for t in p.tables}
    candidates = {}
    for observation in baseline.baseline.observations:
        base = observation.base
        if base.metric_candidate == "parent_profit" and base.value_state == "numeric" and not base.header_path and observation.meaning.state == "unresolved":
            table_id = regions[base.value_evidence].table_id
            candidates.setdefault(table_id, []).append(observation)
    segments, refusals = [], []
    for table_id, observations in candidates.items():
        target_page, target = tables[table_id]
        source_page = pages.get(target_page.physical_page - 1)
        source = source_page.tables[-1] if source_page is not None and source_page.tables else None
        inspected = tuple(r.id for p in (source_page, target_page) if p is not None for r in p.regions)
        try:
            _require(source is not None, "predecessor_missing")
            segment = _close(baseline, source_page, target_page, source, target, tuple(observations), regions)
            segments.append(segment)
        except _Refuse as exc:
            refusals.extend(ContinuationRefusal(target_observation_id=o.id, reasons=(str(exc),),
                inspected_regions=inspected, source_table_candidates=(source.id,) if source is not None else ()) for o in observations)
    return ContinuationFiling(baseline=baseline, segments=tuple(segments), refusals=tuple(refusals))


def _view(baseline: TableFiling, segment: ClosedIncomeSegment, target: TargetSlot) -> ContinuationView:
    index = {o.id: o for o in baseline.baseline.observations}
    original = index[target.original_observation_id]
    lane = segment.lanes[target.lane_index]
    seed = index[lane.seed_observation_ids[0]]
    context = seed.base.meaning
    meaning = InheritedIncomeMeaning(interval=seed.meaning.interval, scope=context.scope.value, scale=context.unit.scale,
        adjustment=context.presentation.adjustment, segment_id=segment.id, seed_observation_ids=lane.seed_observation_ids,
        discharged_reasons=tuple(sorted(set(original.base.meaning.reasons) | set(original.meaning.period_reasons))))
    identifier = _identity("continuation-v5", {"original_observation_id": original.id, "segment_id": segment.id,
                                            "lane_index": target.lane_index})
    return ContinuationView(id=identifier, original_observation_id=original.id, original=original,
                            meaning=meaning, amount_cny=_scale(original.base.original_decimal, context.unit.scale))


def validate_continuation_batch(batch: ContinuationBatch) -> ContinuationBatch:
    """Check saved internal consistency; only fresh original replay checks the PDF."""
    from viewpoint_archive._financial_table_facts import validate_table_batch

    checked = ContinuationBatch.model_validate_json(batch.model_dump_json())
    validate_table_batch(TableBatch(filings=tuple(f.baseline for f in checked.filings)))
    for filing in checked.filings:
        if derive_continuations(filing.baseline) != filing:
            raise ValueError("续页证明、拒绝或唯一最终视图重算不符")
        identifiers = [o.id for o in filing.observations]
        if len(set(identifiers)) != len(identifiers) or len(identifiers) != len(filing.baseline.observations):
            raise ValueError("续页最终视图必须与基线原槽一一对应")
    return checked
