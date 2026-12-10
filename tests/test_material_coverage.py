from viewpoint_archive.material_coverage import material_coverage


def entry(kind, title, published_at, *, online=False, downloaded=False, fulltext=None, institution="券商"):
    item = {"id": title, "title": title, "kind": kind, "published_at": published_at,
            "fulltext_available": fulltext}
    return {"kind": kind, "value": item, "candidate": item if online else None,
            "published_at": published_at, "institution": institution, "online": online, "downloaded": downloaded}


def test_coverage_counts_original_states_and_only_internal_filing_gaps():
    filings, reports = material_coverage([
        entry("disclosure", "2025年一季度报告", "2025-04-29"),
        entry("disclosure", "2025年半年报摘要", "2025-08-28", online=True, fulltext=False),
        entry("disclosure", "2025年三季度报告", "2025-10-30", online=True, downloaded=True),
        entry("report", "公司点评一", "2025-11-02"),
        entry("report", "公司点评二", "2025-11-03", online=True),
        entry("report", "公司点评三", "2025-11-03", online=True, institution="另一家券商"),
    ])
    assert [(row["报告期"], row["状态"]) for row in filings] == [
        ("2025Q1", "已有入库记录"), ("2025H1", "清单中缺期"), ("2025Q3", "待取证"),
    ]
    assert filings[-1]["已下载待核"] == 1
    by_institution = {row["机构"]: row for row in reports}
    assert by_institution["券商"] == {
        "公开日期所在季度": "2025 Q4", "机构": "券商", "已入库": 1, "已下载待核": 0, "目录待取": 1,
    }
    assert by_institution["另一家券商"]["目录待取"] == 1
