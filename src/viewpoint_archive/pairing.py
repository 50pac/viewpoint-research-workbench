"""Pure atomic-claim pairing rules shared by analysis and correction."""

from __future__ import annotations

import re
from collections import Counter
from dataclasses import dataclass
from typing import Literal

from .domain import ChangeProposal, Record, Viewpoint
from .source_rules import REVENUE_TERMS, normalize_risk_subject


class PairingRejection(Record):
    proposal_index: int | None
    old_id: str | None
    new_id: str | None
    code: str
    reason: str
    disposition: Literal["rejected", "downgraded", "normalized"]


class CheckedAlignment(Record):
    pairs: list[ChangeProposal]
    rejections: list[PairingRejection]


_UNKNOWN = {"", "unknown", "未知", "未说明", "不详", "n/a", "none"}
_SUBJECTS = {"国内": "中国区", "国内市场": "中国区", "中国市场": "中国区",
             "海外市场": "海外", "境外": "海外", "公司": "公司整体", "整体": "公司整体"}
_METRICS = {"归母利润": "归母净利润", "归属于母公司股东的净利润": "归母净利润",
            "归属于上市公司股东的净利润": "归母净利润",
            "每股收益": "eps", "投资评级": "评级"}
_UNITS = {"亿": "亿元", "百万元人民币": "百万元", "％": "%"}
_BASIS = {"归属于母公司股东": "归母", "归属于上市公司股东": "归母"}


def _known(value: str | None) -> str | None:
    if value is None:
        return None
    result = "".join(value.split()).casefold()
    return None if result in _UNKNOWN else result


def _subject(value: str | None) -> str | None:
    value = _known(value)
    return _SUBJECTS.get(value, value)


def _metric(value: str | None, basis: str | None = None) -> str | None:
    value = _known(value)
    if value in {"净利润", "净利率"} and _known(basis) == "归母":
        return "归母" + value
    return _METRICS.get(value, value)


def _period(value: str | None) -> str | None:
    value = _known(value)
    if value is None:
        return None
    value = value.replace("—", "-").replace("–", "-")
    year = re.fullmatch(r"(\d{4})(?:年|全年)?", value)
    if year:
        return year[1]
    quarter = re.fullmatch(r"(\d{4})(?:年|-)?(?:q([1-4])|第?([一二三四1234])季度)", value)
    if quarter:
        number = quarter[2] or quarter[3]
        if number in "一二三四":
            number = str("一二三四".index(number) + 1)
        return f"{quarter[1]}-q{number}"
    half = re.fullmatch(r"(\d{4})(?:年|-)?(h[12]|上半年|下半年)", value)
    if half:
        suffix = {"上半年": "h1", "下半年": "h2"}.get(half[2], half[2])
        return f"{half[1]}-{suffix}"
    cumulative = re.fullmatch(r"(\d{4})(?:年|-)?(?:前三季度|q1-q3|9m)", value)
    if cumulative:
        return f"{cumulative[1]}-9m"
    return value


def claim_pair_key(claim: dict, quantity: dict | None = None) -> tuple:
    """One normalization contract for proposal generation and final pair checking."""
    basis = (quantity or {}).get("basis")
    subject = normalize_risk_subject(claim.get("subject")) if claim.get("kind") == "risk" else claim.get("subject")
    raw = claim.get("raw_metric")
    metric = raw if raw in REVENUE_TERMS else _metric(claim.get("metric"), basis)
    return claim.get("kind"), _subject(subject), metric, _period(claim.get("period")), claim.get("measure")


@dataclass(frozen=True)
class _Atom:
    point: Viewpoint
    location: dict

    @property
    def key(self) -> tuple:
        return claim_pair_key(self.point.claim.model_dump(),
                              self.point.quantity.model_dump() if self.point.quantity else None)


def _atoms(points: list[dict]) -> list[_Atom]:
    result = []
    for raw in points:
        point = Viewpoint.model_validate({k: raw[k] for k in Viewpoint.model_fields if k in raw})
        result.append(_Atom(point, raw.get("verified_quote") or raw["quote"]))
    return result


