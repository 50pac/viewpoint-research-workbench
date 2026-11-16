"""A two-column cover and the legal disclaimer both identify the issuing broker."""
from viewpoint_archive.company_sources import _publisher_verification

COVER = "买入\n证券研究报告•2026年三季报点评\n贵州茅台（600519）\n茅台酒增长平稳\n投资要点 西南证券研究院\n事件：公司发布三季报"
DISCLAIMER = "重要声明\n西南证券股份有限公司（以下简称“本公司”）具有中国证券监督管理委员会核准的证券投资咨询业务资格。"


def test_section_label_and_right_column_masthead_on_one_line_prove_the_broker():
    assert _publisher_verification([COVER], "西南证券")["matched"]
    # The label must not be read as part of the broker name.
    assert not _publisher_verification([COVER], "国信证券")["matched"]


def test_legal_disclaimer_naming_the_company_as_issuer_proves_the_broker():
    assert _publisher_verification(["标题\n正文", DISCLAIMER], "西南证券")["matched"]
    assert not _publisher_verification(["标题\n正文", DISCLAIMER], "东吴证券")["matched"]


def test_a_conflicting_cover_and_disclaimer_still_refuse():
    other = DISCLAIMER.replace("西南证券", "国信证券")
    assert not _publisher_verification([COVER, other], "西南证券")["matched"]


def test_prose_or_a_label_outside_the_cover_headings_is_not_a_masthead():
    assert not _publisher_verification(["标题\n据西南证券研究院预测，收入增长"], "西南证券")["matched"]
    late = "\n".join(["行"] * 9) + "\n投资要点 西南证券研究院"
    assert not _publisher_verification([late], "西南证券")["matched"]
