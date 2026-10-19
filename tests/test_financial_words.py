from __future__ import annotations

import hashlib
import io
from decimal import Decimal
from pathlib import Path

import pytest
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.cidfonts import UnicodeCIDFont
from reportlab.pdfgen import canvas

from viewpoint_archive._financial_pdf import capture_pdf
from viewpoint_archive._financial_periods import PeriodPagePlan
from viewpoint_archive._financial_table_facts import derive_word_projection
from viewpoint_archive._financial_words import (
    WordCapture,
    capture_words,
    recover_word_rows,
    recovery_pages,
    semantic_view,
    validate_words,
)


def _sample(tmp_path, *, missing=False, extra=False, transition=None, split=False,
            grouped=False, unknown_header=False, title="2025年度合并及公司利润表",
            restated=False, dash=False, notes=False, close_footer=False, placement="body",
            duplicate_scope=False, displaced_values=False):
    stream = io.BytesIO()
    pdfmetrics.registerFont(UnicodeCIDFont("STSong-Light"))
    pdf = canvas.Canvas(stream, pagesize=(600, 800), invariant=1)
    pdf.setFont("STSong-Light", 9)
    pdf.drawString(60, 760, title)
    pdf.drawString(60, 740, "金额单位为人民币千元")
    anchors = (300, 380, 460, 540)
    pdf.drawString(60, 710, "项目")
    if notes:
        pdf.drawString(220, 710, "附注")
    years = (2025, 2024, 2025, 2025 if duplicate_scope else 2024)
    scopes = ("合并", "合并", "公司", "母公司" if duplicate_scope else "公司")
    for i, (x, year, scope) in enumerate(zip(anchors, years, scopes, strict=True)):
        pdf.drawRightString(x, 710, f"{year}年度" + ("某项目" if unknown_header and i == 0 else ""))
        pdf.drawRightString(x, 695, scope)
    if restated:
        pdf.drawRightString(380, 680, "(经重列)")
    for row, (y, label) in enumerate(((650, "一、营业总收入"), (625, "其中：营业收入"), (577, "净利润"))):
        pdf.drawString(60 if row < 2 else 90, y, label)
        if row == 2:
            pdf.drawString(80, 590, "归属于母公司股东的")
            if grouped:
                pdf.drawString(80, 584, "(二)按所有权归属分类")
        if row == 1 and notes:
            pdf.drawString(216, y, "十八(3)")
        for col, (x, value) in enumerate(zip(anchors, ("123,456", "11,000", "(503,753)", "90"), strict=True)):
            if missing and row == 1 and col == 1:
                continue
            if split and row == 1 and col == 2:
                pdf.drawRightString(x - 60, y, "(")
                pdf.drawRightString(x, y, "503,753)")
            else:
                pdf.drawRightString(x, y - (5 if displaced_values and row == 1 else 0),
                                    "-" if dash and row == 1 and col == 3 else value)
    if transition:
        pdf.drawString(60, {"body": 638, "prelude": 725, "before_title": 780}[placement], transition)
    if extra:
        pdf.drawString(60, 550, "其他项目")
        pdf.drawRightString(580, 550, "777")
    if close_footer:
        pdf.drawString(60, 42, "其他项目")
        pdf.drawRightString(300, 42, "80")
    pdf.drawCentredString(300, 25, "1")
    pdf.showPage()
    pdf.setFont("STSong-Light", 10)
    pdf.drawString(60, 760, "2、会计期间")
    pdf.drawString(60, 735, "会计年度自公历1月1日起至12月31日止。")
    pdf.save()
    path = tmp_path / "words.pdf"
    path.write_bytes(stream.getvalue())
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    original = capture_pdf(path, expected_sha256=digest, pages=(1, 2))
    words = capture_words(path, expected_sha256=digest, pages=recovery_pages(original))
    plan = PeriodPagePlan(attempted=(1, 2), discovered=(1, 2), omitted=(),
                          definition_candidates=(2,), omitted_definitions=())
    return path, original, words, plan


