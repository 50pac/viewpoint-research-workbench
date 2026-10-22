"""Structured chart reading with image provenance and explicit reading precision.

Image observations describe what the chart depicts. Financial facts and value
conclusions are grounded separately against the original financial statements.
"""
from __future__ import annotations

import hashlib
import io
import re
from decimal import Decimal, InvalidOperation
from pathlib import Path, PurePosixPath, PureWindowsPath
from typing import Literal

import pdfplumber
from pydantic import Field

from .domain import Record

CHART_READING_VERSION = "chart-reading-v2"
NATIVE_AXIS_POLICY = "native-axis-witness-v1"
NATIVE_CANDIDATE_POLICY = "native-bulleted-chart-candidates-v1"
ChartMetric = Literal["revenue", "parent_profit", "gross_margin", "consolidated_net_margin",
    "parent_net_margin", "research_expense", "research_expense_ratio", "selling_expense_ratio",
    "admin_expense_ratio", "finance_expense_ratio", "revenue_yoy", "parent_profit_yoy", "other"]


class VisualPoint(Record):
    period: str = Field(max_length=30)
    value: str = Field(max_length=24)
    approximate: bool
    read_method: Literal["data_label", "axis_estimate"]
    lower: str = Field(max_length=24)
    upper: str = Field(max_length=24)


class VisualSeries(Record):
    name: str = Field(max_length=35)
    metric: ChartMetric
    period_basis: Literal["annual", "cumulative", "quarterly", "mixed", "unknown"]
    unit: str = Field(max_length=16)
    axis: Literal["left", "right", "single", "unknown"]
    points: list[VisualPoint] = Field(max_length=2)


class VisualTrend(Record):
    series_name: str = Field(max_length=35)
    start_period: str = Field(max_length=30)
    end_period: str = Field(max_length=30)
    direction: Literal["up", "down", "flat", "mixed", "unknown"]
    basis: Literal["geometry", "labeled_values"]
    turning_periods: list[str] = Field(max_length=2)
    meaning: str = Field(max_length=70)


class VisualObservation(Record):
    chart_id: str
    readable: bool
    metric: str = Field(max_length=50)
    unit: str = Field(max_length=25)
    period: str = Field(max_length=40)
    reading: str = Field(max_length=150)
    series: list[VisualSeries] = Field(max_length=4)
    trends: list[VisualTrend] = Field(max_length=2)
    unreadable_reason: str = Field(max_length=60)


class ChartReview(Record):
    schema_version: Literal["chart-reading-v2"]
    observations: list[VisualObservation] = Field(max_length=16)


def chart_titles(text):
    return list(dict.fromkeys(match.group(0).strip() for match in re.finditer(
        r"图(?:表)?\s*\d+\s*(?:[：:]|[ \t]+)\s*[^。；\n]{2,60}?(?=\s*资料来源|\s*图(?:表)?\s*\d+[：:]|\r?\n|$)", text)))


def _number(title):
    match = re.match(r"图(?:表)?\s*(\d+)", title)
    return int(match.group(1)) if match else -1


def _caption_words(words):
    """Join a split 图表 + number on the same native line, retaining geometry."""
    captions = []
    for word in words:
        if re.match(r"^图(?:表)?\s*\d+(?:[：:]|$)", word["text"]):
            captions.append(word)
        elif word["text"] in {"图", "图表"}:
            following = [other for other in words if abs(other["top"] - word["top"]) < 3
                         and 0 <= other["x0"] - word["x1"] < 18
                         and re.match(r"^\d+(?:[：:]|$)", other["text"])]
            if following:
                other = min(following, key=lambda item: item["x0"])
                captions.append({**word, "text": word["text"] + other["text"],
                    "x1": other["x1"], "bottom": max(word["bottom"], other["bottom"])})
    return captions


