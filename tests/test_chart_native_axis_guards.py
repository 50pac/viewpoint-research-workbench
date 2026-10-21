"""New chart packets require source-axis witnesses; frozen old packets stay readable."""
import copy
import hashlib

import pdfplumber
from PIL import Image
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.cidfonts import UnicodeCIDFont
from reportlab.pdfgen.canvas import Canvas

from viewpoint_archive.chart_analysis import ChartReview, NATIVE_AXIS_POLICY, accept_chart_review, prepare_charts
from viewpoint_archive.chart_batches import chart_batch, completed_chart_ids, merge_chart_batch, pending_chart_batches
from viewpoint_archive.domain import Document, DocumentMeta, Page


def packet(*, native=True):
    chart = {"chart_id": "c1", "image_id": "i1", "title": "股价表现", "native_tokens": [
        {"text": "07/25", "bbox": [10, 80, 30, 90]}, {"text": "08/25", "bbox": [40, 80, 60, 90]},
        {"text": "76", "bbox": [40, 20, 50, 30]}]}
    if native:
        chart["reading_policy"] = NATIVE_AXIS_POLICY
    return {"schema_version": "chart-reading-v2", "scope": "视觉与原格分开", "charts": [chart],
        "images": [{"image_id": "i1", "document_id": "d1", "page": 1}], "observations": [], "omitted": []}


def visual(year="2025", *, method="axis_estimate", value="76"):
    return ChartReview.model_validate({"schema_version": "chart-reading-v2", "observations": [{
        "chart_id": "c1", "readable": True, "metric": "股价", "unit": "人民币",
        "period": "2025-07至" + year + "-08", "reading": year + "年末点回落，不能证明经营变化。",
        "series": [{"name": "公司股价", "metric": "other", "period_basis": "unknown", "unit": "人民币",
            "axis": "left", "points": [{"period": year + "-08", "value": value,
                "approximate": method == "axis_estimate", "read_method": method,
                "lower": "74" if method == "axis_estimate" else "", "upper": "78" if method == "axis_estimate" else ""}]}],
        "trends": [], "unreadable_reason": ""}]})


def test_explicit_2025_axis_prevents_borrowing_2026_report_year_and_stays_pending():
    review = packet()
    batch = chart_batch(review, ["c1"])
    accept_chart_review(batch, visual("2026"))
    merge_chart_batch(review, batch)
    row = review["observations"][0]
    assert not row["points"] and row["period"] == "期间待核"
    assert "2026" not in row["reading"]
    assert row["unverified_visual_candidate"]["series"][0]["points"][0]["period"] == "2026-08"
    assert review["status"] == "partial" and review["unreviewed_chart_ids"] == ["c1"]
    assert not completed_chart_ids(review) and pending_chart_batches(review) == [["c1"]]


def test_2025_month_native_axis_and_numeric_label_preserve_the_actual_witnesses():
    review = accept_chart_review(packet(), visual(method="data_label"))
    point = review["observations"][0]["points"][0]
    assert point["period"] == "2025-08" and point["value"] == "76"
    assert point["native_period_witnesses"][0]["text"] == "08/25"
    assert point["native_value_witnesses"][0]["text"] == "76"
    assert point["verification_status"] == "visible_label_unreconciled"
    assert review["status"] == "completed"


def test_unsupported_exact_label_is_not_promoted_and_old_packet_keeps_compatibility():
    review = accept_chart_review(packet(), visual(method="data_label", value="77"))
    assert not review["observations"][0]["points"]
    assert review["observations"][0]["reading_status"] == "needs_axis_verification"
    old = packet(native=False)
    frozen = copy.deepcopy(old)
    result = accept_chart_review(old, visual("2026"))
    assert result["observations"][0]["points"][0]["period"] == "2026-08"
    assert frozen["charts"] == old["charts"]


def test_visible_hkd_label_cannot_support_a_cny_series():
    review = packet()
    review["charts"][0]["native_tokens"][-1]["text"] = "HKD59.3"
    result = visual(method="data_label", value="59.3")
    rejected = accept_chart_review(copy.deepcopy(review), result)
    assert not rejected["observations"][0]["points"]
    series = result.observations[0].series[0].model_copy(update={"unit": "港元"})
    observation = result.observations[0].model_copy(update={"series": [series]})
    result = result.model_copy(update={"observations": [observation]})
    accepted = accept_chart_review(copy.deepcopy(review), result)
    assert accepted["observations"][0]["points"][0]["native_value_witnesses"][0]["text"] == "HKD59.3"


def test_axis_estimate_requires_two_ticks_on_its_own_axis_not_only_a_date():
    review = packet()
    review["charts"][0]["bbox"] = [0, 0, 100, 100]
    rejected = accept_chart_review(copy.deepcopy(review), visual())
    assert not rejected["observations"][0]["points"]
    review["charts"][0]["native_tokens"].extend([
        {"text": "0", "bbox": [0, 60, 10, 70]}, {"text": "100", "bbox": [0, 10, 10, 20]}])
    accepted = accept_chart_review(copy.deepcopy(review), visual())
    assert len(accepted["observations"][0]["points"][0]["native_axis_witnesses"]) == 2
    wrong_side = visual()
    series = wrong_side.observations[0].series[0].model_copy(update={"axis": "right"})
    observation = wrong_side.observations[0].model_copy(update={"series": [series]})
    rejected = accept_chart_review(copy.deepcopy(review), wrong_side.model_copy(update={"observations": [observation]}))
    assert not rejected["observations"][0]["points"]


