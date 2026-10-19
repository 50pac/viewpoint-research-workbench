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
        r"图\s*\d+[：:]\s*[^。；\n]{2,60}?(?=\s*资料来源|\s*图\s*\d+[：:]|\r?\n|$)", text)))


def _number(title):
    match = re.match(r"图\s*(\d+)", title)
    return int(match.group(1)) if match else -1


def _chart_regions(page, titles):
    """Locate figure captions and source footnotes; never infer chart values."""
    words = page.extract_words()
    captions = [word for word in words if re.match(r"^图\s*\d+[：:]", word["text"])]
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


def prepare_charts(root: Path, documents, checkpoint=lambda: None):
    """At most four page-region images, with each figure separately located."""
    root = Path(root).resolve()
    output = root / "chart-previews"
    images, charts, omitted = [], [], []
    documents = list(documents)
    # Multi-institution collections get one page per report before any report
    # takes a second slot. The same four-image cap and omitted-page accounting
    # remain in place; an unselected image is never treated as checked.
    candidates_by_document = {document.id: [(page, chart_titles(page.text)) for page in document.pages
        if page.status == "text" and chart_titles(page.text)] for document in documents}
    allocated = {(document.id, candidates_by_document[document.id][index][0].number)
        for document, index in [(document, index) for index in range(2) for document in documents
            if len(candidates_by_document[document.id]) > index][:4]}
    for document in documents:
        candidates = candidates_by_document[document.id]
        chosen = candidates[:2]
        omitted.extend({"document_id": document.id, "page": p.number, "titles": titles,
                        "reason": "每份研报最多两张图表页，原件保留。"} for p, titles in candidates[2:])
        if not chosen:
            continue
        path = root / "sources" / f"{document.sha256}.pdf"
        if hashlib.sha256(path.read_bytes()).hexdigest() != document.sha256:
            raise ValueError("图表原件散列校验失败")
        output.mkdir(exist_ok=True)
        with pdfplumber.open(path) as pdf:
            for page, titles in chosen:
                checkpoint()
                if (document.id, page.number) not in allocated:
                    omitted.append({"document_id": document.id, "page": page.number, "titles": titles,
                                    "reason": "本轮四张图页预算已满。"})
                    continue
                native_page = pdf.pages[page.number - 1]
                regions = _chart_regions(native_page, titles[:4])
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
                                   "location": region["location"], "native_tokens": region["text_tokens"]})
                if len(titles) > 4:
                    omitted.append({"document_id": document.id, "page": page.number, "titles": titles[4:],
                                    "reason": "每页最多四幅图，其余保留原件待核。"})
    return {"schema_version": CHART_READING_VERSION, "status": "prepared" if charts else "not_required",
            "images": images, "charts": charts, "omitted": omitted, "observations": [],
            "scope": "图表读取区分明示标签与轴估读；估读保留区间。经营结论另与原始财报自动交叉核对，不将视觉近似值当精确财务事实。"}


def chart_payload(review):
    return {"schema_version": review.get("schema_version", "chart-reading-v1"),
            "images": [{k: value for k, value in image.items() if k != "image_path"}
                       for image in review["images"]], "charts": review["charts"],
            "_images": [{"path": image["image_path"], "sha256": image["image_sha256"]}
                        for image in review["images"]]}


def _decimal(value):
    if not isinstance(value, str) or not re.fullmatch(r"-?\d+(?:\.\d+)?", value.strip()):
        return None
    try:
        result = Decimal(value)
        return result if result.is_finite() else None
    except InvalidOperation:
        return None


def _accepted_series(series, readable):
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
        values["series"], issues = _accepted_series(observation.series, observation.readable)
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
    review["unreviewed_chart_ids"] = sorted(registry.keys() - seen)
    review["status"] = "completed" if not rejected and not review["unreviewed_chart_ids"] else "partial"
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
