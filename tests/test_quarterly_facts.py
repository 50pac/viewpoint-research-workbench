import hashlib
from decimal import Decimal

import pytest
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.cidfonts import UnicodeCIDFont
from reportlab.pdfgen import canvas

from viewpoint_archive._financial_pdf import capture_pdf
from viewpoint_archive.quarterly_facts import _HEADERS, _ROWS, derive_quarterly, tieout_quarters


def _source(tmp_path, *, unit="单位：元 币种：人民币", shift=0, seam="", blank=False, header=None, year=2025):
    pdfmetrics.registerFont(UnicodeCIDFont("STSong-Light"))
    path = tmp_path / "quarters.pdf"
    pdf = canvas.Canvas(str(path), pagesize=(620, 800), invariant=1)

    def grid(rows, top, offset=0):
        xs = [x + offset for x in (40, 240, 325, 410, 495, 580)]
        for i in range(len(rows) + 1):
            pdf.line(xs[0], top - i * 40, xs[-1], top - i * 40)
        for x in xs:
            pdf.line(x, top, x, top - len(rows) * 40)
        for i, row in enumerate(rows):
            for x, text in zip(xs, row, strict=False):
                for n, line in enumerate(text.split("\n")):
                    pdf.drawString(x + 2, top - i * 40 - 10 - n * 9, line)

    pdf.setFont("STSong-Light", 8)
    pdf.drawString(40, 790, f"样本股份有限公司{year}年年度报告")
    pdf.drawString(40, 740, f"九、{year}年分季度主要财务数据")
    pdf.drawString(40, 715, unit)
    headers = [x.replace("（", "\n（") for x in _HEADERS]
    if header:
        headers[0] = header
    grid([["", *headers], ["营业收入", "100", "110", "120", "90"]], 690)
    pdf.drawString(280, 30, "1/2")
    pdf.showPage()
    pdf.setFont("STSong-Light", 8)
    pdf.drawString(40, 790, f"样本股份有限公司{year}年年度报告")
    if seam:
        pdf.drawString(40, 770, seam)
    labels = ["\n".join(label[i:i + 12] for i in range(0, len(label), 12)) for label, _ in _ROWS[1:]]
    grid([[labels[0], "10", "11", "12", "5"], [labels[1], "8", "9", "10", "4"],
          [labels[2], "20", "" if blank else "22", "24", "25"]], 740, shift)
    pdf.drawString(280, 30, "2/2")
    pdf.save()
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    return capture_pdf(path, expected_sha256=digest, pages=(1, 2))


def test_native_four_quarter_slots_keep_source_and_scale(tmp_path):
    result = derive_quarterly(_source(tmp_path, unit="单位：万元 币种：人民币"), "600690-2025FY")
    assert len(result["values"]) == 16 and not result["refusals"]
    q4 = next(v for v in result["values"] if v["metric"] == "revenue" and v["period"] == "2025Q4")
    assert q4["raw_value"] == "90" and Decimal(q4["amount_cny"]) == 900000
    assert {p["role"] for p in q4["evidence"]} >= {"value", "label", "header", "unit", "period", "scope"}
    assert q4["row"]["slot"] == 4


@pytest.mark.parametrize("options", [{"seam": "本表按特殊口径编制"}, {"shift": 4},
    {"header": "第一季度（1-9月份）"}, {"unit": "单位待确认"}, {"year": 2024}])
def test_quarter_continuation_or_context_is_not_guessed(tmp_path, options):
    result = derive_quarterly(_source(tmp_path, **options), "600690-2025FY")
    assert not result["values"] and result["refusals"]


def test_empty_slot_is_local_missingness_and_annual_tieout_is_explicit(tmp_path):
    result = derive_quarterly(_source(tmp_path, blank=True), "600690-2025FY")
    assert len(result["values"]) == 15 and len(result["refusals"]) == 1
    annual = {"comparisons": [{"metric": "revenue", "current": {"amount_cny": "420"}},
                              {"metric": "parent_profit", "current": {"amount_cny": "39"}}]}
    checks = tieout_quarters(result, annual)
    assert checks["revenue"]["status"] == "matches"
    assert checks["parent_profit"]["status"] == "mismatch"
