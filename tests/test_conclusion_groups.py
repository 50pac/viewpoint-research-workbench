from copy import deepcopy

from test_research_review import report

from viewpoint_archive.analysis_planning import exact_alignment
from viewpoint_archive.conclusion_groups import classify_finding, group_results, model_usage
from viewpoint_archive.research_review import bind_forecast_finding, compare_report_forecasts


def forecast_finding(old_text="预计公司2025-2027年归母利润213/237/263亿。"):
    rows = compare_report_forecasts(report(old_text), report("预计公司2026-2028年归母利润206/226/246亿。", 2026))
    row = next(row for row in rows if row["year"] == "2026")
    finding = {"id": "f1", "kind": "uncertain", "number": {}, "evidence": []}
    for side in ("old", "new"):
        finding[side] = {"id": side, "statement": side,
            "claim": {"kind": "forecast", "subject": "公司整体", "metric": "归母净利润",
                "raw_metric": "归母利润", "measure": "amount", "period": "2026"},
            "verified_quote": row["candidates"][side][0]["quote"]}
    bind_forecast_finding(finding, rows)
    return finding, rows


def test_only_source_bound_same_year_exact_forecast_change_is_confirmed():
    finding, rows = forecast_finding()
    assert classify_finding(finding, rows)["category"] == "confirmed_change"
    assert "未来实现" in classify_finding(finding, rows)["scope"]
    for field, value in (("period", "2027"), ("measure", "growth_rate"), ("subject", "国内")):
        bad = deepcopy(finding)
        bad["old"]["claim"][field] = value
        assert classify_finding(bad, rows)["category"] == "possible_change"
    bad = deepcopy(finding)
    bad["reported_forecast_comparison"]["difference"] = "999"
    assert classify_finding(bad, rows)["category"] == "possible_change"


def test_qualified_and_pending_and_model_changed_without_proof_stay_possible():
    finding, rows = forecast_finding("预计公司2025-2027年归母利润213/237/263亿（均为预测下限）。")
    assert classify_finding(finding, rows)["category"] == "possible_change"
    finding, rows = forecast_finding()
    finding["review_status"] = "pending"
    assert classify_finding(finding, rows)["category"] == "possible_change"
    finding.pop("review_status")
    finding.pop("reported_forecast_comparison")
    finding["kind"] = "changed"
    assert classify_finding(finding, [])["category"] == "possible_change"


def test_groups_do_not_duplicate_forecasts_and_visuals_never_enter_confirmed():
    finding, rows = forecast_finding()
    groups = group_results({"findings": [finding], "forecast_comparisons": rows,
        "chart_review": {"observations": [{"chart_id": "c1", "reading": "上行", "scope": "待核"}]}})
    assert len(groups["confirmed_change"]) == 2
    assert sum(item["type"] == "chart" for item in groups["possible_change"]) == 1
    assert len(groups["possible_change"]) == 3
    assert not groups["unchanged"]


def test_canonical_alignment_normalizes_year_and_subject_but_not_account_names():
    def point(identifier, subject, period, raw="营业收入"):
        return {"id": identifier, "statement": identifier, "quantity": None, "claim": {
            "kind": "fact", "subject": subject, "period": period, "raw_metric": raw,
            "metric": "收入", "measure": "amount"}}
    assert len(exact_alignment([point("a", "国内", "2026")], [point("b", "中国区", "2026年")])) == 1
    assert exact_alignment([point("a", "国内", "2026", "营收")], [point("b", "中国区", "2026年")]) == []


def test_model_usage_distinguishes_cache_and_new_calls():
    assert model_usage({"model_new_attempts": 3, "budget_used": 7, "model_cache_hits": 2,
        "model_cache_tasks": ["select", "select"]}) == {
        "new_attempts": 3, "cache_reuses": 2, "cache_by_task": {"select": 2}}
