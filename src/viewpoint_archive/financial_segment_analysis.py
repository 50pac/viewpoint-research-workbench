"""Business-classification revenue/cost analysis from an exact frozen PDF packet.

Native cells only. Report periods, RMB units and header spans are witnessed;
missing cells and internal eliminations never become ordinary margin facts.
The business classification is not represented as independent segment net profit.
"""
from __future__ import annotations

import gzip
import hashlib
import json
import math
import re
from datetime import date
from decimal import Decimal, localcontext
from pathlib import Path

from .domain import Document, text_digest
from .pdf_reading import ReadingReceipt, verify_packet

SCHEMA_V1 = "financial-segment-analysis-v1"
VERSION = SCHEMA_V1
_SCALE = {"元": Decimal(1), "千元": Decimal(1000), "万元": Decimal(10000), "百万元": Decimal(1000000), "亿元": Decimal(100000000)}
_CATEGORIES = (("product", r"主营业务分产品情况|主营业务（分产品）|商品类型|分产品"),
               ("industry", r"主营业务分行业情况|主营业务（分行业）|市场或客户类型|分行业"),
               ("region", r"主营业务分地区情况|主营业务（分地区）|按经营地区分类|分地区"),
               ("sales", r"主营业务分销售模式情况|销售模式"))
_LABEL = {"product": "产品", "industry": "行业", "region": "地区", "sales": "销售模式"}
_UNIT = re.compile(r"单位[：:]?(亿元|百万元|万元|千元|元).*?币种[：:]?(人民币|CNY|RMB)", re.I)
_NUMBER = re.compile(r"[-+]?(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?")
_LIMIT = "原文业务分类可能包含内部交易，抵销及其他业务须另行衔接；毛利不等于独立经营分部净利润，原因与持续性须另有证据。"


def rules_digest():
    return hashlib.sha256(Path(__file__).read_bytes()).hexdigest()


def _compact(text):
    return re.sub(r"\s+", "", str(text or "")).replace("(", "（").replace(")", "）")


