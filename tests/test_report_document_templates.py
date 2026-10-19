import copy
import io
import re
import xml.etree.ElementTree as ET
import zipfile

from viewpoint_archive.report_document_templates import _chart_summary, render_docx, render_html


def example_model():
    row = {'ref': 'P01', 'module': '研报对比', 'category': '可能变化／待核', 'topic': '拟回购计划',
           'period': '2026 年', 'conclusion': '拟回购 30—60 亿元，尚未实施；盈利预测不代表已实现业绩。',
           'evidence_refs': ['E001'], 'scope': '只证明原文计划变化，不能证明实际回购。'}
    return {'title': '示例公司研报对比分析', 'company': '示例公司', 'subtitle': '同机构连续研报比较',
            'status_label': '部分完成', 'partial': True, 'metadata': ['分析截至 2026-10-19'],
            'counts': [{'label': '可能变化／待核', 'count': 1}],
            'summary': [{'ref': 'P01', 'title': '拟回购计划', 'category': '可能变化／待核', 'text': row['conclusion']}],
            'sections': [{'key': 'possible', 'title': '可能变化与待核', 'intro': '保留计划与实际发生的边界。', 'rows': [row]}],
            'topics': [{**row, 'ref': 'T01'}],
            'charts': {'rows': [{'图表': '季度收入', '最新期间': '2026Q3', '已读取': '是', '局部原格支撑': '是',
                                 '最新端点支撑': '否', '已读图点': 4, '全图准确认证': '未认证', '未覆盖范围': '最新端点未读取', '证据定位': 'S01 物理页 3'}],
                       'summary': {'图表数': 1, '最新端点支撑': 0}, 'scope_note': '局部支撑不代表全图准确。'},
            'sources': [{'ref': 'S01', 'title': '样例研报', 'company': '示例公司', 'institution': '示例机构',
                         'published_at': '2026-10-15', 'source_url': 'https://example.org/report?a=1&b=2',
                         'sha256': '1' * 64, 'aliases': ['source-one'], 'gaps': ['存在扫描页']}],
            'evidence': [{'ref': 'E001', 'text': 'S01 · 物理页 2 · 原文拟回购 30—60 亿元'}],
            'scopes': [{'refs': ['P01', 'T01'], 'text': '回购金额为拟议区间，不代表已执行。'}],
            'notices': ['图表步骤超时，其余已完成结果仍保留。'], 'run_id': 'test-run', 'version': 2,
            'template_version': 'presentation-v1'}


def test_html_is_self_contained_printable_and_escaped():
    model = example_model()
    model['title'] = '<img src=x onerror=alert(1)>'
    model['sources'][0]['source_url'] = 'javascript:alert(1)'
    model['sections'][0]['rows'][0]['ref'] = '"><script>alert(1)</script>'
    raw = render_html(model).decode()
    assert '<script>' not in raw
    assert '<img ' not in raw
    assert '&lt;img ' in raw
    assert 'href="javascript:' not in raw
    assert 'onclick="window.print()"' in raw
    assert '<link ' not in raw and '<script src=' not in raw
    assert '全图准确认证：未认证' in raw
    assert '最新端点支撑：否' in raw
    assert '拟回购 30—60 亿元，尚未实施' in raw
    assert '图表步骤超时' in raw
    assert 'onclick=' not in render_html(model, print_button=False).decode()


def test_html_links_resolve_and_do_not_truncate_long_facts():
    model = example_model()
    text = '长期限定语不得截断。' * 700
    model['sections'][0]['rows'][0]['conclusion'] = text
    before = copy.deepcopy(model)
    raw = render_html(model).decode()
    assert text in raw
    assert model == before
    ids = set(re.findall(' id="([^"]+)"', raw))
    assert set(re.findall('href="#([^"]+)"', raw)) <= ids
    assert all(re.fullmatch('[A-Za-z0-9_]+', identifier) for identifier in ids)


def test_word_is_valid_ooxml_with_chinese_repeat_headers_and_page_numbers():
    model = example_model()
    before = copy.deepcopy(model)
    with zipfile.ZipFile(io.BytesIO(render_docx(model))) as archive:
        for name in archive.namelist():
            ET.fromstring(archive.read(name))
        document = archive.read('word/document.xml').decode()
        styles = archive.read('word/styles.xml').decode()
        footer = archive.read('word/footer1.xml').decode()
        text = ''.join(ET.fromstring(document).itertext())
        for required in ('拟回购 30—60 亿元，尚未实施', '最新端点未读取', '不代表已执行', '存在扫描页', '图表步骤超时', 'presentation-v1'):
            assert required in text
        assert '<w:tblHeader/>' in document
        assert 'w:pageBreakBefore' in document
        assert 'w:sz="4" w:color="D9D9D9"' in document
        assert 'w:instr="PAGE"' in footer
        assert 'w:styleId="Title"' in styles
        assert '微软雅黑' in styles
        assert '<w:trHeight ' not in document
        assert 'TargetMode="External"' not in archive.read('word/_rels/document.xml.rels').decode()
    assert model == before


