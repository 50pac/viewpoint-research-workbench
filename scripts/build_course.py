"""Build the self-contained, point-in-time case reader. Standard library only."""
from __future__ import annotations

import itertools
import json
from datetime import date
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parents[1]
CUTOFF = date(2025, 4, 1)
METRICS = (("revenue", "营业收入"), ("profit", "归母净利润"),
           ("coreProfit", "扣非归母净利润"), ("cash", "经营现金流净额"))


def fmt(value, signed=False):
    shown = Decimal(value).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    return format(shown, "+,.2f" if signed else ",.2f")


def check(case):
    a, b, rows = case["filing"], case["follow"], case["reports"]
    if not date.fromisoformat(a["date"]) <= CUTOFF < date.fromisoformat(b["date"]):
        raise ValueError("年度报告的公开时间不符合案例截止日")
    if len(rows) != 3 or len({row["broker"] for row in rows}) != 3:
        raise ValueError("每个案例须有三家不同机构")
    for row in rows:
        if not a["date"] <= row["date"] <= CUTOFF.isoformat():
            raise ValueError("研报日期超出观察窗")
        if row["estimate"] <= 0:
            raise ValueError("本例只处理正数点预测")
    for row in [a, *rows, b]:
        url = urlsplit(row["url"])
        if url.scheme != "https" or not url.netloc or row["page"] < 1:
            raise ValueError("须提供原始 PDF 链接与页码")


def dots(estimates, actual=None):
    """Pixel-independent coordinates for the two distinct axes, in percent."""
    vals = estimates if actual is None else [*estimates, actual]
    lo, hi = min(vals), max(vals)
    margin = max(Decimal("0.1"), (hi - lo) * Decimal("0.12"))
    lo, hi = lo - margin, hi + margin
    return {"left": fmt(lo), "right": fmt(hi),
            "points": [fmt(100 * (x - lo) / (hi - lo)) for x in vals]}


def stats(reports, actual):
    values = [r["estimate"] for r in reports]
    mean = sum(values) / len(values)
    gap = actual - mean
    width = max(values) - min(values)
    return {
        "mean": fmt(mean), "spread": fmt(width),
        "lo": fmt(min(values)), "hi": fmt(max(values)),
        "before": dots(values), "after": dots(values, actual),
        "gap": fmt(gap, True), "absGap": fmt(abs(gap)),
        "rate": fmt(gap / mean * 100, True) + "%",
        "multiple": fmt(abs(gap) / width) if width > 0 else None,
        "outcome": ("低估" if actual > max(values) else "高估" if actual < min(values) else "区间内"),
        "errors": [fmt(actual - val, True) for val in values],
    }


def prepare(case):
    check(case)
    a, b = case["filing"], case["follow"]
    rows = case["reports"]
    financials = []
    for key, label in METRICS:
        old, new = a[key]
        financials.append({"label": label, "old": fmt(old), "now": fmt(new),
                           "growth": fmt((new / old - 1) * 100, True) + "%",
                           "later": fmt(b[key])})
    combinations = {}
    for n in range(1, len(rows) + 1):
        for ids in itertools.combinations(range(len(rows)), n):
            key = ",".join(map(str, ids))
            combinations[key] = stats([rows[i] for i in ids], b["profit"])
    references = ("title", "date", "url", "page")
    return {
        **{k: case[k] for k in ("name", "code", "exchange", "alias", "sector")},
        "financials": financials,
        "filing": {k: a[k] for k in (*references, "context", "check", "checkPage", "adjusted")},
        "reports": [{**r, "estimate": fmt(r["estimate"]), "raw": format(r["estimate"] * 100, "f")}
                    for r in rows],
        "follow": {**{k: b[k] for k in (*references, "note")}, "profit": fmt(b["profit"])},
        "groups": combinations,
    }


def load_cases():
    cases = json.loads((ROOT / "course/cases.json").read_text(encoding="utf-8"), parse_float=Decimal)
    if len({case["code"] for case in cases}) != len(cases):
        raise ValueError("公司代码重复")
    return [prepare(case) for case in cases]


def build():
    template = (ROOT / "course/reader.html").read_text(encoding="utf-8")
    payload = json.dumps(load_cases(), ensure_ascii=False, separators=(",", ":")).replace("<", "\\u003c")
    assert template.count("__CASE_PAYLOAD__") == 1
    return template.replace("__CASE_PAYLOAD__", payload).replace("__CUTOFF__", CUTOFF.isoformat())


if __name__ == "__main__":
    (ROOT / "DeepCheck.html").write_text(build(), encoding="utf-8", newline="\n")
