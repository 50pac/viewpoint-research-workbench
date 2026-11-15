"""Integrated period selection, quarterly arithmetic, history and export checks.

Every original and financial workspace is temporary. No model or live source is
used, including the full worker/restart/export test below.
"""
from __future__ import annotations

import copy
from contextlib import closing
from datetime import date
from decimal import Decimal

import pytest
import test_online_analysis as online_test
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.cidfonts import UnicodeCIDFont
from reportlab.pdfgen import canvas
from test_archive import finish

from viewpoint_archive.analysis_workflow import normalize_spec
from viewpoint_archive.archive import RunArchive
from viewpoint_archive.domain import Document, DocumentMeta

COMPANY = {"name": "北辰股份有限公司", "short_name": "北辰股份", "code": "600001", "exchange": "SSE"}


class NoModelProvider:
    model = "no-model-period-integration"

    def __init__(self):
        self.calls = []

    def propose(self, *args, **kwargs):
        self.calls.append((args, kwargs))
        raise AssertionError("财报期间综合分析不得调用模型")


@pytest.fixture
def owner(tmp_path):
    provider = NoModelProvider()
    with closing(RunArchive(tmp_path / "archive", provider)) as archive:
        yield archive
    assert not provider.calls


@pytest.fixture
def online_resources(tmp_path):
    yield from online_test.resources.__wrapped__(tmp_path)


def _document(owner, tmp_path, title, published="2025-08-20", *, kind="disclosure", serial=""):
    source = tmp_path / f"source-{len(owner.documents())}-{serial}.txt"
    source.write_text(f"{COMPANY['name']}\n{title}\n{serial}\n营业收入列示于原文。", encoding="utf-8")
    return owner.ingest(source, DocumentMeta(company=COMPANY["name"], institution="北辰证券" if kind == "report" else COMPANY["name"],
        title=title, kind=kind, published_at=date.fromisoformat(published)))


def _spec(financial, *, mode="financial", policy="auto", reports=(), supporting=(), **updates):
    result = {"mode": mode, "company": COMPANY, "cutoff": "2025-09-01", "request_id": "period-selection",
        "financial_comparison_type": policy, "financial_document_ids": [item.id for item in financial],
        "report_document_ids": [item.id for item in reports], "supporting_document_ids": [item.id for item in supporting]}
    result.update(updates)
    return result


@pytest.mark.parametrize("policy,titles", [
    ("same_annual", ("2024年年度报告", "2023年年度报告")),
    ("same_interim", ("2025年第一季度报告", "2024年第一季度报告")),
    ("same_interim", ("2025年半年度报告", "2024年半年度报告")),
    ("same_interim", ("2024年第三季度报告", "2023年第三季度报告")),
])
def test_normalize_accepts_matching_complete_accounting_durations(owner, tmp_path, policy, titles):
    documents = [_document(owner, tmp_path, title) for title in titles]
    normalized = normalize_spec(owner, _spec(documents, policy=policy))
    assert normalized["financial_comparison_type"] == policy
    assert normalized["financial_document_ids"] == [item.id for item in documents]
    assert set(normalized["source_versions"]) == {item.id for item in documents}
    assert not owner.runs()


@pytest.mark.parametrize("policy,titles", [
    ("auto", ("2025年第一季度报告", "2024年第三季度报告")),
    ("same_interim", ("2025年半年度报告", "2024年第一季度报告")),
    ("same_annual", ("2024年年度报告", "2025年第一季度报告")),
    ("auto", ("2024年年度报告", "2025年半年度报告")),
])
def test_normalize_refuses_mismatched_cumulative_periods(owner, tmp_path, policy, titles):
    documents = [_document(owner, tmp_path, title) for title in titles]
    with pytest.raises(ValueError, match="累计|完整年度|综合经营"):
        normalize_spec(owner, _spec(documents, policy=policy))
    assert not owner.runs()


def test_annual_interim_is_comprehensive_without_research_but_cannot_be_financial(owner, tmp_path):
    annual = _document(owner, tmp_path, "2024年年度报告", "2025-03-20")
    interim = _document(owner, tmp_path, "2025年半年度报告", "2025-08-20")
    selected = _spec([annual, interim], mode="comprehensive", policy="annual_interim")
    normalized = normalize_spec(owner, selected)
    assert normalized["mode"] == "comprehensive"
    assert normalized["research_submode"] is None
    assert normalized["report_document_ids"] == []
    with pytest.raises(ValueError, match="综合经营分析"):
        normalize_spec(owner, {**selected, "mode": "financial"})
    same_year = _document(owner, tmp_path, "2024年半年度报告", "2024-08-20")
    with pytest.raises(ValueError, match="下一会计年"):
        normalize_spec(owner, _spec([annual, same_year], mode="comprehensive", policy="annual_interim"))


