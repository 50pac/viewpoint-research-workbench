"""Separate supplemental native-table proofs; frozen v1-v5 bundles are never rewritten."""
from __future__ import annotations

import calendar
import hashlib
import json
import re
from datetime import date
from pathlib import Path
from typing import Literal

from viewpoint_archive._financial_context import _numeric, _scale
from viewpoint_archive._financial_pdf import PdfEvidence, Region, _validate_evidence, capture_pdf
from viewpoint_archive._financial_periods import CalendarInterval
from viewpoint_archive._financial_values import BoundValue, EvidencePiece, RowLocator
from viewpoint_archive.domain import Document, Record
from viewpoint_archive.financial_facts import METRIC_LABELS
from viewpoint_archive.pdf_reading import load_reading_record

MAX_SUPPLEMENT_PAGES = 16
_TITLE = re.compile(r"^合并(利润表|现金流量表)$")
_MONTH = re.compile(r"^(20\d{2})年(\d{1,2})[-—–－至](\d{1,2})月$")
_UNIT = re.compile(r"^单位[：:](元|千元|万元|亿元)币种[：:]人民币(?:审计类型[：:](?:未经审计|经审计))?$")
_FORBIDDEN = re.compile(r"预测|模拟|示例|备考|仅供|仅限|限于|仅适用|仅针对|假设|另行编制|特殊口径")
_OPERATING = (
    "一、经营活动产生的现金流量：", "销售商品、提供劳务收到的现金", "客户存款和同业存放款项净增加额",
    "向中央银行借款净增加额", "向其他金融机构拆入资金净增加额", "收到原保险合同保费取得的现金",
    "收到再保业务现金净额", "保户储金及投资款净增加额", "收取利息、手续费及佣金的现金",
    "拆入资金净增加额", "回购业务资金净增加额", "代理买卖证券收到的现金净额", "收到的税费返还",
    "收到其他与经营活动有关的现金", "经营活动现金流入小计", "购买商品、接受劳务支付的现金",
    "客户贷款及垫款净增加额", "存放中央银行和同业款项净增加额", "支付原保险合同赔付款项的现金",
    "拆出资金净增加额", "支付利息、手续费及佣金的现金", "支付保单红利的现金",
    "支付给职工及为职工支付的现金", "支付的各项税费", "支付其他与经营活动有关的现金",
    "经营活动现金流出小计", "经营活动产生的现金流量净额")


def _compact(text):
    return re.sub(r"\s+", "", text)


def _hash(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True,
        separators=(",", ":")).encode()).hexdigest()


class SupplementalRefusal(Record):
    physical_page: int
    table_id: str | None = None
    reason: str


class SupplementalFinancial(Record):
    schema_version: Literal["research-native-financial-v1"] = "research-native-financial-v1"
    filing_id: str
    pdf_sha256: str
    reading_packet_sha256: str
    rules_sha256: str
    attempted_pages: tuple[int, ...]
    omitted_candidate_pages: tuple[int, ...]
    evidence: PdfEvidence | None
    values: tuple[BoundValue, ...]
    refusals: tuple[SupplementalRefusal, ...]
    project_model_calls: Literal[0] = 0
    historical_eligibility: Literal["caller_must_verify"] = "caller_must_verify"
    human_confirmation: Literal["pending"] = "pending"


def supplement_page_plan(document: Document) -> tuple[tuple[int, ...], tuple[int, ...]]:
    """Whole-document text search, at most eight complete adjacent statement windows."""
    starts = [p.number for p in document.pages if re.search(
        r"合并(?:利润表|现金流量表)20\d{2}年", _compact(p.text))]
    selected = set()
    candidates = {n for start in starts for n in (start, start + 1) if n <= len(document.pages)}
    # Cash gaps are addressed first; whole windows are admitted or explicitly omitted.
    starts.sort(key=lambda n: ("合并现金流量表" not in _compact(document.pages[n - 1].text), n))
    for start in starts:
        window = {n for n in (start, start + 1) if n <= len(document.pages)}
        if len(selected | window) <= MAX_SUPPLEMENT_PAGES:
            selected.update(window)
    return tuple(sorted(selected)), tuple(sorted(candidates - selected))


