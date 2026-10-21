from copy import deepcopy

from viewpoint_archive.report_presentation import build_report_model
from viewpoint_archive.result_editorial import build_result_editorial, natural_text


def value(metric, period, amount, *, page=3, source="a"):
    return {"metric": metric, "amount_cny": amount, "currency": "CNY", "scope": "consolidated",
            "adjustment": "not_stated", "interval": {"start": period + "-01-01", "end": period + "-06-30"},
            "pdf_sha256": source, "evidence": [{"physical_page": page, "role": "value", "exact_text": amount,
                                                "bbox": [1, 2, 3, 4]}]}


def conclusion(metric="revenue", *, period="2026", amount="120", source="a", derived=False):
    return {"id": "financial-insight-ratio" if derived else "financial-" + metric, "title": metric,
            "category": "confirmed_change", "status": "calculated", "document_id": "d1", "pdf_sha256": source,
            "conclusion": f"{period}年{metric}由100变为{amount}。", "current_period": period + "H1",
            "values": [value(metric, str(int(period) - 1), "100", source=source), value(metric, period, amount, source=source)]}


def snapshot(rows):
    return {"id": "counting-test", "status": "completed", "company": {"code": "688981", "name": "测试公司"},
            "mode": "financial", "analysis_spec": {"financial_document_ids": ["d1"]},
            "sources": {"d1": {"title": "2026年半年度报告", "sha256": "a", "format": "pdf", "company": "测试公司"}},
            "financial_result": {"reports": [{"filing_id": "688981-2026H1"}], "conclusions": rows}}


def test_alias_and_independent_corroboration_count_as_one_without_losing_evidence():
    sample = snapshot([conclusion(), conclusion("total_revenue"), conclusion(source="b")])
    before = deepcopy(sample)
    result = build_result_editorial(sample)
    assert result["finding_counts"]["core_total"] == 1
    assert result["finding_counts"]["duplicate_corroborations"] == 2
    item = result["core_findings"][0]
    assert len(item["related_refs"]) == 3 and len(item["evidence_fingerprints"]) == 2
    assert sample == before
    assert len(build_report_model(sample)["sections"][0]["rows"]) == 3


def test_cross_original_comparison_displays_both_periods_without_changing_counting_target():
    row = conclusion("cash")
    row.pop("current_period")
    row["values"] = [{"metric": "cash", "start": f"{year}-03-31", "end": f"{year}-03-31",
                       "amount_cny": amount, "pdf_sha256": source, "currency": "CNY"}
                      for year, amount, source in (("2025", "9588018023.85", "old"), ("2026", "8346855665.28", "a"))]
    row["comparison"] = dict(zip(("old", "new"), deepcopy(row["values"]), strict=True))
    sample = snapshot([row])
    before = deepcopy(sample)
    result = build_result_editorial(sample)
    assert "上期：2025-03-31；本期：2026-03-31" == result["core_findings"][0]["period"]
    assert result["core_findings"][0]["target_scope"] == "historical"  # target filing is H1
    assert sample == before
    row["comparison"]["old"]["pdf_sha256"] = "a"
    same_report = build_result_editorial(snapshot([row]))["core_findings"][0]["period"]
    assert same_report == "2026-03-31 至 2026-03-31"


def test_single_quarter_derivation_is_not_relabelled_as_its_cumulative_input_period():
    row = conclusion("quarter-profit-cash-direction")
    row.update(fact_type="financial_operating_context", current_period="2026年4—6月")
    sample = snapshot([row])
    before = deepcopy(sample)
    item = build_result_editorial(sample)["core_findings"][0]
    assert item["period"] == "2026年4—6月" and item["target_scope"] == "derived"
    assert sample == before
    # An inconsistent declaration cannot displace the actual source endpoint.
    row["current_period"] = "2027年4—6月"
    assert "2026-06-30" in build_result_editorial(snapshot([row]))["core_findings"][0]["period"]


def test_legacy_non_mapping_comparison_does_not_change_period_or_raise():
    baseline = build_result_editorial(snapshot([conclusion()]))["core_findings"][0]["period"]
    for legacy in ("原文比较", ["old", "new"], {"old": "旧侧记录", "new": []}):
        row = conclusion()
        row["comparison"] = legacy
        assert build_result_editorial(snapshot([row]))["core_findings"][0]["period"] == baseline


def test_different_metrics_periods_values_currency_and_relationships_never_merge():
    rows = [conclusion(), conclusion("parent_profit"), conclusion(period="2025"), conclusion(amount="121"), conclusion(derived=True)]
    foreign = conclusion()
    foreign["values"][1]["currency"] = "USD"
    rows.append(foreign)
    result = build_result_editorial(snapshot(rows))
    counts = result["finding_counts"]
    assert counts["core_total"] == 4 and counts["historical"] == 1 and counts["derived"] == 1
    assert counts["duplicate_corroborations"] == 0
    assert counts["target_period"] == "2026H1"


def test_unknown_period_or_pending_category_is_never_counted_as_a_current_core_fact():
    missing = conclusion()
    missing.pop("current_period")
    missing.pop("values")
    pending = conclusion("parent_profit")
    pending["category"] = "possible_change"
    result = build_result_editorial(snapshot([missing, pending]))
    assert result["finding_counts"]["core_total"] == 0
    assert result["finding_counts"]["unresolved"] == 2


def test_display_only_financial_gaps_and_exact_amounts_are_natural_language():
    raw = "current_liabilities:end；trade_payables:begin；cash_equivalents:flow；current_interest_bearing_debt:end；purchases:flow；增加6.287066E+9元。"
    text = natural_text(raw)
    assert all(term not in text for term in (":end", ":begin", ":flow", "current_interest_bearing_debt", "purchases", "E+9"))
    assert "6,287,066,000元" in text and "期末" in text and "采购额" in text
    assert natural_text(raw, source_quote=True) == raw


def test_old_derived_quarter_is_historical_and_does_not_inflate_current_relationships():
    sample = snapshot([conclusion(), conclusion(period="2024", derived=True)])
    counts = build_result_editorial(sample)["finding_counts"]
    assert counts["core_total"] == 1 and counts["historical"] == 1 and counts["derived"] == 0


def test_historical_chart_support_stays_history_even_at_latest_filing_endpoint():
    sample = snapshot([conclusion()])
    sample["financial_result"]["conclusions"][0]["fact_type"] = "historical_chart_support"
    counts = build_result_editorial(sample)["finding_counts"]
    assert counts["core_total"] == 0 and counts["historical"] == 1


def test_chinese_half_year_relationships_do_not_treat_the_old_report_as_current():
    sample = snapshot([conclusion()])
    sample["financial_interpretation"] = {"conclusions": [
        {"id": "old", "title": "扣非利润关系", "category": "confirmed_change", "period": "2025年1—6月",
         "conclusion": "旧期扣非增速47.76%。", "business_meaning": "仅适用该历史期间。"},
        {"id": "new", "title": "扣非利润关系", "category": "confirmed_change", "period": "2026年1—6月",
         "conclusion": "本期归母增速94.16%，扣非增速57.25%。", "business_meaning": "两者增速需区分。"}]}
    result = build_result_editorial(sample)
    counts = result["finding_counts"]
    assert counts["historical"] == 1 and counts["derived"] == 1
    assert next(item for item in result["core_findings"] if item["text"].startswith("旧期"))["is_historical"]