@pytest.mark.parametrize("title,published", [("2025年第三季度报告", "2025-10-20"), ("2026年第一季度报告", "2026-04-20")])
def test_annual_interim_rejects_auxiliary_period_newer_than_selected_main_interim(owner, tmp_path, title, published):
    annual = _document(owner, tmp_path, "2024年年度报告", "2025-03-20")
    interim = _document(owner, tmp_path, "2025年半年度报告", "2025-08-20")
    later = _document(owner, tmp_path, title, published)
    with pytest.raises(ValueError, match="辅助|主季报|晚于|主财报"):
        normalize_spec(owner, _spec([annual, interim], mode="comprehensive", policy="annual_interim",
            supporting=[later], cutoff="2026-05-01"))


@pytest.mark.parametrize("early_role", ["primary", "auxiliary"])
def test_normalize_rejects_main_or_auxiliary_publication_before_its_period_end(owner, tmp_path, early_role):
    annual = _document(owner, tmp_path, "2024年年度报告", "2025-03-20")
    interim = _document(owner, tmp_path, "2025年半年度报告", "2025-01-20" if early_role == "primary" else "2025-08-20")
    quarter = _document(owner, tmp_path, "2025年第一季度报告", "2025-01-20" if early_role == "auxiliary" else "2025-04-20")
    with pytest.raises(ValueError, match="公开日期早于报告期"):
        normalize_spec(owner, _spec([annual, interim], mode="comprehensive", policy="annual_interim", supporting=[quarter]))


@pytest.mark.parametrize("outside", ["financial", "report", "supporting"])
def test_publication_range_applies_to_every_selected_source(owner, tmp_path, outside):
    annual = _document(owner, tmp_path, "2024年年度报告", "2025-03-19" if outside == "financial" else "2025-03-20")
    report = _document(owner, tmp_path, "2024年报点评", "2025-04-16" if outside == "report" else "2025-04-15", kind="report")
    support = _document(owner, tmp_path, "补充公告", "2025-03-19" if outside == "supporting" else "2025-04-15")
    selected = _spec([annual], mode="comprehensive", reports=[report], supporting=[support],
        material_start="2025-03-20", material_end="2025-04-15")
    with pytest.raises(ValueError, match="超出.*公开日期范围"):
        normalize_spec(owner, selected)
    # Removing the offending source or widening the range must be explicit.
    widened = normalize_spec(owner, {**selected, "material_start": "2025-03-19", "material_end": "2025-04-16"})
    assert widened["material_start"] == "2025-03-19"
    assert widened["material_end"] == "2025-04-16"
    assert len(widened["source_versions"]) == 3


def test_range_boundaries_are_inclusive_and_auxiliary_limit_is_not_truncated(owner, tmp_path):
    annual = _document(owner, tmp_path, "2024年年度报告", "2025-03-20")
    supporting = [_document(owner, tmp_path, f"经营补充公告{index}", "2025-04-15", serial=str(index)) for index in range(13)]
    selected = _spec([annual], supporting=supporting[:12], material_start="2025-03-20", material_end="2025-04-15")
    normalized = normalize_spec(owner, selected)
    assert normalized["supporting_document_ids"] == [item.id for item in supporting[:12]]
    assert len(normalized["source_versions"]) == 13
    with pytest.raises(ValueError, match="最多选择12份"):
        normalize_spec(owner, {**selected, "supporting_document_ids": [item.id for item in supporting]})
    with pytest.raises(ValueError, match="公开日期范围"):
        normalize_spec(owner, {**selected, "material_start": "2025-04-16", "material_end": "2025-04-15"})
    with pytest.raises(ValueError, match="公开日期范围"):
        normalize_spec(owner, {**selected, "material_end": "2025-09-02"})


