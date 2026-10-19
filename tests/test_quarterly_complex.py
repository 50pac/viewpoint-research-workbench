"""Adversarial native 13-slot quarterly grids and split cash-flow labels.

Fixtures use content-derived PDF evidence identities, not user PDF paths. They
exercise semantic table rules after the evidence geometry itself is validated.
"""
from __future__ import annotations

from decimal import Decimal

import pytest

from viewpoint_archive._financial_pdf import (
    CapturedPage,
    PdfEvidence,
    Table,
    _identity,
    _recipe,
    _region,
    _validate_evidence,
)
from viewpoint_archive.quarterly_facts import derive_quarterly

_DIGEST = "d" * 64
_LANES = ((40, 220), (220, 310), (310, 400), (400, 490), (490, 580))
_SLOTS = (0, 1, 4, 7, 10)
_HEADS = (2, 5, 8, 11)
_NAMES = ("第一季度", "第二季度", "第三季度", "第四季度")
_MONTHS = ("（1-3月份）", "（4-6月份）", "（7-9月份）", "（10-12月份）")
_LABELS = ("营业收入", "归属于上市公司股东的净利润",
           "归属于上市公司股东的扣除非经常性损益后的净利润", "经营活动产生的")


def complex_evidence(*, names_order=(0, 1, 2, 3), months_order=(0, 1, 2, 3),
                     header_shift=0, data_shift=0, misplaced_slot=False, extra_header=False,
                     continuation_shift=0, continuation_label="现金流量净额", continuation_value="",
                     q4_cash="25", main_label=None, seam="", include_continuation=True):
    recipe = _recipe()

    def line(page, text, bbox):
        return _region(_DIGEST, recipe, physical_page=page, bbox=tuple(map(float, bbox)), table_id=None, kind="line", exact_text=text)

    def table(page, bbox):
        return _identity("table", _DIGEST, recipe, {"physical_page": page, "bbox": tuple(map(float, bbox))})

    first_bbox = (40, 110, 580, 270)
    first_id = table(1, first_bbox)
    regions = [line(1, "样本股份有限公司2024年年度报告", (40, 35, 360, 48)),
               line(1, "九、2024年分季度主要财务数据", (40, 75, 400, 88)),
               line(1, "单位：元 币种：人民币", (40, 92, 300, 103))]

    def cell(page, table_id, text, box, bucket):
        value = _region(_DIGEST, recipe, physical_page=page, bbox=tuple(map(float, box)),
                        table_id=table_id, kind="cell", exact_text=text)
        bucket.append(value)
        return value.id

    first_header = [None] * 13
    second_header = [None] * 13
    first_header[0] = cell(1, first_id, "", (40, 110, 220, 130), regions)
    for q, slot in enumerate(_HEADS):
        left, right = _LANES[q + 1]
        first_header[slot] = cell(1, first_id, _NAMES[names_order[q]],
                                  (left + 8 + header_shift, 110, right - 8 + header_shift, 130), regions)
        second_header[slot] = cell(1, first_id, _MONTHS[months_order[q]],
                                   (left + 8, 130, right - 8, 150), regions)
    if extra_header:
        first_header[3] = cell(1, first_id, "调整后口径", (300, 110, 309, 130), regions)
    grid = [first_header, second_header]
    amounts = (("100", "110", "120", "90"), ("10", "11", "12", "5"),
               ("8", "9", "10", "4"), ("20", "22", "24", q4_cash))
    for row_number, (label, numbers) in enumerate(zip(_LABELS, amounts, strict=True)):
        row = [None] * 13
        top = 150 + row_number * 30
        if row_number == 3 and main_label is not None:
            label = main_label
        row[0] = cell(1, first_id, label, (40, top, 220, top + 30), regions)
        for quarter, text in enumerate(numbers):
            if text is None:
                continue
            left, right = _LANES[quarter + 1]
            shift = data_shift if row_number == 1 and quarter == 3 else 0
            slot = _SLOTS[quarter + 1]
            if misplaced_slot and row_number == 1 and quarter == 3:
                slot += 1
            row[slot] = cell(1, first_id, text, (left + shift, top, right + shift, top + 30), regions)
        grid.append(row)
    page1 = CapturedPage(physical_page=1, width=620, height=800, rotation=0, state="text",
        tables=(Table(id=first_id, physical_page=1, bbox=first_bbox, grid=tuple(tuple(r) for r in grid)),),
        regions=tuple(regions))
    pages = [page1]
    if include_continuation:
        second_bbox = (40 + continuation_shift, 80, 580 + continuation_shift, 110)
        second_id = table(2, second_bbox)
        regions2 = [line(2, "样本股份有限公司2024年年度报告", (40, 35, 360, 48))]
        if seam:
            regions2.append(line(2, seam, (40, 71, 580, 78)))
        row = [cell(2, second_id, continuation_label,
                    (40 + continuation_shift, 80, 220 + continuation_shift, 110), regions2)]
        for index, (left, right) in enumerate(_LANES[1:]):
            text = continuation_value if index == 3 else ""
            row.append(cell(2, second_id, text, (left + continuation_shift, 80, right + continuation_shift, 110), regions2))
        pages.append(CapturedPage(physical_page=2, width=620, height=800, rotation=0, state="text",
            tables=(Table(id=second_id, physical_page=2, bbox=second_bbox, grid=(tuple(row),)),), regions=tuple(regions2)))
    evidence = PdfEvidence(pdf_sha256=_DIGEST, recipe=recipe, pages=tuple(pages))
    _validate_evidence(evidence)
    return evidence


