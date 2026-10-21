"""Two actionable conclusion groups, with unchanged items kept as reference.

Certainty concerns a source-proven report change, not a forecast's truth or its causes.
"""
from __future__ import annotations

import copy
import re
from collections import Counter
from decimal import Decimal, InvalidOperation

from .pairing import claim_pair_key

GROUP_LABELS = {"confirmed_change": "已确认变化", "possible_change": "可能变化／待核", "unchanged": "已确认未变化（对照）"}
_RATINGS = re.compile(r"优于大市|弱于大市|跑赢行业|跑输行业|同步大市|买入|增持|减持|卖出|中性|持有|推荐")
_RATING_UNCERTAIN = re.compile(r"不再|暂不|尚未|未予|不予|取消|撤销|撤回|终止|否认|否定|不维持|不建议|不推荐|不能|不可|不会|无意|尚不|未给予|拟|计划|可能|预计|有望|将|待")
_RATING_CONDITIONAL = re.compile(r"如果|假如|假设|倘若|若|条件下|为前提")


def _verified(point):
    quote = (point or {}).get("verified_quote") or {}
    return (quote and all(quote.get(k) is not None for k in
            ("document_id", "page", "text", "start", "end", "source_sha256", "text_sha256"))
            and quote["start"] >= 0 and quote["end"] > quote["start"]
            and len(quote["text"]) == quote["end"] - quote["start"])


def _overlaps(point, observation):
    quote = (point or {}).get("verified_quote") or {}
    source = (observation or {}).get("quote") or {}
    return (quote.get("document_id") == source.get("document_id") and quote.get("page") == source.get("page")
            and max(quote.get("start", -1), source.get("start", -1))
            < min(quote.get("end", -1), source.get("end", -1)))


def forecast_context(finding, rows):
    if finding.get("review_status") == "pending":
        return None
    for row in rows:
        points = [(side, finding.get(side)) for side in ("old", "new") if finding.get(side)]
        if not points:
            continue
        matches = True
        for side, point in points:
            claim = point.get("claim") or {}
            candidates = row.get("candidates", {}).get(side, [])
            if not (claim.get("kind") == "forecast" and claim.get("measure") == "amount"
                    and claim_pair_key(claim)[1] == "公司整体"
                    and claim_pair_key(claim)[2:4] == (row["metric"], row["year"])
                    and _verified(point) and any(_overlaps(point, value) for value in candidates)):
                matches = False
        if matches:
            return row
    return None


def _valid_forecast_row(row):
    if not row or row.get("status") != "reported_comparison":
        return False
    try:
        a, b = row["old"], row["new"]
        values = [Decimal(value["value"]) for value in (a, b)]
        return (all(value.is_finite() for value in values) and a["unit"] == b["unit"]
                and all(_verified({"verified_quote": value["quote"]})
                        and value.get("comparable_as_point", True) for value in (a, b))
                and values[1] - values[0] == Decimal(row["difference"]))
    except (KeyError, InvalidOperation, TypeError):
        return False


