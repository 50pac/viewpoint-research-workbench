"""Reason tags and the user-confirmed gap-fill record reach every export format."""
import csv
import io
import zipfile

import pytest
from test_report_exports import report_fixture

from viewpoint_archive.report_exports import export_report, report_rows

CONFIRMED = {"title": "示例股份2025年第三季度报告", "period": "2025Q3", "first_announced_at": "2025-10-28",
             "available_at": "2025-10-28", "report_published_at": "2025-11-05", "unlock_count": 5,
             "decided_at": "2026-10-22T00:10:00", "source": "补齐建议（用户确认）"}


def gap_fixture():
    snapshot = report_fixture("comprehensive")
    snapshot["analysis_spec"].update(financial_document_ids=["fy"], evidence_gap_confirmations=[CONFIRMED])
    snapshot["sources"]["fy"] = {"title": "示例股份2024年年度报告", "kind": "disclosure", "published_at": "2025-03-28"}
    snapshot["cross_validation"]["rows"] = [
        {**snapshot["cross_validation"]["rows"][0], "side": "new", "claim_metric": "营业收入",
         "claim_period": "2025Q3", "claim_kind": "fact", "report_cutoff": "2025-11-05"},
        {"status": "insufficient", "finding_id": "f2", "side": "new", "conclusion": "行业景气判断无法核验。",
         "business_meaning": "", "claim_metric": "", "claim_period": "", "report_cutoff": "2025-11-05"}]
    return snapshot


def test_rows_carry_reason_and_confirmation():
    rows = report_rows(gap_fixture())
    cross = [row for row in rows if row["模块"] == "综合交叉验证"]
    assert "缺材料（可补）（缺 2025Q3 财报）" in cross[0]["适用范围与缺口"]
    assert "研报表述过模糊" in cross[1]["适用范围与缺口"]
    (record,) = [row for row in rows if row["模块"] == "依据不足补齐"]
    assert "用户确认补入《示例股份2025年第三季度报告》" in record["结论与原文"] and "预计多验证 5 条" in record["结论与原文"]


@pytest.mark.parametrize("extension", ["html", "docx", "xlsx", "csv", "pdf"])
def test_every_format_shows_reason_and_confirmation(extension):
    data = export_report(gap_fixture(), extension)
    if extension in {"docx", "xlsx"}:
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            text = "".join(archive.read(name).decode("utf-8", "ignore") for name in archive.namelist())
    elif extension == "pdf":
        import pdfplumber
        with pdfplumber.open(io.BytesIO(data)) as document:
            text = "".join(page.extract_text() or "" for page in document.pages).replace("\n", "")
    elif extension == "csv":
        text = "".join(str(row) for row in csv.DictReader(io.StringIO(data.decode("utf-8-sig"))))
    else:
        text = data.decode()
    assert "缺材料（可补）" in text
    assert "用户确认补入" in text


def test_spec_rejects_malformed_or_look_ahead_confirmation():
    from viewpoint_archive.evidence_gap import confirmations_for, normalize_confirmations
    assert normalize_confirmations([CONFIRMED]) == [CONFIRMED]
    with pytest.raises(ValueError):
        normalize_confirmations([{**CONFIRMED, "available_at": "2025-11-05"}])
    with pytest.raises(ValueError):
        normalize_confirmations([{**CONFIRMED, "unlock_count": "5"}])
    with pytest.raises(ValueError):
        normalize_confirmations([CONFIRMED] * 15)
    decisions = [{**CONFIRMED, "filing_id": "q3", "action": "add"}, {**CONFIRMED, "filing_id": "gone", "action": "add"}]
    assert confirmations_for(decisions, ["fy", "q3"]) == [CONFIRMED]
    undone = [*decisions, {"filing_id": "q3", "action": "undo", "decided_at": "later"}]
    assert confirmations_for(undone, ["fy", "q3"]) == []
