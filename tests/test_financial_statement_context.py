from types import SimpleNamespace

import pytest

from viewpoint_archive.financial_dimensions_annual import annual_context_pages
from viewpoint_archive.financial_dimensions_halfyear import _CALENDAR, halfyear_context_pages
from viewpoint_archive.financial_dimensions_quarter import _restatement_state, _security_pattern


def test_context_selection_does_not_join_stock_code_to_following_year():
    document = SimpleNamespace(pages=[
        SimpleNamespace(number=1, text="证券代码：000988 2026年3月26日"),
        SimpleNamespace(number=5, text="元 指 人民币元"),
        SimpleNamespace(number=6, text="股票代码 000988"),
        SimpleNamespace(number=82, text="本公司会计年度为公历年度，即每年1月1日起至12月31日止。"),
    ])
    assert annual_context_pages(document, "000988-2025FY") == (1, 5, 82)
    assert halfyear_context_pages(document, "000988-2025H1") == (1, 5, 82)
    assert _security_pattern("000988-2025FY").search("证券代码：000988 2026年3月26日")
    assert not _security_pattern("000988-2025FY").search("证券代码：0009882026")


def test_identity_evidence_beyond_five_pages_is_not_silently_missing():
    from viewpoint_archive.corpus import text_digest
    from viewpoint_archive.domain import Document, DocumentMeta, Page
    from viewpoint_archive.prepared_ledger import _identity

    pages = [Page(number=i, text="目录", status="text") for i in range(1, 6)]
    pages.append(Page(number=6, text="样本股份有限公司 股票代码 600001", status="text"))
    document = Document(id="test", sha256="a" * 64, text_sha256=text_digest(pages), pages=pages,
                        meta=DocumentMeta(company="样本股份有限公司", institution="样本", title="2025年年报",
                                          kind="disclosure", published_at=None), acquired_at="test", parser="test")
    record = SimpleNamespace(filing_id="600001-2025FY", metadata=document.meta)
    result = _identity(document, record)
    assert result["company_supported"] and result["security_supported"]
    assert {item["quote"]["page"] for item in result["quotes"]} == {6}


@pytest.mark.parametrize("text", [
    "本公司会计年度自公历1月1日起至12月31日止。",
    "本公司会计年度为公历年度，即每年1月1日起至12月31日止。",
    "本集团会计年度采用公历年度，即每年自1月1日起至12月31日止。",
])
def test_equivalent_calendar_year_policies_are_explicit(text):
    assert _CALENDAR.fullmatch(text)
    assert not _CALENDAR.fullmatch(text.replace("1月1日", "7月1日"))
    assert not _CALENDAR.fullmatch(text.replace("12月31日", "6月30日"))


@pytest.mark.parametrize(("text", "state"), [
    ("公司无需追溯调整或重述以前年度会计数据", "no"),
    ("公司需追溯调整或重述以前年度会计数据", "yes"),
    ("公司是否需追溯调整或重述以前年度会计数据", None),
    ("公司尚未明确是否需追溯调整或重述以前年度会计数据", None),
    ("公司无需追溯调整或重述以前年度会计数据，但存在例外", None),
])
def test_declaration_is_not_confused_with_a_question_or_qualified_statement(text, state):
    assert _restatement_state(text) == state
