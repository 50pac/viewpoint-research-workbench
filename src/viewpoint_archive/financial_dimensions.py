"""Source-bound balance-sheet, cash and working-capital analysis.

Independent additions leave frozen financial bundles untouched. Native rows need
explicit scope, currency, scale and period. Continuations require adjacent pages,
matching lanes and a complete statement ending; missing cells never become zero.
"""

from __future__ import annotations

import calendar
import hashlib
import json
import re
from collections import OrderedDict
from copy import deepcopy
from datetime import date, timedelta
from decimal import ROUND_HALF_UP, Context, Decimal, localcontext
from pathlib import Path
from threading import Lock
from typing import Literal

from pydantic import Field, field_serializer, field_validator, model_validator

from ._financial_context import _numeric
from ._financial_context import _scale as _legacy_scale
from ._financial_pdf import PdfEvidence, _validate_evidence, capture_pdf
from ._financial_values import EvidencePiece, RowLocator
from ._research_financial import _MONTH, _UNIT, _compact, _furniture, _interval, _lanes, _piece
from .domain import Document, Record
from .limits import hash_file
from .pdf_reading import load_reading_record


def _scale(number, scale):
    # Preserve every previous scale operation byte-for-byte in value meaning.
    # DimensionValue separately requires a bank-native unit proof for 百万元.
    if scale == "百万元":
        sign, digits, exponent = number.as_tuple()
        return Decimal((sign, digits, exponent + 6))
    return _legacy_scale(number, scale)

LABELS = {
    "货币资金": "cash",
    "存货": "inventory",
    "合同资产": "contract_assets",
    "合同负债": "contract_liabilities",
    "信用减值损失": "credit_impairment",
    "资产减值损失": "asset_impairment",
    "财务费用": "finance_costs",
    "预付款项": "prepayments",
    "流动资产合计": "current_assets",
    "资产总计": "total_assets",
    "流动负债合计": "current_liabilities",
    "负债合计": "total_liabilities",
    "应收账款": "trade_receivables",
    "应收票据": "receivable_notes",
    "应付账款": "trade_payables",
    "应付票据": "payable_notes",
    "短期借款": "short_term_borrowings",
    "长期借款": "long_term_borrowings",
    "应付债券": "bonds_payable",
    "租赁负债": "lease_liabilities",
    "一年内到期的非流动负债": "current_noncurrent_liabilities",
    "所有者权益（或股东权益）合计": "total_equity",
    "所有者权益合计": "total_equity",
    "归属于母公司所有者权益合计": "parent_equity",
    "归属于母公司股东权益合计": "parent_equity",
    "归属于母公司所有者权益（或股东权益）合计": "parent_equity",
    "负债和所有者权益（或股东权益）总计": "liabilities_equity_total",
    "负债和所有者权益总计": "liabilities_equity_total",
    "营业收入": "revenue",
    "营业总收入": "total_revenue",
    "营业成本": "cost_of_sales",
    "净利润": "consolidated_net_profit",
    "归属于母公司股东的净利润": "parent_profit",
    "归属于母公司所有者的净利润": "parent_profit",
    "归属于上市公司股东的净利润": "parent_profit",
    "归属于上市公司股东的扣除非经常性损益的净利润": "parent_profit_ex_nonrecurring",
    "利润总额": "profit_before_tax",
    "所得税费用": "income_tax_expense",
    "利息费用": "interest_expense",
    "经营活动产生的现金流量净额": "operating_cash_flow",
    "投资活动产生的现金流量净额": "investing_cash_flow",
    "筹资活动产生的现金流量净额": "financing_cash_flow",
    "汇率变动对现金及现金等价物的影响": "fx_cash_effect",
    "现金及现金等价物净增加额": "cash_net_change",
    "购建固定资产、无形资产和其他长期资产支付的现金": "cash_capex",
    "期末现金及现金等价物余额": "cash_equivalents",
    "销售商品、提供劳务收到的现金": "cash_collections",
}
_TITLES = {
    "合并资产负债表": ("balance", "consolidated"),
    "母公司资产负债表": ("balance", "parent"),
    "合并利润表": ("income", "consolidated"),
    "母公司利润表": ("income", "parent"),
    "合并现金流量表": ("cash_flow", "consolidated"),
    "母公司现金流量表": ("cash_flow", "parent"),
}
_POINT = re.compile(r"^(20\d{2})年(\d{1,2})月(\d{1,2})日$")
_BAD = re.compile(r"预测|模拟|示例|备考|特殊口径|仅适用|仅针对|另行编制")


def _title_key(text):
    """Normalize only a conventional statement number; preserve source evidence."""
    return re.sub(r"^(?:[一二三四五六七八九十]+|\d+)[、.．]", "", _compact(text))


def _label(text):
    text = _compact(text)
    text = re.sub(r"^(?:[一二三四五六七八九十]+[、.]|\d+[.、]|其中[：:]|加[：:]|减[：:])", "", text)
    return re.sub(r"[（(](?:净亏损|亏损总额|亏损|损失)以.+[）)]$", "", text)


def rules_digest() -> str:
    directory = Path(__file__).parent
    digest = hashlib.sha256(Path(__file__).read_bytes())
    for name in ("financial_dimensions_words.py", "financial_dimensions_summary.py", "financial_dimensions_quarter.py",
                 "financial_dimensions_halfyear.py", "financial_dimensions_annual.py",
                 "financial_dimensions_annual_summary.py", "financial_dimensions_reconciled_summary.py", "financial_proof_codec.py",
                 "financial_income_components.py", "financial_bank_statements.py",
                 "_financial_context.py", "_financial_values.py", "_financial_pdf.py", "_research_financial.py"):
        extra_rules = directory / name
        if extra_rules.is_file():
            digest.update(extra_rules.read_bytes())
    return digest.hexdigest()


def _digest(value):
    return hashlib.sha256(
        json.dumps(value, ensure_ascii=False, sort_keys=True, default=str).encode()
    ).hexdigest()


def _dimension_numeric(raw):
    """Read typographical minus/comma variants without joining separate cells.

    The frozen shared parser remains unchanged. Original strings and coordinates
    remain evidence; only equivalent glyphs enter this versioned calculation.
    Embedded whitespace, broken thousands groups and double signs stay invalid.
    """
    return _numeric(raw.translate(str.maketrans({"−": "-", "－": "-", "，": ","})))


