from copy import deepcopy
from datetime import date
from pathlib import Path

import pytest

from viewpoint_archive._financial_words import SourceWord, WordPage, _recipe, _word_id
from viewpoint_archive.domain import Document, DocumentMeta, Page, text_digest
from viewpoint_archive.financial_dimensions import DimensionValue, dimension_results
from viewpoint_archive.financial_dimensions_words import (
    _page_values,
    prepare_word_dimensions,
    validate_word_dimension_value,
    verify_word_dimensions,
)

SHA = "a" * 64


def source_page(*, dash=False, competing=False, reversed_scopes=False, adjustment=False):
    words = []

    def add(text, left, top, right):
        fields = dict(page=7, ordinal=len(words), text=text,
            bbox=tuple(float(v) for v in (left, top, right, top + 10)), upright=True, direction="ltr")
        words.append(SourceWord(id=_word_id(SHA, _recipe(), fields), **fields))

    add("2025年度合并及公司利润表", 40, 40, 220)
    add("(除特别注明外，金额单位为人民币千元)", 40, 60, 260)
    add("项目", 50, 90, 80)
    add("附注", 210, 90, 235)
    for index, year in enumerate((2025, 2024, 2025, 2024)):
        right = 340 + index * 80
        add(f"{year}年度", right - 55, 90, right)
        scope = ("公司", "公司", "合并", "合并") if reversed_scopes else ("合并", "合并", "公司", "公司")
        add(scope[index], right - 25, 110, right)
    if adjustment:
        add("调整后", 300, 125, 340)
    for label, values, top in (
        ("其中：营业收入", ("120", "100", "12", "10"), 150),
        ("减：营业成本", ("(80)", "(70)", "-" if dash else "(8)", "(7)"), 175),
        ("四、净利润", ("30", "20", "3", "2"), 200),
        ("归属于母公司股东的", (), 225),
        ("净利润", ("28", "18", "3", "2"), 245),
    ):
        add(label, 50, top, 185)
        for index, number in enumerate(values):
            right = 340 + index * 80
            add(number, right - 45, top + 1, right)
        if competing and label == "其中：营业收入":
            add("999", 300, top + 1, 341)
    page = WordPage(physical_page=7, width=650, height=800, rotation=0, words=tuple(words))
    calendar_text = "会计年度自公历1月1日起至12月31日止"
    calendar = {"document_id": "source", "page": 20, "text": calendar_text,
        "start": 0, "end": len(calendar_text), "source_sha256": SHA, "text_sha256": SHA}
    return page, calendar


def test_four_lanes_keep_scope_and_year_and_parent_wrapped_profit_separate():
    page, calendar = source_page()
    values, refused = _page_values(page, _recipe(), SHA, "000333-2025FY", calendar)
    assert not refused and len(values) == 16
    validated = [DimensionValue.model_validate(v) for v in values]
    current = {(v.metric, v.scope): v for v in validated if v.end == date(2025, 12, 31)}
    assert current["revenue", "consolidated"].amount_cny == 120000
    assert current["revenue", "parent"].amount_cny == 12000
    assert current["parent_profit", "consolidated"].amount_cny == 28000
    assert current["consolidated_net_profit", "consolidated"].amount_cny == 30000
    cost = current["cost_of_sales", "consolidated"]
    assert cost.raw_value == "(80)" and cost.amount_cny == -80000
    assert cost.word_proof["source_presentation"] == "deduction_negative"
    assert any(p.exact_text == "减：营业成本" for p in cost.evidence)


def test_scope_order_comes_from_each_original_header_rather_than_column_number():
    page, calendar = source_page(reversed_scopes=True)
    values, _ = _page_values(page, _recipe(), SHA, "000333-2025FY", calendar)
    current = {(v["metric"], v["scope"]): v for v in values if v["end"] == "2025-12-31"}
    assert current["revenue", "parent"]["raw_value"] == "120"
    assert current["revenue", "consolidated"]["raw_value"] == "12"


def test_dash_is_missing_and_competing_value_rejects_row_instead_of_picking_one():
    page, calendar = source_page(dash=True, competing=True)
    values, refused = _page_values(page, _recipe(), SHA, "000333-2025FY", calendar)
    assert not any(v["metric"] == "revenue" for v in values)
    assert not any(v["metric"] == "cost_of_sales" and v["scope"] == "parent" and v["end"] == "2025-12-31" for v in values)
    assert any("竞争" in reason for reason in refused) and any("未猜零" in reason for reason in refused)


@pytest.mark.parametrize("field,value", [("scope", "parent"), ("amount_cny", "1"), ("end", "2024-12-31"), ("metric", "total_revenue")])
def test_word_projection_rejects_changed_financial_fields(field, value):
    page, calendar = source_page()
    values, _ = _page_values(page, _recipe(), SHA, "000333-2025FY", calendar)
    changed = deepcopy(values[0])
    changed[field] = value
    with pytest.raises(ValueError):
        validate_word_dimension_value(changed)


def test_word_identity_geometry_adjustment_and_calendar_are_not_inferred():
    page, calendar = source_page()
    values, _ = _page_values(page, _recipe(), SHA, "000333-2025FY", calendar)
    changed = deepcopy(values[0])
    changed["word_proof"]["words"][0]["text"] = "伪造"
    with pytest.raises(ValueError, match="身份"):
        validate_word_dimension_value(changed)
    with pytest.raises(ValueError, match="会计年度"):
        _page_values(page, _recipe(), SHA, "000333-2025FY", None)
    adjusted, calendar = source_page(adjustment=True)
    with pytest.raises(ValueError, match="调整列"):
        _page_values(adjusted, _recipe(), SHA, "000333-2025FY", calendar)


def test_real_midea_fy_primary_statements_bind_both_scopes_and_preserve_signed_capex():
    import hashlib

    import pdfplumber

    path = Path(__file__).resolve().parents[1] / "data/longitudinal-20261015/financial/raw/000333-2025FY.pdf"
    if not path.exists():
        pytest.skip("真实PDF样本未随当前测试包提供")
    # Physical-page fixtures only build the supplied test Document. Production
    # discovery uses that Document's title text, never these page numbers.
    with pdfplumber.open(path) as pdf:
        pages = [Page(number=n, text=pdf.pages[n - 1].extract_text(), status="text") for n in (132, 133, 134, 135, 136, 137, 144)]
    sha = hashlib.sha256(path.read_bytes()).hexdigest()
    document = Document(id="midea-source", sha256=sha, text_sha256=text_digest(pages),
        meta=DocumentMeta(company="美的集团", institution="公司公告", title="2025年度报告", kind="disclosure",
            published_at=date(2026, 3, 31)), pages=pages, acquired_at="test", parser="test-selected-physical-pages")
    values, refused, attempted = prepare_word_dimensions(path, document, "000333-2025FY", sha)
    assert len(values) == 123 and attempted == (132, 133, 135, 136, 137)
    validated = tuple(DimensionValue.model_validate(v) for v in values)
    current = {(v.metric, v.scope): v for v in validated if v.end == date(2025, 12, 31)}
    assert current["total_assets", "consolidated"].amount_cny == 608791766000
    assert current["total_assets", "parent"].amount_cny == 295444621000
    assert current["cash_capex", "consolidated"].amount_cny == -11141889000
    assert current["cash_capex", "consolidated"].word_proof["source_presentation"] == "deduction_negative"
    assert any("未猜零" in r for r in refused)
    results = dimension_results(validated, "000333-2025FY")
    assert sum(r.status == "calculated" for r in results) >= 12
    verify_word_dimensions(path, document, "000333-2025FY", sha, validated)