def _same_atom(left: _Atom, right: _Atom) -> bool:
    if left.key != right.key:
        return False
    a, b = left.location, right.location
    if (a["document_id"], a["page"]) != (b["document_id"], b["page"]):
        return False
    if all("start" in p and "end" in p for p in (a, b)):
        return max(a["start"], b["start"]) < min(a["end"], b["end"])
    return a["text"] in b["text"] or b["text"] in a["text"]


def _quantity_conflict(old: _Atom, new: _Atom) -> str | None:
    for atom in (old, new):
        point, claim = atom.point, atom.point.claim
        quantity = point.quantity
        if quantity is None:
            continue
        if claim.kind in {"forecast", "fact"}:
            expected = "forecast" if claim.kind == "forecast" else "actual"
            if quantity.nature != expected:
                return "原子种类与数值的实际／预测性质冲突"
        metric = _metric(quantity.metric, quantity.basis)
        if metric and atom.key[2] and metric != atom.key[2]:
            return "原子指标与数值指标冲突"
        if _period(quantity.period) and atom.key[3] and _period(quantity.period) != atom.key[3]:
            return "原子期间与数值期间冲突"
    left, right = old.point.quantity, new.point.quantity
    if left is None or right is None:
        return None
    for name, normalizer in (
        ("company", _known), ("nature", _known), ("scope", _subject),
        ("basis", lambda s: _BASIS.get(_known(s), _known(s))),
        ("unit", lambda s: _UNITS.get(_known(s), _known(s))),
    ):
        a, b = normalizer(getattr(left, name)), normalizer(getattr(right, name))
        if a and b and a != b:
            return f"数值的{name}口径冲突"
    # Cross-period actual observations can differ in period type; they are never a revision ratio.
    if old.key[0] != "fact" or old.key[3] == new.key[3]:
        a, b = _known(left.period_type), _known(right.period_type)
        if a and b and a != b:
            return "数值的期间类型冲突"
    return None


def _pair_rule(change: ChangeProposal, before: _Atom | None, after: _Atom | None,
               coverage: dict) -> tuple[str | None, str | None, str | None]:
    """Return resulting kind, diagnostic code, reason; no kind means refusal."""
    if before is None and after is None:
        return None, "empty_pair", "配对不能两侧都为空"
    if change.kind in {"changed", "maintained", "fact_update"} and (before is None or after is None):
        return None, "missing_side", "变化、维持或事实更新缺少一侧观点"
    if (change.kind == "new" and before is not None) or (change.kind == "not_mentioned" and after is not None):
        return None, "invalid_side", "新增或未再提及的空侧不符合定义"
    if before is None or after is None:
        if change.kind in {"new", "not_mentioned"} and not (
            coverage and all(c.get("complete") and c.get("extraction_complete") for c in coverage.values())
        ):
            return "uncertain", "coverage_incomplete", "页面覆盖或观点抽取未证明穷尽，不能确认新增或消失"
        return change.kind, None, None
    a, b = before.key, after.key
    if a[0] != "unknown" and b[0] != "unknown" and a[0] != b[0]:
        return None, "kind_mismatch", "不同原子种类不能配对"
    for index, name in ((1, "subject"), (2, "metric")):
        if a[index] and b[index] and a[index] != b[index]:
            return None, f"{name}_mismatch", f"观点的{name}不同，拒绝强配"
    if "unknown" in (a[0], b[0]) or any(x is None for x in (*a[1:3], *b[1:3])):
        return "uncertain", "unknown_key", "原子种类、对象或指标不明，保留待核"
    if a[4] != "unknown" and b[4] != "unknown" and a[4] != b[4]:
        return None, "measure_mismatch", "原文金额、增速或比率的量度不同，拒绝互配"
    if a[0] in {"fact", "forecast"} and (
        "unknown" in (a[4], b[4]) or before.point.claim.raw_metric is None or after.point.claim.raw_metric is None
    ):
        return "uncertain", "unknown_measure", "财务指标原词或量度未明确，保留待核"
    if a[0] in {"forecast", "fact"} and (a[3] is None or b[3] is None):
        return "uncertain", "unknown_period", "财务目标期或观察期不明，保留待核"
    if a[0] == "forecast" and not all(
        re.fullmatch(r"\d{4}(?:-(?:q[1-4]|h[12]|9m))?", period) for period in (a[3], b[3])
    ):
        return "uncertain", "non_atomic_forecast_period", "预测目标期间不是一个明确单期，须拆分后复核"
    if a[0] == "forecast" and a[3] != b[3]:
        return None, "forecast_period_mismatch", "预测只能比较同一目标期间，不能把预测滚动当修订"
    conflict = _quantity_conflict(before, after)
    if conflict:
        return "uncertain", "quantity_conflict", conflict
    if a[0] == "fact" and a[3] != b[3]:
        return "fact_update", "cross_period_fact", "不同观察期的经营事实更新，不是同年预测修订"
    if change.kind == "fact_update" and (a[0] != "fact" or a[3] == b[3]):
        return "uncertain", "invalid_fact_update", "事实更新必须是不同观察期的实际事实"
    return change.kind, None, None