def _interval(text, caption):
    text = _compact(text)
    adjustment = "not_stated"
    for marker, value in (("调整后", "adjusted"), ("调整前", "unadjusted"), ("经重述", "restated")):
        if text.endswith(marker):
            adjustment = value
            text = text[:-len(marker)]
            break
    match = _MONTH.fullmatch(text)
    if match:
        year, start, end = map(int, match.groups())
    else:
        match = re.fullmatch(r"(20\d{2})年度", text)
        half = re.fullmatch(r"(20\d{2})年半年度", text)
        quarter = re.fullmatch(r"(20\d{2})年第一季度", text)
        cumulative = re.fullmatch(r"(20\d{2})年前三季度[（(]1-9月[）)]", text)
        if match:
            year, start, end = int(match[1]), 1, 12
        elif half:
            year, start, end = int(half[1]), 1, 6
        elif quarter:
            year, start, end = int(quarter[1]), 1, 3
        elif cumulative:
            year, start, end = int(cumulative[1]), 1, 9
        else:
            return None
    try:
        if (start, end) != (caption.start.month, caption.end.month):
            return None
        interval = CalendarInterval(start=date(year, start, 1),
            end=date(year, end, calendar.monthrange(year, end)[1]), kind=caption.kind)
        if year not in {caption.start.year, caption.start.year - 1}:
            return None
        return interval, adjustment
    except ValueError:
        return None


def _piece(region: Region, role):
    return EvidencePiece(id=region.id, role=role, kind=region.kind, physical_page=region.physical_page,
                         bbox=region.bbox, exact_text=region.exact_text)


def _furniture(region, page):
    text = _compact(region.exact_text)
    return (region.bbox[1] < 70 and bool(re.fullmatch(r".+20\d{2}年.+报告", text))
            or region.bbox[1] > page.height - 90 and bool(re.fullmatch(r"\d+(?:/\d+)?", text)))


def _lanes(table, regions):
    header = table.grid[0]
    if _compact(regions[header[0]].exact_text) != "项目":
        raise ValueError("原生表无明确项目表头")
    if len(header) not in {3, 4} or any(x is None for x in header):
        raise ValueError("仅支持明确的标签、可选附注和两金额列")
    if len(header) == 4 and _compact(regions[header[1]].exact_text) != "附注":
        raise ValueError("附注列未明确，不能按金额列解释")
    return (len(header) - 2, len(header) - 1)