def test_full_page_words_and_wrapped_labels_project_without_rewriting_original(tmp_path):
    _, original, words, plan = _sample(tmp_path, restated=True)
    recovery, observations = derive_word_projection(original, words, plan)
    assert not recovery.refusals and len(observations) == 12
    assert all(o.meaning.state == "mechanically_bound" for o in observations)
    assert {o.base.original_decimal for o in observations} == {
        Decimal("123456"), Decimal("11000"), Decimal("-503753"), Decimal("90")}
    statement = recovery.statements[0]
    assert len(statement.rows[-1].label_word_ids) == 2
    assert statement.boundary_word_ids
    assert statement.inspected_word_ids == tuple(w.id for w in words.pages[0].words)
    assert statement.columns[1].adjustment_word_ids
    assert all(not c.adjustment_word_ids for i, c in enumerate(statement.columns) if i != 1)
    view = semantic_view(original, words, recovery)
    assert view.recipe != original.recipe
    for source, projected in zip(original.pages, view.pages, strict=True):
        assert all(r in projected.regions for r in source.regions)
        assert all(t in projected.tables for t in source.tables)
    assert WordCapture.model_validate_json(words.model_dump_json()) == words
    assert recover_word_rows(original, words) == recovery


def test_absent_middle_slot_keeps_later_columns_and_has_no_value_cell(tmp_path):
    _, original, words, plan = _sample(tmp_path, missing=True, dash=True)
    recovery, observations = derive_word_projection(original, words, plan)
    row = recovery.statements[0].rows[1]
    assert row.value_word_ids[1] is None
    index = {w.id: w for w in words.pages[0].words}
    assert tuple(index[i].text for i in row.value_word_ids[2:]) == ("(503,753)", "-")
    assert len(observations) == 11
    assert len([o for o in observations if o.base.value_state == "dash"]) == 1
    values = [o for o in observations if o.base.metric_candidate == "revenue"]
    assert len(values) == 3
    assert [o.base.original_decimal for o in values] == [Decimal("123456"), Decimal("-503753"), None]


@pytest.mark.parametrize("transition", ["单位：人民币元", "公司利润表", "以下为预测数据",
                                         "本表仅适用于子公司甲", "本表数据为示例", "本表仅限子公司甲",
                                         "本表适用于子公司甲", "本表限于子公司甲", "本表仅针对子公司甲",
                                         "本表只针对子公司甲", "以下为模拟数据"])
def test_body_context_switch_refuses_instead_of_borrowing_old_headers(tmp_path, transition):
    _, original, words, plan = _sample(tmp_path, transition=transition)
    recovery, observations = derive_word_projection(original, words, plan)
    assert observations == ()
    code = "body_context_boundary" if transition in {"单位：人民币元", "公司利润表"} else "statement_context_qualified"
    assert [r.code for r in recovery.refusals] == [code]


@pytest.mark.parametrize("placement", ["prelude", "before_title"])
@pytest.mark.parametrize("transition", ["以下为预测数据", "本表仅限子公司甲", "以下为模拟数据", "本表数据为示例"])
def test_full_page_qualifiers_cannot_hide_before_headers_or_title(tmp_path, placement, transition):
    _, original, words, plan = _sample(tmp_path, transition=transition, placement=placement)
    recovery, observations = derive_word_projection(original, words, plan)
    assert observations == ()
    assert [r.code for r in recovery.refusals] == ["statement_context_qualified"]
    assert recovery.refusals[0].inspected_word_ids == tuple(w.id for w in words.pages[0].words)


@pytest.mark.parametrize("option,code", [("extra", "unassigned_or_competing_value_lane"),
                                        ("split", "unknown_or_split_data_token"),
                                        ("grouped", "ambiguous_wrapped_target_label"),
                                        ("close_footer", "ambiguous_footer_boundary"),
                                        ("duplicate_scope", "duplicate_year_scope"),
                                        ("displaced_values", "unpaired_numeric_row"),
                                        ("unknown_header", "unknown_annual_header")])