def check_alignment(proposals: list[ChangeProposal], old_points: list[dict], new_points: list[dict],
                    coverage: dict, *, occupied: dict[str, list[dict]] | None = None) -> CheckedAlignment:
    """Keep valid atomic pairs and expose every refusal and unpaired claim without mutation."""
    atoms = {"old": _atoms(old_points), "new": _atoms(new_points)}
    taken = {side: _atoms((occupied or {}).get(side, [])) for side in atoms}
    maps = {side: {p.point.id: p for p in rows} for side, rows in atoms.items()}
    for side, rows in atoms.items():
        if len(maps[side]) != len(rows):
            raise ValueError(f"{side}侧观点id重复，不能建立无歧义索引")
    rejections, pairs = [], []
    resolved = []
    for i, change in enumerate(proposals):
        before, after = maps["old"].get(change.old_id), maps["new"].get(change.new_id)
        missing = (change.old_id is not None and before is None) or (change.new_id is not None and after is None)
        resolved.append((i, change, before, after, missing))
    uses = Counter((side, point.point.id) for _, _, before, after, missing in resolved if not missing
                   for side, point in (("old", before), ("new", after)) if point is not None)

    def record(i, change, code, reason, disposition="rejected"):
        rejections.append(PairingRejection(proposal_index=i, old_id=change.old_id,
                                          new_id=change.new_id, code=code, reason=reason,
                                          disposition=disposition))

    consumed = {"old": set(), "new": set()}
    for i, change, before, after, missing in resolved:
        if missing:
            record(i, change, "missing_id", "模型引用了不存在的原子观点编号")
            continue
        conflict = False
        for side, point in (("old", before), ("new", after)):
            if point is None:
                continue
            if uses[(side, point.point.id)] > 1 or any(
                other.point.id != point.point.id and _same_atom(point, other) for other in atoms[side]
            ):
                record(i, change, "duplicate_atom", "同一原子被重复抽取或消费；所有冲突配对均拒绝")
                conflict = True
                break
            if any(_same_atom(point, other) for other in taken[side]):
                record(i, change, "occupied_atom", "该来源原子已被其他条目使用，改编号不能重复消费")
                conflict = True
                break
        if conflict:
            continue
        kind, code, reason = _pair_rule(change, before, after, coverage)
        if code:
            disposition = "rejected" if kind is None else "downgraded" if kind == "uncertain" else "normalized"
            if disposition != "normalized" or kind != change.kind:
                record(i, change, code, reason, disposition)
        if kind is None:
            continue
        updates = {"kind": kind}
        if kind != change.kind and reason:
            updates["explanation"] = f"程序校验：{reason}。模型原说明：{change.explanation}"
        pairs.append(change.model_copy(update=updates))
        for side, point in (("old", before), ("new", after)):
            if point:
                consumed[side].add(point.point.id)
    for side, rows in atoms.items():
        for point in rows:
            if point.point.id in consumed[side]:
                continue
            explanation = "该原子未取得合法对应项，保留待核；不代表观点新增、撤回或错误。"
            if any(_same_atom(point, other) for other in taken[side]):
                explanation = "该原子与其他条目占用的来源判断重叠，本次修订未获得独立配对。"
            pairs.append(ChangeProposal(old_id=point.point.id if side == "old" else None,
                                        new_id=point.point.id if side == "new" else None,
                                        kind="uncertain", explanation=explanation, questions=[]))
    return CheckedAlignment(pairs=pairs, rejections=rejections)
