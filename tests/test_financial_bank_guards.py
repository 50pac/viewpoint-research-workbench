"""Synthetic source/amount fixtures; no issuer retrieval or production analyses."""
import copy

from test_financial_applicability import bank_document
from test_financial_operating_trends import filing

from viewpoint_archive.financial_applicability import build_financial_profile
from viewpoint_archive.financial_interpretation import build_financial_interpretation
from viewpoint_archive.financial_operating_trends import analyze_operating_trends


def with_bank_profile(raw):
    # The classifier's actual text/offset proof is exercised independently.
    # Here this synthetic Document and all amount cells share the fixture's
    # immutable declared source identity, with no real issuer or PDF claim.
    doc = bank_document().model_copy(update={"id": raw["document_id"], "sha256": raw["source_sha256"]})
    raw["analysis_profile"] = build_financial_profile(doc)
    return raw


def relationship_source():
    rows = []
    for metric, current, prior in (("revenue", 1000, 900), ("cost_of_sales", 600, 500),
        ("consolidated_net_profit", 100, 80), ("parent_profit", 90, 75),
        ("parent_profit_ex_nonrecurring", 85, 72), ("operating_cash_flow", -200, 100),
        ("cash_capex", 30, 25)):
        rows.extend([(metric, "2025-01-01", "2025-06-30", current),
                     (metric, "2024-01-01", "2024-06-30", prior)])
    for metric, beginning, ending in (("total_assets", 400, 500), ("total_equity", 240, 300),
        ("current_assets", 200, 260), ("current_liabilities", 110, 130),
        ("inventory", 60, 80), ("prepayments", 10, 20),
        ("trade_receivables", 40, 60), ("trade_payables", 50, 70)):
        rows.extend([(metric, "2024-12-31", "2024-12-31", beginning),
                     (metric, "2025-06-30", "2025-06-30", ending)])
    for metric, amount in (("investing_cash_flow", 20), ("financing_cash_flow", 100),
                          ("fx_cash_effect", -5), ("cash_net_change", -85)):
        rows.append((metric, "2025-01-01", "2025-06-30", amount))
    raw = filing(2025, "H1", rows)
    labels = {"operating_cash_flow": "经营活动产生的现金流量净额", "investing_cash_flow": "投资活动产生的现金流量净额",
              "financing_cash_flow": "筹资活动产生的现金流量净额", "fx_cash_effect": "汇率变动对现金及现金等价物的影响",
              "cash_net_change": "现金及现金等价物净增加额"}
    for value in raw["dimensions"]["values"]:
        if value["metric"] in labels:
            value["statement"] = "cash_flow"
            year = value["start"][:4]
            texts = {"label": labels[value["metric"]], "header": year + "年1—6月",
                     "period": year + "年1—6月", "scope": "合并现金流量表", "unit": "单位：元 币种：人民币"}
            for piece in value["evidence"]:
                if piece["role"] in texts:
                    piece["exact_text"] = texts[piece["role"]]
    return raw


def quarter_source():
    rows = []
    for year, amounts in ((2024, {"revenue": (400, 900), "parent_profit": (40, 90),
        "consolidated_net_profit": (50, 100), "operating_cash_flow": (100, 300), "cost_of_sales": (220, 500)}),
        (2025, {"revenue": (450, 1000), "parent_profit": (50, 120),
        "consolidated_net_profit": (60, 130), "operating_cash_flow": (-50, -150), "cost_of_sales": (260, 600)})):
        for metric, (q1, h1) in amounts.items():
            rows.extend([(metric, f"{year}-01-01", f"{year}-03-31", q1),
                         (metric, f"{year}-01-01", f"{year}-06-30", h1)])
    return filing(2025, "H1", rows)


def findings(result):
    return {row["key"]: row for row in result["conclusions"]}


def cards(result):
    return {row["key"]: row for row in result["cards"]}


def test_bank_keeps_valid_profit_and_cash_bridge_but_not_industrial_meanings():
    raw = with_bank_profile(relationship_source())
    frozen = copy.deepcopy(raw)
    result = build_financial_interpretation({"reports": [raw]})
    kept = findings(result)
    assert {"profit_relationship", "parent_profit_quality", "cash_movement_bridge"} <= kept.keys()
    assert kept["cash_movement_bridge"]["reconciliation"]["status"] == "matched"
    assert kept["cash_movement_bridge"]["reconciliation"]["computed_total_cny"] == "-85"
    assert kept["cash_movement_bridge"]["inputs"][0]["amount_cny"] == "-200"
    assert "银行经营现金流" in kept["cash_movement_bridge"]["business_meaning"]
    assert all(key not in kept for key in ("cash_profit_support", "cash_investment_cover", "gross_margin_relationship",
        "liquidity_composition", "trade_working_capital", "dupont_relationship"))
    assert all(row["status"] == "not_applicable" and not row["missing_evidence"] for row in result["not_applicable"])
    assert result["gaps"] == []
    assert raw == frozen


