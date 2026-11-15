"""Literal numeric checks survive a model omission without creating viewpoints."""
from copy import deepcopy
from io import BytesIO
from zipfile import ZipFile

import pytest
from test_financial_income_components import source
from test_research_period_context import EVENT, SENTENCE, TITLE, example

from viewpoint_archive.domain import Page, text_digest
from viewpoint_archive.financial_income_components import prepare_income_components
from viewpoint_archive.literal_income_review import POLICY, POLICY_FIELD, REVIEW_FIELD
from viewpoint_archive.research_period_context import POLICY as CONTEXT_POLICY
from viewpoint_archive.research_source_identity import SCHEMA, build_source_identity_review
from viewpoint_archive.shared_evidence import (
    _attach_shared_evidence,
    attach_shared_evidence,
    verify_shared_evidence,
)


def literal_sample(monkeypatch, *, keep_finding=False, **changes):
    snapshot, docs = example(monkeypatch, **changes)
    if not keep_finding:
        snapshot['findings'] = []
    company = {'name': docs['filing'].meta.company, 'short_name': '示例银行', 'code': '600999', 'exchange': 'SSE'}
    snapshot.update(id='literal-original-check', mode='comprehensive', status='completed', result_version=1,
        company=company, errors=[], limitations=[], model_new_attempts=0,
        analysis_spec={'company': company, 'cutoff': '2028-09-10', 'financial_document_ids': ['filing'],
            'report_document_ids': ['research'], 'research_source_identity_policy': SCHEMA,
            'source_versions': {key: {'sha256': doc.sha256, 'text_sha256': doc.text_sha256, 'parser': doc.parser}
                                for key, doc in docs.items()}},
        financial_result={'reports': [], 'conclusions': []}, single_report_result={'findings': []},
        sources={key: {**doc.meta.model_dump(mode='json'), 'sha256': doc.sha256, 'text_sha256': doc.text_sha256}
                 for key, doc in docs.items()})
    snapshot['research_source_identity_review'] = build_source_identity_review(docs, ['research'])
    return snapshot, docs


def test_missing_model_viewpoint_still_checks_original_amount_and_growth(monkeypatch):
    snapshot, docs = literal_sample(monkeypatch, sentence=SENTENCE.replace('亿元，同比+9.99', '亿元、同比+9.99'))
    before = deepcopy(snapshot['findings'])
    attach_shared_evidence(snapshot, docs)
    review = snapshot[REVIEW_FIELD]
    assert snapshot[POLICY_FIELD] == POLICY
    assert snapshot['findings'] == before == [] and snapshot['model_new_attempts'] == 0
    assert review['summary'] == {'literal_sentences': 1, 'checked_numeric_components': 2,
                                 'conflicting_numeric_components': 1, 'blocked_sentences': 0}
    observation = review['observations'][0]
    assert observation['quote']['text'].startswith('报告期净利息收入')
    assert {r['component']: r['status'] for r in observation['checks']} == {
        'numeric_level': 'supported', 'year_on_year': 'conflict'}
    assert '同句其他指标、比重及其变化未由非利息净收入原格证明' in observation['unproven_components']
    frozen = deepcopy(snapshot)
    verify_shared_evidence(snapshot, docs)
    assert snapshot == frozen