def _encoded(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _piece(page, block, *, role):
    bbox = block.get("bbox")
    if (not bbox or len(bbox) != 4 or not all(math.isfinite(x) for x in bbox)
            or bbox[0] > bbox[2] or bbox[1] > bbox[3]):
        raise ValueError("分类表来源坐标无效")
    return {"physical_page": page, "bbox": list(bbox), "exact_text": block["text"], "role": role}


def _cell(page, table, row, column, *, role):
    text, bbox = table["cells"][row][column], table["cell_bboxes"][row][column]
    if text is None or bbox is None:
        return None
    return {**_piece(page, {"text": text, "bbox": bbox}, role=role), "row": row, "column": column}


def _category(text):
    text = _compact(text)
    return next((key for key, pattern in _CATEGORIES if re.fullmatch(pattern, text)), None)


def _number(text, *, percentage=False):
    raw = str(text or "").strip().translate(str.maketrans({"−": "-", "－": "-", "，": ",", "％": "%"}))
    directional = bool(re.match(r"增加|上升|提高|减少|下降|降低", raw))
    sign = -1 if raw.startswith(("减少", "下降", "降低")) else 1
    raw = re.sub(r"^(?:增加|上升|提高|减少|下降|降低)", "", raw)
    if directional and raw.startswith(("-", "+")):
        return None
    raw = re.sub(r"(?:个百分点|%)$", "", raw) if percentage else raw
    if not _NUMBER.fullmatch(raw):
        return None
    value = Decimal(raw.replace(",", "")) * sign
    precision = len(raw.split(".")[1]) if "." in raw else 0
    return value, Decimal("0.5") * Decimal(10) ** -precision


def _period(filing_id, lines):
    match = re.fullmatch(r"(\d{6})-(20\d{2})(FY|H1|Q[1-4])", filing_id)
    if not match:
        raise ValueError("分类表需要明确公司代码与财报期间")
    code, year, kind = match[1], int(match[2]), match[3]
    month = {"FY": 12, "H1": 6, "Q1": 3, "Q2": 6, "Q3": 9, "Q4": 12}[kind]
    suffix = r"(?:年)?年度报告" if kind == "FY" else r"年半年度报告" if kind in {"H1", "Q2"} else (
        r"年第?[一1]季度报告" if kind == "Q1" else r"年第?[三3]季度报告" if kind == "Q3" else r"年第四季度报告")
    title = next((p for p in lines if re.search(str(year) + suffix, _compact(p["exact_text"]))), None)
    security = next((p for p in lines if p["physical_page"] <= 4 and re.search(
        r"(?:证券|公司|股票)代码[：:]?" + code + r"(?!\d)", _compact(p["exact_text"]))), None)
    interval = next((p for p in lines if re.fullmatch(
        str(year) + r"年1(?:月)?[—–－\-至]" + str(month) + r"月", _compact(p["exact_text"]))), None)
    if not title or not security or not interval:
        raise ValueError("未取得同一原件的报告年份、公司代码及明确累计起止月份，未猜测分类表期间")
    import calendar
    return {"start": f"{year}-01-01", "end": date(year, month, calendar.monthrange(year, month)[1]).isoformat(),
            "prior_start": f"{year - 1}-01-01", "prior_end": date(year - 1, month, calendar.monthrange(year - 1, month)[1]).isoformat(),
            "proof": [{**title, "role": "report_identity"}, {**security, "role": "security"}, {**interval, "role": "period"}]}


def _column_kind(text):
    text = _compact(text)
    if re.search(r"比上年|同比|增长|增减", text):
        metric = "margin_change" if "毛利率" in text else "revenue_growth" if "收入" in text else "cost_growth" if "成本" in text else None
        return metric
    return "margin" if re.fullmatch(r"毛利率(?:（%）)?", text) else "revenue" if text in {"营业收入", "主营业务收入", "收入"} else "cost" if text in {"营业成本", "主营业务成本", "成本"} else None


def _headers(page, table, row):
    """Resolve a merged parent header by its original horizontal span, not fill-forward."""
    result = {}
    for col, text in enumerate(table["cells"][row]):
        metric = _column_kind(text)
        if not metric:
            continue
        leaf = _cell(page, table, row, col, role="header")
        if not leaf:
            continue
        group = []
        center = (leaf["bbox"][0] + leaf["bbox"][2]) / 2
        for previous in range(max(0, row - 2), row):
            for parent_col in range(len(table["cells"][previous])):
                parent = _cell(page, table, previous, parent_col, role="header")
                if parent and parent["bbox"][0] < center < parent["bbox"][2] and re.fullmatch(
                        r"本期发生额|本年发生额|本期金额|本报告期|上期发生额|上年发生额|上期金额|上年同期", _compact(parent["exact_text"])):
                    group.append(parent)
        sides = {"prior" if re.search(r"上期|上年", p["exact_text"]) else "current" for p in group}
        if len(sides) > 1:
            return {}
        side = next(iter(sides)) if sides else "current"
        key = metric + ("_prior" if side == "prior" and metric in {"revenue", "cost", "margin"} else "")
        if key in result:
            return {}  # Repeated income columns without a witnessed period are ambiguous.
        result[key] = {"column": col, "proof": [*group, leaf]}
    return result if "revenue" in result and "cost" in result else {}


def _ratio_interval(numerator, denominator, *, margin=False):
    n, ne = numerator
    d, de = denominator
    if d - de <= 0:
        return None
    values = [a / b * 100 for a in (n - ne, n + ne) for b in (d - de, d + de)]
    low, high = min(values), max(values)
    return (100 - high, 100 - low) if margin else (low, high)


def _check_rate(reported, expected_interval):
    if not reported or expected_interval is None:
        return "not_checked"
    value, error = reported
    low, high = expected_interval
    return "consistent_with_rounding" if value + error >= low and value - error <= high else "conflict"


def _finish_v1(row):
    """V1 arithmetic retained for frozen replay; new formula schemas get a new dispatcher."""
    values = row["values"]
    revenue, cost = values.get("revenue"), values.get("cost")
    row["calculations"], row["rate_checks"] = {}, {}
    if row["row_kind"] == "elimination":
        row.update(status="disclosed_elimination", conclusion="抵销原格单独保留，未对负收入计算普通毛利率。")
        return
    if not revenue or not cost or Decimal(revenue["amount_cny"]) <= 0 or Decimal(cost["amount_cny"]) < 0:
        row.update(status="needs_evidence", conclusion="收入或成本原格缺失、无效或不适合普通毛利率，未补零计算。")
        return
    rev, cog = Decimal(revenue["amount_cny"]), Decimal(cost["amount_cny"])
    gross, margin = rev - cog, (1 - cog / rev) * 100
    row["calculations"].update(gross_profit_cny=str(gross), gross_margin_pct=str(margin),
        formula="(原文收入－原文成本)÷原文收入×100")
    if "margin" in values:
        row["rate_checks"]["margin"] = _check_rate(_number(values["margin"]["raw_value"], percentage=True),
            _ratio_interval((cog, Decimal(cost["rounding_cny"])), (rev, Decimal(revenue["rounding_cny"])), margin=True))
    old_revenue, old_cost = values.get("revenue_prior"), values.get("cost_prior")
    detail = f"{row['label']}列示收入{rev / 100000000:.2f}亿元、成本{cog / 100000000:.2f}亿元，毛利率{margin:.2f}%。"
    if old_revenue and old_cost and Decimal(old_revenue["amount_cny"]) > 0 and Decimal(old_cost["amount_cny"]) >= 0:
        old_rev, old_cog = Decimal(old_revenue["amount_cny"]), Decimal(old_cost["amount_cny"])
        old_margin = (1 - old_cog / old_rev) * 100
        change = margin - old_margin
        row["calculations"].update(prior_gross_margin_pct=str(old_margin), gross_margin_change_pp=str(change),
            gross_profit_change_cny=str(gross - old_rev + old_cog), revenue_growth_pct=str((rev / old_rev - 1) * 100))
        detail += f"上年同期毛利率{old_margin:.2f}%，变化{change:.2f}个百分点。"
        if old_margin < 0 <= margin:
            detail += "列示毛利由负转正。"
        for key, current, prior in (("revenue_growth", revenue, old_revenue), ("cost_growth", cost, old_cost)):
            if key in values and Decimal(prior["amount_cny"]) > 0:
                bounds = _ratio_interval((Decimal(current["amount_cny"]), Decimal(current["rounding_cny"])),
                                         (Decimal(prior["amount_cny"]), Decimal(prior["rounding_cny"])))
                row["rate_checks"][key] = _check_rate(_number(values[key]["raw_value"], percentage=True),
                    (bounds[0] - 100, bounds[1] - 100) if bounds else None)
    else:
        if "revenue_growth" in values:
            raw = values["revenue_growth"]["raw_value"].strip()
            detail += "原文列示收入同比" + raw + ("" if raw.endswith(("%", "％")) else "%") + "（未由上期金额独立复算）。"
        if "margin_change" in values:
            raw = values["margin_change"]["raw_value"].strip()
            detail += "原文列示毛利率变化：" + raw + "（未由上期金额独立复算）。"
    if "margin_prior" in values and old_revenue and old_cost:
        row["rate_checks"]["margin_prior"] = _check_rate(_number(values["margin_prior"]["raw_value"], percentage=True),
            _ratio_interval((Decimal(old_cost["amount_cny"]), Decimal(old_cost["rounding_cny"])),
                            (Decimal(old_revenue["amount_cny"]), Decimal(old_revenue["rounding_cny"])), margin=True))
    row["status"] = "conflict" if "conflict" in row["rate_checks"].values() else "calculated"
    row["conclusion"] = detail + ("原文列示率与原格重算不一致，保留冲突。" if row["status"] == "conflict" else "")


def analyze_financial_segments(document, reading_directory, receipt, *, filing_id):
    """Read only the exact supplied packet; never create, refresh or import material."""
    document = document if isinstance(document, Document) else Document.model_validate(document)
    receipt = receipt if isinstance(receipt, ReadingReceipt) else ReadingReceipt.model_validate(receipt)
    if (document.sha256 != receipt.source_sha256 or document.text_sha256 != receipt.text_sha256
            or text_digest(document.pages) != receipt.text_sha256 or len(document.pages) != receipt.pages):
        raise ValueError("分类分析的完整文档、阅读包和原件版本不一致")
    path = verify_packet(Path(reading_directory), receipt)
    lines, candidates, excluded, page_numbers = [], [], [], []
    parent_notes = False
    with gzip.open(path, "rt", encoding="utf-8") as stream:
        for raw in stream:
            page = json.loads(raw)
            if page.get("kind") == "header" and page.get("source_sha256") != document.sha256:
                raise ValueError("分类表阅读包头的原件指纹不符")
            if page.get("kind") != "page":
                continue
            number = page["physical_page"]
            page_numbers.append(number)
            if page.get("text") != document.pages[number - 1].text:
                raise ValueError("分类表阅读包页面与冻结全文不一致")
            blocks = [_piece(number, block, role="context") for block in page.get("blocks", [])]
            lines.extend(p for p in blocks if number <= 4 or re.search(r"20\d{2}年1(?:月)?[—–－\-至]\d{1,2}月", _compact(p["exact_text"])))
            if any(re.fullmatch(r"(?:[一二三四五六七八九十]+|\d+)[、.．]母公司财务报表主要项目(?:注释|说明)",
                                _compact(block["exact_text"])) for block in blocks):
                parent_notes = True
            classified = (any(_category(cell) for table in page.get("tables", []) for row in table.get("cells") or [] for cell in row[:1])
                          or any(_category(p["exact_text"]) for p in blocks))
            if classified:
                if parent_notes:
                    excluded.append({"physical_page": number, "reason": "母公司财务报表项目注释中的分类另行保留，未混作集团业务分类。"})
                else:
                    candidates.append({"physical_page": number, "blocks": blocks, "tables": page.get("tables", [])})
    if page_numbers != list(range(1, receipt.pages + 1)):
        raise ValueError("分类表阅读包缺页、重复页或物理顺序不符")
    if len(_compact(document.meta.company)) < 2 or not any(
            _compact(document.meta.company) in _compact(piece["exact_text"]) for piece in lines if piece["physical_page"] <= 4):
        raise ValueError("业务分类公司的名称未与同一原件首页身份对应")
    result = {"schema_version": VERSION, "filing_id": filing_id, "document_id": document.id,
              "company": document.meta.company, "rows": [], "conclusions": [], "gaps": [], "exclusions": excluded,
              "coverage": {"pages_checked": len(page_numbers), "candidate_pages": [p["physical_page"] for p in candidates]},
              "proof": {"source_sha256": document.sha256, "text_sha256": document.text_sha256,
                        "reading_packet_sha256": receipt.packet_sha256, "rules_sha256": rules_digest()},
              "scope": _LIMIT, "project_model_calls": 0}
    if not candidates:
        result["coverage"].update(bound_rows=0, calculated_rows=0, conflicting_rows=0, independent_conclusions=0,
            observation="未观察到符合明确列头条件的原生分类表；不代表原文没有其他业务信息")
        return result
    try:
        period = _period(filing_id, lines)
    except ValueError as error:
        result["gaps"].append({"reason": str(error), "physical_pages": result["coverage"]["candidate_pages"]})
        return result
    result["period"] = period
    found = {}
    with localcontext() as context:
        context.prec = 60
        for page in candidates:
            number = page["physical_page"]
            for index, table in enumerate(page["tables"]):
                cells = table.get("cells") or []
                captions = [p for p in page["blocks"] if p["bbox"][3] <= table["bbox"][1]
                            and table["bbox"][1] - p["bbox"][3] < 100 and _category(p["exact_text"])]
                caption = max(captions, key=lambda p: p["bbox"][3]) if captions else None
                if not cells or not (any(_category(r[0]) for r in cells if r) or caption):
                    continue
                if not any("收入" in _compact(cell) for row in cells[:3] for cell in row):
                    continue  # Cost-construction and volume tables are not revenue/cost classifications.
                nearby = [p["exact_text"] for p in page["blocks"] if p["bbox"][3] <= table["bbox"][1]
                          and table["bbox"][1] - p["bbox"][3] < 90]
                if re.search(r"预测|预算|经营计划|经营目标|模拟|备考", "".join(nearby) + "".join(str(c or "") for row in cells[:2] for c in row)):
                    result["gaps"].append({"physical_page": number, "reason": "分类表涉及预测、预算或计划口径，未绑定为已实现业务事实。"})
                    continue
                if (len(cells) != len(table.get("cell_bboxes") or [])
                        or any(len(r) != len(cells[0]) for r in cells)
                        or any(len(r) != len(cells[0]) for r in table["cell_bboxes"])):
                    result["gaps"].append({"physical_page": number, "reason": "分类表格槽不是完整矩形，未重排或猜测列。"})
                    continue
                units = [p for p in page["blocks"] if p["bbox"][3] <= table["bbox"][1]
                         and table["bbox"][1] - p["bbox"][3] < 180 and "单位" in p["exact_text"]]
                unit = max(units, key=lambda p: p["bbox"][3]) if units else None
                if not unit or not _UNIT.search(_compact(unit["exact_text"])):
                    result["gaps"].append({"physical_page": number, "reason": "分类表上方缺少明确人民币金额单位，未借用其他页单位。"})
                    continue
                unit = {**unit, "role": "unit"}
                scale = _UNIT.search(_compact(unit["exact_text"]))[1]
                category = _category(caption["exact_text"]) if caption else None
                headers, category_proof = {}, {**caption, "role": "classification"} if caption else None
                table_id = hashlib.sha256(_encoded([document.sha256, receipt.packet_sha256, number, index, table["bbox"]]).encode()).hexdigest()
                for row_index, cells_row in enumerate(cells):
                    group = _category(cells_row[0])
                    if group:
                        category, category_proof = group, _cell(number, table, row_index, 0, role="classification")
                    new_headers = _headers(number, table, row_index)
                    if new_headers:
                        headers = new_headers
                        continue
                    if cells_row[0] and not group and all(not _compact(c) for c in cells_row[1:]):
                        category = None  # A new, unsupported classification cannot inherit the preceding category.
                    if group or not category or not cells_row[0] or not any(_number(c) for c in cells_row[1:]):
                        continue
                    if not headers:
                        result["gaps"].append({"physical_page": number, "row": row_index, "reason": "分类行缺少同表收入与成本表头，未猜测金额。"})
                        continue
                    label = _compact(cells_row[0])
                    values, proof = {}, [unit, category_proof]
                    for key, header in headers.items():
                        col = header["column"]
                        evidence = _cell(number, table, row_index, col, role="value")
                        if not evidence:
                            continue
                        numeric = _number(evidence["exact_text"], percentage=key not in {"revenue", "cost", "revenue_prior", "cost_prior"})
                        if not numeric:
                            continue
                        value, rounding = numeric
                        monetary = key in {"revenue", "cost", "revenue_prior", "cost_prior"}
                        values[key] = {"raw_value": evidence["exact_text"], "value": str(value),
                                       **({"amount_cny": str(value * _SCALE[scale]), "rounding_cny": str(rounding * _SCALE[scale])} if monetary else {})}
                        proof.extend([*header["proof"], evidence])
                    label_proof = _cell(number, table, row_index, 0, role="label")
                    proof.append(label_proof)
                    key = (category, label)
                    source_proof = {"physical_page": number, "table_id": table_id, "table_bbox": table["bbox"],
                                    "row": row_index, "pieces": list({(_encoded(p)): p for p in proof if p}.values())}
                    if key in found:
                        previous = found[key]
                        if any(Decimal(previous["values"][k].get("amount_cny", previous["values"][k]["value"])) != Decimal(value.get("amount_cny", value["value"]))
                               for k, value in values.items() if k in previous["values"]):
                            previous["conflicting_rows"].append({"values": values, "proof": source_proof})
                        else:
                            previous["values"].update(values)
                            previous["proof"].append(source_proof)
                        continue
                    found[key] = {"id": "business-" + hashlib.sha256(_encoded([document.id, filing_id, *key]).encode()).hexdigest()[:20],
                        "classification": category, "classification_label": _LABEL[category], "label": label,
                        "period": {k: v for k, v in period.items() if k != "proof"}, "scale": scale, "currency": "CNY",
                        "row_kind": "elimination" if re.search(r"抵销|抵消", label) else "total" if re.search(r"合计|总计", label) else "item",
                        "values": values, "proof": [source_proof], "conflicting_rows": [], "limitations": [_LIMIT]}
        for row in found.values():
            _finish_v1(row)
            if row["conflicting_rows"]:
                row.update(status="conflict", conclusion="相同原件业务分类存在不同列示候选，未静默选择；请复核各原表口径。")
            result["rows"].append(row)
            if row["status"] in {"needs_evidence", "conflict"}:
                result["gaps"].append({"row_id": row["id"], "reason": row["conclusion"], "physical_pages": [p["physical_page"] for p in row["proof"]]})
            if row["status"] == "calculated" and row["row_kind"] == "item":
                result["conclusions"].append({"id": row["id"], "title": _LABEL[row["classification"]] + "业务毛利：" + row["label"],
                    "conclusion": row["conclusion"], "category": "已核实列示财务关系", "row_id": row["id"],
                    "period": period["start"] + " 至 " + period["end"], "scope": _LIMIT})
    result["coverage"].update(bound_rows=len(result["rows"]), calculated_rows=sum(r["status"] == "calculated" for r in result["rows"]),
        conflicting_rows=sum(r["status"] == "conflict" for r in result["rows"]), independent_conclusions=len(result["conclusions"]),
        observation="原生分类表已处理" if result["rows"] else "未观察到符合明确列头条件的原生分类表；不代表原文没有其他业务信息")
    return result


def _proof_values_v1(source_proof, row, page, *, document, receipt):
    """Validate an existing row's original coordinates, header roles and amounts.

    This does not discover a new table or regenerate the saved narrative. Keep
    this V1 proof contract when adding a later discovery or presentation schema.
    """
    table = next((table for index, table in enumerate(page.get("tables", [])) if hashlib.sha256(
        _encoded([document.sha256, receipt.packet_sha256, page["physical_page"], index, table["bbox"]]).encode()).hexdigest()
                  == source_proof.get("table_id")), None)
    number, index = page["physical_page"], source_proof.get("row")
    if (table is None or table["bbox"] != source_proof.get("table_bbox") or type(index) is not int
            or not 0 <= index < len(table["cells"])):
        raise ValueError("历史分类表格或行坐标不能对应固定原件")
    pieces = source_proof.get("pieces") or []
    for piece in pieces:
        if piece.get("physical_page") != number:
            raise ValueError("历史分类原格物理页不符")
        if "row" in piece or "column" in piece:
            try:
                expected = _cell(number, table, piece["row"], piece["column"], role=piece["role"])
            except (KeyError, IndexError, TypeError) as error:
                raise ValueError("历史分类格槽坐标无效") from error
            if expected != piece:
                raise ValueError("历史分类原格文字或坐标被改变")
        elif not any(_piece(number, block, role=piece["role"]) == piece for block in page.get("blocks", [])):
            raise ValueError("历史分类单位或标题片段不属于固定原文")
    labels = [p for p in pieces if p["role"] == "label"]
    if len(labels) != 1 or labels[0].get("row") != index or labels[0].get("column") != 0 or _compact(labels[0]["exact_text"]) != row["label"]:
        raise ValueError("历史分类行名称与原格不一致")
    units = [b for b in page.get("blocks", []) if "单位" in b["text"] and b["bbox"][3] <= table["bbox"][1]
             and table["bbox"][1] - b["bbox"][3] < 180]
    unit = max(units, key=lambda b: b["bbox"][3]) if units else None
    match = _UNIT.search(_compact(unit["text"])) if unit else None
    if not match or _piece(number, unit, role="unit") not in pieces:
        raise ValueError("历史分类表缺少最近明确人民币单位，未借用别处单位")
    category_pieces = [p for p in pieces if p["role"] == "classification"]
    if len(category_pieces) != 1 or _category(category_pieces[0]["exact_text"]) != row["classification"]:
        raise ValueError("历史分类分组不能对应原文")
    category = row["classification"] if "row" not in category_pieces[0] else None
    headers = {}
    for ri, original in enumerate(table["cells"][:index]):
        group, current_headers = _category(original[0]), _headers(number, table, ri)
        if group:
            category = group
        if current_headers:
            headers = current_headers
        elif original[0] and not group and all(not _compact(c) for c in original[1:]):
            category = None
    if category != row["classification"] or not headers:
        raise ValueError("历史分类行未处在其明确分组及表头之下")
    values = {}
    for key, header in headers.items():
        monetary = key in {"revenue", "cost", "revenue_prior", "cost_prior"}
        evidence = _cell(number, table, index, header["column"], role="value")
        numeric = _number(evidence["exact_text"], percentage=not monetary) if evidence else None
        if not numeric:
            continue
        if evidence not in pieces or any(part not in pieces for part in header["proof"]):
            raise ValueError("历史分类金额缺少对应原格与完整列头证明")
        value, rounding = numeric
        values[key] = {"raw_value": evidence["exact_text"], "value": str(value),
            **({"amount_cny": str(value * _SCALE[match[1]]), "rounding_cny": str(rounding * _SCALE[match[1]])} if monetary else {})}
    return values


def _source_replay_v1(result, document, reading_directory, receipt, *, filing_id):
    """Source-only compatibility: unchanged saved narrative plus V1 numeric proof."""
    document = document if isinstance(document, Document) else Document.model_validate(document)
    receipt = receipt if isinstance(receipt, ReadingReceipt) else ReadingReceipt.model_validate(receipt)
    proof = result.get("proof") or {}
    if (result.get("schema_version") != SCHEMA_V1 or result.get("document_id") != document.id
            or result.get("company") != document.meta.company or result.get("filing_id") != filing_id
            or proof.get("source_sha256") != document.sha256 or proof.get("text_sha256") != document.text_sha256
            or proof.get("reading_packet_sha256") != receipt.packet_sha256
            or document.sha256 != receipt.source_sha256 or document.text_sha256 != receipt.text_sha256
            or text_digest(document.pages) != receipt.text_sha256):
        raise ValueError("历史业务分类原件、文档、主体或固定阅读包身份不一致")
    path = verify_packet(Path(reading_directory), receipt)
    pages = {}
    with gzip.open(path, "rt", encoding="utf-8") as stream:
        for line in stream:
            item = json.loads(line)
            if item.get("kind") == "page":
                number = item["physical_page"]
                if number in pages or item.get("text") != document.pages[number - 1].text:
                    raise ValueError("历史业务分类阅读包页码或冻结文本不符")
                pages[number] = item
    if sorted(pages) != list(range(1, receipt.pages + 1)):
        raise ValueError("历史业务分类阅读包不完整")
    saved_period = result.get("period")
    if not saved_period:
        if result.get("rows") or result.get("conclusions"):
            raise ValueError("历史业务分类无期间证明却有数值结论")
        return True
    for part in saved_period.get("proof", []):
        page = pages.get(part.get("physical_page"))
        if not page or not any(_piece(page["physical_page"], block, role=part["role"]) == part for block in page["blocks"]):
            raise ValueError("历史业务分类期间片段不能对应原文")
    if _period(filing_id, saved_period.get("proof", [])) != saved_period:
        raise ValueError("历史业务分类报告期与原文证明不符")
    from copy import deepcopy
    row_ids = set()
    with localcontext() as context:
        context.prec = 60
        for row in result.get("rows", []):
            expected_id = "business-" + hashlib.sha256(_encoded([document.id, filing_id, row["classification"], row["label"]]).encode()).hexdigest()[:20]
            kind = "elimination" if re.search(r"抵销|抵消", row["label"]) else "total" if re.search(r"合计|总计", row["label"]) else "item"
            if (row.get("id") != expected_id or expected_id in row_ids or row.get("currency") != "CNY"
                    or row.get("row_kind") != kind or row.get("period") != {k: v for k, v in saved_period.items() if k != "proof"}):
                raise ValueError("历史业务分类身份、期间或行类型不符")
            row_ids.add(expected_id)
            original_units = [p for source in row.get("proof", [])[:1] for p in source.get("pieces", []) if p["role"] == "unit"]
            if len(original_units) != 1 or _UNIT.search(_compact(original_units[0]["exact_text"]))[1] != row.get("scale"):
                raise ValueError("历史业务分类原始金额单位不一致")
            merged = {}
            for source in row.get("proof", []):
                original = _proof_values_v1(source, row, pages[source["physical_page"]], document=document, receipt=receipt)
                for key, value in original.items():
                    if key in merged and Decimal(merged[key].get("amount_cny", merged[key]["value"])) != Decimal(value.get("amount_cny", value["value"])):
                        raise ValueError("历史分类将不同值静默合并")
                merged.update(original)
            if merged != row.get("values"):
                raise ValueError("历史业务分类金额或换算与原格不符")
            for conflict in row.get("conflicting_rows", []):
                source = conflict["proof"]
                original = _proof_values_v1(source, row, pages[source["physical_page"]], document=document, receipt=receipt)
                if original != conflict["values"] or not any(key in merged and Decimal(merged[key].get("amount_cny", merged[key]["value"])) != Decimal(value.get("amount_cny", value["value"])) for key, value in original.items()):
                    raise ValueError("历史分类冲突候选与原格不符")
            replayed = deepcopy(row)
            _finish_v1(replayed)
            if row.get("conflicting_rows"):
                replayed["status"] = "conflict"
            if any(row.get(key) != replayed.get(key) for key in ("calculations", "rate_checks", "status")):
                raise ValueError("历史业务分类V1计算或核验状态与原格不符")
        for conclusion in result.get("conclusions", []):
            row = next((r for r in result["rows"] if r["id"] == conclusion.get("row_id")), None)
            if row is None or row["status"] != "calculated" or row["row_kind"] != "item":
                raise ValueError("历史业务分类结论引用了缺证或冲突行")
    return True


def verify_financial_segments(result, document, reading_directory, receipt, *, filing_id):
    """Exact current replay, with source-and-V1-arithmetic compatibility for saved runs."""
    if result.get("proof", {}).get("rules_sha256") != rules_digest():
        try:
            return _source_replay_v1(result, document, reading_directory, receipt, filing_id=filing_id)
        except (KeyError, IndexError, TypeError, AttributeError) as error:
            raise ValueError("历史业务分类原格证明结构不完整") from error
    expected = analyze_financial_segments(document, reading_directory, receipt, filing_id=filing_id)
    if _encoded(result) != _encoded(expected):
        raise ValueError("业务分类结论、数值或原格证明与固定阅读包回放不一致")
    return True
