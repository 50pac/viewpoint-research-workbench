import json
import re
from datetime import date
from unittest.mock import patch

import pypdfium2 as pdfium
import pytest
from reportlab.pdfgen import canvas
from test_financial_dimensions import statement_pdf

from viewpoint_archive.domain import DocumentMeta
from viewpoint_archive.filing_intake import prepare_intake, register_filing
from viewpoint_archive.prepared_ledger import (
    compare_prepared_filings,
    list_prepared_filings,
    load_latest_preparation,
)


def source(tmp_path, year, *, code="600001", revenue="1000", prior_revenue="1000", identity=True,
           half=False, header_padding=False):
    original_canvas = canvas.Canvas

    class YearCanvas(original_canvas):
        def drawString(self, x, y, text, *args, **kwargs):
            text = re.sub(r"2025|2024", lambda m:str(year if m.group()=="2025" else year-1), text)
            if half:
                text = text.replace(f"{year}年12月31日", f"{year}年6月30日").replace("1—12月", "1—6月")
                text = re.sub(r"(20\d{2})年度", r"\1年1—6月", text).replace("年年度报告", "年半年度报告")
            if text == "1000":
                text = revenue
            # Normal restart/cache scenarios use a coherent comparative base:
            # the next report's prior column repeats the old original's values.
            # A deliberate differing prior is tested separately below.
            if re.fullmatch(r"-?\d+(?:\.\d+)?", text):
                if 300 <= x < 430:
                    self.current_rows = {**getattr(self, "current_rows", {}), y: text}
                elif x >= 430:
                    label = getattr(self, "row_labels", {}).get(y)
                    text = prior_revenue if label == "营业收入" else getattr(self, "current_rows", {}).get(y, text)
            elif x < 300:
                self.row_labels = {**getattr(self, "row_labels", {}), y: text}
            return super().drawString(x, y, text, *args, **kwargs)

    raw = tmp_path/f"raw-{year}-{code}-{revenue}-{prior_revenue}.pdf"
    with patch.object(canvas, "Canvas", YearCanvas):
        statement_pdf(raw, header_padding=header_padding)
    cover = tmp_path/f"cover-{year}-{code}.pdf"
    c = original_canvas(str(cover), pagesize=(600,800), invariant=1)
    c.setFont("STSong-Light",12)
    c.drawString(40,750,"样本股份有限公司")
    if identity:
        c.drawString(40,720,f"证券代码：{code}")
    c.save()
    combined = tmp_path/f"combined-{year}-{code}-{revenue}-{prior_revenue}.pdf"
    with pdfium.PdfDocument.new() as output, pdfium.PdfDocument(cover) as first, pdfium.PdfDocument(raw) as rest:
        output.import_pages(first)
        output.import_pages(rest)
        output.save(combined)
    return combined


def config(tmp_path):
    p = tmp_path/"workspace.json"
    p.write_text('{"financial_root":"financial"}',encoding="utf-8")
    return p


def add(config, path, year, *, published=None, company="样本股份有限公司", filing=None, conflict=False):
    meta = DocumentMeta(company=company,institution=company,title=f"{year}年年度报告",kind="disclosure",
        published_at=published or date(year+1,4,30), date_note="原件下载页公开日期",date_conflict=conflict)
    record = register_filing(config,path,meta,filing_id=filing or f"600001-{year}FY")
    result = prepare_intake(config,record.id)
    return record,result


def test_prepare_survives_session_restart_and_automatically_enters_comparison_ledger(tmp_path):
    c = config(tmp_path)
    before = c.read_bytes()
    old,_ = add(c,source(tmp_path,2024),2024)
    new,result = add(c,source(tmp_path,2025,revenue="1500"),2025)
    recovered = load_latest_preparation(c,new.id)
    assert recovered[0].model_dump(mode="json") == result.model_dump(mode="json") and recovered[1]
    rows = list_prepared_filings(c,company="样本股份有限公司",cutoff=date(2026,10,18))
    assert len(rows) == 2 and all(r["status"]=="available" for r in rows)
    assert all(r["historical_eligibility"]=="not_verified" for r in rows)
    compared = compare_prepared_filings(c,old.id,new.id,cutoff=date(2026,10,18))
    revenue = next(r for r in compared["comparisons"] if r["metric"]=="revenue")
    assert revenue["difference_cny"] == "500" and revenue["change_pct"] == "50.0"
    assert revenue["old"]["pdf_sha256"] != revenue["new"]["pdf_sha256"]
    assert revenue["old"]["evidence"] and revenue["new"]["evidence"]
    assert c.read_bytes() == before
    assert not (tmp_path/"outputs/publication-history-20261016").exists()


def test_conflicting_latest_comparative_is_retained_as_source_version_conflict(tmp_path):
    c = config(tmp_path)
    old, _ = add(c, source(tmp_path, 2024), 2024)
    new, _ = add(c, source(tmp_path, 2025, revenue="1500", prior_revenue="900"), 2025)
    result = compare_prepared_filings(c, old.id, new.id, cutoff=date(2026, 10, 18))
    revenue = next(row for row in result["comparisons"] if row["metric"] == "revenue")
    assert revenue["status"] == "not_comparable" and "difference_cny" not in revenue
    assert revenue["comparative_version_check"]["status"] == "conflict"
    assert revenue["old"]["amount_cny"] == "1000" and revenue["new"]["amount_cny"] == "1500"


