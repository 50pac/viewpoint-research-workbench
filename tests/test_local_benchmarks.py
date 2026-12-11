"""Deterministic local compute benchmarks (compatible with pytest-benchmark when installed)."""
from __future__ import annotations

from datetime import date
from time import perf_counter

import pytest

from viewpoint_archive.broker_review import build_broker_review
from viewpoint_archive.material_coverage import summarize_three_checklists
from viewpoint_archive.two_year_catalog import parse_local_catalog_rows


def _run_bench(request, fn, *args, **kwargs):
    """Use pytest-benchmark if installed; otherwise execute cleanly with a timing assertion."""
    if "benchmark" in request.fixturenames:
        return request.getfixturevalue("benchmark")(fn, *args, **kwargs)
    started = perf_counter()
    result = fn(*args, **kwargs)
    elapsed = perf_counter() - started
    assert elapsed < 5.0
    return result


@pytest.fixture
def sample_coverage_rows():
    rows = []
    for year in (2025, 2026):
        for period, day in (("一季度报告", f"{year}-04-28"), ("半年度报告", f"{year}-08-27"), ("三季度报告", f"{year}-10-30")):
            rows.append({
                "kind": "disclosure",
                "value": {"id": f"d-{year}-{period}", "title": f"{year}年{period}", "kind": "disclosure", "published_at": day},
                "candidate": None,
                "published_at": day,
                "institution": "华工科技",
                "online": False,
                "downloaded": True,
            })
    for idx in range(60):
        month = (idx % 12) + 1
        rows.append({
            "kind": "report",
            "value": {"id": f"r-{idx}", "title": f"2025年报点评_{idx}", "kind": "report", "published_at": f"2026-{month:02d}-15"},
            "candidate": {"id": f"eastmoney:AP{idx}", "source_name": "东方财富研报中心（转载平台）", "source_url": ""},
            "published_at": f"2026-{month:02d}-15",
            "institution": f"机构{idx % 10}",
            "online": idx % 4 != 0,
            "downloaded": idx % 4 == 1,
        })
    return rows


def test_benchmark_three_checklists_reconciliation(request, sample_coverage_rows):
    out = _run_bench(
        request,
        summarize_three_checklists,
        sample_coverage_rows,
        start_date=date(2024, 12, 10),
        end_date=date(2026, 12, 9),
    )
    assert len(out["filings"]) >= 8
    assert len(out["missing_originals"]) == 45


def test_benchmark_wind_catalog_parsing(request):
    company = {"code": "000988", "name": "华工科技产业股份有限公司", "short_name": "华工科技", "exchange": "深交所"}
    raw_rows = [
        {"股票代码": "000988.SZ", "标题": f"2025年报点评_{i}", "发布日期": "2026-03-28", "研究机构": f"机构{i % 8}", "类型": "研报"}
        for i in range(120)
    ]
    candidates, warnings = _run_bench(
        request,
        parse_local_catalog_rows,
        raw_rows,
        company,
        start_date=date(2024, 12, 10),
        end_date=date(2026, 12, 9),
    )
    assert len(candidates) == 120
    assert not warnings


def test_benchmark_broker_review_aggregation(request):
    obs = [
        {
            "company": "华工科技",
            "institution": f"券商{i % 4}",
            "metric": "营业收入",
            "subject": "公司整体",
            "period": "2026FY",
            "nature": "forecast",
            "measure": "amount",
            "value": str(220 + i),
            "unit": "亿元",
            "published_at": f"2026-0{(i % 6) + 3}-15",
            "document_id": f"doc-{i}",
            "title": "2025年报点评",
            "statement": f"预计2026年营收{220 + i}亿元",
            "quote": {"document_id": f"doc-{i}", "page": 1, "start": 0, "end": 12, "text": f"预计营收{220 + i}亿元"},
        }
        for i in range(24)
    ]
    snapshot = {"research_synthesis": {"observations": obs}}
    timeline, peers = _run_bench(request, build_broker_review, snapshot)
    assert timeline or peers
