"""Source-bound industry applicability, separate from missing financial cells.

This small classifier only enables bank guards after bank balance-sheet rows
and a second statement/issuer cue were located in the selected original.  A
company name, free-form industry flag or research note alone is not sufficient.
It changes no numerical proof, and unsupported/legacy profiles stay unknown.
"""
from __future__ import annotations

import hashlib
import json
import re

SCHEMA = "financial-applicability-v1"
BANK_NOT_APPLICABLE_DIMENSIONS = frozenset({
    "current_ratio", "quick_ratio", "receivables_days", "inventory_days", "payables_days_cost_proxy",
    "cash_cycle_cost_proxy", "payables_days_purchases", "cash_net_profit", "cash_after_capex",
    "interest_bearing_debt", "net_cash", "interest_bearing_debt_floor", "net_cash_ceiling",
})
BANK_CASH_QUALITY_INSIGHTS = frozenset({"cash_parent_profit_multiple", "cash_revenue_ratio"})
BANK_METHOD_SOURCES = (
    {"title": "财政部：金融企业财务报表格式及银行专用项目",
     "url": "https://kjs.mof.gov.cn/gongzuotongzhi/201812/t20181227_3109872.htm"},
    {"title": "财政部：企业会计准则第31号——现金流量表",
     "url": "https://kjs.mof.gov.cn/zt/kjzzss/kuaijizhunzeshishi/200806/t20080618_46250.htm"},
    {"title": "CFA Institute：金融机构财务分析",
     "url": "https://www.cfainstitute.org/insights/professional-learning/refresher-readings/2026/analysis-of-financial-institutions"},
)
_LABELS = {
    "bank_loans": ("发放贷款和垫款", "发放贷款及垫款", "客户贷款和垫款", "客户贷款及垫款",
                   "贷款和垫款", "贷款及垫款"),
    "bank_deposits": ("吸收存款", "客户存款"),
    "bank_net_interest": ("利息净收入", "净利息收入"),
    "bank_net_fee": ("手续费及佣金净收入", "净手续费及佣金收入"),
}
_SHA = re.compile(r"^[0-9a-f]{64}$")
_STATEMENT = re.compile(r"合并(?:及|和)?(?:本行|银行|公司)?(?:资产负债表|财务状况表)")


def _compact(text):
    return re.sub(r"\s+", "", str(text or ""))


def _digest(payload):
    return hashlib.sha256(json.dumps(payload, ensure_ascii=False, sort_keys=True,
                                    separators=(",", ":")).encode()).hexdigest()


def unknown_profile(reason="尚无足够原文证明银行行业适用性，保持已有分析口径。"):
    return {"schema_version": SCHEMA, "kind": "unknown", "status": "unclassified",
            "reason": reason, "evidence": []}


def _find(text, literal):
    return re.search(r"\s*".join(re.escape(char) for char in literal), text)


def _quote(document, page, match, role):
    return {"role": role, "document_id": document.id, "source_sha256": document.sha256,
            "physical_page": page.number, "page_text_sha256": hashlib.sha256(page.text.encode()).hexdigest(),
            "start_offset": match.start(), "end_offset": match.end(),
            "exact_text": page.text[match.start():match.end()]}


def build_financial_profile(document):
    """Inspect every native-text page; return quoted classification or unknown.

    This is an applicability aid, not an assertion about regulatory licensing.
    Original prose and offsets are retained so the workflow can replay cues.
    Generic accounting policies and a bank customer mentioned by an industrial
    company must not turn that company into a bank.
    """
    if document.meta.kind != "disclosure":
        return unknown_profile("研报及其他非财务披露不用于自动确定发行人的银行行业适用性。")
    evidence, bank_balance_pages, balance_blocks = {}, [], {}
    pages = [page for page in document.pages if page.status == "text"]
    issuer_name = _compact(document.meta.company)
    bank_name = "银行" in issuer_name
    for index, page in enumerate(pages):
        text = page.text
        compact = _compact(text)
        # A balance sheet may continue after its heading; inspect all pages,
        # but retain a short, explicit physical-page statement window.
        previous = pages[max(0, index - 2):index + 1]
        statements = [p for p in previous if page.number - p.number <= 2
                      and _STATEMENT.search(_compact(p.text))]
        labels = {}
        if statements:
            for role in ("bank_loans", "bank_deposits"):
                for literal in _LABELS[role]:
                    match = _find(text, literal)
                    if match and re.match(r"[\s（(]*(?:[\d一二三四五六七八九十]+[)）]?\s*)?[-−－(（]?\d",
                                          text[match.end():match.end() + 80]):
                        labels[role] = _quote(document, page, match, role)
                        break
        if labels:
            heading_page = statements[-1]
            block = balance_blocks.setdefault(heading_page.number, {})
            # A long balance sheet can repeat its consolidated heading on the
            # liabilities continuation. Retain the nearby asset-side witness
            # instead of requiring both sides to fit one physical page.
            for previous_number, previous_block in balance_blocks.items():
                if 0 < heading_page.number - previous_number <= 2:
                    block.update({role: row for role, row in previous_block.items() if role not in block})
            block.update({role: row for role, row in labels.items() if role not in block})
            if {"bank_loans", "bank_deposits"} <= block.keys():
                bank_balance_pages.extend(row["physical_page"] for row in block.values()
                                          if row["physical_page"] not in bank_balance_pages)
                evidence.update({role: row for role, row in block.items() if role not in evidence})
                heading_match = re.search(r"合\s*并(?:\s*[及和])?(?:\s*本\s*行|\s*银\s*行|\s*公\s*司)?\s*资\s*产\s*负\s*债\s*表|合\s*并\s*财\s*务\s*状\s*况\s*表", heading_page.text)
                if heading_match:
                    evidence.setdefault("bank_statement", _quote(document, heading_page, heading_match, "bank_statement"))
        if re.search(r"(?:合并|本行|银行).{0,8}(?:利润表|损益表)", compact):
            for role in ("bank_net_interest", "bank_net_fee"):
                for literal in _LABELS[role]:
                    match = _find(text, literal)
                    if match and re.search(r"\d", text[match.end():match.end() + 80]):
                        evidence.setdefault(role, _quote(document, page, match, role))
                        break
        if bank_name:
            # The metadata name must also occur in the original. A short name
            # is only corroboration, never the primary bank classification cue.
            match = _find(text, issuer_name)
            if match:
                evidence.setdefault("bank_issuer", _quote(document, page, match, "bank_issuer"))
    required = {"bank_loans", "bank_deposits", "bank_statement"}
    corroborated = "bank_issuer" in evidence or {"bank_net_interest", "bank_net_fee"} <= evidence.keys()
    if not required <= evidence.keys() or not corroborated:
        return unknown_profile()
    payload = {"schema_version": SCHEMA, "kind": "bank", "status": "source_classified",
               "document_id": document.id, "source_sha256": document.sha256,
               "basis": "原件合并资产负债表同时列示银行贷款与存款，并有原文发行人/银行利润表交叉线索。",
               "reason": "银行存贷款属于经营活动，工业毛利、贸易营运资金及OCF/利润质量解释不直接适用。",
               "evidence": [evidence[key] for key in sorted(evidence)],
               "scanned_pages": len(document.pages), "bank_balance_pages": bank_balance_pages,
               "scope": "仅确定银行核心业务的分析适用性；不认证全部附注、不证明数值正确、不提供监管评级。"}
    return {**payload, "profile_sha256": _digest(payload)}


