"""Describe chart proof coverage without turning untested points into accuracy.

This is a read-only projection of saved visual readings and source comparisons.
It deliberately does not create financial facts or certify an entire chart.
"""
from __future__ import annotations

import re
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation, localcontext

_ALIASES = {"admin_expense_ratio": "administrative_expense_ratio"}
_NET = {"consolidated_net_margin", "parent_net_margin"}
_GOOD = {"matched", "approximate_consistent"}
_NOTE = ("局部支撑指已有列明指标与期间的原格结论；最新端点支撑只代表至少一个指标，"
         "不代表所有系列或历史图点均已核准。有源值比较包含定义未证明的数值对照；"
         "近似吻合不等于精确标签核对。未发现差异不等于准确率100%。")


def _number(value):
    try:
        number = Decimal(str(value).replace(",", "").replace("%", "").strip())
        return number if number.is_finite() else None
    except (InvalidOperation, TypeError, ValueError):
        return None


def _metric(value):
    return _ALIASES.get(value, value or "unknown")


def _unit(value):
    return {"百分比": "%", "人民币元": "元", "CNY": "元"}.get(str(value).strip(), str(value).strip())


def _period(value, basis="unknown"):
    text = re.sub(r"\s+", "", str(value)).upper().replace("年", "")
    year = re.search(r"20\d{2}", text)
    if not year:
        return None
    prefix = year[0]
    if re.search(r"Q1[-—–至~～]Q3|前三季度|1[-—]9月|9M", text):
        return prefix + "Q1-Q3"
    if "H1" in text or "上半年" in text:
        return prefix + "H1"
    if "FY" in text or "全年" in text:
        return prefix + "FY"
    quarter = re.search(r"Q([1-4])", text)
    if quarter:
        return prefix + "Q" + quarter[1]
    return prefix + "FY" if basis == "annual" else None


def _rank(period):
    if not period:
        return (0, 0)
    end = 12 if period.endswith("FY") else 9 if period.endswith("Q1-Q3") else 6 if period.endswith("H1") else int(period[-1]) * 3
    return int(period[:4]), end


def _latest(observation, points):
    periods = {point["period"] for point in points if point.get("period")}
    bases = {s.get("period_basis") for s in observation.get("series", [])}
    basis = next(iter(bases)) if len(bases) == 1 else "unknown"
    text = str(observation.get("period", ""))
    # Read the stated range as well: a model may only have read older endpoints.
    fragments = re.findall(r"20\d{2}(?:年)?(?:Q1[-—–至~～]Q3|Q[1-4]|FY|H1|前三季度|上半年|全年)?", text, re.I)
    for fragment in fragments:
        normalized = _period(fragment, basis)
        if normalized:
            periods.add(normalized)
    if not periods:
        return None
    latest_rank = max(map(_rank, periods))
    latest = sorted(p for p in periods if _rank(p) == latest_rank)
    # A FY and Q4 endpoint share a date, but never the same accounting interval.
    return latest[0] if len(latest) == 1 else None


def _claims(observation, review):
    candidates = [*(observation.get("grounding", {}).get("confirmed_subclaims") or []),
                  *(c for c in review.get("chart_conclusions", []) if c.get("chart_id") == observation.get("chart_id"))]
    unique = {}
    for item in candidates:
        # A category label alone is not a source proof.
        if item.get("status") != "calculated" or not item.get("source_values") or not item.get("source_pieces"):
            continue
        key = (item.get("semantic_key") or item.get("id") or "", item.get("metric"),
               item.get("prior_period"), item.get("current_period"))
        unique.setdefault(key, item)
    return list(unique.values())


def _series_identity(series, point=None):
    point = point or {}
    return tuple((key, re.sub(r"\s+", "", str(point.get(key, series.get(key, "")))))
        for key in ("name", "period_basis", "subject", "scope", "currency", "axis", "nature"))


