"""Annual relative columns need complete original context and unbroken statements."""
import copy
import hashlib
from datetime import date
from decimal import Decimal
from pathlib import Path

import pytest
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.cidfonts import UnicodeCIDFont
from reportlab.pdfgen import canvas

from viewpoint_archive._financial_pdf import capture_pdf
from viewpoint_archive.financial_dimensions import DimensionValue, analyze_dimension_evidence


def annual_pdf(path, *, security="600001", currency="元指人民币元", calendar=True,
               seam="", shift=0, missing_page=False, date_caption="2025年12月31日",
               flow_header="2025年度", unit="单位：元", leading="", body_scope="",
               calendar_text=None, balance_header=("项目", "期末余额", "期初余额")):
    pdfmetrics.registerFont(UnicodeCIDFont("STSong-Light"))
    pdf = canvas.Canvas(str(path), pagesize=(600, 800), invariant=1)

    def page(title=None, caption=None):
        pdf.setFont("STSong-Light", 8)
        pdf.drawString(40, 790, "样本股份有限公司2025年年度报告全文")
        if title:
            pdf.drawString(40, 760, title)
            pdf.drawString(40, 743, "编制单位：样本股份有限公司")
            if caption:
                pdf.drawString(250, 728, caption)
            pdf.drawString(470, 710, unit)
            if leading:
                pdf.drawString(40, 695, leading)

    def grid(rows, top=675, offset=0):
        xs = tuple(x + offset for x in (40, 310, 430, 560))
        for index in range(len(rows) + 1):
            pdf.line(xs[0], top - index * 18, xs[-1], top - index * 18)
        for x in xs:
            pdf.line(x, top, x, top - len(rows) * 18)
        for index, row in enumerate(rows):
            for x, text in zip(xs, row):
                pdf.drawString(x + 2, top - index * 18 - 11, text)

    page()
    pdf.drawString(40, 760, f"证券代码：{security}")
    if currency:
        pdf.drawString(40, 740, currency)
    if calendar:
        for index, line in enumerate((calendar_text or "本公司会计年度自公历1月1日起至12月31日止。").splitlines()):
            pdf.drawString(40, 720 - index * 20, line)
    pdf.showPage()
    page("1、合并资产负债表", date_caption)
    grid([balance_header, ("流动资产：", "", ""),
          ("货币资金", "100", "90"), ("应收账款", "60", "40"), ("存货", "80", "60"),
          ("预付款项", "20", "10"), ("流动资产合计", "260", "200"),
          ("非流动资产：", "", ""), ("资产总计", "500", "400")])
    pdf.showPage()
    page()
    if seam:
        pdf.drawString(40, 760, seam)
    grid([("流动负债：", "", ""), ("应付账款", "70", "50"),
          ("流动负债合计", "130", "110"), ("非流动负债：", "", ""),
          ("负债合计", "200", "160"), ("归属于母公司所有者权益合计", "300", "240"),
          ("所有者权益合计", "300", "240"), ("负债和所有者权益总计", "500", "400")],
         top=730, offset=shift)
    pdf.showPage()
    page("3、合并利润表")
    rows = [("项目", flow_header, "2024年度"), ("营业收入", "1000", "900")]
    if body_scope:
        rows.append((body_scope, "", ""))
    rows.extend([("营业成本", "600", "500"), ("利润总额", "100", "80"),
                 ("净利润", "100", "80"), ("归属于母公司股东的净利润", "90", "75")])
    grid(rows)
    pdf.showPage()
    page("5、合并现金流量表")
    grid([("项目", flow_header, "2024年度"), ("经营活动产生的现金流量净额", "120", "100"),
          ("购建固定资产、无形资产和其他长期资产支付的现金", "30", "25"),
          ("期末现金及现金等价物余额", "100", "90")])
    pdf.save()
    sha = hashlib.sha256(path.read_bytes()).hexdigest()
    pages = (1, 2, 4, 5) if missing_page else (1, 2, 3, 4, 5)
    return capture_pdf(path, expected_sha256=sha, pages=pages)


def result(tmp_path, **options):
    return analyze_dimension_evidence(annual_pdf(tmp_path / "annual.pdf", **options), "600001-2025FY")


def test_numbered_native_annual_titles_relative_balances_and_separate_currency_are_replayed(tmp_path):
    report = result(tmp_path)
    by = {row.key: row for row in report.dimensions}
    assert by["current_ratio"].result == 2
    assert by["cash_after_capex"].result == 90
    assert by["balance_identity"].result == 0
    assert {v.start for v in report.values if v.metric == "revenue"} == {date(2025, 1, 1), date(2024, 1, 1)}
    for value in report.values:
        assert value.relative_proof["version"] == "annual-native-v1"
        assert DimensionValue.model_validate_json(value.model_dump_json()) == value
    # No reconstructed value, new row, artificial caption or changed snapshot.
    assert all(v.row.value_id in {p.id for p in v.evidence if p.role == "value"} for v in report.values)


def test_wrapped_calendar_statement_keeps_both_original_line_witnesses(tmp_path):
    report = result(tmp_path, calendar_text="本集团的会计期间分为年度和中期。本集团会计\n年度采用公历年度，即每年自1月1日起至12月31日止。")
    value = next(v for v in report.values if v.metric == "revenue")
    assert len(value.relative_proof["calendar_context"]) == 2
    assert DimensionValue.model_validate_json(value.model_dump_json()) == value
    raw = value.model_dump(mode="python")
    raw["relative_proof"]["calendar_context"].pop()
    with pytest.raises(ValueError):
        DimensionValue.model_validate(raw)


