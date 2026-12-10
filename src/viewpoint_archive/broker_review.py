"""Read-only comparisons of source-bound research observations."""
from __future__ import annotations

import re
from collections import defaultdict
from decimal import Decimal

from .research_synthesis import (
    _classify,
    _date,
    _finite,
    _key,
    _known,
    _latest_per_institution,
    _numeric_problems,
    _reported_forecast_comparison,
    _variables,
)
from .temporal_material_plan import filing_period

_PERIOD = re.compile(r"20\d{2}(?:FY|H[12]|9M|Q[1-4])")
_ACTUAL_METRICS = {"营业收入": "revenue", "归母净利润": "parent_profit"}
_HUNDRED_MILLION = Decimal(100_000_000)
_EVENT = re.compile(r"(?:发布|披露|公布)\s*(?:了\s*)?(20\d{2}\s*年?\s*(?:年度报告|年报|半年度报告|半年报|"
                    r"第一季度报告|一季度报告|一季报|第三季度报告|三季度报告|三季报))")
_EVENT_TITLE = re.compile(r".*(?:年报|年度报告|半年报|半年度报告|一季报|第一季度报告|三季报|第三季度报告)\s*点评")
_ANNUAL_ACTUAL = re.compile(r"(20\d{2})\s*年\s*(?:全年\s*)?(?:公司\s*)?(?:实现|录得)\s*(?:营业收入|营收)")
_Q4_ACTUAL = re.compile(r"(20\d{2})\s*(?:年\s*)?(?:Q4|第四季度)\s*(?:公司\s*)?(?:实现|录得)", re.I)


def _usable(row, cutoff):
    published = _date(row.get("published_at"))
    quote = row.get("quote") or {}
    return (published and (cutoff is None or published <= cutoff)
            and row.get("document_id") and quote.get("document_id") == row["document_id"]
            and quote.get("text") and not row.get("date_conflict") and not row.get("source_identity")
            and all(_known(row.get(key)) for key in ("company", "institution", "metric", "subject")))


def _value(row):
    return _finite(row.get("value"))


def _number(value):
    return format(value.normalize(), "f")


def _unique(rows):
    by_document = {}
    for row in rows:
        quote = row["quote"]
        key = (row["document_id"], quote.get("page"), quote.get("start"), quote.get("end"),
               row.get("period"), row.get("value"))
        if key not in by_document or (row.get("rationale") and not by_document[key].get("rationale")):
            by_document[key] = row
    return list(by_document.values())


def _scope(row):
    return _key({**row, "data_as_of": ""})


def _timeline_result(days):
    revisions = []
    for (previous, left), (current, right) in zip(days, days[1:]):
        rows = [*left, *right]
        if (all(row.get("nature") == "forecast" and not row.get("comparison_blockers") for row in rows)
                and len({_value(row) for row in left}) == len({_value(row) for row in right}) == 1
                and all(_value(row) is not None for row in rows)):
            strict = not _numeric_problems(rows)
            # Table forecasts can have a verified period and value with no
            # separately declared adjustment basis. Compare the printed figures.
            printed = strict or all(any(row.get("table_binding") for row in side)
                                    and _reported_forecast_comparison([r for r in side if r.get("table_binding")])
                                    for side in (left, right))
            if not printed:
                revisions.append(f"{previous} 至 {current}，可按原文回看判断及理由，数值修订需要同口径依据。")
                continue
            old, new = _value(left[0]), _value(right[0])
            unit = left[0]["unit"]
            difference_unit = "个百分点" if unit == "%" else unit
            change = "持平" if new == old else f"{'上调' if new > old else '下调'} {_number(abs(new - old))}{difference_unit}"
            qualifier = "同口径预测" if strict else "原表列示预测"
            revisions.append(f"{previous} 至 {current}，{qualifier}从 {_number(old)}{unit} 到 {_number(new)}{unit}，{change}。")
        else:
            revisions.append(f"{previous} 至 {current}，可按原文回看判断及理由，数值修订需要同口径依据。")
    return " ".join(revisions)