def _chart(observation, review, *, series_aware=False):
    buckets = {}
    series = observation.get("series") or []
    if not series and observation.get("points"):
        series = [{"metric": observation.get("metric", "unknown"), "unit": observation.get("unit", ""),
                   "period_basis": "unknown", "points": observation["points"]}]
    for series_index, item in enumerate(series):
        for point in item.get("points", []):
            # Current snapshots duplicate series points in observation.points.
            # Count a point once by the metric/period/unit it purports to read.
            metric = _metric(point.get("metric", item.get("metric")))
            period = _period(point.get("period"), item.get("period_basis", "unknown"))
            unit = _unit(point.get("unit", item.get("unit", "")))
            raw_period = str(point.get("period", ""))
            identity = _series_identity(item, point)
            key = (metric, period or raw_period, unit, identity) if series_aware else (metric, period or raw_period, unit)
            entry = buckets.setdefault(key, {"metric": metric, "period": period, "raw_period": raw_period,
                "unit": unit, "readings": [], "checks": [], "definition_unproved": False})
            if series_aware:
                entry["series_identity"] = dict(identity)
                entry["series_name"] = item.get("name") or point.get("series_name", "")
                entry.setdefault("series_indices", [])
                if series_index not in entry["series_indices"]:
                    entry["series_indices"].append(series_index)
            reading = {k: point.get(k) for k in ("value", "read_method", "approximate", "lower", "upper")}
            if reading not in entry["readings"]:
                entry["readings"].append(reading)
    def targets(key, check):
        if not series_aware:
            return [buckets[key]] if key in buckets else []
        matches = [value for bucket_key, value in buckets.items() if bucket_key[:3] == key]
        if check.get("series_name"):
            matches = [item for item in matches if item["series_name"] == check["series_name"]]
        if len(matches) > 1 and check.get("visual_value") is not None:
            matches = [item for item in matches if any(str(r.get("value")) == str(check["visual_value"])
                for r in item["readings"])]
        # Older proof checks without a series binding must not be copied to
        # unrelated series merely because their metric/period/unit coincide.
        return matches if len(matches) == 1 else []
    claims = _claims(observation, review)
    ambiguous_net = any(c.get("metric") in _NET and (c.get("chart_consistency") or {}).get("definition_status") for c in claims)
    for claim in claims:
        consistency = claim.get("chart_consistency") or {}
        for check in consistency.get("points", []):
            key = (_metric(check.get("metric", claim.get("metric"))),
                   _period(check.get("period"), claim.get("period_basis", "unknown")) or str(check.get("period", "")),
                   _unit(check.get("unit", "")))
            tagged = {**check, "definition_unproved": bool(consistency.get("definition_status")),
                      "claim_id": claim.get("id", "")}
            for target in targets(key, check):
                if tagged not in target["checks"]:
                    target["checks"].append(tagged)
                target["definition_unproved"] |= bool(consistency.get("definition_status"))
    for check in observation.get("registered_point_checks") or []:
        key = (_metric(check.get("metric")), _period(check.get("period")) or str(check.get("period", "")),
               _unit(check.get("unit", "")))
        if check.get("fact_ids") and check.get("proof_kind") == "shared_registered_point":
            tagged = {**check, "definition_unproved": False, "claim_id": "shared-registered-point"}
            for target in targets(key, check):
                if tagged not in target["checks"]:
                    target["checks"].append(tagged)
    points = []
    for point in buckets.values():
        point["definition_unproved"] |= ambiguous_net and point["metric"] in _NET
        numeric = [r for r in point["readings"] if _number(r.get("value")) is not None]
        checks = [c for c in point["checks"] if _number(c.get("source_value")) is not None]
        point["read"] = bool(numeric)
        point["source_compared"] = bool(checks)
        distinct_sources = {_number(c["source_value"]) for c in checks}
        if not numeric:
            status = "unreadable"
        elif any(c.get("status") == "conflict" for c in checks) or len(distinct_sources) > 1:
            status = "conflict"
        elif point["definition_unproved"]:
            status = "definition_unproved"
        elif len({_number(r["value"]) for r in numeric}) > 1:
            status = "ambiguous_reading"
        elif checks and all(c.get("status") == "matched" for c in checks) and all(r.get("read_method") == "data_label" and not r.get("approximate") for r in numeric):
            status = "exact_label_matched"
        elif checks and all(c.get("status") in _GOOD for c in checks) and any(r.get("approximate") or r.get("read_method") == "axis_estimate" for r in numeric):
            status = "approximate_consistent"
        else:
            status = "unchecked"
        point["status"] = status
        points.append(point)
    latest = _latest(observation, points)
    endpoint_claims = [c for c in claims if latest and _period(c.get("current_period"), c.get("period_basis")) == latest
                       and not (c.get("chart_consistency") or {}).get("definition_status")]
    supported_periods = sorted({p for c in claims for p in (c.get("prior_period"), c.get("current_period")) if p}, key=_rank)
    return {"chart_id": observation.get("chart_id", ""), "title": observation.get("title", "未命名图表"),
        "source": observation.get("source") or {},
        "readable": observation.get("readable") is True or (observation.get("readable") is not False and bool(points or observation.get("reading"))),
        "partially_supported": bool(claims), "latest_period": latest,
        "latest_endpoint_supported": bool(endpoint_claims),
        "latest_endpoint_claim_ids": list(dict.fromkeys(c.get("id", "") for c in endpoint_claims)),
        "supported_periods": supported_periods,
        "source_conclusion_ids": list(dict.fromkeys(c.get("id", "") for c in claims)),
        "points": points, "unsupported_scope": list(observation.get("grounding", {}).get("unsupported_scope") or []),
        "scope_note": _NOTE}