def test_online_operating_supplements_keep_same_publication_window_and_deduplicate_periods(online_resources):
    archive, _, make = online_resources
    filing = online_test.filing
    candidates = [filing("annual", 2024, published="2025-03-20"),
        filing("current-half", 2025, "半年度", "2025-08-20"),
        filing("current-q1", 2025, "第一季度", "2025-04-20"),
        filing("prior-q1", 2024, "第一季度", "2024-04-20"),
        filing("prior-q1-copy", 2024, "第一季度", "2024-04-21"),
        filing("prior-half", 2024, "半年度", "2024-08-20"),
        filing("prior-q3", 2024, "第三季度", "2024-10-20"),
        filing("older-annual", 2023, published="2024-03-20"),
        filing("too-old-year", 2022, published="2024-01-20"),
        filing("outside-window", 2023, "第一季度", "2023-04-20"),
        filing("after-cutoff", 2025, "第三季度", "2025-10-20")]
    manager = make(candidates)
    supplied = online_test.spec("comprehensive", cutoff="2025-09-01", financial_comparison_type="annual_interim",
        financial_count=2, report_count=0, material_start="2024-01-01", material_end="2025-08-20")
    job = online_test.run(manager, supplied)
    assert job["status"] == "completed", job["error"]
    submission = archive.submissions()[0]
    assert len(submission["financial_document_ids"]) == 2
    assert submission["report_document_ids"] == []
    auxiliary = submission["supporting_document_ids"]
    assert len(auxiliary) == 5 and len(auxiliary) <= 12
    assert set(auxiliary).isdisjoint(submission["financial_document_ids"])
    selected = [row for row in job["materials"] if row.get("document_id") in auxiliary]
    selected_candidates = {row["candidate"]["id"] for row in selected}
    assert selected_candidates == {"current-q1", "prior-q1-copy", "prior-half", "prior-q3", "older-annual"}
    assert "too-old-year" not in manager.downloader.calls
    assert "outside-window" not in manager.downloader.calls and "after-cutoff" not in manager.downloader.calls
    assert all("2024-01-01" <= row["metadata"]["published_at"] <= "2025-08-20" for row in selected)
    assert {kwargs["kind"] for _, kwargs in manager.discovery.calls} == {"disclosure"}
    assert submission["material_start"] == "2024-01-01" and submission["material_end"] == "2025-08-20"


def test_online_auxiliary_verified_date_outside_window_is_rejected_without_losing_main_reports(online_resources):
    archive, _, make = online_resources
    filing = online_test.filing
    downloader = online_test.Downloader(metadata={"outside-after-verification": {"published_at": date(2025, 9, 2)}})
    manager = make([filing("annual", 2024, published="2025-03-20"),
        filing("current-half", 2025, "半年度", "2025-08-20"),
        filing("outside-after-verification", 2025, "第一季度", "2025-04-20")], downloader=downloader)
    job = online_test.run(manager, online_test.spec("comprehensive", cutoff="2025-09-01",
        financial_comparison_type="annual_interim", financial_count=2, report_count=0,
        material_start="2025-01-01", material_end="2025-08-20"))
    assert job["status"] == "completed", job["error"]
    submission = archive.submissions()[0]
    assert len(submission["financial_document_ids"]) == 2 and submission["supporting_document_ids"] == []
    rejected = next(row for row in job["materials"] if row["candidate"]["id"] == "outside-after-verification")
    assert rejected["status"] != "ready" and not rejected.get("document_id")


