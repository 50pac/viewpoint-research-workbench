from copy import deepcopy
from datetime import date
from decimal import Decimal
from pathlib import Path

import pytest

from viewpoint_archive._financial_words import SourceWord, WordPage, _recipe, _word_id
from viewpoint_archive.domain import Document, DocumentMeta, Page, text_digest
from viewpoint_archive.financial_applicability import build_financial_profile
from viewpoint_archive.financial_bank_statements import (
    _derive_statement, prepare_bank_dimensions, validate_bank_value, verify_bank_dimensions,
)
from viewpoint_archive.financial_dimensions import DimensionValue

SHA = "a" * 64


def profile():
    pages = [Page(number=1, status="text", text="示例银行合并资产负债表 贷款和垫款 10 客户存款 20")]
    doc = Document(id="bank", sha256=SHA, text_sha256=text_digest(pages), pages=pages,
        parser="test", acquired_at="test", meta=DocumentMeta(company="示例银行", institution="公司公告",
            title="2026年半年度报告", kind="disclosure", published_at=date(2026, 8, 28)))
    return build_financial_profile(doc)


def word_page(number=7, *, title="未经审计合并利润表", four=False, swap=False,
              missing=False, competing=False, unit="百万元", forecast=False, continuation=False):
    words = []

    def add(text, x0, y, x1):
        data = dict(page=number, ordinal=len(words), text=text, bbox=(float(x0), float(y), float(x1), float(y + 10)),
            upright=True, direction="ltr")
        words.append(SourceWord(id=_word_id(SHA, _recipe(), data), **data))

    if not continuation:
        add(title, 35, 35, 260)
        add(f"（除特别注明外，货币单位均以人民币{unit}列示）", 35, 55, 310)
    if forecast:
        add("预测", 35, 68, 65)
    add("截至6月30日止6个月期间", 300, 80, 510)
    add("项目", 35, 105, 65)
    add("附注", 240, 105, 265)
    anchors = (345, 415, 495, 565) if four else (415, 505)
    for lane, right in enumerate(anchors):
        if missing and lane == len(anchors) - 1:
            continue
        add(f"{2026 - lane % 2}年", right - 35, 105, right)
    if four:
        for label, x0, x1 in (("本行" if swap else "本集团", 340, 390), ("本集团" if swap else "本行", 490, 535)):
            add(label, x0, 90, x1)
    for label, values, y in (
        ("营业收入合计", ("120", "100", "12", "10"), 135),
        ("净利润", ("30", "20", "3", "2"), 155),
        ("本行股东的净利润", ("28", "18", "3", "2"), 175),
    ):
        add(label, 35, y, 190)
        for lane, right in enumerate(anchors):
            add(values[lane], right - 25, y, right)
        if competing and label == "营业收入合计":
            add("999", anchors[0] - 22, y, anchors[0] + 1)
    add("附注为财务报表的组成部分", 35, 215, 220)
    return WordPage(physical_page=number, width=620, height=800, rotation=0, words=tuple(words))


def derive(page):
    return _derive_statement({page.physical_page: page}, _recipe(), SHA, "600001-2026H1", profile(), page.physical_page)


def with_line(page, text, y, x0=35, x1=260):
    data = dict(page=page.physical_page, ordinal=max(w.ordinal for w in page.words) + 1, text=text,
        bbox=(float(x0), float(y), float(x1), float(y + 10)), upright=True, direction="ltr")
    return page.model_copy(update={"words": (*page.words, SourceWord(id=_word_id(SHA, _recipe(), data), **data))})


def test_two_columns_bind_real_periods_signed_unit_and_unaudited_status():
    values, refused = derive(word_page())
    assert not refused and len(values) == 6
    checked = [DimensionValue.model_validate(v) for v in values]
    current = {v.metric: v for v in checked if v.end == date(2026, 6, 30)}
    assert current["revenue"].amount_cny == 120000000
    assert current["parent_profit"].amount_cny == 28000000
    assert current["revenue"].start == date(2026, 1, 1)
    assert all(v.scope == "consolidated" for v in checked)
    assert all(v.word_proof["audit_status"] == "unaudited" for v in checked)
    assert any(p.exact_text == "未经审计合并利润表" and p.role == "scope" for p in checked[0].evidence)
    assert next(v for v in checked if v.end == date(2025, 6, 30)).start == date(2025, 1, 1)