def derive_supplemental(evidence: PdfEvidence, filing_id: str) -> tuple[tuple[BoundValue, ...], tuple]:
    """Interpret complete native rows; cash inheritance requires all 27 ordered labels."""
    _validate_evidence(evidence)
    filing = re.fullmatch(r"\d{6}-(20\d{2})(FY|H1|Q1|Q3)", filing_id)
    if filing is None:
        raise ValueError("补充证明财报编号无效")
    expected_year, expected_end_month = int(filing[1]), {"FY": 12, "H1": 6, "Q1": 3, "Q3": 9}[filing[2]]
    pages = {p.physical_page: p for p in evidence.pages}
    values, refused = [], []
    for page in evidence.pages:
        regions = {r.id: r for r in page.regions}
        lines = [r for r in page.regions if r.kind == "line"]
        titles = [r for r in lines if _TITLE.fullmatch(_compact(r.exact_text))]
        for title in titles:
            candidates = [t for t in page.tables if t.bbox[1] > title.bbox[3]]
            if not candidates:
                refused.append(SupplementalRefusal(physical_page=page.physical_page,
                    reason="合并主表未找到同页原生表格"))
                continue
            table = min(candidates, key=lambda t: t.bbox[1])
            try:
                if _FORBIDDEN.search("\n".join(r.exact_text for r in lines)):
                    raise ValueError("页内存在预测、范围限制或特殊口径，保留待核")
                context = [r for r in lines if title.bbox[3] <= r.bbox[1] < table.bbox[1]]
                captions = [r for r in context if _MONTH.fullmatch(_compact(r.exact_text))]
                units = [r for r in context if _UNIT.fullmatch(_compact(r.exact_text))]
                if len(captions) != 1 or len(units) != 1:
                    raise ValueError("主表缺少唯一明确的年月区间或人民币单位")
                y, m, em = map(int, _MONTH.fullmatch(_compact(captions[0].exact_text)).groups())
                caption = CalendarInterval(start=date(y, m, 1),
                    end=date(y, em, calendar.monthrange(y, em)[1]),
                    kind="annual" if (m, em) == (1, 12) else
                         "half_year" if (m, em) == (1, 6) else "explicit_month_interval")
                if (y, m, em) != (expected_year, 1, expected_end_month):
                    raise ValueError("主表期间与所选财报编号不符")
                scale = _UNIT.fullmatch(_compact(units[0].exact_text))[1]
                allowed_context = {r.id for r in (*captions, *units)}
                if any(r.id not in allowed_context and not re.fullmatch(
                    r"编制单位[：:].+(?:有限公司|有限责任公司)", _compact(r.exact_text)) for r in context):
                    raise ValueError("标题至表格间存在无法解释的上下文")
                lanes = _lanes(table, regions)
                headers = [regions[table.grid[0][col]] for col in lanes]
                periods = [_interval(h.exact_text, caption) for h in headers]
                if (any(p is None for p in periods)
                        or {p[0].start.year for p in periods} != {y, y - 1}):
                    raise ValueError("两列未明确给出与主表区间一致的相邻年度")
                target = table
                target_regions = regions
                selected_rows = list(enumerate(table.grid[1:], 1))
                boundary = ()
                if any(re.search(r"单位[：:]|(?:合并|母公司)(?:利润表|现金流量表|资产负债表)|20\d{2}年|调整前|调整后",
                    target_regions[identifier].exact_text) for row in table.grid[1:] for identifier in row
                    if identifier is not None):
                    raise ValueError("主表格内有另一期间、单位或范围上下文")
                if _compact(title.exact_text) == "合并现金流量表":
                    labels = [_compact(regions[row[0]].exact_text) if row[0] else "" for _, row in selected_rows]
                    if "经营活动产生的现金流量净额" not in labels:
                        following = pages.get(page.physical_page + 1)
                        if following is None or not following.tables:
                            raise ValueError("现金表净额在当前窗口外，禁止跨越未捕获页")
                        target = following.tables[0]
                        target_regions = {r.id: r for r in following.regions}
                        if len(target.grid[0]) != len(table.grid[0]):
                            raise ValueError("现金表续页列数不同")
                        if (any(not _furniture(r, page) for r in lines if r.bbox[1] > table.bbox[3])
                                or any(not _furniture(r, following) for r in following.regions
                                    if r.kind == "line" and r.bbox[3] < target.bbox[1])):
                            raise ValueError("现金表页缝存在未解释说明或另一报表上下文")
                        if any(_FORBIDDEN.search(r.exact_text) for r in following.regions):
                            raise ValueError("续页存在范围限制或预测说明")
                        if any(re.search(r"单位[：:]|(?:合并|母公司)(?:利润表|现金流量表|资产负债表)|调整前|调整后",
                            target_regions[identifier].exact_text) for row in target.grid for identifier in row
                            if identifier is not None):
                            raise ValueError("续页格内存在另一单位、报表或调整上下文")
                        if any(abs(a - b) > 1 for a, b in zip(table.bbox[::2], target.bbox[::2], strict=True)):
                            raise ValueError("现金表续页外边界不一致")
                        # Check every lane boundary, including the optional notes lane.
                        for col in range(len(table.grid[0])):
                            a = regions[table.grid[0][col]].bbox
                            bs = [target_regions[row[col]].bbox for row in target.grid if all(row)]
                            if not bs or any(abs(a[i] - b[i]) > 1 for b in bs for i in (0, 2)):
                                raise ValueError("现金表续页列边界不一致")
                        next_labels = [_compact(target_regions[row[0]].exact_text) if row[0] else ""
                                       for row in target.grid]
                        labels += next_labels
                        selected_rows = list(enumerate(target.grid))
                        boundary = tuple(_piece(r, "continuation") for r in (*regions.values(),
                            *target_regions.values()) if r.kind == "line")
                    if tuple(labels[:len(_OPERATING)]) != _OPERATING:
                        raise ValueError("经营现金流完整行序未证明，禁止猜测继承表头")
                    if target is table:
                        selected_rows = list(enumerate(table.grid[1:], 1))
                for row_index, row in selected_rows:
                    if row[0] is None:
                        continue
                    label = target_regions[row[0]]
                    text = re.sub(r"^(?:一、|其中[：:]|[（(]一[）)])", "", _compact(label.exact_text))
                    metric = METRIC_LABELS.get(text)
                    if metric is None or (target is not table and metric != "operating_cash_flow"):
                        continue
                    for col, header, period in zip(lanes, headers, periods, strict=True):
                        if row[col] is None:
                            continue
                        value = target_regions[row[col]]
                        state, number = _numeric(value.exact_text)
                        if state != "numeric":
                            continue
                        evidence_pieces = (_piece(value, "value"), _piece(label, "label"),
                            _piece(header, "header"), _piece(title, "scope"), _piece(units[0], "unit"),
                            _piece(captions[0], "period"), *boundary)
                        row_locator = RowLocator(kind="native_grid", table_id=target.id,
                            row_id=f"{target.id}:row:{row_index}", slot=col, value_id=value.id,
                            label_ids=(label.id,))
                        values.append(BoundValue(filing_id=filing_id,
                            observation_id="research-native-" + _hash({"rule": "research-native-v1",
                                "pdf": evidence.pdf_sha256, "value": value.id,
                                "evidence": [p.model_dump(mode="json") for p in evidence_pieces]}),
                            pdf_sha256=evidence.pdf_sha256, metric=metric, value_state=state,
                            raw_value=value.exact_text, original_decimal=number, amount_cny=_scale(number, scale),
                            scope="consolidated", interval=period[0], scale=scale, adjustment=period[1],
                            row=row_locator, evidence=evidence_pieces))
            except (ValueError, KeyError, IndexError) as exc:
                refused.append(SupplementalRefusal(physical_page=page.physical_page,
                    table_id=table.id, reason=str(exc)))
    return tuple(values), tuple(refused)


def supplemental_financial_values(pdf_path: Path, reading_directory: Path, *, filing_id: str,
                                  expected_sha256: str) -> SupplementalFinancial:
    """Freshly reparse <=16 targeted pages, retaining omissions and full original evidence."""
    document, receipt = load_reading_record(reading_directory)
    if document.sha256 != expected_sha256:
        raise ValueError("补充证明的阅读来源与所选财报不符")
    pages, omitted = supplement_page_plan(document)
    evidence = capture_pdf(pdf_path, expected_sha256=expected_sha256, pages=pages) if pages else None
    values, refusals = derive_supplemental(evidence, filing_id) if evidence is not None else ((), ())
    if hashlib.sha256(Path(pdf_path).read_bytes()).hexdigest() != expected_sha256:
        raise ValueError("补充证明生成期间原件发生变化")
    return SupplementalFinancial(filing_id=filing_id, pdf_sha256=expected_sha256,
        reading_packet_sha256=receipt.packet_sha256,
        rules_sha256=hashlib.sha256(Path(__file__).read_bytes()).hexdigest(), attempted_pages=pages,
        omitted_candidate_pages=omitted, evidence=evidence, values=values, refusals=refusals)
