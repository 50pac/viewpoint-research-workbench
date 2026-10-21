"""Bounded report-header identity risks over immutable source pages.

This is neither a whole-page company-name scan nor a determination that a page
belongs to another issuer. It freezes explicit leading report-title conflicts,
keeps their source text, and prevents automatic certification of affected pages.
"""
from __future__ import annotations

import copy
import hashlib
import re
from pathlib import Path

from .domain import Document, Quote, text_digest, verify_quote

SCHEMA = "research-source-identity-v1"
_PERIOD_TITLE = re.compile(
    r"20\d{2}\s*年\s*(?:年度|半年度|第?[一二三四1-4]季度|一季报|中报|半年报|年报|三季报|季报)"
    r"\s*(?:业绩)?(?:点评(?:报告)?|报告|跟踪|快报)(?![\u4e00-\u9fff])")
_NON_HEADER = re.compile(r"相关研[究报]|历史研[究报]|参考|引用|摘自|资料来源|数据来源|同行|同业|"
                         r"对比|比较|曾任|任职|分析师|研究员|附件|附录|目录|本报告|公司公告")
_PREFIX = re.compile(r"^(?:证券研究报告|[\u4e00-\u9fff]{0,8}(?:点评|研究|快报|报告|深度)|[Pp]\d{0,4}|\d{1,4})")


def rules_digest():
    return hashlib.sha256(Path(__file__).read_bytes()).hexdigest()


def _compact(value):
    return re.sub(r"\s+", "", str(value or ""))


def _company_core(value):
    return re.sub(r"(?:股份有限公司|有限责任公司|有限公司)$", "", _compact(value))


def _leading_title(text):
    """Accept only an isolated title after a short structural page masthead.

    Coordinate reading may serialize a header as one line, including a page
    number and a wrapped title. The company and title must still precede prose,
    and may not follow a related-research/source/peer-comparison label.
    """
    window = text[:220]
    for match in _PERIOD_TITLE.finditer(window):
        left = window[:match.start()]
        if match.start() > 100 or _NON_HEADER.search(left):
            continue
        compact = _compact(left)
        skipped = 0
        while prefix := _PREFIX.match(compact):
            skipped += prefix.end()
            compact = compact[prefix.end():]
        compact = re.sub(r"[（(]\d{5,6}(?:\.(?:SH|SZ|BJ|HK))?[）)]$", "", compact, flags=re.I)
        if not re.fullmatch(r"[\u4e00-\u9fffA-Za-z][\u4e00-\u9fffA-Za-z&·]{1,24}", compact):
            continue
        if (compact in {"行业", "银行业", "证券业", "保险业", "金融业"}
                or re.search(r"行业|产业|板块$", compact)
                or re.match(r"^\s*行业(?:研究|点评|报告)", left)):
            continue
        if re.match(r"\s*(?:显示|指出|认为|表示|预计|提到|提及|称|披露|介绍|表明|中指出|中提到)", window[match.end():]):
            continue
        # A company-name token cannot be ordinary narrative introducing a peer.
        if re.search(r"认为|预计|根据|比如|例如|其中|包括|我们|提及|关注|公司与|以及|指出|表示|披露", compact):
            continue
        positions = [item.start() for item in re.finditer(r"\S", left)]
        if skipped >= len(positions):
            continue
        return {"company": compact, "start": positions[skipped], "end": match.end(),
                "text": text[positions[skipped]:match.end()]}
    return None


def build_source_identity_review(docs, report_ids=None):
    selected = set(report_ids) if report_ids is not None else None
    reports = []
    for key in sorted(docs):
        doc = docs[key] if isinstance(docs[key], Document) else Document.model_validate(docs[key])
        if doc.meta.kind != "report" or selected is not None and key not in selected:
            continue
        if doc.id != key or text_digest(doc.pages) != doc.text_sha256:
            raise ValueError("研报页级身份检查的来源编号或冻结文字指纹不一致")
        aliases = sorted({_compact(doc.meta.company), _company_core(doc.meta.company)} - {""})
        first = next((page for page in doc.pages if page.number == 1), None)
        confirmed = bool(first and any(alias in _compact(first.text[:700]) for alias in aliases))
        anomalies = []
        if confirmed:
            for page in doc.pages:
                if page.number == 1 or page.status != "text":
                    continue
                title = _leading_title(page.text)
                if title is None or _company_core(title["company"]) in aliases:
                    continue
                quote = verify_quote(Quote(document_id=doc.id, page=page.number, text=title["text"]), {doc.id: doc})
                anomalies.append({"document_id": doc.id, "page": page.number,
                    "printed_company": title["company"], "expected_company": doc.meta.company,
                    "quote": quote.model_dump(mode="json"),
                    "page_text_sha256": hashlib.sha256(page.text.encode()).hexdigest(),
                    "reason": f"物理第{page.number}页开头的研报标题写为“{title['company']}”，"
                              f"与封面目标公司“{doc.meta.company}”不一致；可能为源文件页眉或文字层错误，"
                              "该页内容保留，暂不自动认定属于目标公司。"})
        reports.append({"document_id": doc.id, "title": doc.meta.title, "source_sha256": doc.sha256,
            "text_sha256": doc.text_sha256, "expected_company": doc.meta.company, "aliases": aliases,
            "cover_target_confirmed": confirmed, "checked_pages": [p.number for p in doc.pages if p.status == "text"],
            "anomalies": anomalies})
    return {"schema_version": SCHEMA, "rules_sha256": rules_digest(), "reports": reports,
        "scope": "仅检查各页开头可明确识别的研报标题，不扫描全文公司提及；未发现异常不代表全部页面身份已经核实。"}