def classify_finding(finding, forecast_rows=()):
    def result(category, reason, scope=""):
        return {"category": category, "label": GROUP_LABELS[category], "reason": reason, "scope": scope}

    if finding.get("source_identity", {}).get("status") == "page_identity_unresolved":
        return result("possible_change", finding["source_identity"]["reason"],
                      "观点原文保留；所在页公司归属未明确，不计为已确认变化。")
    if finding.get("review_status") == "pending":
        return result("possible_change", "人工纠正尚在重判，不能沿用旧版的确定结论。")
    old, new = finding.get("old"), finding.get("new")
    if not old or not new:
        context = forecast_context(finding, forecast_rows)
        reason = context["conclusion"] if context else "只取得一侧观点，不能确认新增、撤回或变化。"
        return result("possible_change", reason)
    if not (_verified(old) and _verified(new)):
        return result("possible_change", "两侧引用尚未完成来源和字符位置核验。")
    a, b = claim_pair_key(old.get("claim", {})), claim_pair_key(new.get("claim", {}))
    if a != b or a[0] == "unknown" or any(x in (None, "unknown", "") for x in (a[1], a[2], a[4])):
        return result("possible_change", "两侧对象、指标、期间或量度不一致／未明确；跨期更新仍需同口径对照。")
    row = finding.get("reported_forecast_comparison")
    if _valid_forecast_row(row) and forecast_context(finding, [row]):
        try:
            difference = Decimal(row["difference"])
            expected = Decimal(row["new"]["value"]) - Decimal(row["old"]["value"])
        except (KeyError, InvalidOperation, TypeError):
            return result("possible_change", "预测金额的绑定或算术证明尚不完整。")
        if expected != difference:
            return result("possible_change", "预测金额与差额证明不一致。")
        return result("unchanged" if difference == 0 else "confirmed_change", row["conclusion"],
                      "仅确认同目标年正文列示预测的变化；经营归因、会计可比性与未来实现另行核查。")
    context = forecast_context(finding, forecast_rows)
    if context and context.get("status") != "reported_comparison":
        return result("possible_change", context["conclusion"])
    if a[0] == "rating":
        texts = [p["verified_quote"]["text"] for p in (old, new)]
        uncertain = any(_RATING_CONDITIONAL.search(text) or any(
            _RATINGS.search(clause) and _RATING_UNCERTAIN.search(clause)
            for clause in re.split(r"[，,；;。！？!?]", text)) for text in texts)
        if uncertain:
            return result("possible_change", "评级原文包含否定、意向或条件表述，不能仅凭评级词确认变化或维持。")
        ratings = [set(_RATINGS.findall(p["verified_quote"]["text"])) for p in (old, new)]
        if all(len(values) == 1 for values in ratings):
            before, after = (next(iter(values)) for values in ratings)
            return result("unchanged" if before == after else "confirmed_change",
                          f"研报明示评级由“{before}”变为“{after}”。" if before != after else f"两份研报均明确给出“{before}”评级。",
                          "仅确认原文评级表述，不表示评级合理或收益可实现。")
    if (finding.get("kind") == "maintained" and a[4] == "qualitative"
            and "".join(old["verified_quote"]["text"].split()) == "".join(new["verified_quote"]["text"].split())):
        return result("unchanged", "同一对象和主题的两侧原文表述一致，未发现该项发生变化。", "仅为原文对照，解释的证据状态另列。")
    return result("possible_change", "已取得两侧原文，但尚无足够的同口径数值证明或明确评级差异来确认变化。")