def test_later_batch_keeps_source_bound_unresolved_candidate_without_completing_it():
    review = packet()
    review["charts"].append({"chart_id": "c2", "image_id": "i2", "title": "另一页图"})
    review["images"].append({"image_id": "i2", "document_id": "d1", "page": 2})
    first = chart_batch(review, ["c1"])
    merge_chart_batch(review, accept_chart_review(first, visual("2026")))
    pending = copy.deepcopy(review["observations"][0])
    second = chart_batch(review, ["c2"])
    observation = visual().observations[0].model_copy(update={"chart_id": "c2"})
    result = ChartReview(schema_version="chart-reading-v2", observations=[observation])
    merge_chart_batch(review, accept_chart_review(second, result))
    assert review["observations"][0] == pending
    assert len(review["observations"]) == 2
    assert pending["unverified_visual_candidate"]["period"] == "2025-07至2026-08"
    assert completed_chart_ids(review) == {"c2"}
    assert pending_chart_batches(review) == [["c1"]]
    assert review["status"] == "partial"


def plot(canvas, number, *, top=650):
    canvas.setFont("STSong-Light", 11)
    canvas.drawString(40, top, "图表")
    canvas.drawString(70, top, str(number) + "：目标价历史")
    for index in range(7):
        canvas.line(50, top-25-index*10, 500, top-30-index*9)
    canvas.setFont("Helvetica", 10)
    canvas.drawString(100, top-110, "06/25")
    canvas.drawString(400, top-110, "08/25")
    canvas.setFont("STSong-Light", 10)
    canvas.drawString(40, top-135, "资料来源：公开行情")


def original(root, label, draw_pages):
    pdfmetrics.registerFont(UnicodeCIDFont("STSong-Light"))
    path = root / (label + ".pdf")
    canvas = Canvas(str(path), pagesize=(600, 800))
    for draw in draw_pages:
        draw(canvas)
        canvas.showPage()
    canvas.save()
    data = path.read_bytes()
    sha = hashlib.sha256(data).hexdigest()
    (root/"sources").mkdir(exist_ok=True)
    (root/"sources"/(sha+".pdf")).write_bytes(data)
    with pdfplumber.open(path) as pdf:
        pages = [Page(number=p.page_number, status="text", text=(p.extract_text() or "").replace("\n", " ")) for p in pdf.pages]
    return Document(id=label, sha256=sha, text_sha256="a"*64, pages=pages,
        meta=DocumentMeta(company="样本", institution="样本证券", title=label, kind="report", published_at="2026-08-24"),
        parser="synthetic-flat-text", acquired_at="2026-10-21")


def test_flattened_source_still_inventories_split_captions_and_reuses_all_four_page_slots(tmp_path):
    banner = tmp_path/"banner.png"
    Image.new("RGB", (550, 140), "navy").save(banner)

    def cover(canvas):
        canvas.drawImage(str(banner), 20, 650, width=550, height=140)
        canvas.setFont("STSong-Light", 11)
        canvas.drawString(40, 740, "公司研究")
        canvas.drawString(40, 500, "股价表现")
        for index in range(7):
            canvas.line(50, 470-index*12, 200, 465-index*10)
        canvas.drawString(40, 350, "资料来源：公开行情")

    def table(canvas):
        canvas.setFont("STSong-Light", 11)
        canvas.drawString(40, 700, "图表")
        canvas.drawString(70, 700, "1：盈利预测和财务指标")
        canvas.setFont("Helvetica", 10)
        for column, year in enumerate(["2025A", "2026E", "2027E"]):
            canvas.drawRightString(250+column*100, 670, year)
            for row in range(3):
                canvas.drawRightString(250+column*100, 640-row*20, str(100+column*10+row))
        canvas.setFont("STSong-Light", 10)
        canvas.drawString(40, 550, "资料来源：公司报告")

    first = original(tmp_path, "one-page", [lambda c: plot(c, 1)])
    second = original(tmp_path, "three-data-pages", [table,
        lambda c: (plot(c, 2), plot(c, 3, top=350)),
        lambda c: (plot(c, 4), plot(c, 5, top=350)), cover])
    review = prepare_charts(tmp_path, [first, second])
    assert len(review["images"]) == 4 and len(review["charts"]) == 6
    assert not review["omitted"]
    assert len(review["tabular_regions"]) == 1
    assert not any(row["location"] == "unidentified_raster_candidate" for row in review["charts"])
    figures = [row for row in review["charts"] if row["document_id"] == second.id and row["page"] in {2, 3}]
    assert len(figures) == 4 and all(row["location"] == "caption_and_source" for row in figures)
    assert all(row["reading_policy"] == NATIVE_AXIS_POLICY for row in review["charts"])
