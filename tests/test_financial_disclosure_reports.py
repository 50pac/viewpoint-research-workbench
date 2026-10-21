import io
import json
import zipfile
from copy import deepcopy
from xml.etree import ElementTree as ET

import pdfplumber

from test_report_exports import report_fixture
from viewpoint_archive.reading_brief import build_reading_brief
from viewpoint_archive.report_exports import export_report
from viewpoint_archive.report_presentation import build_report_model


def disclosure_snapshot():
    sample = report_fixture("financial")
    findings = []
    for kind, modality, text in (
        ("dividend", "proposal", "公司拟每10股派发现金红利8.10元，尚待股东会审议。"),
        ("share_repurchase", "implemented", "公司已完成股份回购，累计支付499,979,551.44元。"),
        ("expense_driver", "management_explanation", "公司披露财务费用增加主要由于汇兑损益变化，利息费用同比下降。"),
    ):
        findings.append({"topic": "shareholder_return" if kind != "expense_driver" else "operating_explanation",
            "topic_label": "原文重要事项", "status": "reported_fact", "conclusion": "原文事项陈述。",
            "modality": modality, "disclosure_kind": kind, "disclosure_kinds": [kind],
            "implementation_status": "completed" if modality == "implemented" else "not_stated",
            "reported_statement": text, "independently_verified": False,
            "quote": {"document_id": "d1", "source_sha256": "abc123", "page": 1, "text": text}})
    sample["financial_result"]["reports"] = [{"document_id": "d1", "filing_id": "600001-2026H1",
        "notes": {"findings": findings}}]
    return sample


def test_reported_developments_remain_literal_and_separate_from_verified_findings():
    sample = disclosure_snapshot()
    original = deepcopy(sample)
    model = build_report_model(sample)
    brief = build_reading_brief(model)
    items = brief["financial_disclosures"]["items"]
    assert len(items) == 3
    assert items[0]["category"] == "拟议安排（原文披露）"
    assert items[0]["text"] == original["financial_result"]["reports"][0]["notes"]["findings"][0]["reported_statement"]
    assert all(item["locators"] for item in items)
    assert "不计作独立已核实核心发现" in brief["financial_disclosures"]["scope"]
    without = deepcopy(sample)
    without["financial_result"]["reports"][0]["notes"]["findings"] = []
    assert brief["counts"] == build_reading_brief(build_report_model(without))["counts"]
    assert sample == original


def test_policy_ambiguous_quotes_and_unverified_leads_do_not_become_disclosure_highlights():
    sample = disclosure_snapshot()
    notes = sample["financial_result"]["reports"][0]["notes"]["findings"]
    notes[0]["status"] = "needs_context"
    notes[1]["quote"]["text"] = "不同的原句"
    notes[2]["modality"] = "policy"
    assert not build_reading_brief(build_report_model(sample))["financial_disclosures"]["items"]


def test_all_reading_formats_include_qualified_developments_and_keep_full_raw_records():
    sample = disclosure_snapshot()
    outputs = {}
    outputs["html"] = export_report(sample, "html", profile="reading").decode()
    with zipfile.ZipFile(io.BytesIO(export_report(sample, "docx", profile="reading"))) as package:
        outputs["docx"] = "".join(ET.fromstring(package.read("word/document.xml")).itertext())
    with pdfplumber.open(io.BytesIO(export_report(sample, "pdf", profile="reading"))) as pdf:
        outputs["pdf"] = "".join(page.extract_text() or "" for page in pdf.pages)
    for text in outputs.values():
        compact = "".join(text.split())
        assert "经营解释与股东回报（原文披露）" in compact
        assert "拟每10股" in compact and "尚待股东会审议" in compact
        assert "499,979,551.44" in compact and "利息费用同比下降" in compact
        assert "不计作独立已核实核心发现" in compact
    assert json.loads(export_report(sample, "json")) == sample


def test_old_snapshot_without_new_disclosure_metadata_is_not_rewritten():
    sample = report_fixture("financial")
    before = deepcopy(sample)
    assert not build_reading_brief(build_report_model(sample))["financial_disclosures"]["items"]
    assert sample == before