def _build_coverage_v1(review: dict | None, *, series_aware=False) -> dict:
    """Return counts with explicit denominators, never a chart accuracy score.

    Counts of ``source_compared_points`` and ``definition_unproved_points`` can
    overlap: a numeric comparison cannot prove an ambiguous series definition.
    ``unchecked_points`` counts numeric readings without a valid comparison or
    a resolved definition; it can therefore include definition-unproved points.
    """
    review = review or {}
    observations = {}
    for index, item in enumerate(review.get("observations") or []):
        key = item.get("chart_id") or f"unnamed-{index}"
        observations.setdefault(key, item)
    charts = [_chart(item, review, series_aware=series_aware) for item in observations.values()]
    points = [p for chart in charts for p in chart["points"]]
    summary = {"charts_observed": len(charts), "charts_read": sum(c["readable"] for c in charts),
        "charts_partially_supported": sum(c["partially_supported"] for c in charts),
        "charts_latest_endpoint_supported": sum(c["latest_endpoint_supported"] for c in charts),
        "unique_read_points": sum(p["read"] for p in points),
        "source_compared_points": sum(p["read"] and p["source_compared"] for p in points),
        "approximate_consistent_points": sum(p["status"] == "approximate_consistent" for p in points),
        "exact_label_matched_points": sum(p["status"] == "exact_label_matched" for p in points),
        "conflicting_points": sum(p["status"] == "conflict" for p in points),
        "unchecked_points": sum(p["read"] and p["status"] not in {"exact_label_matched", "approximate_consistent", "conflict"} for p in points),
        "definition_unproved_points": sum(p["read"] and p["definition_unproved"] for p in points),
        "unreadable_point_slots": sum(not p["read"] for p in points),
        "unreviewed_charts": len(set(review.get("unreviewed_chart_ids") or []))}
    return {"schema_version": "chart-coverage-v1", "summary": summary, "charts": charts,
        "scope_note": _NOTE,
        "counting_note": "唯一图点按图表、指标、期间、单位去重；有源值比较与定义不明可能重叠。未核含无有效比较或定义未明的已读数值点。"}


