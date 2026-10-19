from datetime import date
from decimal import Decimal

import pytest

from viewpoint_archive.domain import (
    Document,
    DocumentMeta,
    Page,
    Quantity,
    Quote,
    compare_quantities,
    text_digest,
    verify_quote,
)


def test_quote_must_be_exact_on_correct_physical_page():
    pages = [Page(number=1, text="收入 10 亿元", status="text"),
             Page(number=2, text="净利润 2 亿元", status="text")]
    doc = Document(id="d", sha256="filehash", text_sha256=text_digest(pages), pages=pages,
                   meta=DocumentMeta(company="甲", institution="乙", title="研报", kind="report",
                                     published_at=date(2025, 1, 1)), acquired_at="now", parser="test")
    verified = verify_quote(Quote(document_id="d", page=1, text="收入 10 亿元"), {"d": doc})
    assert verified.start == 0 and verified.end == 8
    for quote in [Quote(document_id="d", page=2, text="收入 10 亿元"),
                  Quote(document_id="d", page=1, text="收入10亿元"),
                  Quote(document_id="missing", page=1, text="收入 10 亿元")]:
        with pytest.raises(ValueError):
            verify_quote(quote, {"d": doc})
    changed = doc.model_copy(update={"pages": [Page(number=1, text="收入 99 亿元", status="text")]})
    with pytest.raises(ValueError, match="冻结文本"):
        verify_quote(Quote(document_id="d", page=1, text="收入 99 亿元"), {"d": changed})


def quantity(**changes):
    values = dict(company="甲", metric="净利润", period="2026", period_type="全年", scope="合并",
                  basis="归母", nature="forecast", unit="亿元", value=Decimal("10"))
    values.update(changes)
    return Quantity(**values)


@pytest.mark.parametrize("field,value", [("period", "2027"), ("unit", "百万元"), ("basis", "扣非"),
                                          ("nature", "actual"), ("scope", "unknown"),
                                          ("period_type", "单季"), ("company", "乙")])
def test_incomparable_figures_never_produce_percent(field, value):
    result = compare_quantities(quantity(), quantity(**{field: value}))
    assert result["status"] == "incomparable" and "percent" not in result


def test_decimal_zero_and_negative_base():
    assert compare_quantities(quantity(), quantity(value=Decimal("12")))["percent"] == "20.0"
    assert compare_quantities(quantity(value=Decimal(0)), quantity())["percent"] is None
    assert compare_quantities(quantity(value=Decimal(-10)), quantity(value=Decimal(-5)))["percent"] == "50.0"
