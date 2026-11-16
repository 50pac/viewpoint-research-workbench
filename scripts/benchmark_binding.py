"""Measure statement binding across many companies, without model calls.

For each stock code this downloads the chosen official filings from cninfo
into an isolated cache, reads every page with the production reader and runs
the production statement binding. It reports, per filing, how many source
cells were bound, how many financial dimensions could be computed, which
primary statements are present for the current period, and why the rest was
refused. Refusal reasons are grouped so a layout problem that affects many
companies is visible as one class instead of many separate failures.

Nothing is written to the working archive. The cache defaults to
``tmp/binding-benchmark`` and may be deleted at any time.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
import time
from collections import Counter
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

# One or two issuers per sector and board; layouts differ by filing agent and exchange.
DEFAULT_CODES = (
    "600519", "000858",  # liquor
    "600690", "000333",  # appliances
    "600309", "002493",  # chemicals
    "601668", "002307",  # construction
    "600276", "300760",  # pharma, devices
    "002594", "600104",  # autos
    "688981", "002415",  # semiconductors, electronics
    "000002", "600048",  # property
    "600900", "600011",  # utilities
    "601888", "603288",  # consumer
    "000630", "601899",  # non-ferrous
    "300750", "601012",  # new energy
    "600036", "601318", "600030",  # bank, insurer, broker
    "920118", "830799",  # Beijing exchange
)
PRIMARY = {"balance": ("total_assets", "end"), "income": ("revenue", "flow"),
           "profit": ("parent_profit", "flow"), "cash_flow": ("operating_cash_flow", "flow")}
PERIOD_END = {"Q1": (3, 31), "H1": (6, 30), "Q3": (9, 30), "FY": (12, 31)}


def filing_id(code, period):
    match = re.fullmatch(r"(20\d{2})(Q1|H1|Q3|FY|年度)", period or "")
    return f"{code}-{match[1]}{'FY' if match[2] == '年度' else match[2]}" if match else None


def reason_class(text):
    """Drop page numbers, line-item names and dates so equal causes group together."""
    text = re.sub(r"第\d+页", "某页", str(text))
    if re.search(r"为(?:blank|dash)，未补零|原格为空，未补零", text):
        return "原表该科目为空，未补零"
    if "数值格跨列，未绑定" in text:
        return "某页某科目数值格跨列，未绑定"
    text = re.sub(r"^某页\s*(?:\d+|[一二三四五六七八九十]+)[、.．]\s*", "某页 ", text)
    text = re.sub(r"[：:].*$", "", text) if text.startswith("某页主要会计数据") else text
    return re.sub(r"\d+", "N", text)[:60]


def measure(path, meta, identifier, cache):
    from viewpoint_archive.financial_dimensions import prepare_dimensions
    from viewpoint_archive.pdf_reading import ReadingMaterial, prepare_material

    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    reading = cache / "readings" / digest[:24]
    reading.mkdir(parents=True, exist_ok=True)
    started = time.perf_counter()
    document, _ = prepare_material(ReadingMaterial(digest[:24], path, digest, meta), reading)
    report = prepare_dimensions(path, reading, filing_id=identifier, expected_sha256=digest)
    year, kind = int(identifier[-6:-2]), identifier[-2:]
    end = date(year, *PERIOD_END[kind])
    bound = {}
    for name, (metric, side) in PRIMARY.items():
        # Some income statements list only 营业总收入 without a separate 营业收入 row.
        metrics = {"revenue", "total_revenue"} if metric == "revenue" else {metric}
        bound[name] = any(v.metric in metrics and v.scope == "consolidated" and v.end == end
                          and (v.temporal == "instant") == (side == "end") for v in report.values)
    statuses = Counter(d.status for d in report.dimensions)
    return {"pages": len(document.pages), "values": len(report.values),
            "calculated": statuses.get("calculated", 0), "dimensions": len(report.dimensions),
            "primary": bound, "refusals": Counter(reason_class(r) for r in report.refusals),
            "seconds": round(time.perf_counter() - started, 1)}


def online_filings(code, kinds, cache, cutoff):
    from viewpoint_archive.company_sources import CompanyDirectory, MaterialDiscovery, download_candidate

    found = CompanyDirectory(cache / "directory").search(code, limit=5)
    company = next((c for c in found.companies if c.code == code), None)
    if company is None:
        raise ValueError("官方目录未找到该代码")
    listing = MaterialDiscovery(cache / "discovery").search(company, kind="disclosure", end_date=cutoff, limit=60)
    for kind in kinds:
        chosen = next((c for c in listing.candidates if c.fulltext_available is not False and "摘要" not in c.title
                       and "英文" not in c.title and (filing_id(code, c.period) or "").endswith(kind)), None)
        if chosen is None:
            yield kind, None, None, "目录中没有该类全文"
            continue
        material = download_candidate(chosen, cache / "sources", cache_dir=cache / "discovery")
        yield kind, material, filing_id(code, chosen.period), chosen.title


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--codes", nargs="*", default=list(DEFAULT_CODES))
    parser.add_argument("--kinds", nargs="*", default=["Q3"], choices=["Q1", "H1", "Q3", "FY"])
    parser.add_argument("--cache", type=Path, default=ROOT / "tmp" / "binding-benchmark")
    parser.add_argument("--cutoff", type=date.fromisoformat, default=date.today())
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    args.cache.mkdir(parents=True, exist_ok=True)
    rows, classes = [], Counter()
    for code in args.codes:
        try:
            for attempt in range(3):
                try:
                    filings = list(online_filings(code, args.kinds, args.cache, args.cutoff))
                    break
                except Exception:
                    # The official site times out now and then; finished downloads stay cached.
                    if attempt == 2:
                        raise
                    time.sleep(5 * (attempt + 1))
        except Exception as exc:
            rows.append({"code": code, "error": f"{type(exc).__name__}: {exc}"})
            print(code, "检索或下载失败：", exc, flush=True)
            continue
        for kind, material, identifier, title in filings:
            row = {"code": code, "kind": kind, "title": title, "filing_id": identifier}
            if material is None or identifier is None:
                row["error"] = title if material is None else "报告期无法识别"
            else:
                row["company"] = material.metadata.company
                try:
                    row.update(measure(material.path, material.metadata, identifier, args.cache))
                    classes.update(row["refusals"].keys())
                    row["refusals"] = dict(row["refusals"])
                except Exception as exc:
                    row["error"] = f"{type(exc).__name__}: {exc}"
            rows.append(row)
            primary = "".join("✓" if row.get("primary", {}).get(k) else "·" for k in PRIMARY)
            print(f"{code} {row.get('company', ''):8} {identifier or kind:14} "
                  f"原格{row.get('values', '-'):>4} 指标{row.get('calculated', '-'):>2}/{row.get('dimensions', '-'):<2} "
                  f"主表[{primary}] {row.get('error', '')}", flush=True)
    measured = [r for r in rows if "values" in r]
    summary = {"filings": len(rows), "measured": len(measured),
               "all_primary_bound": sum(all(r["primary"].values()) for r in measured),
               "no_primary_bound": sum(not any(r["primary"].values()) for r in measured),
               "median_calculated": sorted(r["calculated"] for r in measured)[len(measured) // 2] if measured else 0,
               "refusal_classes_by_filings": dict(classes.most_common()),
               "scope": "仅统计可下载的官方全文；主表标记指当前期间合并口径的资产总计、营业收入、归母净利润、经营现金流是否绑定；"
                        "不调用模型，不代表数值已经人工核对。"}
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    if args.output:
        args.output.write_text(json.dumps({"summary": summary, "rows": rows}, ensure_ascii=False, indent=2),
                               encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