def group_results(snapshot):
    """Return all items once; do not confuse one-sided candidates with confirmed changes."""
    grouped = {key: [] for key in GROUP_LABELS}
    from .research_source_identity import identity_risks
    for row in snapshot.get("financial_analysis", {}).get("conclusions", []):
        if row.get("status") != "calculated" or row.get("category") not in {"confirmed_change", "unchanged"}:
            continue
        category = row["category"]
        grouped[category].append({"type": "financial", "id": row["id"], "row": copy.deepcopy(row),
            "classification": {"category": category, "label": GROUP_LABELS[category],
                "reason": row["conclusion"], "scope": row["scope"]}})
    covered_forecasts = set()
    rows = snapshot.get("forecast_comparisons", [])
    for finding in snapshot.get("findings", []):
        classification = classify_finding(finding, rows)
        grouped[classification["category"]].append({"type": "finding", "id": finding["id"],
            "classification": classification})
        context = forecast_context(finding, rows)
        # A one-sided or otherwise uncertain finding can refer to a valid
        # annual forecast row without proving that revision itself. Keep the
        # independent source-bound comparison visible until a confirmed pair
        # actually represents both sides of the same numerical comparison.
        if (context and finding.get("old") and finding.get("new")
                and classification["category"] in {"confirmed_change", "unchanged"}
                and _valid_forecast_row(context)):
            covered_forecasts.add((context["year"], context["metric"]))
    for row in rows:
        if (row["year"], row["metric"]) in covered_forecasts:
            continue
        # A source-bound series may contain an annual target omitted by model selection.
        risks = [risk for side in ("old", "new") for risk in identity_risks(snapshot, (row.get(side) or {}).get("quote") or {})]
        confirmed = _valid_forecast_row(row) and not risks
        if risks:
            row = {**row, "source_identity": {"status": "page_identity_unresolved", "pages": risks},
                "conclusion": "预测所在页的公司归属待核，暂不确认预测修订；原文比较留存：" + row["conclusion"]}
        category = ("unchanged" if Decimal(row["difference"]) == 0 else "confirmed_change") if confirmed else "possible_change"
        grouped[category].append({"type": "forecast", "id": f"forecast-{row['year']}-{row['metric']}",
            "row": row, "classification": {"category": category, "label": GROUP_LABELS[category],
                "reason": row["conclusion"], "scope": row["basis"]}})
    review = snapshot.get("chart_review", {})
    by_semantic = {}
    aliases = {"parent_net_margin": "financial-insight-parent_profit_revenue_share",
               "period_expense_ratio": "financial-ratio-four_expense_ratio"}
    for row in review.get("chart_conclusions", []):
        if row.get("status") != "calculated" or row.get("category") not in {"confirmed_change", "unchanged"}:
            continue
        category, key = row["category"], row.get("semantic_key") or row["id"]
        reference = copy.deepcopy({"chart_id": row["chart_id"], "source": row.get("chart_source", {}),
                     "chart_consistency": row.get("chart_consistency", {})})
        existing = by_semantic.get(key)
        if existing is None:
            metric = row.get("metric", "")
            candidate_ids = {"financial-" + metric, "financial-ratio-" + metric,
                             aliases.get(metric, "")}
            # Reuse only the same source PDF, metric, interval and numerical inputs.
            for item in grouped[category]:
                financial = item.get("row", {})
                if item["type"] != "financial" or item["id"] not in candidate_ids:
                    continue
                def signature(values):
                    return sorted((v.get("metric", ""), str(v.get("amount_cny", "")),
                                   str(v.get("interval", {}).get("start", "")),
                                   str(v.get("interval", {}).get("end", ""))) for v in values)
                if (financial.get("pdf_sha256") == row.get("pdf_sha256")
                        and signature(financial.get("values", [])) == signature(row.get("source_values", []))):
                    existing = item
                    break
        if existing is None:
            existing = {"type": "chart_conclusion", "id": row["id"], "row": copy.deepcopy(row),
                "classification": {"category": category, "label": GROUP_LABELS[category],
                    "reason": row["conclusion"], "scope": row["scope"]}}
            grouped[category].append(existing)
        by_semantic[key] = existing
        refs = existing["row"].setdefault("chart_refs", [])
        if reference not in refs:
            refs.append(reference)
    from .chart_pending_review import chart_pending_reviews
    chart_pending = chart_pending_reviews(review)
    for row in review.get("observations", []):
        pending = chart_pending.get(row["chart_id"])
        if row.get("grounding", {}).get("confirmed_subclaims") and not pending:
            # Generic untested history stays in coverage. Concrete missing or
            # conflicting points remain actionable beside valid subclaims.
            continue
        displayed = copy.deepcopy(row)
        if pending:
            displayed["pending_review"] = pending
        grouped["possible_change"].append({"type": "chart", "id": row["chart_id"], "row": displayed,
            "classification": {"category": "possible_change", "label": GROUP_LABELS["possible_change"],
                "reason": pending["reason"] if pending else row.get("reading", "图表尚待核对。"),
                "scope": pending["scope"] if pending else row.get("scope", "图表视觉线索，待原格复核。")}})
    topic_metrics = {"dividend_per_share", "dividend_payout_ratio", "dividend_yield", "buyback_budget",
                     "target_price", "investment_rating", "disclosed_risk_list"}
    for topic in (snapshot.get("critical_topic_review") or {}).get("topics") or []:
        for row in topic.get("comparisons") or []:
            if row.get("metric") not in topic_metrics or row.get("status") not in {"reported_change", "reported_unchanged"}:
                continue
            if not all(_verified({"verified_quote": (row.get(side) or {}).get("quote")}) for side in ("old", "new")):
                continue
            risks = [risk for side in ("old", "new") for risk in identity_risks(snapshot, (row.get(side) or {}).get("quote") or {})]
            if risks:
                identity = row.get("id") or f"topic-{topic['key']}-{row['metric']}-{row.get('period')}"
                projected = {**row, "source_identity": {"status": "page_identity_unresolved", "pages": risks},
                    "conclusion": "重要主题所在页的公司归属待核，暂不确认变化；原文比较留存：" + row["conclusion"]}
                grouped["possible_change"].append({"type": "critical_topic", "id": identity, "row": projected,
                    "topic": topic["label"], "classification": {"category": "possible_change",
                    "label": GROUP_LABELS["possible_change"], "reason": projected["conclusion"], "scope": row["scope"]}})
                continue
            if row["metric"] == "investment_rating" and any(
                classify_finding(f, rows)["category"] in {"confirmed_change", "unchanged"}
                and all(f.get(s) and (f[s].get("claim") or {}).get("kind") == "rating"
                    and _overlaps(f[s], row[s]) for s in ("old", "new")) for f in snapshot.get("findings") or []):
                continue
            category = "confirmed_change" if row["status"] == "reported_change" else "unchanged"
            identity = row.get("id") or f"topic-{topic['key']}-{row['metric']}-{row.get('period')}"
            grouped[category].append({"type": "critical_topic", "id": identity, "row": copy.deepcopy(row),
                "topic": topic["label"], "classification": {"category": category, "label": GROUP_LABELS[category],
                    "reason": row["conclusion"], "scope": row["scope"]}})
    return grouped