def _chart_regions(page, titles):
    """Locate figure captions and source footnotes; never infer chart values."""
    words = page.extract_words()
    captions = _caption_words(words)
    sources = [word for word in words if word["text"].startswith("资料来源")]
    regions = []
    for title in sorted(titles, key=_number):
        matches = [word for word in captions if _number(word["text"]) == _number(title)]
        if len(matches) != 1:
            regions.append({"title": title, "bbox": list(page.bbox), "location": "page_fallback",
                            "text_tokens": []})
            continue
        caption = matches[0]
        left = max(0, caption["x0"] - 3)
        next_column = [word["x0"] - 7 for word in captions
                       if abs(word["top"] - caption["top"]) < 8 and word["x0"] > caption["x1"]]
        right = min(next_column, default=page.width - 35)
        footnotes = [word for word in sources if left <= word["x0"] < right
                     and word["top"] > caption["bottom"]]
        next_titles = [word["top"] - 6 for word in captions if left <= word["x0"] < right
                       and word["top"] > caption["bottom"] + 10]
        bottom = min((word["bottom"] + 4 for word in footnotes), default=min(next_titles, default=page.height - 65))
        bbox = [left, max(0, caption["top"] - 4), max(left + 1, right), min(page.height, bottom)]
        # Only native tokens in this individual figure region. They aid reading,
        # but are not a semantic binding between a number, series and period.
        tokens = [{"text": word["text"], "bbox": [word[k] for k in ("x0", "top", "x1", "bottom")]}
                  for word in words if left <= word["x0"] and word["x1"] <= right
                  and caption["bottom"] < word["top"] and word["bottom"] < bottom - 8]
        regions.append({"title": title, "bbox": bbox, "location": "caption_and_source",
                        "text_tokens": tokens[:150]})
    return regions


def _native_table_region(page, region):
    """Do not spend a visual plot slot on an explicit aligned financial table."""
    left, top, right, bottom = region["bbox"]
    words = [word for word in page.extract_words() if left <= word["x0"] and word["x1"] <= right
             and top <= word["top"] and word["bottom"] <= bottom]
    lines = {}
    for word in words:
        lines.setdefault(round(word["top"] / 3) * 3, []).append(word)
    year_columns = [row for row in lines.values()
                    if sum(bool(re.fullmatch(r"20\d{2}[AEF]?", word["text"], re.I)) for word in row) >= 3]
    for header in year_columns:
        positions = [word["x1"] for word in header if re.fullmatch(r"20\d{2}[AEF]?", word["text"], re.I)]
        matching = sum(sum(bool(re.fullmatch(r"[-(（]?\d[\d,.%]*(?:[)）])?", word["text"]))
                           and any(abs(word["x1"] - x) < 12 for x in positions) for word in row) >= 3
                       for row in lines.values() if min(word["top"] for word in row) > header[0]["bottom"])
        if matching >= 3:
            return True
    return False


_UNNUMBERED = re.compile(r"^(?:(?:公司)?近[一二三123]年|公司)?(?:市场表现|市场走势|个股表现|股价表现|股价走势|相对表现|相对走势|股票走势|"
    r"行情走势|盈利能力|营收及增速|收入及增速|利润及增速|财务趋势|业绩趋势)(?:[（(][^）)]{0,20}[）)])?$")