class DimensionValue(Record):
    filing_id: str
    observation_id: str
    pdf_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    metric: str
    raw_value: str
    original_decimal: Decimal
    amount_cny: Decimal
    scale: Literal["元", "千元", "万元", "百万元", "亿元"]
    currency: Literal["CNY"] = "CNY"
    scope: Literal["consolidated", "parent"]
    statement: Literal["balance", "income", "cash_flow", "bound_bundle", "word_statement", "key_accounting"]
    adjustment: str
    start: date
    end: date
    temporal: Literal["instant", "duration"]
    row: RowLocator
    evidence: tuple[EvidencePiece, ...]
    word_proof: dict | None = None
    summary_proof: dict | None = None
    relative_proof: dict | None = Field(default=None, exclude_if=lambda value: value is None)

    @field_validator("relative_proof", mode="before")
    @classmethod
    def restore_relative_proof(cls, value):
        from .financial_proof_codec import decode_relative_proof

        return decode_relative_proof(value)

    @field_serializer("relative_proof", when_used="json")
    def store_relative_proof(self, value):
        from .financial_proof_codec import encode_relative_proof

        return encode_relative_proof(value)

    @model_validator(mode="after")
    def validate_source(self):
        state, number = _dimension_numeric(self.raw_value)
        if state != "numeric" or number != self.original_decimal or not self.amount_cny.is_finite():
            raise ValueError("财务维度金额不是有限原格数值")
        if self.scale == "百万元":
            # This newly supported unit is admitted only by the bank adapter's
            # explicit original-unit/column witness, never by a generic guess.
            if (self.statement != "word_statement"
                    or (self.word_proof or {}).get("schema_version") != "bank-primary-word-dimensions-v2"):
                raise ValueError("百万元需银行主表明确原词单位及列证明")
            from .financial_bank_statements import _scaled as bank_scaled
            scaled = bank_scaled(number, self.scale)
        else:
            scaled = _scale(number, self.scale)
        if scaled != self.amount_cny or self.start > self.end:
            raise ValueError("金额尺度或起止期间不一致")
        pieces = {p.id: p for p in self.evidence}
        if (
            self.row.value_id not in pieces
            or not set(self.row.label_ids) <= pieces.keys()
            or pieces[self.row.value_id].exact_text != self.raw_value
            or not {"value", "label", "header", "unit", "period", "scope"} <= {p.role for p in self.evidence}
        ):
            raise ValueError("缺少可回放的原格、标签、表头、单位、期间、范围证明")
        if self.temporal == "instant" and self.start != self.end:
            raise ValueError("资产负债表时点不可作为流量区间")
        if self.relative_proof is not None:
            if self.word_proof is not None or self.summary_proof is not None:
                raise ValueError("季度相对列证明不能混合其他来源证明")
            try:
                if self.relative_proof.get("version") == "annual-summary-native-v1":
                    from .financial_dimensions_annual_summary import validate_annual_summary_value

                    validate_annual_summary_value(self)
                elif self.relative_proof.get("version") == "annual-native-v1":
                    from .financial_dimensions_annual import validate_annual_value

                    validate_annual_value(self)
                else:
                    from .financial_dimensions_quarter import validate_quarter_value

                    validate_quarter_value(self)
            except (KeyError, IndexError, TypeError) as exc:
                raise ValueError("季度原格证明结构不完整") from exc
            return self
        if self.statement == "key_accounting":
            from .financial_dimensions_summary import validate_summary_value

            if self.summary_proof is None or self.word_proof is not None:
                raise ValueError("主要会计数据缺少主表勾稽及原格证明")
            try:
                if self.summary_proof.get("version") == "reconciled-summary-native-v2":
                    from .financial_dimensions_reconciled_summary import validate_value
                    validate_value(self)
                else:
                    validate_summary_value(self)
            except (KeyError, IndexError, TypeError) as exc:
                raise ValueError("主要会计数据证明结构不完整") from exc
            return self
        if self.summary_proof is not None:
            raise ValueError("主要会计数据证明不能附于其他来源")
        if self.statement == "word_statement":
            if self.word_proof is None:
                raise ValueError("无框线金额缺少完整原词证明")
            if self.word_proof.get("schema_version") == "bank-primary-word-dimensions-v2":
                from .financial_bank_statements import validate_bank_value
                validate_bank_value(self)
            else:
                from .financial_dimensions_words import validate_word_dimension_value
                validate_word_dimension_value(self)
            return self
        if self.word_proof is not None:
            raise ValueError("原词证明不能附在原生格槽或冻结金额上")
        if self.statement != "bound_bundle":
            labels = [p for p in self.evidence if p.role == "label" and p.id in self.row.label_ids]
            headers = [p for p in self.evidence if p.role == "header"]
            scopes = [p for p in self.evidence if p.role == "scope"]
            units = [p for p in self.evidence if p.role == "unit"]
            periods = [p for p in self.evidence if p.role == "period"]
            if len(labels) == 2:
                first, last = (pieces[x] for x in self.row.label_ids)
                if (not _open_profit_label(first.exact_text)
                        or _compact(last.exact_text) not in {"填列）", "填列)"}
                        or last.physical_page != first.physical_page + 1
                        or any(abs(a - b) > 1 for a, b in zip(first.bbox[::2], last.bbox[::2]))
                        or not any(p.role == "continuation" and p.physical_page == last.physical_page
                                   and _compact(p.exact_text) == "项目" for p in self.evidence)):
                    raise ValueError("跨页标签缺少相邻同列续接证明")
            if (
                not 1 <= len(labels) <= 2
                or LABELS.get(_label("".join(pieces[x].exact_text for x in self.row.label_ids))) != self.metric
                or len(headers) != 1
                or len(scopes) != 1
                or len(units) != 1
                or len(periods) != 1
                or _TITLES.get(_title_key(scopes[0].exact_text)) != (self.statement, self.scope)
            ):
                raise ValueError("指标或报表范围与原文标签不一致")
            unit = _UNIT.fullmatch(_compact(units[0].exact_text))
            if unit is None or unit[1] != self.scale:
                raise ValueError("原单位与人民币尺度不一致")
            if self.statement == "balance":
                caption = (self.start, self.end)
            else:
                match = _MONTH.fullmatch(_compact(periods[0].exact_text))
                if match is None:
                    raise ValueError("流量表期间原文不明确")
                year, first, last = map(int, match.groups())
                caption = (date(year, first, 1), date(year, last, calendar.monthrange(year, last)[1]))
            if _period(headers[0].exact_text, caption, self.statement) != (
                self.start,
                self.end,
                self.temporal,
                self.adjustment,
            ):
                raise ValueError("列头与金额期间或调整标记不一致")
        return self


class DimensionResult(Record):
    key: str
    name: str
    status: Literal["calculated", "needs_evidence", "not_comparable"]
    conclusion: str
    formula: str
    unit: str
    result: Decimal | None = None
    substituted_formula: str = ""
    observation_ids: tuple[str, ...] = ()
    inputs: tuple[DimensionValue, ...] = ()
    gaps: tuple[str, ...] = ()
    limitations: tuple[str, ...] = ()


class NoteCoverage(Record):
    topic: str
    status: Literal["located", "needs_evidence"]
    physical_pages: tuple[int, ...] = ()
    source_sha256: str
    samples: tuple[str, ...] = ()
    conclusion: str = "仅定位原文线索，尚未验证附注的实质含义。"


class FinancialDimensions(Record):
    schema_version: Literal["financial-dimensions-v1"] = "financial-dimensions-v1"
    filing_id: str
    pdf_sha256: str
    rules_sha256: str
    values: tuple[DimensionValue, ...] = ()
    dimensions: tuple[DimensionResult, ...] = ()
    notes: tuple[NoteCoverage, ...] = ()
    income_components: dict | None = Field(default=None, exclude_if=lambda value: value is None)
    attempted_pages: tuple[int, ...] = ()
    omitted_candidate_pages: tuple[int, ...] = ()
    refusals: tuple[str, ...] = ()
    project_model_calls: Literal[0] = 0
    scope: str = "原表财务比率和附注定位；未证明变化原因、偿债安全或投资价值。"


    @field_validator("income_components")
    @classmethod
    def validate_income_component_proof(cls, value):
        if value is not None:
            from .financial_income_components import validate_income_components
            validate_income_components(value)
        return value


def _filing(filing_id):
    match = re.fullmatch(r"\d{6}-(20\d{2})(FY|H1|Q1|Q3)", filing_id)
    if not match:
        raise ValueError("计算财务维度须先明确六位证券代码、年度与期别")
    year, month = int(match[1]), {"FY": 12, "H1": 6, "Q1": 3, "Q3": 9}[match[2]]
    return date(year, 1, 1), date(year, month, calendar.monthrange(year, month)[1])


def _period(header, caption, statement):
    text = _compact(header)
    adjustment = "not_stated"
    for suffix, value in (("调整后", "adjusted"), ("调整前", "unadjusted"), ("经重述", "restated")):
        if text.endswith(suffix):
            text, adjustment = text[: -len(suffix)], value
    if statement == "balance":
        match = _POINT.fullmatch(text)
        if match is None:
            return None
        try:
            point = date(*map(int, match.groups()))
        except ValueError:
            return None
        return point, point, "instant", adjustment
    from ._financial_periods import CalendarInterval

    interval = CalendarInterval(
        start=caption[0],
        end=caption[1],
        kind="annual"
        if caption[1].month == 12
        else "half_year"
        if caption[1].month == 6
        else "explicit_month_interval",
    )
    parsed = _interval(header, interval)
    if parsed is None:
        return None
    return parsed[0].start, parsed[0].end, "duration", parsed[1]