@pytest.mark.parametrize("swap", [False, True])
def test_four_columns_require_original_group_bank_headers_not_lane_position(swap):
    values, refused = derive(word_page(title="未经审计合并及本行利润表", four=True, swap=swap))
    assert not refused
    checked = [DimensionValue.model_validate(v) for v in values]
    current = {(v.metric, v.scope): v for v in checked if v.end == date(2026, 6, 30)}
    assert current["revenue", "consolidated"].raw_value == ("12" if swap else "120")
    assert current["revenue", "parent"].raw_value == ("120" if swap else "12")
    for value in checked:
        assert value.scale == "百万元"


def test_separate_company_statement_never_becomes_consolidated():
    values, _ = derive(word_page(title="未经审计公司利润表"))
    assert values and {v["scope"] for v in values} == {"parent"}
    for value in values:
        DimensionValue.model_validate(value)


@pytest.mark.parametrize("kwargs", [
    {"missing": True}, {"forecast": True},
    {"four": True}, {"title": "未经审计合并及本行利润表"},
    {"unit": "美元百万元"},
])
def test_missing_scope_year_unit_and_forecast_are_rejected(kwargs):
    with pytest.raises(ValueError):
        derive(word_page(**kwargs))


def test_competing_cell_rejects_whole_metric_not_select_one_number():
    values, refused = derive(word_page(competing=True))
    assert all(v["metric"] != "revenue" for v in values)
    assert any("竞争" in row for row in refused)


@pytest.mark.parametrize("field,value", [("scope", "parent"), ("metric", "total_assets"),
    ("end", "2026-12-31"), ("amount_cny", "120"), ("scale", "万元")])
def test_projection_tampering_is_rejected(field, value):
    values, _ = derive(word_page())
    changed = deepcopy(values[0])
    changed[field] = value
    with pytest.raises(ValueError):
        validate_bank_value(changed)


def test_word_identity_source_scope_and_unsupported_unit_cannot_be_inferred():
    values, _ = derive(word_page())
    changed = deepcopy(values[0])
    changed["word_proof"]["pages"][0]["words"][0]["text"] = "伪造标题"
    with pytest.raises(ValueError, match="原词身份"):
        validate_bank_value(changed)
    changed = deepcopy(values[0])
    changed["word_proof"]["analysis_profile"]["source_sha256"] = "b" * 64
    with pytest.raises(ValueError, match="同份原件"):
        validate_bank_value(changed)
    changed = deepcopy(values[0])
    changed["word_proof"]["schema_version"] = "four-column-word-dimensions-v1"
    with pytest.raises(ValueError, match="百万元"):
        DimensionValue.model_validate(changed)


def test_industrial_disclosure_and_broker_forecast_never_enter_bank_capture(monkeypatch):
    from viewpoint_archive import financial_bank_statements as module
    monkeypatch.setattr(module, "capture_words", lambda *args, **kwargs: pytest.fail("不应捕获非银行原件"))
    for kind, company, text in (("disclosure", "工业公司", "公司营业收入120，应收客户款项20。"),
                                ("report", "示例银行", "预测：合并资产负债表 贷款和垫款10 客户存款20")):
        pages = [Page(number=1, status="text", text=text)]
        doc = Document(id="source", sha256=SHA, text_sha256=text_digest(pages), pages=pages, parser="test",
            acquired_at="test", meta=DocumentMeta(company=company, institution="测试", title="报告", kind=kind,
                published_at=date(2026, 8, 28)))
        assert prepare_bank_dimensions(Path("unused.pdf"), doc, "600001-2026H1", SHA) == ([], [], ())


def test_bank_native_values_reach_real_boundvalue_analysis_with_original_unit():
    from types import SimpleNamespace
    from viewpoint_archive.analysis_workflow import _analyze_prepared_dimensions
    from viewpoint_archive.financial_dimensions import FinancialDimensions

    values, _ = derive(word_page())
    dimensions = FinancialDimensions(filing_id="600001-2026H1", pdf_sha256=SHA,
        rules_sha256="b" * 64, values=tuple(DimensionValue.model_validate(value) for value in values))
    row = {"dimensions": dimensions.model_dump(mode="json"), "intake_id": "isolated-bank",
           "filing_id": "600001-2026H1", "reading": {"blocks": 2}}
    result = _analyze_prepared_dimensions(row, SimpleNamespace(sha256=SHA, id="bank"))
    revenue = next(r for r in result["comparisons"] if r["metric"] == "revenue")
    assert revenue["result"]["status"] == "calculated"
    assert Decimal(revenue["current"]["amount_cny"]) == 120000000
    assert revenue["current"]["raw_value"] == "120" and revenue["current"]["scale"] == "百万元"