def _extra_regions(page, text, numbered, *, candidate_policy=None):
    """Inventory unnumbered chart-like layouts, without recognizing numbers.

    A short chart label alone is insufficient. A raster image or a cluster of
    plot strokes below it is also required. Large uncaptioned raster regions
    remain *candidates*, including scanned pages; they never become facts.
    """
    words = page.extract_words()
    extra, covered = [], [region["bbox"] for region in numbered]
    lines = {}
    for word in words:
        lines.setdefault(round(word["top"] / 3) * 3, []).append(word)
    for row in lines.values():
        ordered = sorted(row, key=lambda w: w["x0"])
        for index, word in enumerate(ordered):
            # Text extractors sometimes join Chinese title glyphs and sometimes
            # split them. Limit the title span; prose containing a keyword is
            # never promoted to a figure heading.
            for end in range(index + 1, min(index + 5, len(ordered)) + 1):
                title = "".join(w["text"] for w in ordered[index:end]).strip()
                if not (_UNNUMBERED.fullmatch(title) or
                        candidate_policy == NATIVE_CANDIDATE_POLICY and title == "走势比较"):
                    continue
                left, top = max(0, word["x0"] - 4), word["top"]
                if candidate_policy == NATIVE_CANDIDATE_POLICY and index:
                    marker = ordered[index - 1]
                    if (re.fullmatch(r"[■◼▪●•◆◇]", marker["text"])
                            and 0 <= word["x0"] - marker["x1"] < 24):
                        # A bullet indents the title relative to its plot. Keep
                        # the native column's left edge, rather than clipping
                        # axis/series strokes which begin left of the text.
                        left = max(0, marker["x0"] - 4)
                right = min(page.width - 15, max(ordered[end - 1]["x1"] + 165, left + 180))
                next_columns = [w["x0"] - 8 for w in words if abs(w["top"] - top) < 8
                    and w["x0"] > ordered[end - 1]["x1"] + 20]
                right = min(next_columns, default=right)
                lower = min(page.height - 35, top + 235)
                strokes = [obj for obj in [*page.lines, *page.curves] if left <= obj["x0"] < right
                    and top + 10 < obj["top"] < lower and obj["x1"] - obj["x0"] > 2]
                rasters = [obj for obj in page.images if left - 16 <= obj["x0"] < right
                    and top < obj["top"] < lower and obj["width"] > 65 and obj["height"] > 40]
                if len(strokes) < 5 and not rasters:
                    continue
                if rasters:
                    left = max(0, min(left, *(obj["x0"] for obj in rasters)))
                footnotes = [w["bottom"] + 4 for w in words if w["text"].startswith(("资料来源", "数据来源"))
                    and left <= w["x0"] < right and top + 20 < w["top"] < lower]
                bottom = min(footnotes, default=min(lower, max(
                    [obj["bottom"] + 4 for obj in [*strokes, *rasters]], default=lower)))
                bbox = [left, max(0, top - 4), right, bottom]
                if any(box[0] <= word["x0"] < box[2] and box[1] <= top < box[3] for box in covered):
                    continue
                tokens = [{"text": w["text"], "bbox": [w[k] for k in ("x0", "top", "x1", "bottom")]}
                    for w in words if left <= w["x0"] and w["x1"] <= right and top < w["top"] < bottom]
                extra.append({"title": title + "（未编号图）", "bbox": bbox,
                    "location": "unnumbered_label_and_graphics", "text_tokens": tokens[:150]})
                covered.append(bbox)
    for raster in page.images:
        bbox = [max(0, raster["x0"]), max(0, raster["top"]),
                min(page.width, raster["x1"]), min(page.height, raster["bottom"])]
        area = (bbox[2] - bbox[0]) * (bbox[3] - bbox[1])
        # Wide masthead images above all analytical content are not data plots.
        # Scans and captioned plots remain candidates; originals stay untouched.
        masthead = (bbox[1] < page.height * .06 and bbox[3] < page.height * .25
            and raster["width"] > page.width * .80 and raster["width"] / raster["height"] > 2.8
            and any(re.search(r"研究|证券", word["text"]) for word in words
                    if bbox[0] <= word["x0"] and word["x1"] <= bbox[2]
                    and bbox[1] <= word["top"] and word["bottom"] <= bbox[3]))
        if (area < page.width * page.height * .08 or raster["width"] < 100 or raster["height"] < 65
                or masthead
                or raster["width"] / raster["height"] > 4.5 and raster["height"] < page.height * .18
                or any(box[0] <= (bbox[0] + bbox[2]) / 2 <= box[2]
                    and box[1] <= (bbox[1] + bbox[3]) / 2 <= box[3] for box in covered)):
            continue
        extra.append({"title": "未编号图像区域（图表候选，待辨识）", "bbox": bbox,
            "location": "unidentified_raster_candidate", "text_tokens": []})
        covered.append(bbox)
    return extra