def _statement_grid(table, regions):
    """Interpret blank header padding without changing any captured cell or its ID.

    Some PDFs draw small inset boxes around header text. pdfplumber then exposes
    those edges as extra grid slots, although complete body rows prove only three
    or four actual columns. Only blank subdivisions may be folded; every text
    header must belong to one body column and every body cell retains its extent.
    """
    if len(table.grid[0]) in {3, 4}:
        return table, tuple(regions[x].bbox[::2] if x else () for x in table.grid[0]), ()
    partitions = []
    witnesses = []
    for row in table.grid[1:]:
        cells = [regions[x] for x in row if x]
        if len(cells) not in {3, 4}:
            continue
        bounds = tuple(c.bbox[::2] for c in cells)
        if (abs(bounds[0][0] - table.bbox[0]) <= 1
                and abs(bounds[-1][1] - table.bbox[2]) <= 1
                and all(abs(a[1] - b[0]) <= 1 for a, b in zip(bounds, bounds[1:]))
                and all(b - a > 20 for a, b in bounds)):
            partitions.append(bounds)
            witnesses.append(cells)
    if len(partitions) < 2 or any(len(p) != len(partitions[0]) or any(
            abs(a - b) > 1 for x, y in zip(p, partitions[0]) for a, b in zip(x, y)) for p in partitions):
        raise ValueError("分格表头缺少两行以上一致的正文原格列边界")
    bounds = partitions[0]
    header = [None] * len(bounds)
    for identifier in table.grid[0]:
        if not identifier:
            continue
        cell = regions[identifier]
        lanes = [i for i, (left, right) in enumerate(bounds)
                 if left - 1 <= cell.bbox[0] < cell.bbox[2] <= right + 1]
        if len(lanes) != 1:
            raise ValueError("表头分格跨越正文年度列边界")
        if not _compact(cell.exact_text):
            continue
        lane = lanes[0]
        left, right = bounds[lane]
        if header[lane] or cell.bbox[0] - left > 10 or right - cell.bbox[2] > 10:
            raise ValueError("表头有竞争文字或内边距无法解释")
        header[lane] = identifier
    if any(x is None for x in header):
        raise ValueError("分格表头缺少项目、附注或年度文字")
    grid = [tuple(header)]
    for row in table.grid[1:]:
        projected = [None] * len(bounds)
        occupied = set()
        for identifier in row:
            if not identifier:
                continue
            cell = regions[identifier]
            left = [i for i, (a, _) in enumerate(bounds) if abs(cell.bbox[0] - a) <= 1]
            right = [i for i, (_, b) in enumerate(bounds) if abs(cell.bbox[2] - b) <= 1]
            if len(left) != 1 or len(right) != 1 or left[0] > right[0]:
                raise ValueError("正文格槽未与已证明的列边界对应")
            span = set(range(left[0], right[0] + 1))
            if occupied & span:
                raise ValueError("正文格槽重复或跨列竞争")
            if len(span) > 1 and (left[0] != 0 or right[0] != len(bounds) - 1
                                  or not _compact(cell.exact_text).endswith("：")):
                raise ValueError("正文含无法解释的跨列原格")
            projected[left[0]] = identifier
            occupied.update(span)
        grid.append(tuple(projected))
    view = table.model_copy(update={"grid": tuple(grid)})
    # Original header fragments and a complete body row explain the mapping.
    proof = tuple(_piece(regions[x], "continuation") for x in table.grid[0] if x)
    proof += tuple(_piece(c, "continuation") for c in witnesses[0])
    return view, bounds, proof


def _chain(evidence, page, table, regions, statement, title, column_bounds=None):
    """Follow only geometrically continuous native statement rows, never another table."""
    tables = [(table, regions)]
    pages = {p.physical_page: p for p in evidence.pages}
    end_label = {
        "balance": "liabilities_equity_total",
        "cash_flow": "cash_equivalents",
        "income": "consolidated_net_profit",
    }[statement]

    def finished():
        complete = any(
            LABELS.get(_label(rs[row[0]].exact_text)) == end_label
            for t, rs in tables
            for row in t.grid
            if row[0]
        ) or any(
            # The closing label itself may wrap across the page seam, e.g.
            # "负债和所有者权益" at the page bottom and "总计" alone on the next page.
            _split_end_label(t.grid[-1], rs, following_t, following_rs, end_label)
            for (t, rs), (following_t, following_rs) in zip(tables, tables[1:])
        )
        # A loss-presentation qualifier may be physically split at a page seam.
        # Do not stop at total net profit while the parent-profit label is open.
        if statement == "income":
            for index, (t, rs) in enumerate(tables):
                last = t.grid[-1]
                if last[0] and _open_profit_label(rs[last[0]].exact_text):
                    if index + 1 == len(tables):
                        return False
                    following, following_rs = tables[index + 1]
                    if _continued_label(last, rs, following, following_rs) is None:
                        return False
        return complete

    if finished():
        return tables
    original = table
    for number in range(page.physical_page + 1, page.physical_page + 4):
        following = pages.get(number)
        if following is None or not following.tables:
            raise ValueError("主表续页未捕获或无原生格槽")
        target = min(following.tables, key=lambda t: t.bbox[1])
        rs = {r.id: r for r in following.regions}
        prev, prev_rs = tables[-1]
        prev_page = pages[prev.physical_page]
        if any(
            not _furniture(r, prev_page)
            for r in prev_page.regions
            if r.kind == "line" and r.bbox[1] > prev.bbox[3]
        ) or any(
            not _furniture(r, following)
            for r in following.regions
            if r.kind == "line" and r.bbox[3] < target.bbox[1]
        ):
            raise ValueError("续页页缝有无法解释的正文或新报表范围")
        repeated = bool(target.grid[0][0] and _compact(rs[target.grid[0][0]].exact_text) == "项目")
        if repeated:
            target, next_bounds, _ = _statement_grid(target, rs)
            if len(next_bounds) != len(column_bounds or original.grid[0]):
                raise ValueError("续页列数变化")
            if tuple(_compact(rs[x].exact_text) if x else "" for x in target.grid[0]) != tuple(
                _compact(regions[x].exact_text) if x else "" for x in original.grid[0]
            ):
                raise ValueError("续页重复表头与原范围、期间或调整标记不一致")
        if len(target.grid[0]) != len(original.grid[0]):
            raise ValueError("续页列数变化")
        bounds = column_bounds or tuple(regions[x].bbox[::2] for x in original.grid[0])
        # PDF pagination may slightly rescale the whole grid. Align only when
        # both outer edges remain within the existing one-point tolerance; the
        # original cells and original coordinates stay in every evidence piece.
        # Interior columns must still match within one point after alignment.
        if all(abs(a - b) <= 1 for a, b in zip(original.bbox[::2], target.bbox[::2])):
            old_left, old_right = original.bbox[::2]
            new_left, new_right = target.bbox[::2]
            scale = (new_right - new_left) / (old_right - old_left)
            bounds = tuple(tuple(new_left + (x - old_left) * scale for x in lane) for lane in bounds)
        elif all(abs(a - b) <= 2 for a, b in zip(original.bbox[::2], target.bbox[::2])) and len(bounds) > 1:
            # Some filings redraw only the outer frame of a continued table about
            # 1.4 pt wider or narrower while every interior column line stays put.
            # Move just the two outer edges; interior lanes are not rescaled, so the
            # per-cell check below still requires each column to match within one point.
            new_left, new_right = target.bbox[::2]
            bounds = ((new_left, bounds[0][1]), *bounds[1:-1], (bounds[-1][0], new_right))
        for row_number, row in enumerate(target.grid):
            if repeated and row_number == 0:
                if any(abs(a - b) > 1 for x, y in zip(next_bounds, bounds) for a, b in zip(x, y)):
                    raise ValueError("续页重复表头列边界不能与原年度列对应")
                continue
            if any(
                re.search(
                    r"(?:合并|母公司)(?:利润表|资产负债表|现金流量表)|单位[：:]|20\d{2}年|调整前|调整后|经重述",
                    rs[x].exact_text,
                )
                for x in row
                if x
            ):
                raise ValueError("续页格槽含另一个范围、单位、期间或调整头")
            for col, value in enumerate(row):
                # Section labels may be merged across all lanes; they carry no amount.
                if (
                    all(row)
                    and value
                    and any(abs(a - b) > 1 for a, b in zip(rs[value].bbox[::2], bounds[col]))
                ):
                    raise ValueError("续页格槽边界不能与原年度列对应")
        if any(_BAD.search(r.exact_text) for r in following.regions):
            raise ValueError("续页存在预测或特殊口径")
        tables.append((target, rs))
        if finished():
            return tables
    raise ValueError("四页窗口内未证明主表终点，不继承表头")