def test_current_half_year_drivers_outrank_q1_and_repeated_dividends_do_not_fill_the_brief():
    sample = disclosure_snapshot()
    notes = sample["financial_result"]["reports"][0]["notes"]["findings"]
    half = deepcopy(notes[2])
    half.update(disclosure_kind="operating_driver", disclosure_kinds=["operating_driver"],
                reported_statement="报告期内公司完成乙烷原料改造，成本下降。")
    half["quote"]["text"] = half["reported_statement"]
    notes.append(half)
    repeated = deepcopy(notes[0])
    repeated["reported_statement"] = repeated["reported_statement"].replace("公司", "公 司")
    repeated["quote"]["text"] = repeated["reported_statement"]
    notes.append(repeated)
    old = deepcopy(half)
    old["reported_statement"] = "公司一季度销量增长，经营有所改善。"
    old["quote"]["text"] = old["reported_statement"]
    sample["financial_result"]["reports"].append({"document_id": "d1", "filing_id": "600001-2026Q1",
        "notes": {"findings": [old]}})
    items = build_reading_brief(build_report_model(sample))["financial_disclosures"]["items"]
    first_driver = next(item for item in items if "operating_driver" in item["kinds"])
    assert "乙烷" in first_driver["text"] and first_driver["period"] == "2026年上半年"
    assert sum("dividend" in item["kinds"] for item in items) == 1
    assert len(items) == 5


def test_cash_reconciliation_conflict_is_not_relabelled_as_verified_or_broker_disagreement():
    from viewpoint_archive.result_editorial import build_result_editorial
    sample = disclosure_snapshot()
    sample["financial_interpretation"] = {"conclusions": [{"title": "现金变动来源与勾稽",
        "category": "conflict", "status": "conflict", "period": "2026H1",
        "conclusion": "三类现金流与汇率影响合计100元，列示净增加额120元，差额20元。",
        "business_meaning": "存在现金流勾稽差异，未确认现金来源已闭合。"}]}
    model = build_report_model(sample)
    rows = [row for section in model["sections"] for row in section["rows"] if row["topic"] == "现金变动来源与勾稽"]
    assert rows and rows[0]["category"] == "有冲突"
    brief = build_reading_brief(model)
    assert any("差额20元" in item["text"] for item in brief["risks"])
    editorial = build_result_editorial(sample)
    assert editorial["financial_meaning"][0]["category"] == "有冲突"


def test_rounded_cash_bridge_retains_precision_qualification_in_report_and_editorial():
    from viewpoint_archive.result_editorial import build_result_editorial
    sample = disclosure_snapshot()
    sample["financial_interpretation"] = {"conclusions": [{"title": "现金变动来源与勾稽",
        "category": "verified_fact", "status": "rounded", "period": "2026H1",
        "conclusion": "现金流分项合计与列示净增加额相差1万元，在原格披露精度容差内，未精确闭合。",
        "business_meaning": "保存实际差额；容差内一致不证明差额必然来自舍入。"}]}
    model = build_report_model(sample)
    row = next(row for section in model["sections"] for row in section["rows"]
               if row["topic"] == "现金变动来源与勾稽")
    assert row["category"] == "披露精度容差内一致"
    assert "未精确闭合" in row["display_conclusion"]
    assert build_result_editorial(sample)["financial_meaning"][0]["category"] == "披露精度容差内一致"


def test_business_gap_keeps_source_title_and_physical_page_in_reading_boundary():
    sample = disclosure_snapshot()
    report = sample["financial_result"]["reports"][0]
    sample["sources"][report["document_id"]]["format"] = "pdf"
    report["business_segments"] = {"gaps": [{"physical_page": 19, "reason": "分类表缺少明确金额单位，未借用其他页单位。"}]}
    model = build_report_model(sample)
    boundary = next(item for item in model["notices"] if "分类表缺少" in item)
    assert "来源：" in boundary and "第 19 页（PDF物理页）" in boundary
    assert sample["sources"][report["document_id"]]["title"] in boundary


def test_workbench_brief_shows_the_qualified_source_section_without_expanding_workpapers():
    from streamlit.testing.v1 import AppTest
    encoded = json.dumps(disclosure_snapshot(), ensure_ascii=True)
    script = ("import json\nfrom viewpoint_archive.result_brief_page import render_result_brief\n"
              + "render_result_brief(json.loads(" + repr(encoded) + "), key_prefix='disclosures-ui')\n")
    app = AppTest.from_string(script, default_timeout=30).run()
    assert not app.exception
    assert any(item.value == "经营解释与股东回报（原文披露）" for item in app.subheader)
    text = " ".join(str(item.value) for item in app.markdown)
    assert "尚待股东会审议" in text and "利息费用同比下降" in text
    assert len(app.checkbox) == 1 and not app.checkbox[0].value