def cash_page(number, *, continuation=False, footer=True, shift=0, year=2026, parent=False):
    words = []
    def add(text, x0, y, x1):
        data = dict(page=number, ordinal=len(words), text=text, bbox=(float(x0), float(y), float(x1), float(y + 10)),
            upright=True, direction="ltr")
        words.append(SourceWord(id=_word_id(SHA, _recipe(), data), **data))
    if not continuation or parent:
        add("未经审计公司现金流量表" if parent else "未经审计合并现金流量表", 35, 35, 260)
        add("（除特别注明外，货币单位均以人民币百万元列示）", 35, 55, 310)
    add("截至6月30日止6个月期间", 300, 80, 510)
    add("项目", 35, 105, 65)
    add("附注", 240, 105, 265)
    for lane, right in enumerate((415 + shift, 505 + shift)):
        add(f"{year - lane}年", right - 35, 105, right)
    add("三、筹资活动产生的现金流量" if continuation else "一、经营活动产生的现金流量", 35, 125, 210)
    rows = (("筹资活动产生的现金流量净额", ("30", "25")),
            ("四、汇率变动对现金及现金等价物的影响额", ("(5)", "(3)")),
            ("五、现金及现金等价物净增加／（减少）额", ("(5)", "2"))) if continuation else (
                ("经营活动产生的现金流量净额", ("120", "100")),
                ("投资活动产生的现金流量净额", ("(150)", "(120)")))
    for index, (label, amounts) in enumerate(rows):
        add(label, 35, 145 + 20 * index, 230)
        for lane, amount in enumerate(amounts):
            right = (415, 505)[lane] + shift
            add(amount, right - 35, 145 + 20 * index, right)
    if footer:
        add("附注为财务报表的组成部分", 35, 230, 220)
    return WordPage(physical_page=number, width=620, height=800, rotation=0, words=tuple(words))


def test_adjacent_cash_continuation_keeps_start_scope_and_signed_originals():
    pages = {7: cash_page(7), 8: cash_page(8, continuation=True)}
    values, refused = _derive_statement(pages, _recipe(), SHA, "600001-2026H1", profile(), 7)
    assert not refused and len(values) == 10
    current = {v["metric"]: v for v in values if v["end"] == "2026-06-30"}
    assert Decimal(current["cash_net_change"]["amount_cny"]) == -5000000
    assert current["cash_net_change"]["word_proof"]["statement_start_page"] == 7
    assert [p["physical_page"] for p in current["cash_net_change"]["word_proof"]["pages"]] == [7, 8]
    for value in values:
        DimensionValue.model_validate(value)


@pytest.mark.parametrize("changes", [{"footer": False}, {"shift": 8}, {"year": 2025}, {"parent": True}])
def test_incomplete_changed_period_shifted_lanes_and_parent_next_page_are_not_inherited(changes):
    pages = {7: cash_page(7), 8: cash_page(8, continuation=True, **changes)}
    values, _ = _derive_statement(pages, _recipe(), SHA, "600001-2026H1", profile(), 7)
    assert {v["metric"] for v in values} == {"operating_cash_flow", "investing_cash_flow"}


def test_missing_statement_footer_never_establishes_any_primary_cell():
    with pytest.raises(ValueError, match="页尾边界"):
        _derive_statement({7: cash_page(7, footer=False)}, _recipe(), SHA, "600001-2026H1", profile(), 7)


@pytest.mark.parametrize("text,y,x0,x1", [
    ("同业比较：甲银行财务报表", 15, 35, 260),
    ("预测", 119, 380, 410), ("经重述", 119, 380, 410),
    ("币种：港元", 68, 35, 110), ("货币单位均以美元列示", 68, 35, 230),
    ("本表数据为调整后", 195, 35, 220),
])
def test_whole_statement_frame_rejects_peer_forecast_adjustment_and_currency_competition(text, y, x0, x1):
    with pytest.raises(ValueError):
        derive(with_line(word_page(), text, y, x0, x1))


def test_genuine_provision_account_and_peer_on_other_page_do_not_poison_primary_frame():
    page = with_line(word_page(), "预计负债", 195, 35, 95)
    # An unrelated physical page is not inspected as this income statement.
    unrelated = with_line(word_page(number=9), "同业比较：甲银行", 15)
    values, refused = _derive_statement({7: page, 9: unrelated}, _recipe(), SHA, "600001-2026H1", profile(), 7)
    assert not refused and len(values) == 6
    for value in values:
        DimensionValue.model_validate(value)
        assert all(p["physical_page"] == 7 for p in value["word_proof"]["pages"])
        assert any(w["text"] == "预计负债" for w in value["word_proof"]["pages"][0]["words"])


