"""Deterministic catalog regression cases. No HTTP requests, downloads or model calls."""
from datetime import date
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from viewpoint_archive import company_sources as sources

COMPANY = sources.Company("000333", "美的集团股份有限公司", "美的集团", "深交所")
START = date(2025, 1, 1)
END = date(2025, 8, 31)


def row(i, **changes):
    return {"stockCode": COMPANY.code, "infoCode": f"AP20250801{i:06}",
            "orgSName": "机构甲", "title": f"中报点评 {i}", "publishDate": "2025-08-01", **changes}


class ReportSearchTests(TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.discovery = sources.MaterialDiscovery(self.root, client=object())
        self.pages = []

    def search(self, responses, *, end=END, **kwargs):
        def lookup(client, method, url, *, params, **options):
            self.assertEqual((method, url), ("GET", sources.REPORTS_URL))
            self.assertEqual(params["code"], COMPANY.code)
            self.assertEqual((params["beginTime"], params["endTime"]), (str(START), str(end)))
            page = params["pageNo"]
            self.pages.append(page)
            response = responses[page]
            if isinstance(response, Exception):
                raise response
            return {"pageNo": page, **response}

        with patch.object(sources, "_query_json", side_effect=lookup):
            result = self.discovery.search(COMPANY, kind="report", start_date=START,
                                           end_date=END, cutoff=end, **kwargs)
        self.assertFalse(list(self.root.rglob("*.pdf")))
        return result

    def test_refills_after_duplicates_and_foreign_rows_at_ui_limit(self):
        rows = [row(i) for i in range(202)]
        rows[49] = rows[50]
        rows[99] = row(99, stockCode="600519")
        result = self.search({i // 50 + 1: {"hits": 202, "data": rows[i:i + 50]}
                              for i in range(0, 202, 50)}, limit=200)
        self.assertEqual(self.pages, [1, 2, 3, 4, 5])
        self.assertEqual(len({r.id for r in result.candidates}), 200)
        self.assertTrue(all(r.code == COMPANY.code for r in result.candidates))
        self.assertIn("重复编号 1 条", "".join(result.warnings))

    def test_short_pages_use_declared_total_page_and_keep_pairing(self):
        result = self.search({
            1: {"hits": 3, "data": [row(1), row(2, orgSName="机构乙")], "TotalPage": "2"},
            2: {"hits": 3, "data": [row(3, publishDate="2025-07-09")], "TotalPage": 2},
        }, limit=200)
        self.assertEqual(self.pages, [1, 2])
        self.assertEqual(len(result.candidates), 3)
        current = next(r for r in result.candidates if r.title == "中报点评 1")
        self.assertEqual(current.recommended_pair_id, "eastmoney:" + row(3)["infoCode"])
        self.assertIsNone(current.fulltext_available)
        self.assertEqual(current.download_url, "")

    def test_invalid_rows_do_not_erase_valid_reports_or_bypass_cutoff(self):
        rows = [None, row(1, publishDate="no date"), row(2, infoCode="bad"), row(3, title=""),
                row(4, publishDate="2025-08-10"), row(5, orgSName=" ", orgName="机构丙"),
                row(6, title={"malformed": True}), row(7, orgSName=["机构丁"])]
        result = self.search({1: {"hits": len(rows), "data": rows}}, end=date(2025, 8, 1))
        self.assertEqual([r.institution for r in result.candidates], ["机构丙"])
        self.assertIn("日期超出范围", "".join(result.warnings))
        self.assertIn("1 份独立候选", "".join(result.warnings))

    def test_short_first_page_without_page_count_still_paginates(self):
        result = self.search({1: {"hits": 3, "data": [row(1), row(2)]},
                              2: {"hits": 3, "data": [row(3)]}})
        self.assertEqual(self.pages, [1, 2])
        self.assertEqual(len(result.candidates), 3)

    def test_conflicting_id_not_chosen_and_same_title_other_institution_retained(self):
        rows = [row(1), row(1, orgSName="另一家"), row(1), row(2), row(3, title="中报点评 2", orgSName="机构乙")]
        result = self.search({1: {"hits": len(rows), "data": rows}})
        self.assertEqual({r.id for r in result.candidates}, {"eastmoney:" + row(i)["infoCode"] for i in (2, 3)})
        self.assertIn("冲突", "".join(result.warnings))

    def test_interruption_retains_first_page_and_binds_resume_to_query_scope(self):
        result = self.search({1: {"hits": 3, "data": [row(1), row(1)]},
                              2: sources.SourceLookupError("临时异常")}, limit=2)
        self.assertEqual(len(result.candidates), 1)
        self.assertEqual(result.resume_state["next_page"], 2)
        resumed = self.search({2: {"hits": 3, "data": [row(2)]}}, limit=2, resume_from=result.resume_state)
        self.assertEqual(self.pages, [1, 2, 2])
        self.assertEqual(len(resumed.candidates), 2)
        self.assertIn("重复编号", "".join(resumed.warnings))
        self.assertIsNone(resumed.resume_state)
        earlier = self.search({1: {"hits": 0, "data": []}}, end=date(2025, 7, 31),
                              limit=2, resume_from=result.resume_state)
        self.assertEqual(self.pages[-1], 1)
        self.assertEqual(earlier.candidates, [])
        self.assertIn("重新从首页", "".join(earlier.warnings))

    def test_unchanged_clean_catalog_has_no_warning(self):
        result = self.search({1: {"hits": 2, "data": [row(1), row(2)]}})
        self.assertEqual(len(result.candidates), 2)
        self.assertEqual(result.warnings, [])
        self.assertEqual(self.pages, [1])

    def test_invalid_first_page_envelope_fails_explicitly(self):
        with self.assertRaisesRegex(sources.SourceLookupError, "格式变化"):
            self.search({1: {"data": []}})

    def test_stalled_upstream_has_bounded_requests_and_never_claims_full_coverage(self):
        result = self.search({page: {"hits": 30000, "data": [row(1)]}
                              for page in range(1, sources._REPORT_PAGE_LIMIT + 1)}, limit=200)
        self.assertEqual(len(result.candidates), 1)
        self.assertEqual(len(self.pages), sources._REPORT_PAGE_LIMIT)
        self.assertIn("页上限", "".join(result.warnings))
        self.assertNotIn("展示最新", "".join(result.warnings))