def _open_profit_label(text):
    return bool(re.fullmatch(
        r"(?:\d+[.、])?归属于母公司(?:股东|所有者)的净利润[（(](?:净亏损|亏损)以.+号", _compact(text)
    ))


def _split_end_label(row, regions, following, following_regions, end_label):
    """A statement's closing label wrapped onto the next page as a bare, amount-free cell."""
    if not row[0] or not following.grid:
        return False
    index = 1 if following.grid[0][0] and _compact(
        following_regions[following.grid[0][0]].exact_text
    ) == "项目" else 0
    if index >= len(following.grid):
        return False
    continuation = following.grid[index]
    if (not continuation[0]
            or any(x and _compact(following_regions[x].exact_text) for x in continuation[1:])
            or len(_compact(following_regions[continuation[0]].exact_text)) > 6):
        return False
    joined = regions[row[0]].exact_text + following_regions[continuation[0]].exact_text
    return LABELS.get(_label(joined)) == end_label


def _continued_label(row, regions, following, following_regions):
    """Only close the exact page-bottom loss qualifier, never join amount rows."""
    if not row[0] or not _open_profit_label(regions[row[0]].exact_text):
        return None
    index = 1 if following.grid[0][0] and _compact(
        following_regions[following.grid[0][0]].exact_text
    ) == "项目" else 0
    continuation = following.grid[index]
    if (not continuation[0]
            or _compact(following_regions[continuation[0]].exact_text) not in {"填列）", "填列)"}
            or any(x and _compact(following_regions[x].exact_text) for x in continuation[1:])):
        return None
    label = (regions[row[0]], following_regions[continuation[0]])
    return label if LABELS.get(_label("".join(x.exact_text for x in label))) == "parent_profit" else None


def _continuation_witnesses(chain):
    """Retain the chain's structural proof once per value, not every body label.

    Native capture retains all rows. A value needs page seams, complete repeated
    headers, ordered section boundaries and the statement ending to explain its
    inherited context; unrelated body labels add no proof of that inheritance.
    """
    section_names = {"流动资产：", "非流动资产：", "流动负债：", "非流动负债："}
    end_metrics = {"liabilities_equity_total", "cash_equivalents", "consolidated_net_profit"}
    output = {}
    for table, regions in chain:
        for row_number, row in enumerate(table.grid):
            if not row[0]:
                continue
            text = regions[row[0]].exact_text
            if (row_number in {0, 1, len(table.grid) - 1} or _compact(text) in section_names
                    or LABELS.get(_label(text)) in end_metrics):
                for identifier in (row if row_number == 0 else row[:1]):
                    if identifier:
                        output[identifier] = _piece(regions[identifier], "continuation")
    return tuple(output.values())


def derive_values(evidence: PdfEvidence, filing_id: str):
    _validate_evidence(evidence)
    target = _filing(filing_id)
    values, refusals = [], []
    for page in evidence.pages:
        regions = {r.id: r for r in page.regions}
        lines = [r for r in page.regions if r.kind == "line"]
        for title in [r for r in lines if _title_key(r.exact_text) in _TITLES]:
            statement, scope = _TITLES[_title_key(title.exact_text)]
            candidates = [t for t in page.tables if t.bbox[1] > title.bbox[3]]
            tpage, tregions = page, regions
            if candidates:
                table = min(candidates, key=lambda t: t.bbox[1])
                context = [r for r in lines if title.bbox[3] <= r.bbox[1] < table.bbox[1]]
            else:
                # The title sits at the foot of a page and its table opens the next
                # one. Everything between them on both pages is the context; only
                # running headers and page numbers are set aside, so any other
                # statement, note or sentence in the gap still refuses below.
                following = next((p for p in evidence.pages if p.physical_page == page.physical_page + 1), None)
                if following is None or not following.tables:
                    refusals.append(f"第{page.physical_page}页：主表没有同页原生格槽")
                    continue
                table = min(following.tables, key=lambda t: t.bbox[1])
                tpage, tregions = following, {r.id: r for r in following.regions}
                context = [r for r in lines if r.bbox[1] >= title.bbox[3] and not _furniture(r, page)]
                context += [r for r in following.regions if r.kind == "line" and r.bbox[3] <= table.bbox[1]
                            and not _furniture(r, following)]
            try:
                units = [r for r in context if _UNIT.fullmatch(_compact(r.exact_text))]
                captions = [
                    r
                    for r in context
                    if (_POINT if statement == "balance" else _MONTH).fullmatch(_compact(r.exact_text))
                ]
                if len(units) != 1 or len(captions) != 1:
                    raise ValueError("主表缺少唯一明确的人民币单位或期间")
                known = {r.id for r in (*units, *captions)}
                if any(
                    r.id not in known and not re.fullmatch(r"编制单位[：:].+(?:公司)", _compact(r.exact_text))
                    for r in context
                ):
                    raise ValueError("主表标题与格槽之间有未解释正文")
                if _BAD.search("\n".join(r.exact_text for r in context)):
                    raise ValueError("主表存在预测或特殊口径")
                table, column_bounds, header_proof = _statement_grid(table, tregions)
                lanes = _lanes(table, tregions)
                headers = [tregions[table.grid[0][c]] for c in lanes]
                periods = [_period(h.exact_text, target, statement) for h in headers]
                if any(p is None for p in periods):
                    raise ValueError("年度列头期间未明确")
                if statement == "balance":
                    caption_point = date(
                        *map(int, _POINT.fullmatch(_compact(captions[0].exact_text)).groups())
                    )
                    if caption_point != target[1] or {p[1] for p in periods} != {
                        target[1],
                        target[0] - timedelta(days=1),
                    }:
                        raise ValueError("资产负债表列头不对应本期末与期初")
                elif {p[0].year for p in periods} != {target[0].year, target[0].year - 1}:
                    raise ValueError("流量表不是本期与上年同期列")
                scale = _UNIT.fullmatch(_compact(units[0].exact_text))[1]
                try:
                    chain = _chain(evidence, tpage, table, tregions, statement, title, column_bounds)
                except ValueError as exc:
                    chain = [(table, tregions)]
                    refusals.append(f"第{tpage.physical_page}页续表未接通：{exc}；仅保留直接头下原格")
                if statement == "balance" and len(chain) > 1:
                    # Complete section sequence prevents borrowing a geometrically similar note table.
                    labels = [_compact(rs[row[0]].exact_text) for t, rs in chain for row in t.grid if row[0]]
                    section_names = ("流动资产：", "非流动资产：", "流动负债：", "非流动负债：")
                    places = [
                        next((i for i, label in enumerate(labels) if label == name), -1)
                        for name in section_names
                    ]
                    if min(places) < 0 or places != sorted(places):
                        refusals.append(f"第{page.physical_page}页：续表缺少完整有序资产负债分段；未继承原头")
                        chain = chain[:1]
                boundary = _continuation_witnesses(chain) if len(chain) > 1 else ()
                for table_index, (t, rs) in enumerate(chain):
                    value_bounds = column_bounds
                    if table_index and all(abs(a - b) <= 1 for a, b in zip(table.bbox[::2], t.bbox[::2])):
                        left, right = table.bbox[::2]
                        new_left, new_right = t.bbox[::2]
                        factor = (new_right - new_left) / (right - left)
                        value_bounds = tuple(tuple(new_left + (x - left) * factor for x in lane)
                                             for lane in column_bounds)
                    for row_number, row in enumerate(t.grid):
                        if not row[0]:
                            continue
                        label = rs[row[0]]
                        metric = LABELS.get(_label(label.exact_text))
                        label_parts = (label,)
                        if (metric is None and row_number == len(t.grid) - 1
                                and table_index + 1 < len(chain)):
                            joined = _continued_label(row, rs, *chain[table_index + 1])
                            if joined is not None:
                                label_parts, metric = joined, "parent_profit"
                        if metric is None:
                            continue
                        for col, header, period in zip(lanes, headers, periods, strict=True):
                            cell = rs[row[col]] if row[col] else None
                            state, amount = _dimension_numeric(cell.exact_text) if cell else ("blank", None)
                            if state != "numeric":
                                refusals.append(
                                    f"第{t.physical_page}页 {label.exact_text} {header.exact_text}为{state}，未补零"
                                )
                                continue
                            if any(abs(a - b) > 1 for a, b in zip(cell.bbox[::2], value_bounds[col])):
                                refusals.append(f"第{t.physical_page}页 {label.exact_text}数值格跨列，未绑定")
                                continue
                            pieces = (
                                _piece(cell, "value"),
                                *(_piece(part, "label") for part in label_parts),
                                _piece(header, "header"),
                                _piece(title, "scope"),
                                _piece(units[0], "unit"),
                                _piece(captions[0], "period"),
                                *header_proof,
                                *boundary,
                            )
                            row_ref = RowLocator(
                                kind="native_grid",
                                table_id=t.id,
                                row_id=f"{t.id}:row:{row_number}",
                                slot=next(original.grid[row_number].index(cell.id)
                                          for p in evidence.pages for original in p.tables if original.id == t.id),
                                value_id=cell.id,
                                label_ids=tuple(part.id for part in label_parts),
                            )
                            values.append(
                                DimensionValue(
                                    filing_id=filing_id,
                                    observation_id="dimension-"
                                    + _digest(
                                        {
                                            "pdf": evidence.pdf_sha256,
                                            "value": cell.id,
                                            "scope": scope,
                                            "header": header.id,
                                            "title": title.id,
                                        }
                                    ),
                                    pdf_sha256=evidence.pdf_sha256,
                                    metric=metric,
                                    raw_value=cell.exact_text,
                                    original_decimal=amount,
                                    amount_cny=_scale(amount, scale),
                                    scale=scale,
                                    scope=scope,
                                    statement=statement,
                                    adjustment=period[3],
                                    start=period[0],
                                    end=period[1],
                                    temporal=period[2],
                                    row=row_ref,
                                    evidence=pieces,
                                )
                            )
            except (ValueError, KeyError, IndexError) as exc:
                refusals.append(f"第{page.physical_page}页 {_compact(title.exact_text)}：{exc}")
    return tuple(values), tuple(dict.fromkeys(refusals))


