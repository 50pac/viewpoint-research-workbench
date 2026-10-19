"""Source-verified financial conclusions embedded in a research comparison.

Historical eligibility and PDF identity are checked before any deterministic reading.
The latest eligible filing supplies current facts; the older filing is context only.
"""
from __future__ import annotations

import hashlib
import json
from decimal import Decimal
from pathlib import Path

from ._financial_exports import metric_label
from .financial_workspace import FinancialWorkspace, Pick, Selection


def _encoded(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()


def _publish(root, data, suffix="json"):
    digest = hashlib.sha256(data).hexdigest()
    path = Path(root) / "financial-proofs" / f"{digest}.{suffix}"
    path.parent.mkdir(exist_ok=True)
    if path.exists():
        if path.read_bytes() != data:
            raise ValueError("财务结论的已存证明被改变")
    else:
        with path.open("xb") as stream:
            stream.write(data)
    return {"path": str(path.relative_to(root)), "sha256": digest}


def _card(identifier, title, conclusion, meaning, *, changed=True, values=(), calculations=(), limitations=()):
    return {"id": identifier, "title": title, "status": "calculated", "changed": changed,
        "category": "confirmed_change" if changed else "unchanged", "conclusion": conclusion,
        "business_meaning": meaning, "values": list(values), "calculations": list(calculations),
        "limitations": list(limitations), "scope": "已核验原格的列示金额与同口径计算；因果解释及投资判断分别评估。"}


def financial_cards(report, extended=None):
    """Build distinct facts and analytical angles, without counting duplicated revenue."""
    result = []
    comparisons = report["comparisons"]
    revenue = next((r for r in comparisons if r["metric"] == "revenue" and r["result"]["status"] == "calculated"), None)
    for item in comparisons:
        if item["result"]["status"] != "calculated":
            continue
        if item["metric"] == "total_revenue" and revenue and all(
                item[s]["amount_cny"] == revenue[s]["amount_cny"] for s in ("prior", "current")):
            continue
        label = metric_label(item["metric"])
        values = [{"side": s, **item[s]} for s in ("prior", "current")]
        result.append(_card("financial-" + item["metric"], label + "同比变化", item["result"]["conclusion"],
            {"revenue": "反映本披露期间的收入规模变化。", "total_revenue": "反映列示营业总收入规模变化。",
             "parent_profit": "反映归属于母公司股东的账面盈利变化。",
             "operating_cash_flow": "反映经营活动净现金获取的变化；与利润独立评价。",
             "parent_profit_ex_nonrecurring": "反映扣除非经常性损益后的归母盈利变化。"}[item["metric"]],
            changed=Decimal(item["arithmetic"]["difference_cny"]) != 0, values=values,
            calculations=[item["arithmetic"]], limitations=[item["result"]["basis"]]))
    for insight in report.get("insights", []):
        if insight["status"] != "calculated":
            continue
        # A linkage is a distinct relationship, never an extra count of the same raw amount.
        result.append(_card("financial-insight-" + insight["key"], insight["name"], insight["conclusion"],
            insight["business_meaning"], changed=insight["signal"] != "stable", values=insight["inputs"],
            calculations=insight["calculations"], limitations=insight["limitations"]))
    for ratio in (extended or {}).get("ratios", []):
        if ratio["status"] != "calculated":
            continue
        result.append(_card("financial-ratio-" + ratio["metric"], ratio["title"], ratio["conclusion"],
            ratio.get("basis", "按同披露合并利润表列示值计算的结构变化。"),
            changed=Decimal(ratio["change_pp"]) != 0,
            values=[{"side": s, **v} for s in ("prior", "current") for v in ratio.get(s + "_values", [])],
            calculations=[{"formula": ratio["formula"], "substituted_formulas": ratio["substituted_formulas"],
                "prior_percent": ratio["prior_percent"], "current_percent": ratio["current_percent"],
                "change_pp": ratio["change_pp"]}], limitations=[ratio.get("basis", "")]))
    return result


def financial_readout(report, extended):
    """Synthesize related calculations without counting each sentence as another change."""
    by = {c["metric"]: c for c in report["comparisons"] if c.get("arithmetic")}
    ratios = {r["metric"]: r for r in extended.get("ratios", []) if r["status"] == "calculated"}
    notes = []
    income, profit, cash = (by.get(k) for k in ("revenue", "parent_profit", "operating_cash_flow"))
    if income and profit:
        a, b = income["arithmetic"], profit["arithmetic"]
        if a["ratio"]["kind"] == b["ratio"]["kind"] == "positive":
            left, right = Decimal(a["ratio"]["percent"]), Decimal(b["ratio"]["percent"])
            implication = ("收入与归母利润均增长，利润增速低于收入，规模增长未同步转化为同等幅度的股东盈利增长。"
                if left > right > 0 else "收入与归母利润的增长节奏出现分化。" if left != right else "收入与归母利润同比增速一致。")
            notes.append({"title": "增长结构", "conclusion": f"营业收入同比{left:+.2f}%，归母净利润同比{right:+.2f}%。" + implication,
                "basis": ["financial-revenue", "financial-parent_profit"]})
    gross = ratios.get("gross_margin")
    expense = ratios.get("four_expense_ratio") or ratios.get("period_expense_ratio")
    if gross:
        change = Decimal(gross["change_pp"])
        message = f"毛利率由{Decimal(gross['prior_percent']):.2f}%变为{Decimal(gross['current_percent']):.2f}%，变化{change:+.2f}个百分点。"
        if expense and change < 0 and Decimal(expense["change_pp"]) < 0:
            message += f"销管研财合计费用率下降{abs(Decimal(expense['change_pp'])):.2f}个百分点，在利润表结构上抵消了部分毛利压力；净利润还受其他项目影响。"
        elif change < 0:
            message += "营业收入扣除营业成本后的留存比例下降，毛利环节承压。"
        elif change > 0:
            message += "营业收入扣除营业成本后的留存比例提高，毛利环节改善。"
        notes.append({"title": "利润表结构", "conclusion": message, "basis": ["financial-ratio-gross_margin"]})
    if cash and profit and Decimal(cash["arithmetic"]["difference_cny"]) < 0 < Decimal(profit["arithmetic"]["difference_cny"]):
        notes.append({"title": "现金与利润", "conclusion": "归母利润增长而经营现金流净额下降，现金获取与账面盈利出现分化。"
            "应结合营运资金和现金流附注判断持续性；这一分化本身已能由原表确认。",
            "basis": ["financial-operating_cash_flow", "financial-parent_profit"]})
    return notes


def _supplemental_extended(root, workspace, filing_id, expected_sha256, analysis):
    """Reuse a source-pinned capture, without hard-coded fact files or PDF pages."""
    from ._financial_pdf import PdfEvidence
    from .financial_extended import derive_extended

    proof = analysis.get("source_review", {}).get("supplemental_proof", {})
    if proof.get("path"):
        path = (workspace.root / proof["path"]).resolve()
        path.relative_to(workspace.root)
        data = path.read_bytes()
        if hashlib.sha256(data).hexdigest() != proof["sha256"]:
            raise ValueError("补充财务证明散列不符")
        packet = json.loads(data)
        evidence = PdfEvidence.model_validate(packet["evidence"]) if packet.get("evidence") else None
    else:
        # The workspace review has already replayed this pinned fact bundle.
        # A new independent attachment keeps the exact capture used here.
        from .financial_facts import load_fact_bundle
        path = (workspace.root / workspace.config.facts.path).resolve()
        path.relative_to(workspace.root)
        data = path.read_bytes()
        if hashlib.sha256(data).hexdigest() != workspace.config.facts.sha256:
            raise ValueError("补充分析的事实包散列不符")
        batch = load_fact_bundle(path)
        filing = next((f for f in batch.filings if f.filing_id == filing_id), None)
        evidence = filing.evidence if filing is not None else None
        packet = {"evidence": evidence.model_dump(mode="json") if evidence else None,
                  "facts_reference": workspace.config.facts.model_dump(mode="json")}
        data = _encoded(packet)
    if evidence is None or evidence.pdf_sha256 != expected_sha256:
        raise ValueError("补充费用原格与资格核验原件不一致")
    extended = derive_extended(evidence, filing_id).model_dump(mode="json")
    return extended, [_publish(root, data)], _attributable_income_values(evidence, filing_id, extended)


def _attributable_income_values(evidence, filing_id, extended):
    """Bind the ownership split immediately below an already proved net-profit row."""
    from ._financial_context import _numeric, _scale
    from ._financial_values import BoundValue
    from ._research_financial import _compact, _piece

    tables = {t.id: (p, t, {r.id: r for r in p.regions}) for p in evidence.pages for t in p.tables}
    output = []
    for net in (v for v in extended.get("values", []) if v["metric"] == "consolidated_net_profit"):
        try:
            _, table, regions = tables[net["row"]["table_id"]]
            index = int(net["row"]["row_id"].rsplit(":", 1)[1])
            following = table.grid[index + 1:index + 7]
            labels = [_compact(regions[row[0]].exact_text) if row[0] else "" for row in following]
            prefixes = ("（一）按经营持续性分类", "1.持续经营净利润", "2.终止经营净利润",
                        "（二）按所有权归属分类", "1.归属于母公司股东的净利润", "2.少数股东损益")
            if len(labels) != 6 or any(not text.startswith(prefix) for text, prefix in zip(labels, prefixes, strict=True)):
                continue
            slot = net["row"]["slot"]
            parent_row, minority_row = following[4], following[5]
            parent, minority, label = regions[parent_row[slot]], regions[minority_row[slot]], regions[parent_row[0]]
            p_state, p_amount = _numeric(parent.exact_text)
            m_state, m_amount = _numeric(minority.exact_text)
            if p_state != "numeric" or m_state != "numeric" or p_amount + m_amount != Decimal(net["original_decimal"]):
                continue
            value = {k: v for k, v in net.items() if k != "statement_id"}
            value.update(metric="parent_profit", value_state="numeric", raw_value=parent.exact_text,
                original_decimal=str(p_amount), amount_cny=str(_scale(p_amount, net["scale"])),
                observation_id="ownership-split-" + parent.id,
                row={"kind": "native_grid", "table_id": table.id, "row_id": f"{table.id}:row:{index + 5}",
                    "slot": slot, "value_id": parent.id, "label_ids": [label.id]},
                evidence=[p for p in net["evidence"] if p["role"] not in {"value", "label"}] +
                    [_piece(parent, "value").model_dump(mode="json"), _piece(label, "label").model_dump(mode="json"),
                     _piece(minority, "continuation").model_dump(mode="json"),
                     _piece(regions[following[3][0]], "continuation").model_dump(mode="json")])
            output.append(BoundValue.model_validate(value).model_dump(mode="json"))
        except (ValueError, KeyError, IndexError, TypeError):
            continue
    return output


def collect_supplemental_reports(root, workspace, research_reports, main_reports, docs, checkpoint=lambda: None):
    """Qualified H1 captures supply the 9M−H1 leg; availability is report-specific."""
    years = {int(r["filing_id"].split("-")[-1][:4]) for r in main_reports}
    selected, issues = {}, []
    for research in research_reports:
        checkpoint()
        try:
            eligible = workspace.catalog(company=research.meta.company, cutoff=research.meta.published_at)
        except (ValueError, OSError, KeyError) as error:
            issues.append(f"{research.id}的上半年补充资格检查未完成：{error}")
            continue
        known = {d.sha256: d for d in docs.values() if d.meta.kind == "disclosure"
                 and d.meta.company == research.meta.company and d.meta.published_at is not None
                 and d.meta.published_at < research.meta.published_at}
        for material in eligible.materials:
            filing_id = material.source.filing_id
            if (not material.period.endswith("H1") or int(material.period[:4]) not in years
                    or material.source.pdf_sha256 not in known
                    or not any(d.filing_id == filing_id and d.code == "selected" for d in eligible.decisions)):
                continue
            key = material.source.pdf_sha256
            if key not in selected:
                selected[key] = {"material": material, "document": known[key], "research": research,
                                 "available_before": []}
            selected[key]["available_before"].append(research.id)
            if research.meta.published_at > selected[key]["research"].meta.published_at:
                selected[key]["research"] = research
    output = []
    for source in selected.values():
        checkpoint()
        material, research, document = source["material"], source["research"], source["document"]
        filing_id = material.source.filing_id
        try:
            view = workspace.review(Selection(company=research.meta.company, cutoff=research.meta.published_at,
                prior=Pick(filing_id=filing_id), current=Pick(filing_id=filing_id)))
            analysis = workspace.analyze(view.token, filing_id).model_dump(mode="json")
            extended, attachments, supplemental_values = _supplemental_extended(root, workspace, filing_id, document.sha256, analysis)
            output.append({"side": "supplemental", "filing_id": filing_id, "filing_document_id": document.id,
                "pdf_sha256": document.sha256, "published_at": str(document.meta.published_at),
                "cutoff": str(research.meta.published_at), "available_before": sorted(set(source["available_before"])),
                "analysis": analysis, "extended": extended, "supplemental_values": supplemental_values,
                "attachments": attachments})
        except (ValueError, OSError, KeyError) as error:
            issues.append(f"同年上半年{filing_id}补充原格未完成：{error}")
    return output, issues


def build_financial_bundle(root, config, reports, docs, checkpoint=lambda: None):
    workspace = FinancialWorkspace.open(config)
    bundle = {"schema_version": "research-financial-v1", "reports": [], "conclusions": [], "issues": []}
    for side, report in zip(("old", "new"), reports, strict=True):
        checkpoint()
        try:
            eligible = workspace.catalog(company=report.meta.company, cutoff=report.meta.published_at)
            known = {d.sha256: d for d in docs.values() if d.meta.kind == "disclosure"
                     and d.meta.company == report.meta.company and d.meta.published_at is not None
                     and d.meta.published_at < report.meta.published_at}
            candidates = [m for m in eligible.materials if m.source.pdf_sha256 in known
                and any(d.filing_id == m.source.filing_id and d.code == "selected" for d in eligible.decisions)]
            if not candidates:
                bundle["issues"].append(f"{side}侧历史时点没有原件一致且通过资格核验的财报。")
                continue
            month = {"Q1": 3, "H1": 6, "Q3": 9, "FY": 12}
            material = max(candidates, key=lambda m: (int(m.period[:4]), month[m.period[4:]]))
            filing_id = material.source.filing_id
            view = workspace.review(Selection(company=report.meta.company, cutoff=report.meta.published_at,
                prior=Pick(filing_id=filing_id), current=Pick(filing_id=filing_id)))
            analysis = workspace.analyze(view.token, filing_id).model_dump(mode="json")
            checkpoint()
            proof = analysis.get("source_review", {}).get("supplemental_proof", {})
            extended = {}
            attachments = []
            if proof.get("path"):
                path = (workspace.root / proof["path"]).resolve()
                path.relative_to(workspace.root)
                data = path.read_bytes()
                if hashlib.sha256(data).hexdigest() != proof["sha256"]:
                    raise ValueError("补充财务证明散列不符")
                attachments.append(_publish(root, data))
                supplemental = json.loads(data)
                if supplemental.get("evidence"):
                    from ._financial_pdf import PdfEvidence
                    from .financial_extended import derive_extended
                    extended = derive_extended(PdfEvidence.model_validate(supplemental["evidence"]),
                                               filing_id).model_dump(mode="json")
            bundle["reports"].append({"side": side, "report_document_id": report.id,
                "filing_document_id": known[material.source.pdf_sha256].id,
                "pdf_sha256": material.source.pdf_sha256, "filing_id": filing_id,
                "cutoff": str(report.meta.published_at), "analysis": analysis, "extended": extended,
                "attachments": attachments})
        except (ValueError, OSError, KeyError) as error:
            bundle["issues"].append(f"{side}侧财报分析未完成：{error}")
    latest = next((r for r in bundle["reports"] if r["side"] == "new"), None)
    if latest:
        bundle["conclusions"] = financial_cards(latest["analysis"], latest["extended"])
        bundle["readout"] = financial_readout(latest["analysis"], latest["extended"])
        for conclusion in bundle["conclusions"]:
            conclusion.update(filing_id=latest["filing_id"], document_id=latest["filing_document_id"],
                              pdf_sha256=latest["pdf_sha256"], cutoff=latest["cutoff"])
    bundle["supplemental_reports"], bundle["supplemental_issues"] = collect_supplemental_reports(
        root, workspace, reports, bundle["reports"], docs, checkpoint)
    from .quarterly_facts import build_quarterly_facts, tieout_quarters
    bundle["quarterly_facts"] = []
    materials = {m["source"]["pdf_sha256"]: m for r in bundle["reports"]
                 for m in r["analysis"]["source_review"]["history"]["materials"] if m["period"].endswith("FY")}
    seen = set()
    for document in docs.values():
        if document.sha256 not in materials or document.sha256 in seen:
            continue
        seen.add(document.sha256)
        checkpoint()
        try:
            filing_id = materials[document.sha256]["source"]["filing_id"]
            built = build_quarterly_facts(Path(root) / "sources" / f"{document.sha256}.pdf", document, filing_id)
            if built is None:
                continue
            entry, evidence = built
            entry.update(document_id=document.id, published_at=str(document.meta.published_at),
                available_before=[r.id for r in reports if r.meta.company == document.meta.company
                                  and document.meta.published_at is not None
                                  and document.meta.published_at < r.meta.published_at])
            annual = next((r["analysis"] for r in bundle["reports"] if r["filing_id"] == filing_id), {})
            entry["annual_tieout"] = tieout_quarters(entry, annual)
            entry["proof"] = _publish(root, _encoded({"entry": entry, "evidence": evidence.model_dump(mode="json")}))
            bundle["quarterly_facts"].append(entry)
        except (ValueError, OSError, KeyError) as error:
            bundle.setdefault("quarterly_issues", []).append(f"季度表{document.id}：{error}")
    bundle["status"] = "completed" if latest and not bundle["issues"] else "partial"
    bundle["proof"] = _publish(root, _encoded(bundle))
    return bundle


def verify_financial_bundle(root, bundle, docs):
    def read_pin(pin):
        path = (Path(root) / pin["path"]).resolve()
        path.relative_to((Path(root) / "financial-proofs").resolve())
        data = path.read_bytes()
        if hashlib.sha256(data).hexdigest() != pin["sha256"]:
            raise ValueError("财务分析证明被改变")
        return data

    stored = json.loads(read_pin(bundle["proof"]))
    if stored != {k: v for k, v in bundle.items() if k != "proof"}:
        raise ValueError("财务结论与独立证明不一致")
    for report in [*bundle["reports"], *bundle.get("supplemental_reports", [])]:
        if docs[report["filing_document_id"]].sha256 != report["pdf_sha256"]:
            raise ValueError("财务分析所用原件与归档来源不一致")
        for pin in report["attachments"]:
            read_pin(pin)
    for quarterly in bundle.get("quarterly_facts", []):
        proof = json.loads(read_pin(quarterly["proof"]))
        if proof["entry"] != {k: v for k, v in quarterly.items() if k != "proof"}:
            raise ValueError("季度原表与独立证明不一致")
        if docs[quarterly["document_id"]].sha256 != quarterly["pdf_sha256"]:
            raise ValueError("季度表原件与归档来源不一致")