def prepare_charts(root: Path, documents, checkpoint=lambda: None):
    """At most four page-region images, with each figure separately located."""
    root = Path(root).resolve()
    output = root / "chart-previews"
    images, charts, omitted, tabular_regions = [], [], [], []
    documents = list(documents)
    # Round-robin reports within the same four-image cap. A report with only
    # one data page leaves remaining slots available to other selected reports.
    candidates_by_document, inventory_gaps = {}, []
    regions_by_page = {}
    for document in documents:
        path = root / "sources" / f"{document.sha256}.pdf"
        digest = hashlib.sha256()
        with path.open("rb") as stream:
            for chunk in iter(lambda: stream.read(1024 * 1024), b""):
                digest.update(chunk)
        if digest.hexdigest() != document.sha256:
            raise ValueError("图表原件散列校验失败")
        candidates = []
        with pdfplumber.open(path) as pdf:
            for page in document.pages:
                checkpoint()
                native = pdf.pages[page.number - 1]
                # The archive's source text can flatten columns/newlines. Native
                # PDF caption lines are needed to keep adjacent figures apart.
                titles = chart_titles(native.extract_text() or "")
                regions = _chart_regions(native, titles) if titles else []
                tables = [region for region in regions if _native_table_region(native, region)]
                tabular_regions.extend({"document_id": document.id, "page": page.number,
                    "title": region["title"], "bbox": region["bbox"], "kind": "native_table",
                    "reason": "原生年份表头与多行数值列对齐，保留为研究表格，不占视觉数据图预算。"} for region in tables)
                regions = [region for region in regions if region not in tables]
                regions.extend(_extra_regions(native, page.text, regions,
                    candidate_policy=NATIVE_CANDIDATE_POLICY))
                if regions:
                    regions_by_page[(document.id, page.number)] = regions
                    candidates.append((page, [region["title"] for region in regions]))
                elif page.status != "text":
                    inventory_gaps.append({"document_id": document.id, "page": page.number,
                        "reason": "本页缺少可识别正文及已定位图像；未证明本页没有图表，未新增OCR。"})
        # Financial metric pages precede cover-page market plots within the
        # bounded visual budget. Every unselected figure stays in inventory.
        candidates.sort(key=lambda item: (not any(_number(title) >= 0 for title in item[1]), item[0].number))
        candidates_by_document[document.id] = candidates
    allocated = {(document.id, candidates_by_document[document.id][index][0].number)
        for document, index in [(document, index) for index in range(4) for document in documents
            if len(candidates_by_document[document.id]) > index][:4]}
    for document in documents:
        candidates = candidates_by_document[document.id]
        chosen = [(page, titles) for page, titles in candidates if (document.id, page.number) in allocated]
        omitted.extend({"document_id": document.id, "page": p.number, "titles": titles,
                        "reason": "本轮四张图页预算已满，原件保留。"} for p, titles in candidates
                       if (document.id, p.number) not in allocated)
        if not chosen:
            continue
        path = root / "sources" / f"{document.sha256}.pdf"
        output.mkdir(exist_ok=True)
        with pdfplumber.open(path) as pdf:
            for page, titles in chosen:
                checkpoint()
                if (document.id, page.number) not in allocated:
                    omitted.append({"document_id": document.id, "page": page.number, "titles": titles,
                                    "reason": "本轮四张图页预算已满。"})
                    continue
                native_page = pdf.pages[page.number - 1]
                regions = regions_by_page[(document.id, page.number)][:4]
                bbox = [min(region["bbox"][0] for region in regions), min(region["bbox"][1] for region in regions),
                        max(region["bbox"][2] for region in regions), max(region["bbox"][3] for region in regions)]
                pixels = native_page.crop(tuple(bbox)).to_image(resolution=220).original
                buffer = io.BytesIO()
                pixels.save(buffer, format="PNG")
                data = buffer.getvalue()
                digest = hashlib.sha256(data).hexdigest()
                image_path = output / f"{digest}.png"
                if image_path.exists():
                    if hashlib.sha256(image_path.read_bytes()).hexdigest() != digest:
                        raise ValueError("图表预览缓存被改变")
                else:
                    image_path.write_bytes(data)
                image_id = f"image-{len(images) + 1}"
                image = {"image_id": image_id, "document_id": document.id, "page": page.number,
                         "pdf_sha256": document.sha256, "image_sha256": digest, "image_path": str(image_path),
                         "render": "pdfplumber-220dpi-chart-region-v2", "title": document.meta.title,
                         "page_size": [native_page.width, native_page.height], "bbox": bbox,
                         "pixel_size": list(pixels.size)}
                images.append(image)
                for region in regions:
                    box = region["bbox"]
                    normalized = [(box[0] - bbox[0]) / (bbox[2] - bbox[0]), (box[1] - bbox[1]) / (bbox[3] - bbox[1]),
                                  (box[2] - bbox[0]) / (bbox[2] - bbox[0]), (box[3] - bbox[1]) / (bbox[3] - bbox[1])]
                    charts.append({"chart_id": f"chart-{len(charts) + 1}", "image_id": image_id,
                                   "title": region["title"], "document_id": document.id, "page": page.number,
                                   "bbox": box, "normalized_bbox": [round(v, 5) for v in normalized],
                                   "location": region["location"], "native_tokens": region["text_tokens"],
                                   "reading_policy": NATIVE_AXIS_POLICY})
                if len(titles) > 4:
                    omitted.append({"document_id": document.id, "page": page.number, "titles": titles[4:],
                                    "reason": "每页最多四幅图，其余保留原件待核。"})
    return {"schema_version": CHART_READING_VERSION,
            "inventory_version": "native-layout-inventory-v2",
            "inventory_candidate_policy": NATIVE_CANDIDATE_POLICY,
            "point_identity_version": "chart-series-identity-v1",
            "status": "prepared" if charts else "partial" if omitted or inventory_gaps else "not_required",
            "inventory_gaps": inventory_gaps,
            "inventory_scope": "编号标题、未编号标题与邻近绘图元素、较大原生图像联合清点；候选区域未辨识不等于图表已读，未执行OCR。",
            "images": images, "charts": charts, "omitted": omitted, "observations": [],
            "tabular_regions": tabular_regions,
            "scope": "图表读取区分明示标签与轴估读；估读保留区间。经营结论另与原始财报自动交叉核对，不将视觉近似值当精确财务事实。"}