@pytest.mark.parametrize('changes', [
    {'title': TITLE.replace('600999', '600998')}, {'title': TITLE.replace('2028', '2027')},
    {'event': EVENT.replace('示例银行', '另一银行')}, {'event': EVENT.replace('2028', '2027')},
    {'event': EVENT + EVENT}, {'body': '上期经营数据。'}, {'body': '预测数据。'},
    {'sentence': '示例银行香港分行' + SENTENCE}, {'sentence': '子公司理财' + SENTENCE},
    {'sentence': '其他银行' + SENTENCE}, {'sentence': SENTENCE.replace('报告期', '预计报告期')},
    {'sentence': SENTENCE.replace('报告期', '去年报告期')},
    {'sentence': SENTENCE.replace('报告期', '报告期母公司')},
    {'sentence': SENTENCE.replace('报告期净利息', '报告期如果维持当前增速，净利息')},
    {'sentence': SENTENCE.replace('报告期净利息', '报告期可能实现净利息')},
    {'sentence': SENTENCE.replace('；非利息', '；他行非利息')},
    {'sentence': SENTENCE.replace('；非利息', '；工行非利息')},
    {'sentence': SENTENCE.replace('报告期净利息', '报告期工行净利息')},
    {'sentence': SENTENCE.replace('报告期净利息', '报告期他行净利息')},
    {'sentence': SENTENCE.replace('；非利息', '；工行营业收入100亿元；非利息')},
    {'sentence': SENTENCE.replace('；非利息', '；某金融机构非利息')},
    {'sentence': SENTENCE.replace('；非利息', '；平安非利息')},
    {'sentence': SENTENCE.replace('987.65亿元', '987.65亿美元')}, {'second_page': True},
])
def test_literal_rule_does_not_bypass_existing_issuer_period_scope_or_forecast_gates(monkeypatch, changes):
    snapshot, docs = literal_sample(monkeypatch, **changes)
    attach_shared_evidence(snapshot, docs)
    review = snapshot[REVIEW_FIELD]
    assert review['observations'] and not any(row['checks'] for row in review['observations'])
    assert all(row['blocks'] for row in review['observations'])
    assert snapshot['findings'] == []
    verify_shared_evidence(snapshot, docs)


def test_anomalous_physical_page_remains_blocked_even_with_local_numeric_anchors(monkeypatch):
    snapshot, docs = literal_sample(monkeypatch)
    report = docs['research']
    pages = [report.pages[0].model_copy(update={'text': '示例银行(600999)2028年中报点评。'}),
        Page(number=2, status='text', text='银行点评 P2 另一银行2028年中报点评：\n' + report.pages[0].text)]
    docs['research'] = report.model_copy(update={'pages': pages, 'text_sha256': text_digest(pages)})
    snapshot['analysis_spec']['source_versions']['research']['text_sha256'] = docs['research'].text_sha256
    snapshot['research_source_identity_review'] = build_source_identity_review(docs, ['research'])
    assert snapshot['research_source_identity_review']['reports'][0]['anomalies']
    attach_shared_evidence(snapshot, docs)
    row = snapshot[REVIEW_FIELD]['observations'][0]
    assert row['quote']['page'] == 2 and not row['checks']
    assert row['blocks'][0]['reason_code'] == 'source_page_identity_unresolved'


def test_old_context_only_v3_replays_without_adding_literal_policy(monkeypatch):
    snapshot, docs = literal_sample(monkeypatch)
    _attach_shared_evidence(snapshot, docs, statement_scope_guard=True, context_policy=CONTEXT_POLICY)
    assert POLICY_FIELD not in snapshot and REVIEW_FIELD not in snapshot
    before = deepcopy(snapshot)
    verify_shared_evidence(snapshot, docs)
    assert snapshot == before


@pytest.mark.parametrize('marker', [None, '', 'unknown'])
def test_unknown_or_empty_literal_marker_is_never_a_legacy_escape(monkeypatch, marker):
    snapshot, docs = literal_sample(monkeypatch)
    attach_shared_evidence(snapshot, docs)
    snapshot[POLICY_FIELD] = marker
    with pytest.raises(ValueError, match='独立原文数字核对'):
        verify_shared_evidence(snapshot, docs)


@pytest.mark.parametrize('change', ['no_marker', 'no_review', 'schema', 'amount', 'quote', 'binding', 'source'])
def test_new_literal_record_requires_exact_deterministic_reconstruction(monkeypatch, change):
    snapshot, docs = literal_sample(monkeypatch)
    attach_shared_evidence(snapshot, docs)
    review = snapshot[REVIEW_FIELD]
    if change == 'no_marker':
        snapshot.pop(POLICY_FIELD)
    elif change == 'no_review':
        snapshot.pop(REVIEW_FIELD)
    elif change == 'schema':
        review['schema_version'] = 'unknown'
    elif change == 'amount':
        review['observations'][0]['checks'][0]['source_value'] = '999'
    elif change == 'quote':
        review['observations'][0]['quote']['start'] += 1
    elif change == 'binding':
        review['observations'][0]['period_binding']['period'] = '2027H1'
    else:
        review['sources'][0]['sha256'] = '0' * 64
    with pytest.raises(ValueError):
        verify_shared_evidence(snapshot, docs)