def result(**options):
    return derive_quarterly(complex_evidence(**options), "600690-2024FY")


def test_two_header_parts_keep_quarterly_amounts_and_source_roles():
    output = result()
    assert len(output["values"]) == 16 and output["refusals"] == []
    value = next(v for v in output["values"] if v["metric"] == "revenue" and v["quarter"] == 4)
    assert Decimal(value["amount_cny"]) == 90
    assert [p["exact_text"] for p in value["evidence"] if p["role"] == "header"] == ["第四季度", "（10-12月份）"]
    assert value["row"]["slot"] == 4


def test_split_cash_label_retains_main_page_amounts_and_both_label_fragments():
    output = result()
    cash = [v for v in output["values"] if v["metric"] == "operating_cash_flow"]
    assert [v["amount_cny"] for v in cash] == ["20", "22", "24", "25"]
    for value in cash:
        labels = [p for p in value["evidence"] if p["role"] == "label"]
        assert [p["exact_text"] for p in labels] == ["经营活动产生的", "现金流量净额"]
        assert value["row"]["label_ids"] == [p["id"] for p in labels]
        assert {p["physical_page"] for p in labels} == {1, 2}
        assert all(p["physical_page"] == 1 for p in value["evidence"] if p["role"] == "value")


@pytest.mark.parametrize("options", [
    {"names_order": (1, 0, 2, 3)}, {"months_order": (1, 0, 2, 3)},
    {"extra_header": True}, {"header_shift": 100}, {"misplaced_slot": True},
    {"continuation_shift": 3}, {"include_continuation": False},
    {"continuation_label": "投资活动现金流量净额"}, {"continuation_label": ""},
    {"continuation_value": "999"}, {"main_label": "投资活动产生的"},
    {"seam": "本表采用其他调整口径"},
])
def test_unordered_ambiguous_or_unrelated_composite_grids_are_refused(options):
    output = result(**options)
    assert not output["values"] and output["refusals"]


def test_blank_original_amount_is_not_filled_from_empty_continuation_cells():
    output = result(q4_cash=None)
    assert len(output["values"]) == 15
    assert not any(v["metric"] == "operating_cash_flow" and v["quarter"] == 4 for v in output["values"])
    assert output["refusals"] == [{"metric": "operating_cash_flow", "period": "2024Q4", "reason": "原格为blank，没有替换为零"}]


def test_continuation_amount_cannot_fill_a_blank_main_page_amount():
    output = result(q4_cash=None, continuation_value="999")
    assert not output["values"] and output["refusals"]


def test_later_data_row_geometry_shift_cannot_hide_behind_correct_slot_index():
    output = result(data_shift=4)
    assert not output["values"] and output["refusals"]