def chart_payload(review):
    payload = {"schema_version": review.get("schema_version", "chart-reading-v1"),
            "images": [{k: value for k, value in image.items() if k != "image_path"}
                       for image in review["images"]], "charts": review["charts"],
            "_images": [{"path": image["image_path"], "sha256": image["image_sha256"]}
                        for image in review["images"]]}
    if any(chart.get("reading_policy") == NATIVE_AXIS_POLICY for chart in review["charts"]):
        payload["reading_rules"] = ("逐字采用该图原轴日期，不从研报发布日期补年份。07/25表示2025年7月，不是2026年。"
            "原轴文字没有确定日期时使用‘末点（日期待核）’，不得填具体年月；明示数字须在本图native_tokens有原文见证，"
            "图片轴估读仅为区间，不能冒充原格。图中预测/目标/情景值不是已实现价格。")
    return payload


def _decimal(value):
    if not isinstance(value, str) or not re.fullmatch(r"-?\d+(?:\.\d+)?", value.strip()):
        return None
    try:
        result = Decimal(value)
        return result if result.is_finite() else None
    except InvalidOperation:
        return None


def _period_key(text):
    """An explicit axis label, independent of the report's publication year."""
    compact = re.sub(r"\s+", "", str(text or ""))
    short = re.fullmatch(r"(0?[1-9]|1[0-2])/(\d{2})", compact)
    if short:
        return f"20{short[2]}-{int(short[1]):02d}"
    dated = re.fullmatch(r"(20\d{2})[-/年](0?[1-9]|1[0-2])(?:月)?(?:[-/](\d{1,2})(?:日)?)?", compact)
    if dated:
        return dated[1] + f"-{int(dated[2]):02d}" + (f"-{int(dated[3]):02d}" if dated[3] else "")
    year = re.fullmatch(r"(20\d{2})(?:年|FY|[AEF])?", compact, re.I)
    if year:
        return year[1]
    quarter = re.fullmatch(r"(20\d{2})(Q[1-4]|H[12]|9M)", compact, re.I)
    return quarter[1] + quarter[2].upper() if quarter else None


def _native_periods(chart):
    return {key for token in chart.get("native_tokens", []) if (key := _period_key(token.get("text")))}


def _native_numeric_label(text, unit):
    compact = re.sub(r"\s+", "", str(text or "")).replace(",", "")
    currency = re.match(r"^(HKD|USD|CNY|RMB)", compact, re.I)
    if currency:
        patterns = {"HKD": r"HKD|港元|港币", "USD": r"USD|美元", "CNY": r"CNY|RMB|人民币|^元$", "RMB": r"CNY|RMB|人民币|^元$"}
        if not re.search(patterns[currency[1].upper()], unit, re.I):
            return None
        compact = compact[currency.end():]
    return _decimal(compact.rstrip("%"))


def _native_axis_ticks(chart, axis, unit):
    box = chart.get("bbox")
    if not isinstance(box, (list, tuple)) or len(box) != 4:
        return []
    width = box[2] - box[0]
    ticks = []
    for token in chart.get("native_tokens", []):
        bounds = token.get("bbox") or []
        if len(bounds) != 4 or _period_key(token.get("text")):
            continue
        on_left = bounds[2] <= box[0] + width * .25
        on_right = bounds[0] >= box[2] - width * .25
        if ((on_right if axis == "right" else on_left if axis == "left" else on_left or on_right)
                and _native_numeric_label(token.get("text"), unit) is not None):
            ticks.append(token)
    return ticks if len({token["text"] for token in ticks}) >= 2 else []