def test_printed_opening_date_is_preserved_instead_of_becoming_prior_december(tmp_path):
    report = result(tmp_path, balance_header=("项目", "2025年12月31日", "2025年1月1日"))
    balances = [v for v in report.values if v.statement == "balance"]
    assert balances and {v.end for v in balances} == {date(2025, 12, 31), date(2025, 1, 1)}
    for value in balances:
        assert DimensionValue.model_validate_json(value.model_dump_json()) == value
    by = {row.key: row for row in report.dimensions}
    assert by["inventory_days"].status == "calculated"
    assert by["inventory_days"].result.quantize(Decimal("0.0001")) == Decimal("42.5833")
    assert by["roa_simple_average"].result.quantize(Decimal("0.0001")) == Decimal("22.2222")
    opening = next(v for v in balances if v.metric == "total_assets" and v.end.month == 1)
    assert next(piece.exact_text for piece in opening.evidence if piece.role == "period") == "2025年1月1日"


def test_old_annual_opening_proof_keeps_its_original_period_witness():
    value = DimensionValue.model_validate_json((Path(__file__).parent / "fixtures/annual-opening-v1.json").read_bytes())
    assert value.end == date(2025, 1, 1) and value.amount_cny == 400
    assert next(p.exact_text for p in value.evidence if p.role == "period") == "2025年12月31日"


@pytest.mark.parametrize("opening", ["2024年12月31日", "2025年1月1日"])
def test_printed_balance_dates_do_not_need_a_duplicate_date_caption(tmp_path, opening):
    report = result(tmp_path, date_caption="", balance_header=("项目", "2025年12月31日", opening))
    balances = [v for v in report.values if v.statement == "balance"]
    assert balances
    assert {row.key: row for row in report.dimensions}["current_ratio"].result == 2
    for value in balances:
        assert value.relative_proof["caption"] is None
        assert DimensionValue.model_validate_json(value.model_dump_json()) == value
        period = next(p for p in value.evidence if p.role == "period")
        assert period.exact_text == ("2025年12月31日" if value.relative_proof["side"] == 0 else opening)
    raw = balances[0].model_dump(mode="python")
    raw["relative_proof"].pop("period_basis")
    with pytest.raises(ValueError):
        DimensionValue.model_validate(raw)


@pytest.mark.parametrize("options", [
    {"date_caption": ""},
    {"date_caption": "", "balance_header": ("项目", "2025年6月30日", "2024年12月31日")},
    {"date_caption": "", "balance_header": ("项目", "2025年12月31日", "2023年12月31日")},
    {"date_caption": "2025年6月30日", "balance_header": ("项目", "2025年12月31日", "2024年12月31日")},
])
def test_missing_or_conflicting_balance_dates_are_not_inferred_from_report_year(tmp_path, options):
    report = result(tmp_path, **options)
    assert not [v for v in report.values if v.statement == "balance"]
    assert [v for v in report.values if v.metric == "revenue"]


@pytest.mark.parametrize("options", [
    {"currency": ""}, {"currency": "元指美元元"}, {"calendar": False}, {"security": "600002"},
    {"unit": "单位：美元"}, {"leading": "以下仅为母公司口径"},
])
def test_identity_currency_calendar_and_header_context_are_mandatory(tmp_path, options):
    report = result(tmp_path, **options)
    assert not report.values
    assert report.refusals


@pytest.mark.parametrize("options", [
    {"seam": "母公司资产负债表"}, {"seam": "单位：万元"}, {"seam": "附注十：流动负债"},
    {"shift": 8}, {"missing_page": True}, {"date_caption": "2025年6月30日"},
])
def test_annual_continuations_do_not_inherit_scope_period_units_or_columns_from_notes(tmp_path, options):
    report = result(tmp_path, **options)
    assert not [v for v in report.values if v.statement == "balance"]
    assert [v for v in report.values if v.metric == "revenue"]
    assert {row.key: row for row in report.dimensions}["current_ratio"].status == "needs_evidence"


@pytest.mark.parametrize("options", [
    {"flow_header": "2025年半年度"}, {"flow_header": "2025年度调整后"},
    {"body_scope": "单位：万元"}, {"body_scope": "母公司利润表"},
])
def test_flow_columns_and_internal_context_must_stay_explicit_and_annual(tmp_path, options):
    report = result(tmp_path, **options)
    assert not [v for v in report.values if v.statement == "income"]
    assert [v for v in report.values if v.statement == "balance"]


@pytest.mark.parametrize("field", ["side", "cell", "caption", "security", "calendar", "page", "foreign_proof"])
def test_annual_proof_cannot_be_changed_or_used_for_another_source(tmp_path, field):
    original = next(v for v in result(tmp_path).values if v.metric == "cash")
    raw = original.model_dump(mode="python")
    proof = copy.deepcopy(raw["relative_proof"])
    if field == "side":
        proof["side"] = 1
    elif field == "cell":
        proof["tables"][0]["regions"][0]["exact_text"] += "9"
    elif field in {"caption", "security"}:
        proof[field]["exact_text"] += "9"
    elif field == "calendar":
        proof["calendar_year"]["exact_text"] = "会计年度自7月1日起至6月30日止"
    elif field == "page":
        proof["tables"][1]["table"]["physical_page"] += 1
    else:
        raw["pdf_sha256"] = "f" * 64
    raw["relative_proof"] = proof
    with pytest.raises(ValueError):
        DimensionValue.model_validate(raw)