def test_ambiguous_geometry_is_preserved_as_refusal(tmp_path, option, code):
    _, original, words, plan = _sample(tmp_path, **{option: True})
    recovery, observations = derive_word_projection(original, words, plan)
    assert observations == () and recovery.origins == ()
    assert [r.code for r in recovery.refusals] == [code]
    assert recovery.refusals[0].inspected_word_ids == tuple(w.id for w in words.pages[0].words)


def test_note_number_is_excluded_by_explicit_note_band(tmp_path):
    _, original, words, plan = _sample(tmp_path, notes=True)
    recovery, observations = derive_word_projection(original, words, plan)
    assert not recovery.refusals and len(observations) == 12
    note = next(w for w in words.pages[0].words if w.text == "十八(3)")
    assert note.id in recovery.statements[0].excluded_word_ids
    assert all(note.id not in row.value_word_ids for row in recovery.statements[0].rows)


def test_unknown_title_never_enters_eligible_word_subset(tmp_path):
    _, original, words, plan = _sample(tmp_path, title="2025年度预计合并及公司利润表")
    assert recovery_pages(original) == () and words.pages == ()
    recovery, observations = derive_word_projection(original, words, plan)
    assert recovery.statements == () and observations == ()


def test_words_validate_identity_full_page_set_and_recipe(tmp_path):
    path, original, words, _ = _sample(tmp_path)
    first = words.pages[0].words[0]
    changed = first.model_copy(update={"text": "伪造"})
    page = words.pages[0].model_copy(update={"words": (changed, *words.pages[0].words[1:])})
    with pytest.raises(ValueError, match="身份"):
        validate_words(original, words.model_copy(update={"pages": (page,)}))
    with pytest.raises(ValueError, match="整页"):
        validate_words(original, words.model_copy(update={"pages": ()}))
    with pytest.raises(ValueError, match="配方"):
        validate_words(original, words.model_copy(update={"recipe": words.recipe.model_copy(update={"settings_json": "{}"})}))
    with pytest.raises(ValueError, match="SHA256"):
        capture_words(path, expected_sha256="a" * 64, pages=(1,))
    with pytest.raises(ValueError, match="16"):
        capture_words(path, expected_sha256=original.pdf_sha256, pages=(1, 1))
    with pytest.raises(ValueError, match="越界"):
        capture_words(path, expected_sha256=original.pdf_sha256, pages=(3,))


@pytest.mark.parametrize("year,page,policy,expected", [
    (2024, 158, 166, ("409084266", "407149600", "38537237")),
    (2025, 135, 144, ("458502407", "456451731", "43945411")),
])
def test_real_annual_word_pages_recover_twelve_source_values(year, page, policy, expected):
    path = Path(f"data/longitudinal-20261015/financial/raw/000333-{year}FY.pdf")
    if not path.exists():
        pytest.skip("local original filing is not distributed with tests")
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    original = capture_pdf(path, expected_sha256=digest, pages=(page, policy))
    words = capture_words(path, expected_sha256=digest, pages=recovery_pages(original))
    plan = PeriodPagePlan(attempted=(page, policy), discovered=(page, policy), omitted=(),
                          definition_candidates=(policy,), omitted_definitions=())
    recovery, observations = derive_word_projection(original, words, plan)
    assert not recovery.refusals and len(observations) == 12
    assert all(o.meaning.state == "mechanically_bound" for o in observations)
    assert [o.base.original_decimal for o in observations[::4]] == list(map(Decimal, expected))
    assert all(len(row.value_word_ids) == 4 for row in recovery.statements[0].rows)
    assert len(recovery.statements[0].rows[-1].label_word_ids) == 2
    assert words == capture_words(path, expected_sha256=digest, pages=recovery_pages(original))
