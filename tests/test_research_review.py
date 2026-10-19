"""Year binding, partial conflicts and historical evidence retrieval regressions."""
from datetime import date
from decimal import Decimal

import pytest
from test_archive import SyntheticProvider, finish, inputs

from viewpoint_archive.archive import RunArchive
from viewpoint_archive.corpus import search_for_claim
from viewpoint_archive.domain import Document, DocumentMeta, Page, VerifiedQuote, text_digest, verify_quote
from viewpoint_archive.exports import export_csv, export_json, export_pdf
from viewpoint_archive.research_review import (
    analysis_revision,
    bind_forecast_finding,
    classify_evidence,
    compare_report_forecasts,
    evidence_target,
    gap_for,
    retrieval_point,
)


def report(text, year=2025, kind="report", company="海尔智家"):
    pages = [Page(number=1, text=text, status="text")]
    return Document(id=f"doc-{year}", sha256="hash", text_sha256=text_digest(pages), pages=pages,
        parser="fixture", acquired_at="test", meta=DocumentMeta(company=company, institution="券商",
        title="报告", kind=kind, published_at=date(year, 11, 3)))


def test_all_common_target_years_bound_in_exact_original_order_and_exported():
    old = report("预计公司2025-2027 年归母利润213/237/263亿（前值212/234/257亿）。")
    new = report("预计公司2026-2028年归母利润 206/226/246 亿（前值为237/263/-亿）。", 2026)
    rows = compare_report_forecasts(old, new)
    assert [r["year"] for r in rows] == ["2025", "2026", "2027", "2028"]
    assert [r["status"] for r in rows] == ["one_sided", "reported_comparison", "reported_comparison", "one_sided"]
    for row, a, b in zip(rows[1:3], [237, 263], [206, 226], strict=True):
        assert Decimal(row["difference"]) == b - a
        assert Decimal(row["percent"]) == Decimal(b - a) / a * 100
        assert row["old"]["binding"]["index"] == int(row["year"]) - 2025
        for side, doc in (("old", old), ("new", new)):
            verify_quote(VerifiedQuote.model_validate(row[side]["quote"]), {doc.id: doc})
    assert "预测范围扩展" in rows[-1]["conclusion"]
    snapshot = {"forecast_comparisons": rows, "findings": [{"id": "f1", "kind": "uncertain",
                "quotes": [rows[1]["old"]["quote"]]}], "id": "fixture"}
    assert "237" in export_json(snapshot).decode()
    assert "-13.08%" in export_csv(snapshot).decode("utf-8-sig")
    assert export_pdf(snapshot).startswith(b"%PDF")


@pytest.mark.parametrize("text", [
    "预计公司2025-2027年归母利润213/237亿。",  # Length mismatch.
    "预计公司2027-2025年归母利润213/237/263亿。",  # Reversed years.
    "预计公司2025-2027年归母利润不低于213/237/263亿。",
    "预计公司2025-2027年归母利润约213/237/263亿。",
    "预计公司2025-2027年归母利润213/237/263亿元以上。",
    "预计公司2025-2027年归母利润213/237/263亿港元。",
    "预计公司2025-2027年归母利润213/237/263亿元左右。",
    "公司2025-2027年归母利润213/237/263亿。",  # No forecast marker.
    "预计公司2025-2027年扣非归母净利润213/237/263亿。",  # Different metric.
])
def test_unsupported_or_qualified_series_never_become_exact_values(text):
    rows = compare_report_forecasts(report(text), report("无预测", 2026))
    if any(word in text for word in ("不低于", "约", "以上", "左右")):
        assert rows and all(row["status"] == "qualified_forecast" for row in rows)
        assert all(row["difference"] is None and row["percent"] is None for row in rows)
        assert all(not value["comparable_as_point"] for row in rows for value in row["candidates"]["old"])
    else:
        assert rows == []


def test_competing_series_and_units_are_refused_and_negative_base_has_no_ordinary_rate():
    first = "预计公司2025-2026年归母利润0/-10亿。"
    a = report(first)
    b = report("预计公司2025-2026年归母利润10/-5亿。", 2026)
    rows = compare_report_forecasts(a, b)
    assert all(r["percent"] is None for r in rows)
    assert rows[1]["difference"] == "5"
    c = report(first + "预计公司2025-2026年归母利润100/200亿。")
    assert all(r["status"] == "ambiguous" for r in compare_report_forecasts(c, b))
    d = report("预计公司2025-2026年归母利润10/-5百万元。", 2026)
    assert all(r["status"] == "unit_mismatch" for r in compare_report_forecasts(a, d))
    # Identical repeated disclosures are not summed or treated as conflicts.
    assert compare_report_forecasts(report(first + first), b)[0]["old"]["value"] == "0"


def test_company_boundary_cannot_be_bypassed():
    with pytest.raises(ValueError):
        compare_report_forecasts(report(""), report("", 2026, company="另一公司"))


