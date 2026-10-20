"""Different published versions of a base period cannot masquerade as growth."""

from datetime import date

from viewpoint_archive import prepared_ledger


def test_each_metric_checks_latest_same_period_comparative_without_blocking_equal_revenue(monkeypatch, tmp_path):
    def value(metric, amount, year, adjustment="not_stated"):
        return {"metric": metric, "amount_cny": amount, "adjustment": adjustment,
                "scope": "consolidated", "currency": "CNY", "temporal": "duration",
                "start": f"{year}-01-01", "end": f"{year}-03-31", "pdf_sha256": str(year) * 16,
                "observation_id": f"{metric}-{year}-{amount}"}

    common = {"company": "铜陵有色金属集团股份有限公司", "security_id": "000630",
              "status": "available", "issues": [], "preparation_sha256": "a" * 64}
    old = {**common, "intake_id": "old", "filing_id": "000630-2025Q1", "published_at": "2025-04-30",
           "values": [value("revenue", "35222182663.23", 2025), value("parent_profit", "1128857570.60", 2025),
                      value("operating_cash_flow", "1543499543.66", 2025)]}
    new = {**common, "intake_id": "new", "filing_id": "000630-2026Q1", "published_at": "2026-04-30",
           "values": [value("revenue", "64670173820.02", 2026), value("parent_profit", "1338454558.16", 2026),
                      value("operating_cash_flow", "6631544270.36", 2026),
                      value("revenue", "35222182663.23", 2025, "restated"),
                      value("parent_profit", "1123645752.41", 2025, "restated"),
                      value("operating_cash_flow", "1157146695.60", 2025, "restated")]}
    monkeypatch.setattr(prepared_ledger, "list_prepared_filings", lambda *args, **kwargs: (old, new))
    result = prepared_ledger.compare_prepared_filings(tmp_path / "config.json", "old", "new", cutoff=date(2026, 10, 20))
    rows = {row["metric"]: row for row in result["comparisons"]}
    assert rows["revenue"]["status"] == "calculated"
    assert rows["revenue"]["comparative_version_check"]["status"] == "same_listed_amount"
    for key in ("parent_profit", "operating_cash_flow"):
        assert rows[key]["status"] == "not_comparable" and "change_pct" not in rows[key]
        assert rows[key]["comparative_version_check"]["status"] == "conflict"
        assert any("保留两版本" in gap for gap in rows[key]["gaps"])
