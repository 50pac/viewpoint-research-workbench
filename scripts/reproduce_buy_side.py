"""Regenerate the teaching case with the production calculators and one-click PDF renderer.

Input consists of manually transcribed and cross-checked public tables. This
does not exercise OCR, download, or an external model. Never writes to a run.
"""
from __future__ import annotations

import json
import sys
from decimal import Decimal as D
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from viewpoint_archive.broker_thesis_tracker import BrokerClaimItem, build_deterministic_lookback
from viewpoint_archive.report_exports import export_report
from viewpoint_archive.two_year_financial_review import (
    PeriodFinancialSnapshot, SegmentMetricPoint, TwoYearFinancialReviewGenerator,
)
from viewpoint_archive.valuation_context import (
    DailyMarketPoint, PointInTimeFinancialRecord, build_deterministic_valuation_context,
)


def snapshot():
    source = json.loads((ROOT / "examples/buy_side_duo.json").read_text(encoding="utf-8"))
    filings, research = source["filings"], source["research"]
    company = {"name": filings["issuer"], "short_name": "多氟多", "code": "002407", "exchange": "深交所"}
    name, code, date = company["name"], company["code"], filings["as_of"]
    fields = {"revenue_cny": "营业收入", "parent_profit_cny": "归母净利润",
              "parent_profit_ex_nonrecurring_cny": "扣非归母净利润", "operating_cash_flow_cny": "经营活动现金流量净额",
              "capex_cny": "购建固定资产无形资产和其他长期资产支付的现金"}
    sources, periods, records, claims = {}, [], [], []
    for key in ("2025Q3", "2025FY", "2026Q1", "2026H1", "2026Q3"):
        doc = filings["sources"][key]
        row = filings["periods"][key.replace("Q3", "M9")]
        v = row["values"]
        nums = {k: D(v[label]) for k, label in fields.items()}
        pages = sorted({row["pages"][x] for x in [*fields.values(), "营业成本"]})
        other = "（第2页，与2026三季报同期列核对）" if key == "2025Q3" else "（第" + "、".join(map(str, pages)) + "页）"
        sources[key] = {"title": doc["name"].replace(name, "多氟多") + other, "published_at": doc["disclosure_date"],
                        "source_url": doc["url"], "institution": "多氟多"}
        if key == "2025Q3":
            # The comparative column was available in this form only with the 2026 Q3 release.
            records.append(PointInTimeFinancialRecord(period=key, published_at=filings["sources"]["2026Q3"]["disclosure_date"],
                           comparison_only=True, document_id="2026Q3", **nums))
            continue
        info = dict(period=key, published_at=doc["disclosure_date"], document_id=key)
        segs = []
        if key == "2026H1":
            for item in filings["products"]:
                segs.append(SegmentMetricPoint(period=key, segment_name=item["name"],
                            revenue_cny=D(item["2026H1收入"]), cost_cny=D(item["2026H1成本"]),
                            evidence_label="2026半年报第156页"))
            sources[key]["title"] += "、分产品第156页"
        rev, cost = nums["revenue_cny"], D(v["营业成本"])
        periods.append(PeriodFinancialSnapshot(**info, **nums, cost_of_sales_cny=cost,
                       gross_margin_pct=((rev-cost)*100/rev).quantize(D("0.01")), segments=tuple(segs)))
        records.append(PointInTimeFinancialRecord(**info, **nums))
    review = TwoYearFinancialReviewGenerator().generate(name, periods, stock_code=code, use_ai=False)
    facts = review.model_dump(mode="json")
    facts["management_explanations"] = [
        {"statement": filings["notes"][3].split("第61页")[0], "evidence_labels": ["2026半年报第16、18页"]},
        {"statement": filings["notes"][5], "evidence_labels": ["2026三季报第4页 · 前三季度累计同比"]}]
    facts["uncertainties"] = ["上半年分产品数据不能识别第三季度的量价变化。跟踪六氟磷酸锂实际售价、单位成本、销量和电池业务毛利率。",
                            "核对销售回款和票据到期贡献，区分现金流改善中的经营因素和结算时点。"]
    assert review.quarterly_metrics[-1].parent_profit_cny == D("80355049.44")
    m = research["valuation"]
    cap = D(m["shares"]) * D(m["close_cny"])
    point = DailyMarketPoint(trade_date=date, close_price=D(m["close_cny"]), total_shares=D(m["shares"]),
                            market_cap_cny=cap, source="历史收盘价与章程股本复算")
    val = build_deterministic_valuation_context(name, records, [point], stock_code=code)
    assert val.latest_snapshot.ttm_parent_profit_cny == D("726946880.94")
    valuation = val.model_dump(mode="json")
    valuation["data_sources"] = [
        "12月17日收盘价 20.07 元乘以 12月9日章程列示的 1,190,432,569 股，假设期间股数不变。仅使用一个价格观察值。",
        "滚动归母取2025年报第8页、2026三季报第9页本期与上年同期。2025年报第9页第四季度归母可交叉核对。"]
    for i, r in enumerate(research["reports"]):
        key = "broker" + str(i)
        title = "多氟多（002407）" + r["title"]
        sources[key] = {"title": title + "（第1页）", "source_url": r["url"],
                        "published_at": r["date"], "institution": r["broker"]}
        claims.append(BrokerClaimItem(claim_id=key, document_id=key, institution=r["broker"], title=title,
                      published_at=r["date"], target_period="2026FY", dimension="profitability_margin",
                      metric="归母净利润", subject="多氟多", measure="amount_cny",
                      predicted_value=D(r["forecasts"]["2026"]) * D("1e8"), quote_text=r["excerpt"],
                      statement="全年归母预测 " + r["forecasts"]["2026"] + " 亿元", evidence_label="第1页"))
    book = build_deterministic_lookback(name, claims, periods, stock_code=code, cutoff=date)
    assert len(book.verification_pairs) == 2, "两次华安预测应归于同一机构"
    sources["shares"] = {"title": "公司章程第6页第二十一条", "published_at": "2026-12-09",
                         "institution": "多氟多", "source_url": m["shares_url"]}
    sources["price"] = {"title": "历史行情 · 12月17日收盘", "published_at": date,
                        "institution": "英为财情", "source_url": m["price_url"]}
    spec = {"mode": "comprehensive", "cutoff": date, "company": company,
            "financial_document_ids": [p.document_id for p in periods], "report_document_ids": ["broker0","broker1"]}
    return {"id": "case-002407", "analysis_spec": spec, "company": company, "cutoff": date,
            "mode": "comprehensive", "status": "completed", "result_version": 1, "sources": sources,
            "two_year_financial_review": facts, "valuation_context": valuation,
            "broker_thesis_lookback": book.model_dump(mode="json"), "findings": [], "errors": []}


if __name__ == "__main__":
    sample = snapshot()
    folder = ROOT / "outputs" / "teaching-case"
    folder.mkdir(parents=True, exist_ok=True)
    for ext in ("pdf", "html"):
        data = export_report(sample, ext, profile="deep")
        path = folder / ("DeepCheck-002407." + ext)
        path.write_bytes(data)
        print(path)