def test_forecast_finding_uses_bound_series_without_confusing_accounting_fact_verification():
    from copy import deepcopy

    from viewpoint_archive.analysis_planning import finding_conclusion
    from viewpoint_archive.exports import number_summary

    old = report("预计公司2025-2027年归母利润213/237/263亿。")
    new = report("预计公司2026-2028年归母利润206/226/246亿。", 2026)
    rows = compare_report_forecasts(old, new)
    row = rows[1]
    finding = {"kind": "uncertain", "number": {}, "evidence": [], "review_status": "unreviewed"}
    for side in ("old", "new"):
        finding[side] = {"claim": {"kind": "forecast", "subject": "公司整体", "metric": "归母净利润",
                                  "measure": "amount", "period": "2026"},
                         "verified_quote": row[side]["quote"]}
    original = deepcopy(finding)
    bind_forecast_finding(finding, rows)
    assert finding["kind"] == "changed"
    assert finding["number"]["status"] == "reported_forecast_comparison"
    assert "-13.08%" in finding_conclusion(finding)["comparison"]
    assert "未核实合并范围" in number_summary(finding["number"])
    for field, value in (("period", "2027"), ("subject", "中国区"), ("measure", "growth_rate")):
        bad = deepcopy(original)
        bad["old"]["claim"][field] = value
        bind_forecast_finding(bad, rows)
        assert "reported_forecast_comparison" not in bad
    unrelated = deepcopy(original)
    unrelated["old"]["verified_quote"]["start"] = 10000
    unrelated["old"]["verified_quote"]["end"] = 11000
    bind_forecast_finding(unrelated, rows)
    assert "reported_forecast_comparison" not in unrelated
    original["review_status"] = "pending"
    bind_forecast_finding(original, rows)
    assert "reported_forecast_comparison" not in original


def test_forecast_retrieval_searches_cost_reason_not_future_profit_without_mutating_claim():
    point = {"claim": {"kind": "forecast", "raw_metric": "归母利润", "period": "2026"},
             "quote": {"text": "考虑原材料成本上涨，下调2026年盈利预测"}}
    query = retrieval_point(point)
    assert query["claim"]["raw_metric"] == "毛利率" and query["claim"]["period"] is None
    assert point["claim"]["raw_metric"] == "归母利润" and point["claim"]["period"] == "2026"


def test_local_detail_conflict_does_not_negate_business_thesis_or_hide_true_fact_conflict():
    data = {"status": "conflicts", "explanation": "局部冲突：行业降幅3.1%与3.2%不同，不否定逆势增长。"}
    business = {"claim": {"kind": "business_judgment"}}
    result = classify_evidence(dict(data), business)
    assert result["status"] == "partial_conflict" and result["model_status"] == "conflicts"
    assert classify_evidence(dict(data), {"claim": {"kind": "fact"}})["status"] == "conflicts"
    assert classify_evidence({"status": "conflicts", "explanation": "直接列示额不同"}, business)["status"] == "conflicts"


def test_gap_directions_and_targets_distinguish_fact_forecast_and_risk():
    def point(kind):
        return {"claim": {"kind": kind, "period": "2025Q4", "raw_metric": "归母净利润"},
                "quote": {"text": "历史成本压力"}}
    evidence = {"side": "new", "status": "insufficient", "follow_up": []}
    assert "前三季度原格" in gap_for(point("fact"), evidence)["where"]
    assert "预测假设" in gap_for(point("forecast"), evidence)["missing"]
    assert "触发条件" in gap_for(point("risk"), evidence)["missing"]
    assert "不把风险提示当作已发生" in evidence_target(point("risk"))
    assert "历史经营理由" in evidence_target(point("forecast"))


def test_precision_retrieval_keeps_historical_cutoff_and_metric_specific_passage():
    early = report("2025年前三季度经营活动产生的现金流量净额174.91亿元。", 2025, "disclosure")
    future = report("2025年前三季度经营活动产生的现金流量净额999亿元。", 2026, "disclosure")
    point = {"claim": {"raw_metric": "经营性现金流量净额", "metric": "现金流", "subject": "公司整体",
                       "period": "20259M"}, "quote": {"text": "现金流表现良好"}}
    hits = search_for_claim([early, future], point, "海尔智家", date(2026, 1, 1))
    assert hits and all(h.quote.document_id == early.id for h in hits)
    assert "174.91" in hits[0].quote.text


def test_reanalysis_preserves_old_snapshot_and_links_new_task_with_current_rules(tmp_path):
    archive = RunArchive(tmp_path / "archive", SyntheticProvider())
    try:
        ids = inputs(archive, tmp_path)
        old = finish(archive, archive.submit(ids[0], ids[1], "old"))
        frozen = archive.read(old["id"])
        new_id = archive.reanalyze(old["id"], "reanalysis")
        new = finish(archive, new_id)
        assert new["status"] == "completed", new["errors"]
        assert archive.read(old["id"]) == frozen
        assert new["supersedes"] == old["id"] and new["parent"] is None
        assert new["analysis_revision"] == analysis_revision()
        assert new["research_summary"]["evidence_counts"]["supports"] == 2
    finally:
        archive.close()
