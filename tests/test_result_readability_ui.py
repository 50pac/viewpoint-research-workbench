"""Readable source details and genuinely deferred original-page delivery."""
import hashlib
import json
from pathlib import Path

from streamlit.testing.v1 import AppTest

APP = Path(__file__).resolve().parents[1] / "app.py"


def test_original_page_is_sent_only_when_opened_and_does_not_cross_quote_scopes():
    quote = {"document_id": "doc", "page": 1, "text": "收入增长，仍为原文表述。"}
    source = f'''
import runpy
from viewpoint_archive.domain import Document, DocumentMeta, Page
render = runpy.run_path({str(APP)!r}, run_name="readable_quote_test")
doc = Document(id="doc", sha256="a"*64, text_sha256="b"*64, acquired_at="2026-10-19", parser="test",
    meta=DocumentMeta(company="甲公司", title="甲公司年度报告", institution="公司", kind="disclosure", published_at=None),
    pages=[Page(number=1, text="DEFERRED_ORIGINAL_PAGE" * 1000, status="text")])
render["show_quote"]({quote!r}, {{"doc": doc}}, key_prefix="task-a-quote")
render["show_quote"]({quote!r}, {{"doc": doc}}, key_prefix="task-b-quote")
'''
    at = AppTest.from_string(source, default_timeout=30).run()
    assert not at.exception
    assert len(at.text) == 2 and all("DEFERRED_ORIGINAL_PAGE" not in item.value for item in at.text)
    identity = hashlib.sha256(json.dumps(quote, ensure_ascii=False, sort_keys=True, default=str).encode()).hexdigest()[:16]
    at.session_state[f"task-a-quote-{identity}-full-page"] = True
    at.run()
    assert not at.exception
    assert sum("DEFERRED_ORIGINAL_PAGE" in item.value for item in at.text) == 1
    at.session_state[f"task-a-quote-{identity}-full-page"] = False
    at.run()
    assert not at.exception and all("DEFERRED_ORIGINAL_PAGE" not in item.value for item in at.text)


def test_chart_calculation_details_are_chinese_and_keep_exact_values_without_raw_objects():
    row = {"title": "现金流比较", "conclusion": "现金流下降。", "filing_id": "600690-2025FY",
           "prior_period": "2024FY", "current_period": "2025FY", "source_values": [
               {"metric": "operating_cash_flow", "amount_cny": "16331488981.78", "period": "2025FY",
                "evidence": [{"role": "value", "physical_page": 122, "exact_text": "16,331,488,981.78"}]}],
           "calculations": [{"difference_cny": "-31.001", "formula": "difference_cny = current - prior",
                             "economic_comparability": "not_confirmed", "proof": {"row_id": "internal-row-id"}}]}
    source = f'''
import runpy
render = runpy.run_path({str(APP)!r}, run_name="readable_calculation_test")
render["show_chart_conclusion"]({row!r}, {{}})
'''
    at = AppTest.from_string(source, default_timeout=30).run()
    assert not at.exception and not at.json
    text = "\n".join(str(item.value) for group in (at.text, at.markdown, at.caption) for item in group)
    assert "经营活动现金流量净额" in text and "16331488981.78" in text
    assert "差额（人民币元）：-31.001" in text and "尚未确认" in text and "本期 - 上期" in text
    assert "difference_cny" not in text and "internal-row-id" not in text
    assert "PDF物理页" in text and "122" in text


def test_comprehensive_evidence_uses_bound_document_title_and_physical_page():
    source = '''
from viewpoint_archive.workflow_page import _cross_results
result = {"rows": [{"status": "consistent", "conclusion": "已披露收入与研报所述一致。",
    "statement": "原文披露收入100元。", "finding_id": "internal-finding-id", "citations": [
    {"document_id": "internal-document-id", "page": 8, "text": "营业收入100元。"}]}]}
_cross_results(result, {"sources": {"internal-document-id": {"title": "甲公司三季报", "format": "pdf"}}})
'''
    at = AppTest.from_string(source, default_timeout=30).run()
    assert not at.exception and not at.json
    text = "\n".join(str(item.value) for group in (at.text, at.markdown, at.caption) for item in group)
    assert "甲公司三季报" in text and "第 8 页" in text and "营业收入100元" in text
    assert "internal-finding-id" not in text and "internal-document-id" not in text