def test_literal_and_model_same_numeric_check_show_one_card_without_more_core_findings(monkeypatch):
    from viewpoint_archive.report_presentation import build_report_model
    from viewpoint_archive.result_editorial import shared_numeric_conflict_rows
    snapshot, docs = literal_sample(monkeypatch, keep_finding=True)
    original = deepcopy(snapshot['findings'][0]['new'])
    attach_shared_evidence(snapshot, docs)
    rows = shared_numeric_conflict_rows(snapshot)
    assert len(rows) == 1 and rows[0]['title'].startswith('原文数字交叉核对：')
    assert '同句金额987.65亿元与原格一致' in rows[0]['primary']
    assert '不是模型新增观点或独立经营变化' in rows[0]['scope']
    assert len(snapshot['findings']) == 1 and snapshot['findings'][0]['new'] == original
    assert build_report_model(snapshot)['editorial']['finding_counts']['core_total'] == 0


@pytest.mark.parametrize('extension', ['html', 'pdf', 'docx'])
def test_reading_exports_show_literal_conflict_when_no_viewpoint_was_extracted(monkeypatch, extension):
    from viewpoint_archive.report_exports import export_report
    snapshot, docs = literal_sample(monkeypatch)
    attach_shared_evidence(snapshot, docs)
    data = export_report(snapshot, extension, profile='reading')
    if extension == 'html':
        text = data.decode()
    elif extension == 'docx':
        with ZipFile(BytesIO(data)) as archive:
            text = archive.read('word/document.xml').decode()
    else:
        import pdfplumber
        with pdfplumber.open(BytesIO(data)) as pdf:
            text = '\n'.join(page.extract_text() or '' for page in pdf.pages)
    for value in ['原文数字交叉核对', '9.99%', '12.68%', '同句金额987.65亿元与原格一致',
                  '不是模型新增观点', '报告期净利息收入200亿元', '期间依据', '只核验本指标']:
        assert value in text


def test_genuine_empty_component_keeps_gap_without_alias_rebinding(monkeypatch):
    snapshot, docs = literal_sample(monkeypatch)
    raw, _, _ = source(monkeypatch, company='示例银行', prior_period='2027年1-3月')
    reading = raw.model_copy(update={'id': raw.sha256[:24]})
    component = prepare_income_components('not-opened.pdf', reading, '600999-2028H1', raw.sha256)
    assert component['values'] == [] and component['refusals']
    canonical = raw.model_copy(update={'meta': raw.meta.model_copy(update={'company': '示例银行股份有限公司'})})
    docs['filing'] = canonical
    snapshot['financial_analysis']['reports'][0]['analysis']['dimensions']['income_components'] = component
    original_component = deepcopy(component)
    attach_shared_evidence(snapshot, docs)
    assert snapshot['shared_fact_ledger']['facts'] == []
    gaps = snapshot['shared_fact_ledger']['income_component_gaps']
    assert gaps[0]['refusals'] == component['refusals'] and gaps[0]['status'] == 'no_registered_income_values'
    assert component == original_component
    assert not any(row['checks'] for row in snapshot[REVIEW_FIELD]['observations'])
    verify_shared_evidence(snapshot, docs)


def test_emptying_real_values_cannot_bypass_native_proof_validation(monkeypatch):
    snapshot, docs = literal_sample(monkeypatch)
    component = snapshot['financial_analysis']['reports'][0]['analysis']['dimensions']['income_components']
    component['values'] = []
    with pytest.raises(ValueError, match='非息金额或同比与原格回放不一致'):
        attach_shared_evidence(snapshot, docs)


def test_removing_both_literal_fields_does_not_revert_new_ledger_to_legacy(monkeypatch):
    snapshot, docs = literal_sample(monkeypatch)
    attach_shared_evidence(snapshot, docs)
    snapshot.pop(POLICY_FIELD)
    snapshot.pop(REVIEW_FIELD)
    with pytest.raises(ValueError, match='冻结证据台账'):
        verify_shared_evidence(snapshot, docs)