def validate_source_identity_review(snapshot, docs):
    review = snapshot.get("research_source_identity_review")
    policy = (snapshot.get("analysis_spec") or {}).get("research_source_identity_policy")
    if policy is not None and policy != SCHEMA:
        raise ValueError("研报页级身份检查策略无法识别")
    if review is None:
        if policy == SCHEMA:
            raise ValueError("新任务缺少已冻结的研报页级身份检查，不能当作旧结果跳过")
        return None
    if not isinstance(review, dict) or review.get("schema_version") != SCHEMA:
        raise ValueError("研报页级身份检查版本无法识别")
    if review.get("rules_sha256") != rules_digest():
        raise ValueError("研报页级身份检查规则指纹未知，不能跳过原文重算")
    chosen = (snapshot.get("analysis_spec") or {}).get("report_document_ids")
    if chosen is None:
        chosen = [key for key, value in docs.items()
                  if (value.meta.kind if isinstance(value, Document) else value.get("meta", {}).get("kind")) == "report"]
    identifiers = [report.get("document_id") for report in review.get("reports", [])]
    if len(identifiers) != len(set(identifiers)) or set(identifiers) != set(chosen):
        raise ValueError("研报页级身份检查未完整覆盖所选研报，不能遗漏或替换资料")
    for report in review.get("reports", []):
        source = docs.get(report.get("document_id"))
        doc = source if isinstance(source, Document) else Document.model_validate(source)
        if (doc.meta.kind != "report" or doc.sha256 != report.get("source_sha256")
                or doc.text_sha256 != report.get("text_sha256") or text_digest(doc.pages) != doc.text_sha256):
            raise ValueError("研报页级身份检查的原件或冻结文本指纹不一致")
        for item in report.get("anomalies", []):
            page = next((p for p in doc.pages if p.number == item.get("page")), None)
            if page is None or hashlib.sha256(page.text.encode()).hexdigest() != item.get("page_text_sha256"):
                raise ValueError("研报身份异常页的冻结文字指纹不一致")
            verified = verify_quote(Quote.model_validate({k: item["quote"][k] for k in Quote.model_fields}), {doc.id: doc})
            if verified.model_dump(mode="json") != item["quote"]:
                raise ValueError("研报身份异常页的原文定位不一致")
    expected = build_source_identity_review(docs, chosen)
    if expected != review:
        raise ValueError("研报页级身份检查与同版本原文重算不一致")
    return review


def identity_risks(snapshot, quote):
    review = snapshot.get("research_source_identity_review") or {}
    if review.get("schema_version") != SCHEMA or not isinstance(quote, dict):
        return []
    return [item for report in review.get("reports", []) for item in report.get("anomalies", [])
            if item["document_id"] == quote.get("document_id") and item["page"] == quote.get("page")]


def identity_notices(snapshot):
    review = snapshot.get("research_source_identity_review") or {}
    return [f"《{report['title']}》物理第{'、'.join(str(item['page']) for item in report['anomalies'])}页"
            f"的页眉或文字层出现其他公司标题（{'、'.join(sorted({a['printed_company'] for a in report['anomalies']}))}），"
            f"与封面目标公司“{report['expected_company']}”不一致。原文与观点已保留，相关页暂不用于自动事实认证、"
            "已确认变化或机构共识与分歧计算，须核对发布方原件。"
            for report in review.get("reports", []) if report.get("anomalies")]


def restrict_research_findings(snapshot):
    """Run after shared evidence so later reuse cannot silently restore certainty."""
    if "research_source_identity_review" not in snapshot:
        return
    for finding in snapshot.get("findings", []):
        affected = {}
        for side in ("old", "new"):
            point = finding.get(side) or {}
            risks = identity_risks(snapshot, point.get("verified_quote") or point.get("quote") or {})
            if risks:
                affected[side] = risks
        if not affected:
            if finding.get("source_identity", {}).get("status") == "page_identity_unresolved":
                finding.pop("source_identity")
                finding.pop("certainty", None)
            continue
        finding["source_identity"] = {"status": "page_identity_unresolved", "sides": affected,
            "reason": "观点所在页出现与封面目标公司不一致的研报标题；保留原文，暂停自动认证。"}
        for assessment in finding.get("evidence", []):
            if assessment.get("side") not in affected:
                continue
            assessment.setdefault("source_identity_original_assessment", copy.deepcopy(assessment))
            assessment["status"] = "insufficient"
            assessment["explanation"] = finding["source_identity"]["reason"]
            assessment["source_identity_restriction"] = True
        finding["category"] = "possible_judgment" if not finding.get("old") else "possible_change"
        finding["certainty"] = {"category": "possible_change", "label": "可能变化／待核",
            "reason": finding["source_identity"]["reason"], "scope": "仅限制异常页；原观点及来源指纹保留。"}


def restrict_observation(snapshot, observation):
    risks = identity_risks(snapshot, observation.get("quote") or {})
    if risks:
        observation["source_identity"] = {"status": "page_identity_unresolved", "pages": risks}
        observation["comparison_blockers"] = list(dict.fromkeys([
            *(observation.get("comparison_blockers") or []), "source_page_identity_unresolved"]))
        observation["evidence_status"] = "insufficient"
    return observation