def _period_validation_case():
    """Small in-memory original witnesses isolate archive scope verification."""
    from test_financial_operating_trends import filing

    from viewpoint_archive.financial_dimensions import DimensionValue
    from viewpoint_archive.financial_operating_trends import analyze_operating_trends

    annual = filing(2024, "FY", [("revenue", "2024-01-01", "2024-12-31", 1000)], published_at="2025-03-20")
    interim = filing(2025, "H1", [("revenue", "2025-01-01", "2025-06-30", 700),
        ("revenue", "2024-01-01", "2024-06-30", 550)], published_at="2025-08-20")
    extra = filing(2025, "Q1", [("revenue", "2025-01-01", "2025-03-31", 300),
        ("revenue", "2024-01-01", "2024-03-31", 250)], published_at="2025-08-25")
    documents = {}
    for report, title in ((annual, "2024年年度报告"), (interim, "2025年半年度报告"), (extra, "2025年第一季度报告")):
        report["company"] = COMPANY["name"]
        report["dimensions"]["values"] = [DimensionValue.model_validate(value).model_dump(mode="json")
            for value in report["dimensions"]["values"]]
        documents[report["document_id"]] = Document(id=report["document_id"], sha256=report["source_sha256"],
            text_sha256=report["source_sha256"], pages=[], acquired_at="2025-09-01", parser="synthetic-bound-witness",
            meta=DocumentMeta(company=COMPANY["name"], institution=COMPANY["name"], title=title, kind="disclosure",
                published_at=date.fromisoformat(report["published_at"])))
    primary = [annual, interim]
    selected = _spec([documents[row["document_id"]] for row in primary], mode="comprehensive", policy="annual_interim",
        material_start="2025-03-01", material_end="2025-08-20")
    selected["source_versions"] = {row["document_id"]: {"sha256": row["source_sha256"],
        "text_sha256": row["source_sha256"], "parser": "synthetic-bound-witness"} for row in primary}
    period = analyze_operating_trends(primary, selected["cutoff"])
    snapshot = {"mode": "comprehensive", "company": COMPANY, "cutoff": selected["cutoff"], "analysis_spec": selected,
        "source_ids": list(selected["source_versions"]), "financial_result": {"reports": primary,
            "supporting_reports": [], "period_analysis": period, "conclusions": copy.deepcopy(period["cards"])}}
    return snapshot, documents, extra


def test_operating_replay_rejects_untracked_extra_conclusion():
    from viewpoint_archive.analysis_integrity import validate_operating_period_analysis

    snapshot, documents, _ = _period_validation_case()
    validate_operating_period_analysis(snapshot, documents)
    false_card = copy.deepcopy(snapshot["financial_result"]["period_analysis"]["cards"][0])
    false_card.update(id="untracked-extra-card", conclusion="营业收入增长999999%，已经核实。")
    snapshot["financial_result"]["conclusions"].append(false_card)
    with pytest.raises(ValueError, match="经营分析|分类结论|经营结论"):
        validate_operating_period_analysis(snapshot, documents)


@pytest.mark.parametrize("selected", [False, True])
def test_operating_replay_rejects_unselected_or_out_of_window_auxiliary(selected):
    from viewpoint_archive.analysis_integrity import validate_operating_period_analysis
    from viewpoint_archive.financial_operating_trends import analyze_operating_trends

    snapshot, documents, extra = _period_validation_case()
    if selected:
        snapshot["analysis_spec"]["supporting_document_ids"] = [extra["document_id"]]
        snapshot["analysis_spec"]["source_versions"][extra["document_id"]] = {"sha256": extra["source_sha256"],
            "text_sha256": extra["source_sha256"], "parser": "synthetic-bound-witness"}
        snapshot["source_ids"].append(extra["document_id"])
    financial = snapshot["financial_result"]
    financial["supporting_reports"] = [extra]
    period = analyze_operating_trends(financial["reports"] + [extra], snapshot["cutoff"])
    financial["period_analysis"] = period
    financial["conclusions"] = copy.deepcopy(period["cards"])
    assert any(card["key"] == "quarter-yoy-revenue" for card in period["cards"])
    with pytest.raises(ValueError, match="经营分析|所选|范围|辅助"):
        validate_operating_period_analysis(snapshot, documents)


def test_operating_replay_rejects_swapping_primary_and_auxiliary_roles():
    from viewpoint_archive.analysis_integrity import validate_operating_period_analysis

    snapshot, documents, _ = _period_validation_case()
    financial = snapshot["financial_result"]
    financial["supporting_reports"] = [financial["reports"].pop()]
    with pytest.raises(ValueError, match="经营分析|所选|范围|辅助|主财报"):
        validate_operating_period_analysis(snapshot, documents)


def test_operating_replay_rejects_duplicate_operating_card_ids():
    from viewpoint_archive.analysis_integrity import validate_operating_period_analysis

    snapshot, documents, _ = _period_validation_case()
    card = copy.deepcopy(snapshot["financial_result"]["period_analysis"]["cards"][0])
    snapshot["financial_result"]["period_analysis"]["cards"].append(card)
    snapshot["financial_result"]["conclusions"].append(copy.deepcopy(card))
    with pytest.raises(ValueError, match="经营分析|结论|重复"):
        validate_operating_period_analysis(snapshot, documents)