def test_emptying_values_and_candidates_cannot_hide_native_rows(monkeypatch):
    snapshot, docs = literal_sample(monkeypatch)
    component = snapshot['financial_analysis']['reports'][0]['analysis']['dimensions']['income_components']
    component.update(values=[], comparisons=[], refusals=[], source_quotes={}, attempted_pages=[])
    with pytest.raises(ValueError, match='不能删除本次原件的候选页'):
        attach_shared_evidence(snapshot, docs)


@pytest.mark.parametrize('prefix', ['本集团', '公司实现', '示例银行', '4% 洋'])
def test_only_source_proved_issuer_or_narrow_axis_marker_can_prefix_the_literal_metric(monkeypatch, prefix):
    snapshot, docs = literal_sample(monkeypatch, sentence=SENTENCE.replace('；非利息', '；' + prefix + '非利息'))
    attach_shared_evidence(snapshot, docs)
    assert len(snapshot[REVIEW_FIELD]['observations'][0]['checks']) == 2
    verify_shared_evidence(snapshot, docs)


@pytest.mark.parametrize("marker", [None, "", "future-policy"])
def test_present_invalid_spec_policy_cannot_opt_out_of_required_review(monkeypatch, marker):
    snapshot, docs = literal_sample(monkeypatch)
    snapshot["analysis_spec"][POLICY_FIELD] = marker
    with pytest.raises(ValueError, match="任务冻结"):
        attach_shared_evidence(snapshot, docs)
    with pytest.raises(ValueError, match="任务冻结"):
        verify_shared_evidence(snapshot, docs)


def test_new_spec_required_policy_rejects_removing_all_derived_fields(monkeypatch):
    snapshot, docs = literal_sample(monkeypatch)
    snapshot["analysis_spec"][POLICY_FIELD] = POLICY
    attach_shared_evidence(snapshot, docs)
    verify_shared_evidence(snapshot, docs)
    snapshot.pop(POLICY_FIELD)
    snapshot.pop(REVIEW_FIELD)
    snapshot["shared_fact_ledger"].pop(POLICY_FIELD)
    for validate in (verify_shared_evidence, attach_shared_evidence):
        with pytest.raises(ValueError, match="本任务冻结.*必需"):
            validate(snapshot, docs)


def test_required_policy_cannot_repair_an_existing_context_only_ledger(monkeypatch):
    snapshot, docs = literal_sample(monkeypatch)
    _attach_shared_evidence(snapshot, docs, statement_scope_guard=True, context_policy=CONTEXT_POLICY)
    snapshot["analysis_spec"][POLICY_FIELD] = POLICY
    with pytest.raises(ValueError, match="本任务冻结.*必需"):
        attach_shared_evidence(snapshot, docs)


def test_required_ordinary_research_task_records_non_use_without_claiming_no_data(monkeypatch):
    snapshot, docs = literal_sample(monkeypatch)
    snapshot.pop("financial_analysis")
    snapshot["analysis_spec"][POLICY_FIELD] = POLICY
    snapshot["analysis_spec"]["financial_document_ids"] = []
    snapshot["source_ids"] = ["research"]
    docs.pop("filing")
    attach_shared_evidence(snapshot, docs)
    review = snapshot[REVIEW_FIELD]
    assert snapshot[POLICY_FIELD] == snapshot["shared_fact_ledger"][POLICY_FIELD] == POLICY
    assert review["status"] == "not_evaluated" and review["observations"] == []
    assert review["summary"]["checked_numeric_components"] == 0
    assert "不代表材料无披露或非银行" in review["scope"]
    assert review["sources"][0]["text_pages_scanned"] == []
    assert snapshot["findings"] == []
    verify_shared_evidence(snapshot, docs)


def test_ordinary_historical_task_without_spec_marker_keeps_absent_policy(monkeypatch):
    snapshot, docs = literal_sample(monkeypatch)
    snapshot.pop("financial_analysis")
    attach_shared_evidence(snapshot, docs)
    assert POLICY_FIELD not in snapshot and POLICY_FIELD not in snapshot["shared_fact_ledger"]
    assert REVIEW_FIELD not in snapshot
    before = deepcopy(snapshot)
    verify_shared_evidence(snapshot, docs)
    assert snapshot == before