def _report_event(document):
    """Find the filing being discussed, independently of the forecast horizon."""
    title = document.meta.title
    if _EVENT_TITLE.match(title):
        event = filing_period(title)
        if event:
            return f"{event[0]}{event[1]}"
    if not document.pages:
        return ""
    lead = document.pages[0].text[:1800]
    events = {filing_period(match[1]) for match in _EVENT.finditer(lead)}
    if len(events) == 1:
        event = events.pop()
        if event:
            return f"{event[0]}{event[1]}"
    if not events:
        # Some earnings notes present the year and its Q4 together without
        # naming the filing. Require actuals for both and a subsequent spring.
        years = set(_ANNUAL_ACTUAL.findall(lead[:900])) & set(_Q4_ACTUAL.findall(lead[:900]))
        published = _date(document.meta.published_at)
        if published and published.month <= 5 and years == {str(published.year - 1)}:
            return f"{published.year - 1}FY"
    return ""


def _one_view_per_comparison(groups):
    unique = {}
    for group in groups:
        rows = group["observations"]
        signature = frozenset((row["company"], row["subject"], row["metric"], row["nature"], row["measure"],
                               row["period"], row.get("period_type"), row.get("scope"), row["institution"],
                               row["published_at"], row["document_id"], row.get("unit"),
                               _value(row) if _value(row) is not None else row.get("statement"))
                              for row in rows)
        previous = unique.get(signature)
        if previous is None:
            unique[signature] = group
            continue
        evidence = _unique([*previous["observations"], *rows])
        unique[signature] = {**previous, "observations": evidence}
    return list(unique.values())


def build_broker_review(snapshot, documents=None):
    synthesis = snapshot.get("research_synthesis") or {}
    cutoff = _date(snapshot.get("cutoff") or (snapshot.get("analysis_spec") or {}).get("cutoff"))
    groups = defaultdict(lambda: defaultdict(list))
    chosen = (snapshot.get("analysis_spec") or {}).get("report_document_ids")
    selected = set(chosen) if chosen is not None else None

    def eligible(row):
        return _usable(row, cutoff) and (selected is None or row["document_id"] in selected)

    for row in synthesis.get("observations", []):
        period = row.get("period") or ""
        if not eligible(row) or not _PERIOD.fullmatch(period):
            continue
        # Information changes over time. Keep the target period, metric, basis,
        # and all other scope fields fixed for a potential numeric revision.
        groups[(row["institution"], *_scope(row))][row["published_at"]].append(row)
    timeline = []
    for grouped in groups.values():
        days = [(day, _unique(rows)) for day, rows in sorted(grouped.items())]
        observations = [row for _, rows in days for row in rows]
        if len(days) < 2 or len({row["document_id"] for row in observations}) < 2:
            continue
        first = observations[0]
        timeline.append({"title": f"{first['institution']} · {first['metric']}", "period": first["period"],
                         "observations": observations, "conclusion": _timeline_result(days),
                         "verification_variables": _variables(first["metric"])})

    # A broker can revisit the same business in successive FY/H1/Q3
    # disclosures. Show that sequence on its own terms without subtracting
    # figures or labelling it a revision to any single target period.
    rolling = defaultdict(list)
    for group in groups.values():
        for day in group.values():
            for row in day:
                if row.get("nature") not in {"forecast", "rating", "reported_plan"}:
                    fields = ("institution", "company", "subject", "metric", "nature", "measure")
                    rolling[tuple(row.get(field) for field in fields)].append(row)
    for rows in rolling.values():
        if len({r["period"] for r in rows}) < 2 or len({r["published_at"] for r in rows}) < 2:
            continue
        rows = sorted(_unique(rows), key=lambda row: (row["published_at"], row["period"], row["document_id"]))
        if len({r["document_id"] for r in rows}) < 2:
            continue
        first = rows[0]
        dates = len({r["published_at"] for r in rows})
        timeline.append({"title": f"{first['institution']} · {first['metric']}", "period": "跨期跟踪",
                         "observations": rows,
                         "conclusion": f"{first['institution']}在 {dates} 个日期持续跟踪{first['subject']}的{first['metric']}。"
                         "逐期查看披露事实、当时解释和后续验证条件。不同报告期的金额按原期间列示。",
                         "verification_variables": _variables(first["metric"])})

    events = {identifier: _report_event(doc) for identifier, doc in (documents or {}).items()
              if doc.meta.kind == "report"}
    event_rows = defaultdict(list)
    for row in synthesis.get("observations", []):
        event = events.get(row.get("document_id"))
        if event and eligible(row) and _PERIOD.fullmatch(row.get("period") or ""):
            event_rows[(event, *_scope(row))].append(row)
    peers = []
    for (event, *_), rows in event_rows.items():
        latest, _ = _latest_per_institution(rows)
        if len({row["institution"] for row in latest}) >= 2:
            peers.append({**_classify(latest), "filing_event": event, "observations": _unique(latest)})
    for classification in ("disagreements", "consensus", "not_comparable"):
        for group in synthesis.get(classification, []):
            rows = _unique(group.get("observations", []))
            period = group.get("period") or ""
            if (not _PERIOD.fullmatch(period) or not all(eligible(row) for row in rows)
                    or len({row["institution"] for row in rows}) < 2
                    or len({row["company"] for row in rows}) != 1
                    or {row.get("period") for row in rows} != {period}):
                continue
            report_events = {events.get(row["document_id"]) for row in rows}
            if len(report_events - {None, ""}) > 1:
                continue
            event = next(iter(report_events)) if len(report_events) == 1 else ""
            peers.append({**group, "filing_event": event or "", "observations": rows})
    timeline.sort(key=lambda group: (-len({row["published_at"] for row in group["observations"]}),
                                    group["title"], group["period"]))
    return _one_view_per_comparison(timeline), _one_view_per_comparison(peers)