def resolve_financial_profile(raw):
    """Accept only this version's profile bound to this exact original.

    The workflow builds profiles from the saved Document; this verifies profile
    integrity and provenance references, not a substitute for rereading source.
    A bare ``industry='bank'`` or a copied profile from another filing is ignored.
    """
    profile = raw.get("analysis_profile") if isinstance(raw, dict) else None
    if not isinstance(profile, dict) or profile.get("kind") != "bank":
        return unknown_profile()
    payload = {key: value for key, value in profile.items() if key != "profile_sha256"}
    dimensions = raw.get("dimensions") or (raw.get("analysis") or {}).get("dimensions") or {}
    sha = raw.get("source_sha256") or dimensions.get("pdf_sha256")
    if (profile.get("schema_version") != SCHEMA or profile.get("status") != "source_classified"
            or not _SHA.fullmatch(str(sha or ""))
            or profile.get("source_sha256") != sha or profile.get("document_id") != raw.get("document_id")
            or profile.get("profile_sha256") != _digest(payload)):
        return unknown_profile("行业适用性证明与本份原件不一致，未套用银行规则。")
    rows = profile.get("evidence")
    if not isinstance(rows, list):
        return unknown_profile("行业适用性缺少可追溯原文线索。")
    roles = set()
    for row in rows:
        if (not isinstance(row, dict) or row.get("source_sha256") != sha
                or row.get("document_id") != raw.get("document_id")
                or type(row.get("physical_page")) is not int or row["physical_page"] < 1
                or not _SHA.fullmatch(str(row.get("page_text_sha256") or ""))
                or type(row.get("start_offset")) is not int or row["start_offset"] < 0
                or type(row.get("end_offset")) is not int
                or not isinstance(row.get("exact_text"), str)
                or row["end_offset"] - row["start_offset"] != len(row["exact_text"])):
            return unknown_profile("行业适用性原文位置无效，未套用银行规则。")
        role = row.get("role")
        if role in _LABELS and _compact(row["exact_text"]) not in _LABELS[role]:
            return unknown_profile("行业适用性行标签不符，未套用银行规则。")
        roles.add(role)
    if not {"bank_loans", "bank_deposits", "bank_statement"} <= roles:
        return unknown_profile()
    if not ("bank_issuer" in roles or {"bank_net_interest", "bank_net_fee"} <= roles):
        return unknown_profile()
    return profile


def combine_financial_profiles(profiles):
    indexed = {(profile["document_id"], profile["source_sha256"], profile["profile_sha256"]): profile
               for profile in profiles if profile.get("kind") == "bank"}
    banks = [indexed[key] for key in sorted(indexed)]
    if not banks:
        return unknown_profile()
    # The caller separately validates that all filings belong to one issuer.
    return {"schema_version": SCHEMA, "kind": "bank", "status": "source_classified",
            "reason": banks[0]["reason"],
            "source_profiles": [{key: row[key] for key in ("document_id", "source_sha256", "profile_sha256")}
                                for row in banks],
            "evidence": [piece for row in banks for piece in row["evidence"]]}


def is_bank_profile(profile):
    return isinstance(profile, dict) and profile.get("kind") == "bank" and profile.get("status") == "source_classified"


def not_applicable(profile, key, title, reason, *, document_id=None, filing_id=None):
    return {"key": key, "title": title, "status": "not_applicable", "applicability": "not_applicable",
            "reason": reason, "missing_evidence": [], "document_id": document_id,
            "filing_id": filing_id, "profile_kind": profile.get("kind"),
            "scope": "行业适用性说明，不是数据漏读、证据缺失或经营异常。"}