def _display(value):
    with localcontext(Context(prec=80, rounding=ROUND_HALF_UP)):
        return str(value.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))


def _calculation_amount(value):
    if (
        value.statement == "word_statement"
        and value.word_proof
        and value.word_proof.get("source_presentation") == "deduction_negative"
        and value.metric in {"cost_of_sales", "cash_capex"}
        and value.amount_cny < 0
    ):
        return -value.amount_cny
    if (
        value.metric == "cost_of_sales"
        and value.amount_cny < 0
        and any(
            p.role == "label" and re.match(r"^减[：:]营业成本", _compact(p.exact_text))
            for p in value.evidence
        )
    ):
        return -value.amount_cny
    return value.amount_cny


_JANUARY_OPENING_NOTE = "期初余额采用原表的1月1日列，日期按原文保留。"


def _matches_balance_point(value, start, end, side):
    if value.temporal != "instant":
        return False
    if side == "end":
        return value.end == end
    return value.end == start - timedelta(days=1) or (
        value.end == start and value.statement == "balance"
        and (value.relative_proof or {}).get("version") == "annual-native-v1"
        and value.relative_proof.get("side") == 1
    )


def dimension_results(values, filing_id: str) -> tuple[DimensionResult, ...]:
    start, end = _filing(filing_id)
    # Revalidate instances because model_copy can bypass Pydantic validators.
    validated, invalid = [], []
    for value in values:
        try:
            value = DimensionValue.model_validate(value.model_dump())
            if value.filing_id == filing_id and value.scope == "consolidated":
                validated.append(value)
        except ValueError:
            if value.filing_id == filing_id and value.scope == "consolidated":
                invalid.append(value.metric)
    output = []

    def run(key, name, requests, formula, unit, operation, limitations=(), positive=(), nonnegative=()):
        chosen, gaps, conflicts = [], [], []
        for metric, side in requests:
            candidates = [
                v
                for v in validated
                if v.metric == metric
                and (
                    _matches_balance_point(v, start, end, side)
                    if side in {"end", "begin"}
                    else (v.temporal == "duration" and v.start == start and v.end == end)
                )
            ]
            signatures = {(v.amount_cny, v.pdf_sha256, v.adjustment, v.currency, v.scope) for v in candidates}
            if metric in invalid or len(signatures) > 1:
                conflicts.append(metric + "候选口径冲突或原格无效")
            elif not candidates:
                gaps.append(metric + ":" + side)
            else:
                chosen.append(sorted(candidates, key=lambda v: v.observation_id)[0])
        if any(v.temporal == "instant" and v.end == start for v in chosen):
            limitations = (*limitations, _JANUARY_OPENING_NOTE)
        if chosen and (
            len({(v.pdf_sha256, v.scope, v.currency) for v in chosen}) > 1
            or len({v.adjustment for v in chosen}) > 1
        ):
            conflicts.append("跨指标来源、主体、币种或调整口径不一致")
        if not gaps and not conflicts and any(_calculation_amount(chosen[i]) <= 0 for i in positive):
            conflicts.append("所需分母或平均余额非正数")
        if not gaps and not conflicts and any(_calculation_amount(chosen[i]) < 0 for i in nonnegative):
            conflicts.append("现金支出负号约定尚未核实，不能按正额支出相减")
        if gaps or conflicts:
            output.append(
                DimensionResult(
                    key=key,
                    name=name,
                    status="not_comparable" if conflicts else "needs_evidence",
                    conclusion=name + "暂不能计算：" + "；".join((*conflicts, *gaps)),
                    formula=formula,
                    unit=unit,
                    gaps=tuple((*conflicts, *gaps)),
                    inputs=tuple(chosen),
                    limitations=limitations,
                    observation_ids=tuple(v.observation_id for v in chosen),
                )
            )
            return
        amounts = [_calculation_amount(v) for v in chosen]
        with localcontext(Context(prec=60, rounding=ROUND_HALF_UP)):
            value = operation(amounts)
        sign_notes = tuple(
            f"{v.metric}原表以扣减负数列示，计算支出时转为正额；原金额{v.amount_cny}元保留。"
            for v, amount in zip(chosen, amounts, strict=True)
            if amount != v.amount_cny
        )
        output.append(
            DimensionResult(
                key=key,
                name=name,
                status="calculated",
                result=value,
                conclusion=f"本期{name}为{_display(value)}{unit}。",
                formula=formula,
                unit=unit,
                substituted_formula=formula
                + "；输入："
                + "；".join(
                    f"{m}:{s}={amount}元（原格{v.amount_cny}元）"
                    for (m, s), v, amount in zip(requests, chosen, amounts, strict=True)
                ),
                inputs=tuple(chosen),
                observation_ids=tuple(v.observation_id for v in chosen),
                limitations=(*limitations, *sign_notes),
            )
        )

    def E(metric):
        return metric, "end"

    def B(metric):
        return metric, "begin"

    def F(metric):
        return metric, "flow"

    run(
        "current_ratio",
        "流动比率",
        [E("current_assets"), E("current_liabilities")],
        "流动资产/流动负债",
        "倍",
        lambda a: a[0] / a[1],
        positive=(1,),
        limitations=("余额覆盖不代表可立即变现；需联查受限资金、债务到期和资产质量。",),
    )
    run(
        "quick_ratio",
        "扣存货及预付款速动比率",
        [E("current_assets"), E("inventory"), E("prepayments"), E("current_liabilities")],
        "(流动资产-存货-预付款项)/流动负债",
        "倍",
        lambda a: (a[0] - a[1] - a[2]) / a[3],
        positive=(3,),
        limitations=(
            "按列示流动资产扣除两项；其他流动资产和受限资金尚需逐项审查，不能直接认定速动资产均可使用。",
        ),
    )
    run(
        "liabilities_assets",
        "资产负债率",
        [E("total_liabilities"), E("total_assets")],
        "负债合计/资产总计×100",
        "%",
        lambda a: a[0] / a[1] * 100,
        positive=(1,),
    )
    run(
        "balance_identity",
        "资产减负债及权益勾稽差额",
        [E("total_assets"), E("total_liabilities"), E("total_equity")],
        "资产总计-负债合计-权益合计",
        "元",
        lambda a: a[0] - a[1] - a[2],
        limitations=("零差额只证明列示报表总额勾稽，不证明所有附注与资产质量均无问题。",),
    )
    days = Decimal((end - start).days + 1)
    run(
        "receivables_days",
        "应收账款周转参考天数",
        [B("trade_receivables"), E("trade_receivables"), F("revenue")],
        f"(期初应收账款+期末应收账款)/2/本期营业收入×{days}",
        "天",
        lambda a: (a[0] + a[1]) / 2 / a[2] * days,
        positive=(2,),
        limitations=(
            "使用平均净账面余额与对应期间收入；未包含票据、保理转出和应收款项融资，季节性及并购可影响结果。",
        ),
    )
    run(
        "inventory_days",
        "存货周转天数",
        [B("inventory"), E("inventory"), F("cost_of_sales")],
        f"(期初存货+期末存货)/2/本期营业成本×{days}",
        "天",
        lambda a: (a[0] + a[1]) / 2 / a[2] * days,
        positive=(2,),
        limitations=("平均余额为期初期末简单平均；不是月度加权平均，未证明存货质量。",),
    )
    run(
        "payables_days_cost_proxy",
        "成本口径应付账款周转参考天数",
        [B("trade_payables"), E("trade_payables"), F("cost_of_sales")],
        f"(期初应付账款+期末应付账款)/2/本期营业成本×{days}",
        "天",
        lambda a: (a[0] + a[1]) / 2 / a[2] * days,
        positive=(2,),
        limitations=("营业成本替代采购额；未含票据、资本性应付或非采购往来，不等同采购口径DPO。",),
    )
    run(
        "cash_cycle_cost_proxy",
        "现金转换周期参考值（成本替代采购额）",
        [
            B("trade_receivables"),
            E("trade_receivables"),
            F("revenue"),
            B("inventory"),
            E("inventory"),
            B("trade_payables"),
            E("trade_payables"),
            F("cost_of_sales"),
        ],
        "应收账款平均余额/收入×期间天数+存货平均余额/营业成本×期间天数-应付账款平均余额/营业成本×期间天数",
        "天",
        lambda a: ((a[0] + a[1]) / 2 / a[2] + ((a[3] + a[4]) / 2 - (a[5] + a[6]) / 2) / a[7]) * days,
        positive=(2, 7),
        limitations=(
            "采购额未绑定，使用成本替代；现金循环参考值不等同完整贸易账款和采购口径的现金转换周期。",
        ),
    )
    run(
        "roe_simple_average",
        "简单平均归母权益回报率",
        [F("parent_profit"), B("parent_equity"), E("parent_equity")],
        "归母净利润/((期初归母权益+期末归母权益)/2)×100",
        "%",
        lambda a: a[0] / ((a[1] + a[2]) / 2) * 100,
        positive=(1, 2),
        limitations=("本期未年化；不等于披露的加权平均ROE，期内增资回购分红会导致两者不同。",),
    )
    run(
        "roa_simple_average",
        "简单平均资产净回报率",
        [F("consolidated_net_profit"), B("total_assets"), E("total_assets")],
        "合并净利润/((期初资产+期末资产)/2)×100",
        "%",
        lambda a: a[0] / ((a[1] + a[2]) / 2) * 100,
        positive=(1, 2),
        limitations=("含少数股东合并净利润匹配合并资产；本期未年化。",),
    )
    run(
        "cash_net_profit",
        "经营现金流/合并净利润",
        [F("operating_cash_flow"), F("consolidated_net_profit")],
        "经营活动现金流净额/合并净利润",
        "倍",
        lambda a: a[0] / a[1],
        positive=(1,),
        limitations=(
            "现金与利润的范围匹配；单期倍数受营运资金、一次性收付款和季节性影响，不能单独证明利润质量。",
        ),
    )
    run(
        "cash_after_capex",
        "经营现金流减购建长期资产现金",
        [F("operating_cash_flow"), F("cash_capex")],
        "经营活动现金流净额-购建固定资产无形资产和其他长期资产支付现金",
        "元",
        lambda a: a[0] - a[1],
        nonnegative=(1,),
        limitations=(
            "现金流参考口径；未区分维护性与增长性资本开支，不等同可直接估值的FCFF或股东可分配现金。",
        ),
    )
    run(
        "nonrecurring_parent_profit",
        "归母非经常损益净贡献",
        [F("parent_profit"), F("parent_profit_ex_nonrecurring")],
        "归母净利润-扣非归母净利润",
        "元",
        lambda a: a[0] - a[1],
        limitations=(
            "差额按已披露定义计算；需读取非经常损益明细及税后少数股东影响，不能自动认定全部不可持续。",
        ),
    )
    run(
        "recurring_parent_profit_share",
        "扣非归母利润占比",
        [F("parent_profit_ex_nonrecurring"), F("parent_profit")],
        "扣非归母利润/归母利润×100",
        "%",
        lambda a: a[0] / a[1] * 100,
        positive=(1,),
    )
    debt = [
        E("short_term_borrowings"),
        E("long_term_borrowings"),
        E("bonds_payable"),
        E("lease_liabilities"),
        E("current_interest_bearing_debt"),
    ]
    run(
        "interest_bearing_debt",
        "已核实有息债务合计",
        debt,
        "短期借款+长期借款+应付债券+租赁负债+已核实一年内到期有息债务",
        "元",
        lambda a: sum(a, Decimal(0)),
        limitations=(
            "空格和未披露不能补零；一年内到期非流动负债总额不能直接等同有息债务；其他融资仍需附注确认。",
        ),
    )
    run(
        "net_cash",
        "现金等价物减有息债务",
        [F("cash_equivalents"), *debt],
        "现金及现金等价物-已核实有息债务",
        "元",
        lambda a: a[0] - sum(a[1:], Decimal(0)),
        limitations=("未以货币资金总额替代可用现金；受限资金、融资范围及期末现金等价物均需绑定。",),
    )
    # A balance sheet seldom lists every borrowing line. When some lines are bound
    # and the rest could not be read, the sum of the bound lines is still a
    # source-backed floor. It is published as such, never as the full total, and a
    # missing line is never treated as zero.
    debt_names = {"short_term_borrowings": "短期借款", "long_term_borrowings": "长期借款",
                  "bonds_payable": "应付债券", "lease_liabilities": "租赁负债",
                  "current_interest_bearing_debt": "一年内到期的有息债务"}
    full_debt = next((item for item in output if item.key == "interest_bearing_debt"), None)
    if full_debt is not None and full_debt.status == "needs_evidence":
        bound = [E(metric) for metric in debt_names
                 if any(v.metric == metric and v.temporal == "instant" and v.end == end for v in validated)]
        left = [debt_names[metric] for metric in debt_names
                if not any(v.metric == metric and v.temporal == "instant" and v.end == end for v in validated)]
        if bound and left:
            floor_note = ("下限只加总已绑定原格的科目；未取得原格的“" + "、".join(left)
                          + "”未按零处理，实际有息债务不低于该数。")
            run(
                "interest_bearing_debt_floor",
                "已核实有息债务下限（仅含已绑定科目）",
                bound,
                "已绑定的" + "＋".join(debt_names[m] for m, _ in bound) + "之和",
                "元",
                lambda a: sum(a, Decimal(0)),
                limitations=(floor_note,),
            )
            run(
                "net_cash_ceiling",
                "现金等价物减已核实有息债务下限（净现金上限）",
                [F("cash_equivalents"), *bound],
                "现金及现金等价物-已绑定有息债务科目之和",
                "元",
                lambda a: a[0] - sum(a[1:], Decimal(0)),
                limitations=(floor_note.replace("实际有息债务不低于该数", "实际净现金不高于该数"),
                             "未以货币资金总额替代可用现金；受限资金、融资范围及期末现金等价物均需绑定。"),
            )
    run(
        "payables_days_purchases",
        "采购口径应付周转天数",
        [B("trade_payables"), E("trade_payables"), F("purchases")],
        f"应付账款平均余额/本期采购额×{days}",
        "天",
        lambda a: (a[0] + a[1]) / 2 / a[2] * days,
        positive=(2,),
    )
    from .financial_dimensions_quarter import _CURRENCY_LIMIT

    return tuple(item.model_copy(update={"limitations": (*item.limitations, _CURRENCY_LIMIT)})
                 if any(v.relative_proof and v.relative_proof.get("currency_basis") != "explicit-report-cny-definition"
                        and any(p.role == "unit" and "币种" not in _compact(p.exact_text)
                                                for p in v.evidence) for v in item.inputs)
                 and _CURRENCY_LIMIT not in item.limitations else item for item in output)