def build_chart_coverage(review: dict | None, *, schema_version=None) -> dict:
    """V3 distinguishes series identities; explicit V1/V2 remain replayable."""
    review = review or {}
    if schema_version is None:
        schema_version = ("chart-coverage-v3" if review.get("point_identity_version") == "chart-series-identity-v1"
            else "chart-coverage-v2")
    result = _build_coverage_v1(review, series_aware=schema_version == "chart-coverage-v3")
    if schema_version == "chart-coverage-v1":
        return result
    if schema_version not in {"chart-coverage-v2", "chart-coverage-v3"}:
        raise ValueError("图表覆盖版本无法核验")
    good = {"exact_label_matched", "approximate_consistent"}
    from .shared_evidence import chart_series_eligible, is_forecast_period
    by_id = {o.get("chart_id"): o for o in review.get("observations") or []}
    for chart in result["charts"]:
        original = by_id.get(chart["chart_id"], {})
        for point in chart["points"]:
            sources = [_number(c.get("source_value")) for c in point["checks"] if _number(c.get("source_value")) is not None]
            if (point["status"] == "conflict" and sources and _unit(point["unit"]) == "%"
                    and all(c.get("status") in _GOOD for c in point["checks"])):
                exponent = max(s.as_tuple().exponent for s in sources)
                # Only reconcile high-precision arithmetic tails, never ordinary
                # financial-version or visibly rounded source disagreements.
                if exponent <= -12:
                    with localcontext() as context:
                        context.prec = 80
                        rounded = {s.quantize(Decimal(1).scaleb(exponent), rounding=ROUND_HALF_UP) for s in sources}
                    if len(rounded) == 1 and not point["definition_unproved"]:
                        point["status"] = ("approximate_consistent" if any(r.get("approximate") or r.get("read_method") == "axis_estimate"
                            for r in point["readings"]) else "exact_label_matched")
                        point["arithmetic_precision_reconciled"] = True
            related = [s for s in original.get("series") or [] if _metric(s.get("metric")) == point["metric"]]
            if schema_version == "chart-coverage-v3":
                related = [{**s, **point["series_identity"]} for index, s in enumerate(original.get("series") or [])
                    if index in point.get("series_indices", [])]
            if is_forecast_period(point["raw_period"]) or any(is_forecast_period(p.get("nature"))
                    for s in related for p in s.get("points") or [] if str(p.get("period")) == point["raw_period"]):
                point.update(status="forecast_unproven", source_compared=False)
            elif related and any(not chart_series_eligible({**s, "chart_title": original.get("title", "")}) for s in related):
                point.update(status="definition_unproved" if point["definition_unproved"] else "scope_unproved", source_compared=False)
        latest_points = [p for p in chart["points"] if p.get("period") == chart.get("latest_period")
            and (schema_version != "chart-coverage-v3" or chart.get("latest_period") is not None)]
        supported = [p for p in latest_points if p["status"] in good]
        chart["latest_source_conclusion_supported"] = chart["latest_endpoint_supported"]
        chart["latest_endpoint_supported"] = bool(supported)
        chart["latest_read_series_count"] = len({(p["metric"], p["unit"], tuple(p["series_identity"].items())) if schema_version == "chart-coverage-v3"
            else p["metric"] for p in latest_points})
        chart["latest_supported_series_count"] = len({(p["metric"], p["unit"], tuple(p["series_identity"].items())) if schema_version == "chart-coverage-v3"
            else p["metric"] for p in supported})
        chart["all_read_points_supported"] = bool(chart["points"]) and all(p["status"] in good for p in chart["points"])
        chart["source_conclusion_available"] = chart["partially_supported"]
        chart["partially_supported"] = any(p["status"] in good for p in chart["points"]) or (
            chart["source_conclusion_available"] and not any(p["status"] in {"scope_unproved", "forecast_unproven"} for p in chart["points"]))
        chart["whole_chart_certified"] = False
    points = [p for c in result["charts"] for p in c["points"] if p["read"]]
    statuses = {s: sum(p["status"] == s for p in points) for s in sorted({p["status"] for p in points})}
    observed_ids = {c["chart_id"] for c in result["charts"]}
    catalog_ids = {c.get("chart_id") for c in review.get("charts") or [] if c.get("chart_id")}
    missing_ids = (catalog_ids - observed_ids) | set(review.get("unreviewed_chart_ids") or [])
    omitted = sum(len(item.get("titles") or []) for item in review.get("omitted") or [])
    result["schema_version"] = schema_version
    result["summary"].update(charts_latest_endpoint_supported=sum(c["latest_endpoint_supported"] for c in result["charts"]),
        charts_partially_supported=sum(c["partially_supported"] for c in result["charts"]),
        charts_all_read_points_supported=sum(c["all_read_points_supported"] for c in result["charts"]),
        certified_read_points=sum(p["status"] in good for p in points),
        uncompared_points=sum(not p["source_compared"] for p in points),
        raw_uncompared_points=sum(not any(_number(c.get("source_value")) is not None for c in p["checks"]) for p in points),
        numeric_source_compared_points=sum(any(_number(c.get("source_value")) is not None for c in p["checks"]) for p in points),
        unresolved_read_points=sum(p["status"] not in good | {"conflict"} for p in points),
        catalogued_charts=max(len(catalog_ids | observed_ids), len(observed_ids)) + omitted,
        unreviewed_charts=len(missing_ids), omitted_charts=omitted)
    result["summary"].update(source_compared_points=sum(p["source_compared"] for p in points),
        exact_label_matched_points=statuses.get("exact_label_matched", 0),
        approximate_consistent_points=statuses.get("approximate_consistent", 0),
        conflicting_points=statuses.get("conflict", 0),
        unchecked_points=sum(p["status"] not in good | {"conflict"} for p in points))
    result["point_status_counts"] = statuses
    result["inventory"] = {"unreviewed_chart_ids": sorted(missing_ids), "omitted": review.get("omitted") or []}
    if review.get("inventory_version"):
        gaps = review.get("inventory_gaps") or []
        result["inventory"].update(version=review["inventory_version"], gaps=gaps,
            scope=review.get("inventory_scope", ""))
        result["summary"].update(unresolved_inventory_pages=len(gaps),
            no_chart_candidates_detected=not catalog_ids and not observed_ids and not omitted and not gaps)
    result["counting_note"] = ("图点状态互斥分区，可相加为已读数值点总数；有源值对照是另一统计口径，"
        "不能与未核准数相加。全未对照与定义未明分别展示；全图准确率未测定。")
    if schema_version == "chart-coverage-v3":
        result["point_identity_version"] = "chart-series-identity-v1"
        result["counting_note"] += "唯一图点按图表、系列名称与范围/频率、指标、期间和单位去重；公司与基准系列分别计数。"
    return result