def subsequent_actuals(snapshot, observations, documents):
    """Locate later consolidated annual amounts for the same listed metric."""
    from .financial_interpretation import _Report, _Unavailable

    if not observations:
        return []
    first = observations[0]
    metric = _ACTUAL_METRICS.get(first.get("metric"))
    period = first.get("period") or ""
    if (not metric or not re.fullmatch(r"20\d{2}FY", period)
            or any(r.get("nature") != "forecast" or r.get("subject") != "公司整体"
                   or r.get("measure") != "amount" for r in observations)):
        return []
    company = (snapshot.get("analysis_spec") or {}).get("company") or snapshot.get("company") or {}
    if not isinstance(company, dict) or not re.fullmatch(r"\d{6}", str(company.get("code") or "")):
        return []
    code = company["code"]
    issuer_names = {company.get("name"), company.get("short_name")}
    if first.get("company") not in issuer_names:
        return []
    cutoff = _date(snapshot.get("cutoff") or (snapshot.get("analysis_spec") or {}).get("cutoff"))
    latest = max(_date(row["published_at"]) for row in observations)
    period_end = _date(period[:4] + "-12-31")
    if latest > period_end:
        return []
    matches = []
    for raw in (snapshot.get("financial_result") or {}).get("reports", []):
        doc = documents.get(raw.get("document_id"))
        if (not doc or doc.meta.kind != "disclosure" or doc.meta.company not in issuer_names
                or doc.meta.date_conflict or doc.sha256 != raw.get("source_sha256")
                or raw.get("filing_id") != f"{code}-{period}"):
            continue
        published = doc.meta.published_at
        if not published or not period_end < published or (cutoff and published > cutoff):
            continue
        try:
            value = _Report(raw).pick(metric)
        except (ValueError, TypeError, _Unavailable):
            continue
        amount = value.amount_cny / _HUNDRED_MILLION
        differences = []
        for row in observations:
            forecast = _value(row)
            if (forecast is None or row.get("unit") != "亿元" or row.get("constraint") not in {"point", "exact"}
                    or not row.get("numeric_located") or row.get("comparison_blockers")
                    or row.get("quantity_company") != row.get("company") or row.get("quantity_nature") != "forecast"):
                continue
            delta = amount - forecast
            difference = "实际金额与列示预测一致" if not delta else (
                f"实际金额比列示预测{'高' if delta > 0 else '低'} {_number(abs(delta))} 亿元")
            differences.append(f"{row['institution']}（{row['published_at']}）列示 {_number(forecast)} 亿元，{difference}。")
        matches.append({"title": doc.meta.title, "published_at": str(published),
                        "amount": _number(amount), "url": doc.meta.source_url, "differences": list(dict.fromkeys(differences)),
                        "evidence": value.model_dump(mode="json")})
    return sorted(matches, key=lambda row: row["published_at"])