def test_empty_models_produce_valid_reports():
    assert '投研工作台分析报告' in render_html({}).decode()
    with zipfile.ZipFile(io.BytesIO(render_docx({}))) as archive:
        ET.fromstring(archive.read('word/document.xml'))


def test_editorial_groups_prioritize_meaning_and_hide_internal_source_identifiers():
    model = example_model()
    model['editorial'] = {'research_groups': [{'title': '机构分歧', 'items': [{
        'title': '收入预期不同', 'text': '甲预计增长10%，乙预计持平，尚无实际业绩裁决。',
        'scope': '涉及机构：甲证券、乙证券', 'follow_up': ['核查后续订单与销量。']}]}],
        'questions': [{'title': '评级定义', 'text': '需要补齐各机构评级比较基准。', 'count': 2}]}
    outputs = [render_html(model).decode()]
    with zipfile.ZipFile(io.BytesIO(render_docx(model))) as archive:
        outputs.append(''.join(ET.fromstring(archive.read('word/document.xml')).itertext()))
    for output in outputs:
        assert '尚无实际业绩裁决' in output and '甲证券、乙证券' in output
        assert '后续订单与销量' in output and '优先复核事项' in output
        assert 'source-one' not in output and '1' * 64 not in output


def test_word_retains_very_long_text_and_xml_sensitive_characters():
    model = example_model()
    text = 'a < b & c > d\n预测收入须满足销量条件。' * 1500
    model['sections'][0]['rows'][0]['conclusion'] = text
    with zipfile.ZipFile(io.BytesIO(render_docx(model))) as archive:
        raw = archive.read('word/document.xml')
        root = ET.fromstring(raw)
        value = ''.join(root.itertext())
        assert 'a < b & c > d' in value
        assert value.count('预测收入须满足销量条件。') == 1500


def test_long_excerpts_are_full_width_complete_and_body_uses_display_conclusion():
    model = example_model()
    original = '完整原文 <保持> & 限定条件：拟回购 30—60 亿元，尚未实施。\n' * 80
    display = '回购规划区间发生变化，执行情况尚待核实。完整原文详见 L001。'
    model['sections'][0]['rows'][0]['conclusion'] = original
    model['sections'][0]['rows'][0]['display_conclusion'] = display
    model['topics'][0]['conclusion'] = original
    model['topics'][0]['display_conclusion'] = display
    model['excerpts'] = [{'ref': 'L001', 'refs': ['P01', 'T01'], 'text': original}]
    before = copy.deepcopy(model)
    raw = render_html(model).decode()
    assert '重要主题与限定词' in raw
    assert '长原文与完整节选' in raw
    assert raw.count('完整原文 &lt;保持&gt; &amp; 限定条件') == 80
    assert raw.count(display) == 2
    assert '<section id="excerpts">' in raw
    excerpt_section = raw.split('<section id="excerpts">', 1)[1]
    assert '<table' not in excerpt_section
    assert 'P01；T01' in excerpt_section
    with zipfile.ZipFile(io.BytesIO(render_docx(model))) as archive:
        document = ET.fromstring(archive.read('word/document.xml'))
        full_text = ''.join(document.itertext())
        assert full_text.count('完整原文 <保持> & 限定条件') == 80
        assert full_text.count(display) == 2
        namespace = {'w': 'http://schemas.openxmlformats.org/wordprocessingml/2006/main'}
        for table in document.findall('.//w:tbl', namespace):
            assert '完整原文 <保持>' not in ''.join(table.itertext())
    assert model == before


def test_topics_title_can_be_customized_without_raw_markup():
    model = example_model()
    model['topics_title'] = '附注重点 <不执行>'
    assert '附注重点 &lt;不执行&gt;' in render_html(model).decode()
    with zipfile.ZipFile(io.BytesIO(render_docx(model))) as archive:
        assert '附注重点 <不执行>' in ''.join(ET.fromstring(archive.read('word/document.xml')).itertext())