def note_coverage(document: Document) -> tuple[NoteCoverage, ...]:
    patterns = (
        ("审计意见与持续经营", r"审计意见|持续经营重大不确定"),
        ("会计政策与重述", r"会计政策变更|前期差错|追溯调整|重述"),
        ("减值与资产质量", r"信用减值|存货跌价|商誉减值"),
        ("受限资金与债务到期", r"受限资金|使用受限|到期期限|流动性风险"),
        ("关联交易与或有事项", r"关联交易|关联方交易|或有事项|对外担保"),
        ("非经常损益明细", r"非经常性损益项目|非经常性损益金额"),
    )
    output = []
    for topic, pattern in patterns:
        matches = [(p.number, p.text) for p in document.pages if re.search(pattern, p.text)]
        samples = []
        for _, text in matches[:3]:
            match = re.search(pattern, text)
            samples.append(text[max(0, match.start() - 50) : match.end() + 170])
        output.append(
            NoteCoverage(
                topic=topic,
                status="located" if matches else "needs_evidence",
                physical_pages=tuple(n for n, _ in matches),
                source_sha256=document.sha256,
                samples=tuple(samples),
            )
        )
    return tuple(output)


def analyze_dimension_evidence(
    evidence: PdfEvidence,
    filing_id: str,
    *,
    bound_values=(),
    document=None,
    attempted_pages=(),
    omitted_candidate_pages=(),
    relative_context=None,
) -> FinancialDimensions:
    values, refusals = derive_values(evidence, filing_id)
    from .financial_dimensions_quarter import derive_quarter_summary_values, derive_quarter_values

    quarter_values, quarter_refusals = derive_quarter_values(evidence, filing_id)
    from .financial_dimensions_halfyear import derive_halfyear_values

    halfyear_values, halfyear_refusals = derive_halfyear_values(evidence, filing_id, relative_context)
    from .financial_dimensions_annual import derive_annual_values

    annual_values, annual_refusals = derive_annual_values(evidence, filing_id, relative_context)
    quarter_values = (*quarter_values, *halfyear_values, *annual_values)
    quarter_refusals = (*quarter_refusals, *halfyear_refusals, *annual_refusals)
    # A generic explicit-period parser can legitimately hand a relative or
    # named-half-year header to its stricter versioned adapter. Once that exact
    # title has bound original cells, its first-parser "unsupported header"
    # message is no longer a coverage gap. All cell, scope and seam refusals stay.
    supported_headers = {
        f"第{piece.physical_page}页 {_compact(piece.exact_text)}：主表缺少唯一明确的人民币单位或期间"
        for value in quarter_values for piece in value.evidence if piece.role == "scope"
    }
    refusals = tuple(message for message in refusals if message not in supported_headers)
    values, refusals = (*values, *quarter_values), (*refusals, *quarter_refusals)
    quarter_summary, quarter_summary_refusals = derive_quarter_summary_values(
        evidence, filing_id, quarter_values, relative_context)
    values, refusals = (*values, *quarter_summary), (*refusals, *quarter_summary_refusals)
    from .financial_dimensions_summary import derive_summary_values

    summary_values, summary_refusals = derive_summary_values(evidence, filing_id, values)
    values, refusals = (*values, *summary_values), (*refusals, *summary_refusals)
    from .financial_dimensions_annual_summary import derive_annual_summary_values

    annual_summary, annual_summary_refusals = derive_annual_summary_values(evidence, filing_id, values)
    values, refusals = (*values, *annual_summary), (*refusals, *annual_summary_refusals)
    from .financial_dimensions_reconciled_summary import derive_values as derive_reconciled_summary
    reconciled, reconciled_refusals = derive_reconciled_summary(evidence, filing_id, values, relative_context)
    resolved_summary_pages = {v.evidence[0].physical_page for v in reconciled}
    refusals = tuple(reason for reason in refusals if not any(
        reason.startswith(f"第{number}页主要会计数据：") for number in resolved_summary_pages))
    values, refusals = (*values, *reconciled), (*refusals, *reconciled_refusals)
    additions = []
    for v in bound_values:
        # Keep unresolved observations unresolved; convert only fully bound frozen proof values.
        from ._financial_values import BoundValue

        if isinstance(v, BoundValue) and v.pdf_sha256 == evidence.pdf_sha256 and v.filing_id == filing_id:
            additions.append(
                DimensionValue(
                    filing_id=filing_id,
                    observation_id=v.observation_id,
                    pdf_sha256=v.pdf_sha256,
                    metric=v.metric,
                    raw_value=v.raw_value,
                    original_decimal=v.original_decimal,
                    amount_cny=v.amount_cny,
                    scale=v.scale,
                    scope="consolidated" if v.scope == "consolidated" else "parent",
                    statement="bound_bundle",
                    adjustment=v.adjustment,
                    start=v.interval.start,
                    end=v.interval.end,
                    temporal="duration",
                    row=v.row,
                    evidence=v.evidence,
                )
            )
    values = (*values, *additions)
    return FinancialDimensions(
        filing_id=filing_id,
        pdf_sha256=evidence.pdf_sha256,
        rules_sha256=rules_digest(),
        values=values,
        dimensions=dimension_results(values, filing_id),
        notes=note_coverage(document) if document else (),
        attempted_pages=attempted_pages or tuple(p.physical_page for p in evidence.pages),
        omitted_candidate_pages=omitted_candidate_pages,
        refusals=refusals,
    )