def test_industrial_and_legacy_sources_keep_existing_angles_and_mathematics():
    raw = relationship_source()
    raw["industry"] = "bank"  # A flag/name cannot silently suppress validation.
    result = build_financial_interpretation({"reports": [raw]})
    kept = findings(result)
    assert {"cash_profit_support", "gross_margin_relationship", "liquidity_composition"} <= kept.keys()
    assert "利润尚未形成" in kept["cash_profit_support"]["business_meaning"]
    assert result["not_applicable"] == []


def test_copied_bank_profile_cannot_disable_other_original_analysis():
    raw = with_bank_profile(relationship_source())
    raw["analysis_profile"]["source_sha256"] = "e" * 64
    kept = findings(build_financial_interpretation({"reports": [raw]}))
    assert "cash_profit_support" in kept and "gross_margin_relationship" in kept


def test_bank_cash_bridge_conflicts_and_real_missing_inputs_are_not_hidden():
    raw = with_bank_profile(relationship_source())
    for value in raw["dimensions"]["values"]:
        if value["metric"] == "cash_net_change":
            value.update(raw_value="-80", original_decimal="-80", amount_cny="-80")
            for piece in value["evidence"]:
                if piece["role"] == "value":
                    piece["exact_text"] = "-80"
    kept = findings(build_financial_interpretation({"reports": [raw]}))
    assert kept["cash_movement_bridge"]["status"] == "conflict"
    assert "未闭合" in kept["cash_movement_bridge"]["business_meaning"]
    raw["dimensions"]["values"] = [value for value in raw["dimensions"]["values"] if value["metric"] != "fx_cash_effect"]
    result = build_financial_interpretation({"reports": [raw]})
    assert "cash_movement_bridge" not in findings(result)
    assert any("汇率变动" in missing for gap in result["gaps"] for missing in gap["missing_evidence"])
    assert not any(item["key"] == "cash_movement_bridge" for item in result["not_applicable"])


def test_bank_quarterly_raw_cash_and_profit_survive_without_cash_quality_or_margin():
    raw = with_bank_profile(quarter_source())
    frozen = copy.deepcopy(raw)
    result = analyze_operating_trends([raw], "2025-09-01")
    kept = cards(result)
    assert {"ytd-parent_profit", "ytd-operating_cash_flow", "quarter-yoy-parent_profit", "quarter-yoy-operating_cash_flow",
            "quarter-profit-cash-direction"} <= kept.keys()
    assert "quarter-cash-quality" not in kept and "quarter-gross-margin" not in kept
    direction = kept["quarter-profit-cash-direction"]
    assert direction["calculations"][0]["result"] == "20"
    assert direction["calculations"][1]["result"] == "-300"
    assert "银行经营现金流" in direction["business_meaning"] and "应收、存货" not in direction["business_meaning"]
    assert not any(row["unit"] == "倍" for row in direction["calculations"])
    cash = next(row for row in result["quarterly_series"] if row["metric"] == "operating_cash_flow" and row["year"] == 2025 and row["quarter"] == 2)
    assert cash["amount_cny"] == "-100" and cash["derived"]
    assert {row["key"] for row in result["not_applicable"]} == {"quarter-cash-quality", "quarter-gross-margin"}
    assert not any("银行" in gap["reason"] and "缺少" in gap["reason"] for gap in result["gaps"])
    assert raw == frozen


def test_unclassified_history_keeps_original_quarter_cash_quality():
    result = analyze_operating_trends([quarter_source()], "2025-09-01")
    kept = cards(result)
    assert "quarter-cash-quality" in kept and "quarter-gross-margin" in kept
    assert "暂未得到同季现金支持" in kept["quarter-cash-quality"]["business_meaning"]
    assert result["not_applicable"] == []


def test_future_or_other_issuer_bank_profile_cannot_suppress_valid_source_rules():
    raw = quarter_source()
    late = with_bank_profile(filing(2025, "Q3", [("revenue", "2025-01-01", "2025-09-30", 1200)], published_at="2025-11-01"))
    result = analyze_operating_trends([raw, late], "2025-09-01")
    assert "quarter-cash-quality" in cards(result)
    foreign = with_bank_profile(filing(2025, "H1", [("revenue", "2025-01-01", "2025-06-30", 500)], company="600002"))
    mixed = analyze_operating_trends([raw, foreign], "2025-09-01")
    assert mixed["cards"] == mixed["not_applicable"] == []
    assert any("不同证券代码" in gap["reason"] for gap in mixed["gaps"])


def test_bank_numerical_tampering_remains_missing_not_industry_inapplicability():
    raw = with_bank_profile(relationship_source())
    for value in raw["dimensions"]["values"]:
        if value["metric"] == "consolidated_net_profit":
            value["amount_cny"] = "999999"
    result = build_financial_interpretation({"reports": [raw]})
    assert "profit_relationship" not in findings(result)
    assert any("原格未通过来源验证" in gap["affected_angles"][0]["reason"] for gap in result["gaps"])
    assert not any(row["key"] == "profit_relationship" for row in result["not_applicable"])
