"""Fixed sample, source and numeric checks. No model or network calls."""
import copy
import importlib.util
import json
import unittest
from decimal import Decimal
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("build_course", ROOT / "scripts/build_course.py")
builder = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(builder)


class TestOfflineCase(unittest.TestCase):
    def test_reader_is_reproducible(self):
        reader = (ROOT / "DeepCheck.html").read_text(encoding="utf-8")
        self.assertEqual(reader, builder.build())
        for mark in ("<script src=", "__CASE_PAYLOAD__", "__CUTOFF__", "fetch("):
            self.assertNotIn(mark, reader)

    def test_full_precision_and_signs(self):
        a, b = builder.load_cases()
        for case, answers in ((a, ("429.62", "1.57", "+9.84")), (b, ("213.37", "1.52", "-17.85"))):
            stats = case["groups"]["0,1,2"]
            self.assertEqual((stats["mean"], stats["spread"], stats["gap"]), answers)
            self.assertEqual(len(case["groups"]), 7)
            self.assertIsNone(case["groups"]["1"]["multiple"])
            for k, sample in case["groups"].items():
                self.assertEqual(len(sample["before"]["points"]), len(k.split(",")))
                self.assertEqual(len(sample["after"]["points"]), len(k.split(",")) + 1)

    def test_future_result_cannot_move_forecast_axis(self):
        case = json.loads((ROOT / "course/cases.json").read_text(encoding="utf-8"), parse_float=Decimal)[0]
        updated = copy.deepcopy(case)
        updated["follow"]["profit"] *= 2
        for k, v in builder.prepare(case)["groups"].items():
            new = builder.prepare(updated)["groups"][k]
            self.assertEqual(new["before"], v["before"])
            self.assertNotEqual(new["gap"], v["gap"])
        case["reports"][0]["date"] = "2026-01-01"
        with self.assertRaises(ValueError):
            builder.prepare(case)

    def test_growth_rate_cannot_be_used_as_profit_in_yuan(self):
        from viewpoint_archive.valuation_context import _extract_consensus_profit_from_snapshot as extract
        rate = dict(metric="归母净利润增速", measure="growth_pct", median_value=13, institution_count=2)
        net = dict(metric="归母净利润", measure="amount_cny", median_value=18000, institution_count=2)
        def run(entries):
            return extract({"broker_thesis_lookback": {"consensus_estimates": entries}})[0]

        self.assertIsNone(run([rate]))
        self.assertEqual(run([rate, net]), 18000)

    def test_recent_picks_keep_only_latest_per_broker(self):
        from viewpoint_archive.material_selection import distinct_broker_picks

        def rep(id_, name, day, **kw):
            return dict(id=id_, institution=name, published_at=day, kind="report", title="年报点评", **kw)

        entries = [rep("1", "甲证券股份有限公司", "2025-04-01"), rep("2", "甲证券", "2025-03-30"),
                   rep("3", "乙证券", "2025-03-03"), rep("4", "丙证券", "2025-03-02"),
                   rep("5", "丁证券", "2025-03-31", date_conflict=True),
                   rep("6", "未知机构", "2025-04-02"), rep("7", "戊证券", "2025-04-01", fulltext_available=False)]
        self.assertEqual(distinct_broker_picks(entries), ["1", "3"])
        self.assertEqual(distinct_broker_picks(entries[:2]), [])
        self.assertEqual(distinct_broker_picks(entries[::-1]), ["1", "3"])
