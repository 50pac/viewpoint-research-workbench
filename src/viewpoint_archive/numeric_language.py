"""Conservative language checks for unsupported numerical derivations.

This module detects reliance described in an assessment; it does not prove an
arithmetic result. Negation is local to each operation, so a denial in one clause
cannot exempt a different calculation elsewhere in the explanation.
"""
from __future__ import annotations

import re
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation

_DERIVATION = re.compile(r"自行计算|隐含|推算|倒算|反推|折算|换算|测算|推导|计算")
_CLAUSE_BREAK = re.compile(r"[，,；;。！？!?\n]|但是|然而|不过|而是|但|却")
_NEGATION_WORD = re.compile(
    r"(?:无需|无须|无法|不需要|不需|不必|不曾|不能|不可|不应|不得|"
    r"不涉及|不依赖|不使用|不采用|不进行|不做|不作|不包含|不含|"
    r"未曾|未经|未能|未做|未作|未进行|未涉及|未使用|未采用|未包含|未含|未|"
    r"并非|不是|非|不存在|没有必要|没有(?:进行|使用|采用)?|避免|禁止|无)"
)
_NEGATION_FILLERS = (r"(?:任何|额外|进一步|另行|重新|再次|再行|再|自行|人工|手动|直接|间接|"
                     r"进行|通过|采用|使用|涉及|的|隐含|推算|倒算|反推|计算|换算|折算|测算|或|和|及|与|、)")
_NEGATION_TAIL = re.compile(
    _NEGATION_FILLERS + r"*(?:(?:对[^，,；;。！？!?]{1,12}进行)|"
    r"(?:根据|依据|据|按)[^，,；;。！？!?]{1,12})?" + _NEGATION_FILLERS + r"*$"
)
_NEGATES_DENIAL = re.compile(
    r"(?:并非|不是|不代表|不等于|不能认定|不能说|未必|不认为|不能认为|"
    r"无法认定|不能证明|无法证明|不能确认|无法确认|不能确定|无法确定|未确认|未能确认|未证明|不确定)\s*$"
)
_ROUNDING = re.compile(r"四舍五入|舍入|取整|按(?:研报|报告)?(?:的)?精度|保留.{0,5}小数")
_NUMBER = re.compile(r"(?<![\d.])(?P<value>[+-]?\d+(?:\.\d+)?)(?P<unit>个百分点|亿元|万元|亿|元|[%％]|倍)?")


def _locally_denied(text: str, start: int, end: int) -> bool:
    boundary = 0
    for match in _CLAUSE_BREAK.finditer(text, 0, start):
        boundary = match.end()
    prefix = text[max(boundary, start - 80):start]
    for denial in reversed(list(_NEGATION_WORD.finditer(prefix))):
        if (_NEGATION_TAIL.fullmatch(prefix[denial.end():])
                and not _NEGATES_DENIAL.search(prefix[:denial.start()])):
            return True
    # The operation may be the grammatical subject of an explicit denial.
    return bool(re.match(r"(?:也|均)?(?:无需进行|无须进行|未进行|没有进行|并非必要|不必要)", text[end:]))


def _verified_rounding(text: str, operation: re.Match) -> bool:
    """Exempt only explicit precision changes whose two amounts actually round."""
    if operation.group() not in {"换算", "计算"}:
        return False
    left = max(0, operation.start() - 60)
    right = min(len(text), operation.end() + 45)
    prior_breaks = list(_CLAUSE_BREAK.finditer(text, 0, operation.start()))
    clause_start = prior_breaks[-1].end() if prior_breaks else 0
    following_break = _CLAUSE_BREAK.search(text, operation.end())
    clause_end = following_break.start() if following_break else len(text)
    context = text[clause_start:clause_end]
    if not _ROUNDING.search(context):
        return False
    before = list(_NUMBER.finditer(text, left, operation.start()))
    after = _NUMBER.search(text, operation.end(), right)
    if not before or after is None:
        return False
    a, b = before[-1], after
    if (a['unit'] or '').replace('％', '%') != (b['unit'] or '').replace('％', '%'):
        return False
    old, new = a['value'], b['value']
    old_places = len(old.partition('.')[2])
    new_places = len(new.partition('.')[2])
    if new_places >= old_places:
        return False
    try:
        rounded = Decimal(old).quantize(Decimal(1).scaleb(-new_places), rounding=ROUND_HALF_UP)
        return rounded == Decimal(new)
    except InvalidOperation:
        return False


def requires_unproved_derivation(explanation: str) -> bool:
    """Whether any affirmative derivation wording needs a source arithmetic proof.

    Explicitly negated operations and verifiable rounding at unchanged units do
    not trigger the guard. Every other occurrence remains conservative, including
    an affirmative operation following a separately negated one.
    """
    text = re.sub(r"\s+", "", explanation or "")
    for operation in _DERIVATION.finditer(text):
        if _locally_denied(text, operation.start(), operation.end()):
            continue
        if _verified_rounding(text, operation):
            continue
        return True
    return False