def test_cover_materials_roles_are_explicit_and_limit_does_not_claim_full_list():
    model = example_model()
    model['materials'] = [{'ref': 'S01', 'label': '旧研报', 'title': '前期研报 <原文>', 'published_at': '2025-10-15', 'institution': '同一机构'},
                          {'ref': 'S02', 'label': '新研报', 'title': '本期研报', 'published_at': '2026-10-15', 'institution': '同一机构'},
                          {'ref': 'S03', 'label': '主财报', 'title': '年度报告'},
                          {'ref': 'S04', 'label': '对比财报', 'title': '上年年度报告'},
                          {'ref': 'S05', 'label': '补充资料', 'title': '第五份完整资料'}]
    html = render_html(model).decode()
    cover = html.split('</header>', 1)[0]
    assert '旧研报' in cover and '新研报' in cover
    assert '前期研报 &lt;原文&gt;' in cover
    assert '其余 1 份材料见完整资料来源附录' in cover
    assert '第五份完整资料' not in cover
    with zipfile.ZipFile(io.BytesIO(render_docx(model))) as archive:
        root = ET.fromstring(archive.read('word/document.xml'))
        ns = {'w': 'http://schemas.openxmlformats.org/wordprocessingml/2006/main'}
        first_table = root.find('.//w:tbl', ns)
        assert len(first_table.findall('w:tr', ns)) == 5
        value = ''.join(first_table.itertext())
        assert '旧研报' in value and '新研报' in value
        assert '前期研报 <原文>' in value
        assert '2025-10-15' in value
        assert '第五份完整资料' not in value
    model['materials'] = model['materials'][:1]
    with zipfile.ZipFile(io.BytesIO(render_docx(model))) as archive:
        root = ET.fromstring(archive.read('word/document.xml'))
        assert len(root.find('.//w:tbl', ns).findall('w:tr', ns)) == 2


def test_reading_edition_keeps_excerpt_index_and_all_other_information():
    model = example_model()
    original = '唯一完整长原文：拟议回购仍需批准，不保证最终实施。' * 40
    model['excerpts'] = [{'ref': 'L001', 'refs': ['P01', 'T01'], 'text': original}]
    model['sections'][0]['rows'][0]['display_conclusion'] = '拟回购金额为30—60亿元，尚未实施。参见L001。'
    model['include_full_excerpts'] = False
    before = copy.deepcopy(model)
    html = render_html(model).decode()
    with zipfile.ZipFile(io.BytesIO(render_docx(model))) as archive:
        word = ''.join(ET.fromstring(archive.read('word/document.xml')).itertext())
    for output in (html, word):
        assert '唯一完整长原文' not in output
        assert 'L001' in output and 'P01' in output and 'T01' in output
        assert '原文字符数：' + str(len(original)) in output
        assert '阅读版收起长原文；可在工作台选择完整附录版，或下载JSON/原件核查' in output
        assert '拟回购金额为30—60亿元，尚未实施。参见L001。' in output
        assert '最新端点未读取' in output
        assert '只证明原文计划变化，不能证明实际回购。' in output
        assert '物理页 2' in output
    assert model == before
    model['include_full_excerpts'] = True
    assert original in render_html(model).decode()
    with zipfile.ZipFile(io.BytesIO(render_docx(model))) as archive:
        assert original in ''.join(ET.fromstring(archive.read('word/document.xml')).itertext())


def test_chart_summary_labels_are_chinese_without_losing_values_or_unknown_fields():
    keys = ['catalogued_charts', 'charts_observed', 'charts_read', 'charts_partially_supported',
            'charts_latest_endpoint_supported', 'unique_read_points', 'certified_read_points',
            'source_compared_points', 'approximate_consistent_points', 'exact_label_matched_points',
            'conflicting_points', 'unchecked_points', 'definition_unproved_points', 'unreadable_point_slots',
            'unreviewed_charts', 'charts_all_read_points_supported', 'uncompared_points',
            'raw_uncompared_points', 'numeric_source_compared_points', 'unresolved_read_points', 'omitted_charts']
    model = example_model()
    model['charts']['summary'] = {key: 101 + index for index, key in enumerate(keys)}
    model['charts']['summary']['future_metric'] = 999
    before = copy.deepcopy(model)
    summary = _chart_summary(model)
    assert len(summary) == len(keys) + 1
    assert [value for _, value in summary] == [str(value) for value in model['charts']['summary'].values()]
    assert summary[-1] == ('future_metric', '999')
    assert all(re.search('[\u4e00-\u9fff]', label) for label, _ in summary[:-1])
    html = render_html(model).decode()
    with zipfile.ZipFile(io.BytesIO(render_docx(model))) as archive:
        word = ''.join(ET.fromstring(archive.read('word/document.xml')).itertext())
    for output in (html, word):
        assert all(key not in output for key in keys)
        assert all(label + '：' + value in output for label, value in summary)
    assert model == before