def test_operating_partial_replay_allows_completed_subset_of_selected_sources():
    from viewpoint_archive.analysis_integrity import validate_operating_period_analysis
    from viewpoint_archive.financial_operating_trends import analyze_operating_trends

    snapshot, documents, _ = _period_validation_case()
    financial = snapshot["financial_result"]
    financial["reports"] = financial["reports"][:1]
    period = analyze_operating_trends(financial["reports"], snapshot["cutoff"])
    financial["period_analysis"] = period
    financial["conclusions"] = copy.deepcopy(period["cards"])
    snapshot["status"] = "partial"
    validate_operating_period_analysis(snapshot, documents)


def _statement(path, year, kind, revenue, prior_revenue, cost, prior_cost):
    """Tiny actual PDFs with native grids and explicitly matched periods."""
    month, day, title = {"FY": (12, 31, "年度报告"), "H1": (6, 30, "半年度报告"), "Q1": (3, 31, "第一季度报告")}[kind]
    pdfmetrics.registerFont(UnicodeCIDFont("STSong-Light"))
    writer = canvas.Canvas(str(path), pagesize=(600, 800), invariant=1)
    flow = f"{year}年1-{month}月"
    prior_flow = f"{year - 1}年1-{month}月"

    def page(statement, rows):
        writer.setFont("STSong-Light", 8)
        writer.drawString(40, 790, f"{COMPANY['name']}{year}年{title}")
        writer.drawString(40, 760, "合并" + statement)
        writer.drawString(40, 740, f"{year}年{month}月{day}日" if statement == "资产负债表" else flow)
        writer.drawString(40, 720, "单位：元 币种：人民币")
        edges, top = (40, 310, 430, 560), 680
        for index in range(len(rows) + 1):
            writer.line(edges[0], top - index * 16, edges[-1], top - index * 16)
        for edge in edges:
            writer.line(edge, top, edge, top - len(rows) * 16)
        for index, row in enumerate(rows):
            for edge, text in zip(edges, row, strict=False):
                writer.drawString(edge + 2, top - index * 16 - 11, str(text))
        writer.showPage()

    cash = 100 if kind == "FY" else 150 if kind == "H1" else 120
    page("资产负债表", [
        ("项目", f"{year}年{month}月{day}日", f"{year - 1}年12月31日"),
        ("流动资产：", "", ""), ("货币资金", cash, 90 if kind == "FY" else 100),
        ("应收账款", 60, 40), ("存货", 80, 60), ("预付款项", 20, 10),
        ("流动资产合计", 260, 200), ("非流动资产：", "", ""), ("资产总计", 500, 400),
        ("流动负债：", "", ""), ("应付账款", 70, 50), ("短期借款", 30, 20),
        ("流动负债合计", 130, 110), ("非流动负债：", "", ""), ("长期借款", 20, 10),
        ("负债合计", 200, 160), ("归属于母公司所有者权益合计", 300, 240),
        ("所有者权益合计", 300, 240), ("负债和所有者权益总计", 500, 400)])
    parent, prior_parent = (100, 90) if kind == "FY" else (70, 55) if kind == "H1" else (30, 25)
    net, prior_net = (120, 100) if kind == "FY" else (80, 60) if kind == "H1" else (30, 25)
    page("利润表", [("项目", flow, prior_flow), ("营业收入", revenue, prior_revenue),
        ("营业成本", cost, prior_cost), ("归属于母公司股东的净利润", parent, prior_parent), ("净利润", net, prior_net)])
    cash_flow, prior_cash_flow = (130, 110) if kind == "FY" else (80, 60) if kind == "H1" else (20, 20)
    page("现金流量表", [("项目", flow, prior_flow), ("经营活动产生的现金流量净额", cash_flow, prior_cash_flow),
        ("购建固定资产、无形资产和其他长期资产支付的现金", 10, 8), ("期末现金及现金等价物余额", cash, 90)])
    writer.save()
    return path