@pytest.mark.parametrize("case",["wrong_company","missing_code","wrong_period","prior_column_as_current","date_conflict","future_cutoff","early_date"])
def test_bad_identity_period_or_disclosure_date_cannot_enter_available_ledger(tmp_path,case):
    c = config(tmp_path)
    path = source(tmp_path,2025,identity=case!="missing_code")
    record,_ = add(c,path,2025,company="另外公司" if case=="wrong_company" else "样本股份有限公司",
        filing="600001-2026FY" if case=="wrong_period" else "600001-2024FY" if case=="prior_column_as_current" else None,
        conflict=case=="date_conflict", published=date(2025,4,30) if case=="early_date" else None)
    cutoff = date(2026,4,29) if case=="future_cutoff" else date(2026,10,18)
    row = list_prepared_filings(c,cutoff=cutoff)[0]
    assert row["intake_id"]==record.id and row["status"]=="blocked" and row["issues"]


def test_source_and_saved_preparation_mutations_are_rejected(tmp_path):
    c = config(tmp_path)
    record,_ = add(c,source(tmp_path,2025),2025)
    prepared = next((tmp_path/"outputs/filing-intake-v1/preparations").glob("*.json"))
    data = json.loads(prepared.read_text(encoding="utf-8"))
    data["coverage"]["calculated_dimensions"] = 999
    prepared.write_text(json.dumps(data),encoding="utf-8")
    with pytest.raises(ValueError,match="散列"):
        list_prepared_filings(c)


def test_current_interface_reads_bound_files_without_pdf_parsing(tmp_path,monkeypatch):
    c = config(tmp_path)
    add(c,source(tmp_path,2025),2025)
    import pdfplumber
    monkeypatch.setattr(pdfplumber,"open",lambda *a,**k:(_ for _ in ()).throw(AssertionError("must not parse")))
    assert list_prepared_filings(c)[0]["status"] == "available"


def test_padded_header_old_empty_cache_expires_and_new_preparation_is_append_only(tmp_path):
    from viewpoint_archive import financial_dimensions

    c = config(tmp_path)
    path = source(tmp_path, 2024, header_padding=True)
    real_prepare = financial_dimensions.prepare_dimensions

    def legacy_empty(*args, **kwargs):
        report = real_prepare(*args, **kwargs)
        return report.model_copy(update={"values": (), "rules_sha256": "0" * 64,
                                         "dimensions": financial_dimensions.dimension_results((), report.filing_id)})

    with patch.object(financial_dimensions, "prepare_dimensions", legacy_empty):
        record, old = add(c, path, 2024)
    assert old.coverage["bound_values"] == 0
    saved = {p: p.read_bytes() for p in (tmp_path / "outputs/filing-intake-v1/preparations").glob("*.json")}
    with pytest.raises(ValueError, match="规则已更新"):
        load_latest_preparation(c, record.id)
    refreshed = prepare_intake(c, record.id)
    assert refreshed.coverage["bound_values"] > 0
    assert load_latest_preparation(c, record.id)[0].model_dump(mode="json") == refreshed.model_dump(mode="json")
    assert all(p.read_bytes() == original for p, original in saved.items())
    assert len(list((tmp_path / "outputs/filing-intake-v1/preparations").glob("*.json"))) == 2
    new, _ = add(c, source(tmp_path, 2025, revenue="1500"), 2025)
    comparison = compare_prepared_filings(c, record.id, new.id, cutoff=date(2026, 10, 18))
    revenue = next(r for r in comparison["comparisons"] if r["metric"] == "revenue")
    assert revenue["status"] == "calculated" and revenue["difference_cny"] == "500"


@pytest.mark.parametrize("unrelated_company", ["样本股份有限公司", "其他上市公司"])
def test_selected_comparison_isolated_from_unrelated_stale_preparation(tmp_path, unrelated_company):
    from viewpoint_archive import financial_dimensions

    c = config(tmp_path)
    old, _ = add(c, source(tmp_path, 2024), 2024)
    new, _ = add(c, source(tmp_path, 2025, revenue="1500"), 2025)
    with patch.object(financial_dimensions, "rules_digest", lambda: "0" * 64):
        unrelated, _ = add(c, source(tmp_path, 2023), 2023, company=unrelated_company)
    before = {path: path.read_bytes() for path in (tmp_path / "outputs/filing-intake-v1/preparations").glob("*.json")}
    with pytest.raises(ValueError, match="规则已更新"):
        load_latest_preparation(c, unrelated.id)
    with pytest.raises(ValueError, match="规则已更新"):
        list_prepared_filings(c)
    compared = compare_prepared_filings(c, old.id, new.id, cutoff=date(2026, 10, 19))
    revenue = next(row for row in compared["comparisons"] if row["metric"] == "revenue")
    assert revenue["status"] == "calculated" and revenue["difference_cny"] == "500"
    assert compared["old_intake_id"] == old.id and compared["new_intake_id"] == new.id
    assert all(path.read_bytes() == content for path, content in before.items())