def _accepted_series(series, readable, chart=None):
    accepted, issues, used = [], [], set()
    total_points = 0
    for item in series:
        if not item.name or item.name in used:
            issues.append("图例名称为空或重复，系列不接收")
            continue
        used.add(item.name)
        value = item.model_dump(mode="json")
        points = []
        seen_periods = set()
        for point in item.points if readable else []:
            if total_points >= 4:
                issues.append("整图最多接收四个重点读数，其余仍保留原图")
                break
            numeric = _decimal(point.value)
            low, high = _decimal(point.lower), _decimal(point.upper)
            if not point.period or point.period in seen_periods or numeric is None:
                issues.append(f"{item.name}的点期间重复或读数格式不完整")
                continue
            if point.read_method == "axis_estimate" and (low is None or high is None or not low <= numeric <= high or low == high):
                issues.append(f"{item.name}的轴估读没有有效上下界")
                continue
            values = point.model_dump(mode="json")
            if chart and chart.get("reading_policy") == NATIVE_AXIS_POLICY:
                key = _period_key(point.period)
                if (key and key not in _native_periods(chart)
                        or re.search(r"20\d{2}", point.period) and not key):
                    issues.append(f"{item.name}读点日期缺少本图原生轴文字见证，保留原图待核，不借报告年份补齐")
                    continue
                if point.read_method == "data_label":
                    witnesses = [token for token in chart.get("native_tokens", [])
                        if _native_numeric_label(token.get("text"), item.unit) == numeric]
                    if not witnesses:
                        issues.append(f"{item.name}明示数字缺少本图原文标签见证，保留候选待核")
                        continue
                    values["native_value_witnesses"] = witnesses
                else:
                    ticks = _native_axis_ticks(chart, item.axis, item.unit)
                    if not ticks:
                        issues.append(f"{item.name}轴估读缺少对应侧至少两条原生数值刻度见证，保留候选待核")
                        continue
                    values["native_axis_witnesses"] = ticks
                if key:
                    values["native_period_witnesses"] = [token for token in chart.get("native_tokens", [])
                        if _period_key(token.get("text")) == key]
            if point.read_method == "axis_estimate":
                values["approximate"] = True
            elif point.approximate or point.lower or point.upper:
                # A value with uncertainty must not retain an exact-label tag.
                issues.append(f"{item.name}的明示标签读数带不确定区间，未接收")
                continue
            seen_periods.add(point.period)
            values["verification_status"] = "visual_estimate" if values["approximate"] else "visible_label_unreconciled"
            points.append(values)
            total_points += 1
        value["points"] = points
        accepted.append(value)
    return accepted, issues


def accept_chart_review(review, result):
    """Bind model output to registered figures, retaining uncertainty per point.

    A v1 image/result is historical only. It can never acquire v2 validation by
    merely replaying old output; callers must prepare and read the v2 images.
    """
    if review.get("schema_version") != CHART_READING_VERSION:
        review["verification_status"] = "legacy_visual_only"
        return review
    registry = {chart["chart_id"]: chart for chart in review["charts"]}
    images = {image["image_id"]: image for image in review["images"]}
    seen, accepted, rejected = set(), [], []
    for observation in result.observations:
        key = observation.chart_id
        if key not in registry or key in seen:
            rejected.append(key)
            continue
        seen.add(key)
        chart = registry[key]
        values = observation.model_dump(mode="json")
        values["series"], issues = _accepted_series(observation.series, observation.readable, chart)
        if chart.get("reading_policy") == NATIVE_AXIS_POLICY:
            years = set(re.findall(r"20\d{2}", observation.period))
            native_years = {key[:4] for key in _native_periods(chart)}
            if years - native_years or any("见证" in issue for issue in issues):
                # Keep the proposed model text for review, but do not publish
                # unsupported dates/numbers as the formal chart interpretation.
                values["unverified_visual_candidate"] = observation.model_dump(mode="json")
                values["period"] = "期间待核"
                values["reading"] = "图形已读取，但部分数字或日期尚无本图原生文字见证；候选读数及原图保留，未采用带日期的趋势或确定数值结论。"
                values["trends"] = []
                values["reading_status"] = "needs_axis_verification"
                if years - native_years:
                    issues.append("图示期间缺少本图原生轴文字见证，未借研报发布日期补年")
        names = {item["name"] for item in values["series"]}
        values["trends"] = [trend for trend in values["trends"]
                            if observation.readable and trend["series_name"] in names]
        for trend in values["trends"]:
            series = next(item for item in values["series"] if item["name"] == trend["series_name"])
            exact_periods = {point["period"] for point in series["points"] if not point["approximate"]}
            if trend["basis"] == "labeled_values" and not {
                    trend["start_period"], trend["end_period"]} <= exact_periods:
                trend["basis"] = "geometry"
                issues.append(f"{series['name']}趋势两端无明示标签，改记图形走势")
        values["points"] = [{**point, "series_name": series["name"], "metric": series["metric"], "unit": series["unit"]}
                            for series in values["series"] for point in series["points"]]
        accepted.append({**values, "title": chart["title"], "source": images[chart["image_id"]],
                         "chart_bbox": chart.get("bbox"), "normalized_bbox": chart.get("normalized_bbox"),
                         "schema_version": CHART_READING_VERSION, "validation_issues": issues,
                         "verification_status": "structured_visual_reading" if observation.readable else "unreadable",
                         "category": "possible_change", "label": "图表已结构化读取，经营结论自动核对",
                         "scope": review["scope"]})
    review["observations"] = accepted
    review["rejected_ids"] = rejected
    completed = {row["chart_id"] for row in accepted if row.get("reading_status") != "needs_axis_verification"}
    review["unreviewed_chart_ids"] = sorted(registry.keys() - completed)
    review["status"] = "completed" if not rejected and not review["unreviewed_chart_ids"] and not review.get("omitted") and not review.get("inventory_gaps") else "partial"
    return review


