"""Independent arithmetic and refusal cases for added financial relationships."""
from copy import deepcopy
from decimal import Decimal

import pytest
from test_financial_dimensions import report
from test_financial_interpretation import bundle, by_key

from viewpoint_archive.financial_interpretation import build_financial_interpretation


def with_recurring_profit(data, *, current="60", prior="60"):
    """Explicit synthetic bound-bundle cells; native binding is tested separately."""
    values = data["reports"][0]["dimensions"]["values"]
    for original in list(values):
        if original["metric"] != "parent_profit":
            continue
        cell = deepcopy(original)
        number = current if original["start"].startswith("2025") else prior
        cell.update(metric="parent_profit_ex_nonrecurring", statement="bound_bundle",
            observation_id="synthetic-recurring-" + original["start"], raw_value=number,
            original_decimal=number, amount_cny=number)
        for evidence in cell["evidence"]:
            if evidence["role"] == "value":
                evidence["exact_text"] = number
            if evidence["role"] == "label":
                evidence["exact_text"] = "归属于上市公司股东的扣除非经常性损益的净利润"
        values.append(cell)
    return data


def test_parent_and_recurring_growth_and_contribution_are_distinct(tmp_path):
    data = with_recurring_profit(bundle(report(tmp_path)))
    before = deepcopy(data)
    row = by_key(build_financial_interpretation(data))["parent_profit_quality"]
    assert data == before
    assert "归母增速20.00%" in row["conclusion"]
    assert "扣非增速0.00%" in row["conclusion"]
    assert "20.00%变为33.33%" in row["conclusion"]
    assert row["category"] == "confirmed_change"
    results = [Decimal(c["result"]) for c in row["calculations"]]
    assert results[:4] == [Decimal(30), Decimal(15), Decimal(20), Decimal(0)]
    assert len(row["inputs"]) == 4 and row["evidence"]


@pytest.mark.parametrize("base", ["0", "-10"])
def test_nonpositive_recurring_base_keeps_amounts_without_fake_growth(tmp_path, base):
    data = with_recurring_profit(bundle(report(tmp_path)), prior=base)
    row = by_key(build_financial_interpretation(data))["parent_profit_quality"]
    assert "基期非正" in row["conclusion"]
    assert not any("÷上年同期扣非" in c["formula"] for c in row["calculations"])


def test_mutated_recurring_cell_is_refused_without_losing_gross_margin(tmp_path):
    data = with_recurring_profit(bundle(report(tmp_path)))
    row = next(v for v in data["reports"][0]["dimensions"]["values"] if v["metric"] == "parent_profit_ex_nonrecurring")
    row["amount_cny"] = "999999"
    result = build_financial_interpretation(data)
    assert "parent_profit_quality" not in by_key(result)
    assert "gross_margin_relationship" in by_key(result)


def test_gross_margin_unchanged_is_a_level_fact_not_a_new_change(tmp_path):
    # 2025: (1000-600)/1000 == 2024: (900-540)/900.
    data = bundle(report(tmp_path, cost_row=("营业成本", "600", "540")))
    row = by_key(build_financial_interpretation(data))["gross_margin_relationship"]
    assert row["category"] == "verified_fact" and "保持不变" in row["conclusion"]