def test_proof_preserves_non_target_frame_and_cannot_delete_it_or_use_retired_marker():
    values, _ = derive(with_line(word_page(), "非目标原表说明", 195))
    changed = deepcopy(values[0])
    words = changed["word_proof"]["pages"][0]["words"]
    index = next(i for i, w in enumerate(words) if w["text"] == "净利润")
    words.pop(index)
    with pytest.raises(ValueError, match="完整原词frame"):
        validate_bank_value(changed)
    changed = deepcopy(values[0])
    changed["word_proof"]["schema_version"] = "bank-primary-word-dimensions-v1"
    with pytest.raises(ValueError, match="百万元"):
        DimensionValue.model_validate(changed)


def test_continuation_with_new_qualifier_is_not_certified():
    page = with_line(cash_page(8, continuation=True), "经重述", 113, 380, 410)
    values, refused = _derive_statement({7: cash_page(7), 8: page}, _recipe(), SHA, "600001-2026H1", profile(), 7)
    assert refused and all(v["word_proof"]["target_page"] == 7 for v in values)


def test_split_native_words_do_not_hide_an_explicit_adjustment_flag():
    page = with_line(word_page(), "经", 119, 380, 390)
    page = with_line(page, "重述", 119, 394, 414)
    with pytest.raises(ValueError, match="列限定"):
        derive(page)


@pytest.mark.parametrize("name,filing,sha,expected,period", [
    ("annual", "600036-2025FY", "abe612a273468072b176dd51ea460c1e1596f8ca729cbc6db3fa28ba9a57ea79",
     {"total_assets": "13070523", "total_liabilities": "11789624", "total_equity": "1280899",
      "parent_equity": "1272875", "revenue": "337532", "parent_profit": "150181",
      "consolidated_net_profit": "151126", "operating_cash_flow": "451457", "cash_net_change": "-46705"}, date(2025, 12, 31)),
    ("H1", "600036-2026H1", "c7e68aeca3c8ec331ce7ecfde5faee9d97fa74e302944bf0e7141b154f9704a4",
     {"total_assets": "13785280", "total_liabilities": "12431979", "total_equity": "1353301",
      "parent_equity": "1345033", "revenue": "178181", "parent_profit": "76445",
      "consolidated_net_profit": "76919", "operating_cash_flow": "304611", "cash_net_change": "129920"}, date(2026, 6, 30)),
])
def test_actual_bank_three_statements_and_continuations_are_source_bound(name, filing, sha, expected, period):
    import pdfplumber

    root = Path(__file__).resolve().parents[1]
    paths = {"annual": root / "tmp/three-new-company-cycles-20261021/cycle3-source/upload-originals/招商银行2025年年度报告.pdf",
             "H1": root / "tmp/three-new-company-cycles-20261021/income-real-preparation/original-copy.pdf"}
    path = paths[name]
    if not path.exists():
        pytest.skip("独立真实银行原件未随测试包提供")
    numbers = tuple(range(127, 139)) if name == "annual" else tuple(range(84, 96))
    with pdfplumber.open(path) as pdf:
        pages = [Page(number=n, status="text", text=pdf.pages[n - 1].extract_text() or "") for n in numbers]
    doc = Document(id="bank-source", sha256=sha, text_sha256=text_digest(pages), pages=pages,
        parser="independent-primary-pages", acquired_at="test", meta=DocumentMeta(company="招商银行股份有限公司",
            institution="公司公告", title="2025年年度报告" if name == "annual" else "2026年半年度报告",
            kind="disclosure", published_at=date(2026, 3, 28) if name == "annual" else date(2026, 8, 29)))
    values, refused, attempted = prepare_bank_dimensions(path, doc, filing, sha)
    assert not refused and attempted == numbers
    checked = [DimensionValue.model_validate(value) for value in values]
    current = {v.metric: v for v in checked if v.scope == "consolidated" and v.end == period}
    for metric, amount in expected.items():
        assert current[metric].amount_cny == Decimal(amount) * 1000000
        assert current[metric].evidence[0].physical_page in numbers
        assert current[metric].row.kind == "word_witness"
    assert current["total_equity"].word_proof["target_page"] == numbers[1]
    assert current["total_equity"].word_proof["statement_start_page"] == numbers[0]
    assert current["cash_net_change"].word_proof["target_page"] == numbers[9]
    parent_revenue = next(v for v in checked if v.scope == "parent" and v.metric == "revenue" and v.end == period)
    assert parent_revenue.amount_cny == Decimal("299392000000" if name == "annual" else "156551000000")
    assert parent_revenue.amount_cny != current["revenue"].amount_cny
    verify_bank_dimensions(path, doc, filing, sha, checked)