def resolve_chart_image(root, image):
    """Resolve a chart inside the current archive without rewriting provenance.

    Real previews are content addressed. A historical absolute Windows or POSIX
    path may identify the same hash-named preview after relocation, but can never
    authorize reading an arbitrary old file outside this archive.
    """
    archive = Path(root).resolve()
    base = archive / "chart-previews"
    digest, recorded = image.get("image_sha256"), image.get("image_path")
    if not isinstance(digest, str) or not re.fullmatch(r"[a-f0-9]{64}", digest):
        raise ValueError("图表预览内容散列格式无效")
    if not isinstance(recorded, str) or not recorded or "\x00" in recorded:
        raise ValueError("图表预览路径无效")
    normalized = recorded.replace("\\", "/")
    parts = PurePosixPath(normalized).parts
    if ".." in parts:
        raise ValueError("图表预览路径不得包含上级目录跳转")
    legacy = PurePosixPath(normalized)
    movable = legacy.name == f"{digest}.png" and legacy.parent.name == "chart-previews"
    native = Path(normalized)
    # A Windows path is historical metadata on a POSIX host, not a relative path
    # to be interpreted against that host's current working directory.
    local = None
    if not (PureWindowsPath(recorded).is_absolute() and not native.is_absolute()):
        candidate = native if native.is_absolute() else archive / native
        try:
            candidate.relative_to(base)
        except ValueError:
            pass
        else:
            local = candidate.resolve()
            try:
                local.relative_to(base)
            except ValueError as error:
                raise ValueError("图表预览链接跳出当前归档目录") from error
    if local is None and not movable:
        raise ValueError("图表预览只能来自当前归档 chart-previews 目录")
    path = (base / f"{digest}.png").resolve()
    try:
        path.relative_to(base)
    except ValueError as error:
        raise ValueError("图表预览链接跳出当前归档目录") from error
    if not path.is_file() and local is not None:
        path = local
    if not path.is_file():
        raise FileNotFoundError("当前归档缺少对应内容散列的图表预览")
    if hashlib.sha256(path.read_bytes()).hexdigest() != digest:
        raise ValueError("图表预览被改变")
    return path


def verify_chart_sources(root, review, docs):
    for image in review.get("images", []):
        resolve_chart_image(root, image)
        document = docs[image["document_id"]]
        if document.sha256 != image["pdf_sha256"] or not 1 <= image["page"] <= len(document.pages):
            raise ValueError("图表预览与归档原件不一致")
        if image.get("render") == "pdfplumber-220dpi-chart-region-v2":
            x0, y0, x1, y1 = image["bbox"]
            width, height = image["page_size"]
            if not 0 <= x0 < x1 <= width or not 0 <= y0 < y1 <= height:
                raise ValueError("图表区域超出原页")
