"""Small, resumable visual calls without changing registered chart identities.

The caller still owns cancellation, the shared deadline and model-attempt budget.
Only source-bound V2 observations count as completed; an inventory placeholder
or an old unstructured visual result never becomes a successful batch.
"""
from __future__ import annotations

import copy

from .chart_analysis import CHART_READING_VERSION

CHART_BATCH_TIMEOUT = 90
CHART_BATCH_LIMIT = 4


def completed_chart_ids(review):
    return {row["chart_id"] for row in review.get("observations", [])
        if row.get("schema_version") == CHART_READING_VERSION
        and row.get("verification_status") in {"structured_visual_reading", "unreadable"}
        and row.get("reading_status") not in {"not_completed", "needs_axis_verification"}}


def pending_chart_batches(review):
    """Use one page image per call, at most four figures, preserving global IDs."""
    seen, grouped = set(), {}
    completed = completed_chart_ids(review)
    for chart in review.get("charts", []):
        identity = chart["chart_id"]
        if identity in seen:
            raise ValueError("图表清单标识重复，不能分批读取")
        seen.add(identity)
        if identity not in completed:
            grouped.setdefault(chart["image_id"], []).append(identity)
    return [ids[index:index + CHART_BATCH_LIMIT] for ids in grouped.values()
            for index in range(0, len(ids), CHART_BATCH_LIMIT)]


def chart_batch(review, identities):
    registered = {chart["chart_id"]: chart for chart in review["charts"]}
    if len(identities) != len(set(identities)) or not set(identities) <= registered.keys():
        raise ValueError("图表分批清单含未知或重复标识")
    selected = [registered[identity] for identity in identities]
    images = {chart["image_id"] for chart in selected}
    if len(selected) > CHART_BATCH_LIMIT or len(images) != 1:
        raise ValueError("每批只读取一页图像且最多四幅图")
    return {"schema_version": review["schema_version"], "scope": review["scope"],
        "charts": copy.deepcopy(selected),
        "images": copy.deepcopy([image for image in review["images"] if image["image_id"] in images]),
        "observations": [], "omitted": []}


def merge_chart_batch(review, batch):
    """Merge only the batch's accepted observations; an omitted ID stays pending."""
    allowed = {chart["chart_id"] for chart in batch["charts"]}
    registered = {chart["chart_id"] for chart in review["charts"]}
    rejected = set(batch.get("rejected_ids", []))
    # An allowed ID can be rejected only after it was already returned once.
    # Do not choose the first of duplicate readings as the formal observation;
    # a clean, source-bound retry must resolve that ambiguity.
    duplicates = rejected & allowed
    images = {image["image_id"]: image for image in review.get("images", [])}
    figures = {chart["chart_id"]: chart for chart in review["charts"]}
    completed = completed_chart_ids(review)

    def retained(row):
        figure = figures.get(row.get("chart_id"))
        if figure is None:
            return False
        if row["chart_id"] in completed:
            return True
        return (row.get("schema_version") == CHART_READING_VERSION
            and row.get("reading_status") == "needs_axis_verification"
            and row.get("source") == images.get(figure["image_id"]))

    observed = {row["chart_id"]: row for row in review.get("observations", [])
                if retained(row)}
    for identity in duplicates:
        observed.pop(identity, None)
    observed.update({row["chart_id"]: copy.deepcopy(row) for row in batch.get("observations", [])
                     if row["chart_id"] in allowed - duplicates})
    review["observations"] = [observed[chart["chart_id"]] for chart in review["charts"]
                              if chart["chart_id"] in observed]
    if rejected:
        review.setdefault("batch_rejections", []).append({"chart_ids": [chart["chart_id"] for chart in batch["charts"]],
            "rejected_ids": list(batch["rejected_ids"]), "duplicate_ids": sorted(duplicates),
            "reason": "外批或未知图表已丢弃；本批重复标识不采用任一候选读数，须由有效本批读取解决。"})
    # Rejection history is immutable audit information, not a permanent missing
    # result. A later valid response in that ID's own batch resolves it; a
    # foreign response never replaces an already valid observation.
    unresolved = ((set(review.get("rejected_ids", [])) | rejected) & registered) - set(observed)
    review["rejected_ids"] = [chart["chart_id"] for chart in review["charts"]
                              if chart["chart_id"] in unresolved]
    refresh_batch_status(review)


def refresh_batch_status(review):
    completed = completed_chart_ids(review)
    review["unreviewed_chart_ids"] = [chart["chart_id"] for chart in review["charts"]
                                      if chart["chart_id"] not in completed]
    review["status"] = "partial" if (review["unreviewed_chart_ids"] or review.get("rejected_ids")
        or review.get("omitted") or review.get("inventory_gaps")) else "completed"


def resume_chart_batches(review, previous):
    """Reuse only exactly matching prepared figures from this task's saved packet.

    Paths may move with an archive; immutable image metadata and chart geometry
    must match. Source files are checked by the archive before this is called.
    """
    if previous.get("schema_version") != CHART_READING_VERSION:
        return
    current_images = {image["image_id"]: image for image in review["images"]}
    old_images = {image["image_id"]: image for image in previous.get("images", [])}
    old_charts = {chart["chart_id"]: chart for chart in previous.get("charts", [])}
    old_rows = {row["chart_id"]: row for row in previous.get("observations", [])
                if row["chart_id"] in completed_chart_ids(previous)}
    def immutable(image):
        return {key: value for key, value in image.items() if key != "image_path"}
    for chart in review["charts"]:
        identity, image_id = chart["chart_id"], chart["image_id"]
        row = old_rows.get(identity)
        image = current_images[image_id]
        if (row and chart == old_charts.get(identity)
                and immutable(image) == immutable(old_images.get(image_id, {}))
                and immutable(row.get("source", {})) == immutable(image)):
            accepted = copy.deepcopy(row)
            accepted["source"] = copy.deepcopy(image)
            accepted.pop("grounding", None)
            accepted.pop("registered_point_checks", None)
            review["observations"].append(accepted)
    review["batch_attempts"] = copy.deepcopy(previous.get("batch_attempts", []))
    review["batch_rejections"] = copy.deepcopy(previous.get("batch_rejections", []))
    review["resumed_chart_ids"] = sorted(completed_chart_ids(review))
    refresh_batch_status(review)