def test_selected_stale_rule_version_still_blocks_comparison(tmp_path):
    from viewpoint_archive import financial_dimensions

    c = config(tmp_path)
    with patch.object(financial_dimensions, "rules_digest", lambda: "0" * 64):
        old, _ = add(c, source(tmp_path, 2024), 2024)
    new, _ = add(c, source(tmp_path, 2025, revenue="1500"), 2025)
    with pytest.raises(ValueError, match="规则已更新"):
        compare_prepared_filings(c, old.id, new.id, cutoff=date(2026, 10, 19))


@pytest.mark.parametrize("target", ["preparation", "registration", "source"])
def test_unrelated_corruption_does_not_affect_selected_pair_but_remains_detectable(tmp_path, target):
    c = config(tmp_path)
    old, _ = add(c, source(tmp_path, 2024), 2024)
    new, _ = add(c, source(tmp_path, 2025, revenue="1500"), 2025)
    unrelated, _ = add(c, source(tmp_path, 2023), 2023)
    if target == "preparation":
        path = next((tmp_path / "outputs/filing-intake-v1/preparations").glob(f"{unrelated.id}-*.json"))
        value = json.loads(path.read_text(encoding="utf-8"))
        value["coverage"]["bound_values"] = 999
        path.write_text(json.dumps(value), encoding="utf-8")
    elif target == "registration":
        path = tmp_path / f"outputs/filing-intake-v1/records/{unrelated.id}.json"
        value = json.loads(path.read_text(encoding="utf-8"))
        value["metadata"]["company"] = "篡改名称"
        path.write_text(json.dumps(value), encoding="utf-8")
    else:
        path = tmp_path / unrelated.pdf_relative_path
        path.write_bytes(path.read_bytes() + b"tampered")
    compared = compare_prepared_filings(c, old.id, new.id, cutoff=date(2026, 10, 19))
    assert compared["calculated"] > 0
    with pytest.raises(ValueError, match="散列"):
        list_prepared_filings(c)


@pytest.mark.parametrize("target", ["preparation", "source"])
def test_selected_corruption_still_blocks_selected_comparison(tmp_path, target):
    c = config(tmp_path)
    old, _ = add(c, source(tmp_path, 2024), 2024)
    new, _ = add(c, source(tmp_path, 2025, revenue="1500"), 2025)
    path = next((tmp_path / "outputs/filing-intake-v1/preparations").glob(f"{old.id}-*.json")) if target == "preparation" else tmp_path / old.pdf_relative_path
    path.write_bytes(path.read_bytes() + b"tampered")
    with pytest.raises(ValueError, match="散列"):
        compare_prepared_filings(c, old.id, new.id, cutoff=date(2026, 10, 19))


def test_note_rule_update_withdraws_old_note_judgments_without_losing_bound_amounts(tmp_path,monkeypatch):
    c = config(tmp_path)
    add(c,source(tmp_path,2025),2025)
    from viewpoint_archive import financial_notes
    monkeypatch.setattr(financial_notes,"rules_digest",lambda:"f"*64)
    row = list_prepared_filings(c)[0]
    assert row["status"] == "available" and row["values"]
    assert row["note_analysis_state"] == "needs_refresh" and row["note_analysis"] == {}


def test_interim_and_full_year_flows_are_not_directly_compared_or_annualized(tmp_path):
    c = config(tmp_path)
    old,_ = add(c,source(tmp_path,2024),2024)
    new,_ = add(c,source(tmp_path,2025,half=True),2025,filing="600001-2025H1",published=date(2025,8,30))
    result = compare_prepared_filings(c,old.id,new.id,cutoff=date(2026,10,18))
    revenue = next(r for r in result["comparisons"] if r["metric"]=="revenue")
    assert revenue["status"] == "not_comparable" and "difference_cny" not in revenue
    assert any("覆盖月份不同" in gap for gap in revenue["gaps"])
    balance = next(r for r in result["comparisons"] if r["metric"]=="total_assets")
    assert balance["status"] == "calculated"


def test_fresh_page_session_recovers_preparation_and_compares_without_preparing_again(tmp_path):
    from streamlit.testing.v1 import AppTest
    c = config(tmp_path)
    old,_ = add(c,source(tmp_path,2024),2024)
    new,_ = add(c,source(tmp_path,2025,revenue="1500"),2025)
    page = AppTest.from_string("from pathlib import Path\nfrom viewpoint_archive.financial_analysis_page import _intake_panel\n"+f"_intake_panel(Path({str(c)!r}))", default_timeout=60).run()
    assert not page.error and not page.exception
    assert any("完整读取4页" in info.value for info in page.info)
    page.selectbox(key="prepared-ledger-old").select(old.id)
    page.selectbox(key="prepared-ledger-new").select(new.id)
    page.button(key="prepared-ledger-compare").click().run()
    assert not page.error and not page.exception
    assert any("项同口径列示金额比较" in info.value for info in page.info)