_PREPARATION_CACHE = OrderedDict()
_PREPARATION_LOCK = Lock()


def _copy_preparation(result):
    # Locations and scalar records are frozen; copy mutable proofs once, including ratio inputs.
    memo, values = {}, {}
    originals = {value.observation_id: value for value in result.values}

    def copy_value(value):
        if id(value) not in values:
            original = originals.get(value.observation_id)
            if original is not None and original is not value and original == value:
                values[id(value)] = copy_value(original)
                return values[id(value)]
            values[id(value)] = value.model_copy(update={
                name: deepcopy(getattr(value, name), memo)
                for name in ("relative_proof", "word_proof", "summary_proof")
            })
        return values[id(value)]

    return result.model_copy(update={
        "values": tuple(copy_value(value) for value in result.values),
        "dimensions": tuple(d.model_copy(update={"inputs": tuple(copy_value(v) for v in d.inputs)})
                            for d in result.dimensions),
        "income_components": deepcopy(result.income_components, memo),
    })


def prepare_dimensions(
    pdf_path: Path, reading_directory: Path, *, filing_id: str, expected_sha256: str, bound_values=()
):
    document, receipt = load_reading_record(reading_directory)
    if receipt.source_sha256 != expected_sha256 or document.sha256 != expected_sha256:
        raise ValueError("完整阅读包与财报来源不一致")
    if hash_file(pdf_path) != expected_sha256:
        raise ValueError("原件 SHA256 不符")
    key = (expected_sha256, filing_id, receipt.packet_sha256, rules_digest(),
           hashlib.sha256(document.model_dump_json().encode()).hexdigest())
    if not bound_values:
        with _PREPARATION_LOCK:
            cached = _PREPARATION_CACHE.get(key)
            if cached is not None:
                _PREPARATION_CACHE.move_to_end(key)
                return _copy_preparation(cached)
    result = _prepare_dimensions(pdf_path, document, filing_id, expected_sha256, bound_values)
    if not bound_values:
        with _PREPARATION_LOCK:
            _PREPARATION_CACHE[key] = _copy_preparation(result)
            _PREPARATION_CACHE.move_to_end(key)
            while len(_PREPARATION_CACHE) > 16:
                _PREPARATION_CACHE.popitem(last=False)
    return result


