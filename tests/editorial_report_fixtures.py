"""Clearly labelled synthetic institutions for report layout and qualifier QA."""
from test_research_synthesis import _doc, _point

from viewpoint_archive.research_synthesis import build_research_synthesis


def synthetic_institution_report():
    lines = {
        "synthetic-a": ["2025年公司营业收入为100亿元。", "预计2026年公司营业收入为110亿元，尚未实现。", "维持买入评级。", "预计2026年目标价为30元，以预测兑现为前提。"],
        "synthetic-b": ["2025年公司营业收入为100亿元。", "预计2026年公司营业收入为130亿元，尚未实现。", "维持增持评级。"],
    }
    documents = {identifier: _doc(identifier, "合成甲机构" if identifier.endswith("a") else "合成乙机构",
                                 company="合成测试公司", text="\n".join(text)) for identifier, text in lines.items()}
    points = []
    for identifier, document in documents.items():
        for index, line in enumerate(lines[identifier]):
            nature = "forecast" if "预计" in line else "actual"
            metric = "投资评级" if "评级" in line else "目标价" if "目标价" in line else "营业收入"
            value = "100" if index == 0 else "110" if identifier.endswith("a") else "130"
            point = _point(document, value, nature=nature, period="2025" if index == 0 else "2026", metric=metric,
                           statement=line, quote={"document_id": identifier, "page": 1, "text": line})
            if metric == "投资评级":
                point["quantity"] = None
                point["claim"].update(kind="rating", period=None, measure="qualitative")
            if metric == "目标价":
                point["quantity"].update(value="30", unit="元")
            points.append(point)
    findings = [{"id": f"synthetic-view-{index}", "category": "possible_judgment" if point["claim"]["kind"] != "fact" else "verified_fact",
                 "new": point, "evidence": [{"side": "new", "status": "supports", "explanation": "合成原文位置已定位，不等于预测兑现。"}]}
                for index, point in enumerate(points)]
    snapshot = {"id": "synthetic-institution-layout-qa", "company": {"name": "合成测试公司"}, "status": "completed",
                "mode": "research", "research_submode": "synthesis", "result_version": 1,
                "analysis_spec": {"report_document_ids": list(documents), "financial_document_ids": [], "cutoff": "2026-10-19"},
                "research_collection_result": {"findings": findings},
                "sources": {identifier: {"company": document.meta.company, "institution": document.meta.institution,
                    "title": "【合成测试】" + document.meta.title, "published_at": str(document.meta.published_at),
                    "format": "pdf", "sha256": document.sha256, "source_url": "本地合成测试资料", "gaps": []}
                    for identifier, document in documents.items()},
                "limitations": ["合成测试：缺少完整附注材料。"] * 40}
    snapshot["research_synthesis"] = build_research_synthesis(snapshot, documents)
    return snapshot