def conclusion_profile(snapshot):
    """Separate numerical proof from report revisions and investment judgments."""
    view = {**snapshot, "findings": [{**f, "id": f.get("id", f"display-{i}")}
             for i, f in enumerate(snapshot.get("findings") or [])]}
    groups = group_results(view)
    kinds = {"historical_financial": {"financial", "chart_conclusion"},
             "reported_revision": {"finding", "forecast"}, "critical_topic": {"critical_topic"}}
    labels = {"historical_financial": "历史财务与图表数值变化", "reported_revision": "研报观点与预测修订",
              "critical_topic": "分红回购等重要主题表述变化"}
    return {"schema_version": "conclusion-profile-v1", "categories": [{"key": key, "label": labels[key],
        "confirmed": sum(i["type"] in types for i in groups["confirmed_change"]),
        "unchanged": sum(i["type"] in types for i in groups["unchanged"])} for key, types in kinds.items()],
        "possible": len(groups["possible_change"]),
        "scope": "以上为不同性质的证据结论条目，可能描述同一经营变化；不能相加作为独立投资机会或投资判断数量。"}


def result_counts(snapshot):
    groups = group_results(snapshot)
    counts = {key: len(values) for key, values in groups.items()}
    counts.update(paired=sum(bool(f.get("old")) and bool(f.get("new")) for f in snapshot.get("findings", [])),
                  one_sided=sum(not (f.get("old") and f.get("new")) for f in snapshot.get("findings", [])))
    return counts


def model_usage(snapshot):
    hits = snapshot.get("model_cache_hits")
    return {"new_attempts": snapshot.get("model_new_attempts", snapshot.get("budget_used", 0)), "cache_reuses": hits,
            "cache_by_task": dict(Counter(snapshot.get("model_cache_tasks", [])))}