def _prepare_dimensions(pdf_path, document, filing_id, expected_sha256, bound_values):
    from .financial_income_components import prepare_income_components
    income_components = prepare_income_components(pdf_path, document, filing_id, expected_sha256)
    from .financial_bank_statements import prepare_bank_dimensions
    bank_values, bank_refusals, bank_pages = prepare_bank_dimensions(
        pdf_path, document, filing_id, expected_sha256)
    if bank_values:
        values = tuple(DimensionValue.model_validate(value) for value in bank_values)
        return FinancialDimensions(filing_id=filing_id, pdf_sha256=expected_sha256,
            rules_sha256=rules_digest(), values=values, income_components=income_components,
            dimensions=dimension_results(values, filing_id), notes=note_coverage(document),
            attempted_pages=tuple(bank_pages), refusals=tuple(bank_refusals))
    starts = []
    for page in document.pages:
        text = _compact(page.text)
        if re.search(r"(?:合并|母公司)(?:资产负债表|利润表|现金流量表)20\d{2}年", text):
            starts.append(page.number)
        elif filing_id.endswith(("Q1", "Q3", "H1", "FY")) and re.search(
            r"(?:\d+[、.])?合并(?:年初到报告期末)?(?:资产负债表|利润表|现金流量表)", text
        ) and ("期末余额" in text or "本期发生额" in text or "单位：元" in text):
            # Quarter statements may use relative periods and put their header
            # on the next page. The adapter still requires dated original proof.
            starts.append(page.number)
    # Consolidated statements first, complete four-page windows, explicit omitted candidates.
    starts.sort(key=lambda n: ("合并" not in document.pages[n - 1].text, n))
    quarter_context = {p.number for p in document.pages if p.number <= 4} if starts and filing_id.endswith(("Q1", "Q3")) else set()
    selected = set()
    # First-four-page identity/summary context has its own bounded allowance;
    # it must not be displaced by optional parent-company statement windows.
    page_limit = 16
    candidates = {n for p in starts for n in range(p, min(p + 4, len(document.pages) + 1))}
    for p in starts:
        window = set(range(p, min(p + 4, len(document.pages) + 1)))
        if len(selected | window) <= page_limit:
            selected.update(window)
    if starts and filing_id.endswith(("Q1", "Q3")):
        candidates.update(quarter_context)
    summary_pages = {p.number for p in document.pages
                     if "主要会计数据" in _compact(p.text) and "上年同期" in _compact(p.text)
                     and "本报告期" in _compact(p.text) and "单位" in _compact(p.text)}
    if filing_id.endswith("FY"):
        summary_pages.update(p.number for p in document.pages if "主要会计数据" in _compact(p.text)
                             and "扣除非经常性损益" in _compact(p.text))
    candidates.update(summary_pages)
    for number in sorted(summary_pages):
        if selected and len(selected) < page_limit:
            selected.add(number)
    if selected and quarter_context and len(selected | quarter_context) <= page_limit:
        # Relative-column quarterly statements ("期末余额／本期发生额") are proved by
        # the report title, security code and restatement answer on the opening
        # pages. Those pages must be in the same evidence as the statements, or the
        # adapter has nothing to prove the period with and binds no cell at all.
        # Statement windows keep priority: the opening pages join only when the
        # combined capture still fits the fixed page limit.
        selected.update(quarter_context)
    if not selected:
        if any(
            re.search(r"合并(?:及|和)公司(?:资产负债表|利润表|现金流量表)", _compact(p.text))
            for p in document.pages
        ):
            from .financial_dimensions_words import prepare_word_dimensions

            word_values, word_refusals, word_pages = prepare_word_dimensions(
                pdf_path, document, filing_id, expected_sha256
            )
            values = tuple(DimensionValue.model_validate(v) for v in word_values)
            return FinancialDimensions(
                filing_id=filing_id,
                pdf_sha256=expected_sha256,
                rules_sha256=rules_digest(),
                values=values,
                income_components=income_components,
                dimensions=dimension_results(values, filing_id),
                notes=note_coverage(document),
                attempted_pages=tuple(word_pages),
                refusals=tuple(str(r) for r in word_refusals),
            )
        return FinancialDimensions(
            filing_id=filing_id,
            pdf_sha256=expected_sha256,
            rules_sha256=rules_digest(),
            income_components=income_components,
            dimensions=dimension_results((), filing_id),
            notes=note_coverage(document),
            refusals=(
                (
                    "发现合并及公司多栏无框线主表，需要列范围和单位专门绑定；本次未推断其金额。"
                    if any("合并及公司资产负债表" in _compact(p.text) for p in document.pages)
                    else "完整阅读未找到具有明确期间的原生主表标题，未推断金额。"
                ),
            ),
        )
    evidence = capture_pdf(pdf_path, expected_sha256=expected_sha256, pages=tuple(sorted(selected)))
    relative_context = None
    context_pages = ()
    if filing_id.endswith("H1"):
        from .financial_dimensions_halfyear import halfyear_context_pages

        context_pages = halfyear_context_pages(document, filing_id)
        if context_pages:
            relative_context = capture_pdf(pdf_path, expected_sha256=expected_sha256, pages=context_pages)
    elif filing_id.endswith("FY"):
        from .financial_dimensions_annual import annual_context_pages

        context_pages = annual_context_pages(document, filing_id)
        if context_pages:
            relative_context = capture_pdf(pdf_path, expected_sha256=expected_sha256, pages=context_pages)
    elif quarter_context:
        context_pages = tuple(sorted(quarter_context))
        relative_context = capture_pdf(pdf_path, expected_sha256=expected_sha256, pages=context_pages)
    result = analyze_dimension_evidence(
        evidence,
        filing_id,
        bound_values=bound_values,
        document=document,
        attempted_pages=tuple(sorted(selected | set(context_pages))),
        omitted_candidate_pages=tuple(sorted(candidates - selected - set(context_pages))),
        relative_context=relative_context,
    )
    return result.model_copy(update={"income_components": income_components}) if income_components is not None else result