def test_real_worker_preserves_primary_auxiliary_quarters_history_export_and_source_integrity(tmp_path, monkeypatch):
    from test_financial_workspace import _build_case

    from viewpoint_archive.analysis_integrity import validate_operating_period_analysis
    from viewpoint_archive.financial_operating_trends import rules_digest
    from viewpoint_archive.materials import source_path
    from viewpoint_archive.workflow_exports import export_workflow_html

    configured = _build_case(tmp_path / "financial-config")
    provider = NoModelProvider()
    root = tmp_path / "period-archive"
    forbidden_comparisons = []

    def refuse_annual_to_quarter(*args, **kwargs):
        forbidden_comparisons.append((args, kwargs))
        raise AssertionError("全年金额与中期累计金额不可直接同比")

    monkeypatch.setattr("viewpoint_archive.prepared_ledger.compare_prepared_filings", refuse_annual_to_quarter)
    with closing(RunArchive(root, provider, financial_config=configured.root / "workspace.json")) as archive:
        originals = []
        for year, kind, revenues, costs, published in (
            (2024, "FY", (1000, 900), (700, 630), "2025-03-20"),
            (2025, "H1", (700, 550), (420, 385), "2025-08-20"),
            (2025, "Q1", (300, 250), (180, 175), "2025-04-20"),
        ):
            title = f"{year}年" + {"FY": "年度报告", "H1": "半年度报告", "Q1": "第一季度报告"}[kind]
            original = _statement(tmp_path / f"{year}{kind}.pdf", year, kind, *revenues, *costs)
            originals.append(archive.ingest(original, DocumentMeta(company=COMPANY["name"], institution=COMPANY["name"],
                title=title, kind="disclosure", published_at=date.fromisoformat(published))))
        selected = _spec(originals[:2], mode="comprehensive", policy="annual_interim", supporting=originals[2:],
            material_start="2025-03-20", material_end="2025-08-20", request_id="real-period-worker")
        identifier = archive.submit_analysis(selected)
        result = finish(archive, identifier)
        assert result["status"] == "completed", result["errors"]
        assert not provider.calls and not forbidden_comparisons
        assert result["mode"] == "comprehensive" and result["research_submode"] is None
        financial = result["financial_result"]
        assert [row["document_id"] for row in financial["reports"]] == [item.id for item in originals[:2]]
        assert [row["document_id"] for row in financial["supporting_reports"]] == [originals[2].id]
        assert financial["comparison"] == {}
        period = financial["period_analysis"]
        cards = {card["key"]: card for card in period["cards"]}
        assert cards["quarter-yoy-revenue"]["difference_cny"] == "100"
        assert cards["quarter-qoq-revenue"]["difference_cny"] == "100"
        margin_change = next(row for row in cards["quarter-gross-margin"]["calculations"] if row["unit"] == "个百分点")
        assert Decimal(margin_change["result"]) == 10
        latest = next(row for row in period["quarterly_series"] if row["metric"] == "revenue" and row["year"] == 2025 and row["quarter"] == 2)
        assert latest["amount_cny"] == "400" and latest["derived"]
        assert set(latest["source_document_ids"]) == {originals[1].id, originals[2].id}
        assert all(card in financial["conclusions"] for card in period["cards"])
        assert any("不能判断收入旺淡季" in gap["reason"] for gap in period["gaps"])
        assert period["project_model_calls"] == 0
        assert archive.replay(identifier) == result
        exported = archive.export_snapshot(identifier)
        html = export_workflow_html(exported).decode("utf-8")
        assert "营业收入最新单季同比" in html and "400.00元" in html
        assert len(archive.analysis_runs(mode="comprehensive")) == 1
        assert not archive.analysis_runs(mode="financial")

        assert period["rules_sha256"] == rules_digest(), "分析期间源码发生改变，请冻结依赖后重新运行本次集成验收"
        documents = {item.id: item for item in originals}
        altered = copy.deepcopy(result)
        altered["financial_result"]["period_analysis"]["quarterly_series"][0]["amount_cny"] = "999999"
        with pytest.raises(ValueError, match="重算结果不一致"):
            validate_operating_period_analysis(altered, documents)
        altered = copy.deepcopy(result)
        altered["financial_result"]["conclusions"].remove(cards["quarter-yoy-revenue"])
        with pytest.raises(ValueError, match="分类结论集合与计算原结果"):
            validate_operating_period_analysis(altered, documents)

    # A fresh process-equivalent archive must retain and verify the same result.
    with closing(RunArchive(root, provider, financial_config=configured.root / "workspace.json")) as reopened:
        assert reopened.replay(identifier) == result
        assert reopened.export_snapshot(identifier)["financial_result"] == financial
        source = source_path(reopened, originals[2])
        source.write_bytes(source.read_bytes() + b"\nchanged after analysis")
        with pytest.raises(ValueError, match="原件|校验|文件|摘要|指纹|散列|SHA"):
            reopened.replay(identifier)
    assert not provider.calls and not forbidden_comparisons
