"""A missing STAR share class can only be isolated against its complete source list."""
from collections import Counter
from copy import deepcopy
from decimal import Decimal
import hashlib
import json
from pathlib import Path
from urllib.parse import urlencode

import pytest

from ashare_daily.premarket.coverage import coverage_notice, validate_coverage
from ashare_daily.premarket.selection import build_observation_selection
from ashare_daily.providers.exchange_industry import TAXONOMY, exchange_industry_snapshot
from ashare_daily.providers.exchange_universe import SSE_METADATA_ENDPOINT
from ashare_daily.sector_selection import evaluate, symbol_of
from ashare_daily.universe_coverage import assess_universe_coverage
from test_exchange_industry import dump, fixture, freeze, rewrite_page


DAY = '2026-09-11'
GAP = {'security_id': 'fixture-689001', 'code': '689001'}
SYSTEM_ERROR = b'\n({"jsonCallBack":"null","success":"false","errorType":"ExceptionInterceptor","error":"System Error, Please try again later..."})'


def failed_detail(root, universe, *, status='http_error', http=502, body=b'Bad Gateway', **changes):
    run = root / 'archive'
    response_path = run / 'exchange_lists' / 'requests' / '00025-sse-star-type-689001.json'
    params = {'isPagination': 'false', 'sqlId': 'COMMON_SSE_CP_GPJCTPZ_GPLB_GPGK_GSGK_C', 'COMPANY_CODE': '689001'}
    raw_path = response_path.with_suffix('.raw')
    raw_path.write_bytes(body)
    response = {'params': params, 'url': SSE_METADATA_ENDPOINT + '?' + urlencode(params),
        'response_path': str(response_path), 'raw_path': str(raw_path), 'raw_sha256': hashlib.sha256(body).hexdigest(),
        'ok': False, 'status': status, 'attempts': 1, 'prior_attempts': [], 'target_date': DAY,
        'fetched_at': DAY + 'T18:00:00+08:00', 'verification_kind': 'offline_test', 'provenance_mode': 'offline_test'}
    if http is not None:
        response['http_status'] = http
    if status == 'schema_error':
        response['content_type'] = 'application/json;charset=UTF-8'
    response.update(changes)
    dump(response_path, response)
    dump(run / 'result.json', {'snapshot_id': universe['snapshot_id'], 'content_hash': universe['content_hash'],
        'requested_date': DAY, 'scope': 'sse_szse_a', 'source_requests': [response], 'snapshot_path': str(run / 'snapshot.json')})
    return response_path


def source_gap(root, *, missing=()):
    universe = fixture(root)
    members = universe['members']
    template = next(m for m in members if m['code'] == '688001')
    extra = []
    for code in ('688002', '688003', '688004', '688005'):
        member = deepcopy(template)
        member.update(security_id='fixture-' + code, code=code)
        member['raw']['listing'].update(A_STOCK_CODE=code, COMPANY_CODE=code)
        members.append(member)
        extra.append(member['raw']['listing'])

    def append_rows(response):
        body = response['body']
        body['result'].extend(extra)
        body['pageHelp'].update(data=body['result'], total=len(body['result']))

    page = next(p for p in universe['page_manifest'] if p['dataset'] == 'star')
    page['record_count'] = page['source_boundary']['expected_records'] = 6
    next(m for m in universe['source_manifests'] if m['dataset'] == 'star')['expected_records'] = 6
    rewrite_page(root, universe, 'star', append_rows)
    for member in members:
        member.update(listing_date='2020-01-01', listing_status='listed', discovery_classification='ordinary_a')
    unknown = next(m for m in members if m['code'] == GAP['code'])
    unknown.update(provider='sse', metadata_verified=False, exchange='UNKNOWN', board='unknown',
        security_type='unknown', listing_status='unknown', discovery_classification='metadata_unknown',
        metadata_issues=['star_share_class_requires_SEC_TYPE'], evidence_id=page['raw_sha256'],
        unverified_metadata={'exchange': 'SSE', 'board': 'star', 'security_type': 'unknown', 'listing_status': 'listed'})
    unknown['raw']['detail'] = None
    universe.update(structural_verified=False, universe_verified=False, collection_ready=False,
        resolved_trade_date=DAY, calendar_verified=True, ordinary_a_count=8, unknown_metadata_count=1,
        board_counts=dict(Counter(m['board'] for m in members if m['metadata_verified'])),
        blockers=['unclassified_metadata:1', 'board_count_drop_unexplained:star'],
        changes={'missing_unexplained': list(missing), 'coverage_baseline_snapshot_id': 'previous'})
    if missing:
        universe['blockers'].append('previous_members_missing_unexplained:' + str(len(missing)))
    freeze(root, universe)
    failed_detail(root, universe)
    return universe


def quote(member):
    change = 4 if member['code'] == '688001' else 1 if member['board'] == 'star' else -5
    return {'security_id': member['security_id'], 'symbol': symbol_of(member),
        'identity': {k: member[k] for k in ('code', 'security_id', 'metadata_verified', 'security_type', 'board', 'exchange')},
        'trade_date': DAY, 'quote_at': DAY + 'T15:01:00+08:00', 'reference_price': '10',
        'close': str(Decimal(10) + Decimal(change) / 10), 'change_pct': change, 'amount_cny': 60000000,
        'amount_unit': 'CNY', 'price_unit': 'CNY/share', 'percentage_basis': 'source_reference_price'}


@pytest.mark.parametrize('missing', [(), ('prior-identity-689001', 'other-prior-member')])
def test_frozen_three_lists_support_known_sample_without_claiming_unclassified_share(tmp_path, missing):
    universe = source_gap(tmp_path, missing=missing)
    original = deepcopy(universe)
    coverage = assess_universe_coverage(universe)
    assert coverage['schema_version'] == 'premarket-coverage-v2'
    assert coverage['unclassified_members'] == [GAP] and coverage['unclassified_count'] == 1
    assert coverage['observed_count'] == 8 and coverage['reference_count'] == 8 + len(missing)
    assert coverage['missing_ids'] == sorted(missing)
    assert not exchange_industry_snapshot(tmp_path, universe)['catalog']['complete']
    exchange = exchange_industry_snapshot(tmp_path, universe, allow_partial=True)
    catalog = exchange['catalog']
    assert catalog['complete'] and catalog['boundary_verified'] and catalog['new_network_requests'] == 0
    assert catalog['unclassified_members'] == [GAP]
    mapped = [m for section in exchange['memberships'].values() for m in section['rows']]
    assert len(mapped) == 8 and all(m['code'] != GAP['code'] for m in mapped)
    packet = {**exchange, 'universe': universe, 'calendar': {'calendar_verified': True, 'calendar': {DAY: True}},
        'quotes': {'provenance_mode': 'offline_test', 'rows': [quote(m) for m in universe['members'] if m['metadata_verified']]}}
    strict, _ = evaluate(universe, catalog, exchange['memberships'], packet['quotes'], target=DAY,
        cutoff=DAY + 'T20:00:00+08:00', config={'taxonomy': TAXONOMY}, calendar=packet['calendar'], mode='offline_test')
    assert not strict['selection_verified']
    selection = build_observation_selection(strict, packet, allow_partial=True)
    assert selection['selection_verified'] and [m['code'] for m in selection['members']] == ['688001']
    assert selection['relative_market_baseline']['scope'] == 'observed_sample'
    research = selection['research_coverage']
    assert research['quote_sample_count'] == 8 and research['quote_missing_count'] == 0
    assert research['comparison_scope'] == 'observed_sample' and research['confirmed_exit_ids'] == []
    notice = coverage_notice(research)
    assert GAP['code'] in notice and '未分类' in notice and '样本' in notice
    assert universe == original
    for mutation in ({'unclassified_count': 2}, {'comparison_scope': 'verified_universe'},
                     {'unclassified_members': []}, {'confirmed_exit_ids': [GAP['security_id']]}):
        with pytest.raises(ValueError):
            validate_coverage({**research, **mutation})


@pytest.mark.parametrize('fault', ['other_issue', 'wrong_dataset', 'wrong_raw_code', 'detail_conflict',
    'page_hash', 'missing_manifest', 'incomplete_source', 'duplicate_identity', 'duplicate_code',
    'count', 'extra_blocker', 'wrong_dropped_board', 'missing_source_row', 'raw_row_conflict',
    'response_file_missing', 'bad_page_number', 'bad_evidence_type', 'duplicate_blocker', 'missing_baseline'])
def test_frozen_unclassified_exception_cannot_hide_other_source_or_identity_defects(tmp_path, fault):
    universe = source_gap(tmp_path)
    unknown = next(m for m in universe['members'] if m['security_id'] == GAP['security_id'])
    if fault == 'other_issue': unknown['metadata_issues'].append('sse_detail_identity_conflict')
    elif fault == 'wrong_dataset': unknown['unverified_metadata']['board'] = 'sse_main'
    elif fault == 'wrong_raw_code': unknown['raw']['listing']['COMPANY_CODE'] = '688777'
    elif fault == 'detail_conflict': unknown['raw']['detail'] = {'SEC_TYPE': 'unknown'}
    elif fault == 'page_hash': unknown['evidence_id'] = '0' * 64
    elif fault == 'missing_manifest': universe['source_manifests'].pop()
    elif fault == 'incomplete_source': universe['source_manifests'][0]['complete'] = False
    elif fault == 'duplicate_identity': unknown['security_id'] = universe['members'][0]['security_id']
    elif fault == 'duplicate_code':
        unknown['code'] = '688001'
        unknown['raw']['listing'].update(A_STOCK_CODE='688001', COMPANY_CODE='688001')
    elif fault == 'count': universe['blockers'][0] = 'unclassified_metadata:2'
    elif fault == 'extra_blocker': universe['blockers'].append('source_permission_denied')
    elif fault == 'wrong_dropped_board': universe['blockers'].append('board_count_drop_unexplained:szse_main')
    elif fault == 'missing_source_row':
        universe['members'].remove(unknown)
        universe['blockers'] = ['previous_members_missing_unexplained:1']
        universe['changes']['missing_unexplained'] = ['another']
    elif fault == 'raw_row_conflict': unknown['raw']['listing']['CSRC_CODE_DESC'] = '另一行业'
    elif fault == 'response_file_missing':
        Path(universe['page_manifest'][0]['raw_response_path']).unlink()
    elif fault == 'bad_page_number': universe['page_manifest'][0].pop('page_number')
    elif fault == 'bad_evidence_type': unknown['evidence_id'] = []
    elif fault == 'duplicate_blocker': universe['blockers'].append('unclassified_metadata:1')
    elif fault == 'missing_baseline': universe['changes']['coverage_baseline_snapshot_id'] = None
    freeze(tmp_path, universe)
    failed_detail(tmp_path, universe)
    assert not exchange_industry_snapshot(tmp_path, universe, allow_partial=True)['catalog']['complete']
    if fault in {'bad_page_number', 'bad_evidence_type', 'duplicate_blocker', 'missing_baseline'}:
        with pytest.raises(ValueError):
            assess_universe_coverage(universe)


def test_classification_alone_needs_no_missing_historical_id_or_baseline(tmp_path):
    universe = source_gap(tmp_path)
    universe.update(blockers=['unclassified_metadata:1'], changes={'missing_unexplained': [], 'coverage_baseline_snapshot_id': None})
    freeze(tmp_path, universe)
    coverage = assess_universe_coverage(universe)
    assert coverage['unclassified_members'] == [GAP] and coverage['missing_count'] == 0


@pytest.mark.parametrize('reason', ['upstream_error', 'system_exception', 'network', 'denied', 'throttled',
    'no_request', 'no_file', 'broken_hash', 'newer', 'unknown_html', 'challenge', 'unexpected_json', 'other_code',
    'restricted_error_field', 'receipt_malformed', 'repeated_receipt'])
def test_each_unclassified_share_needs_a_dated_bounded_failure_receipt(tmp_path, reason):
    universe = source_gap(tmp_path)
    if reason == 'system_exception': failed_detail(tmp_path, universe, status='schema_error', http=200, body=SYSTEM_ERROR)
    elif reason == 'network': failed_detail(tmp_path, universe, status='network_error', http=None, body=b'')
    elif reason == 'denied': failed_detail(tmp_path, universe, status='access_denied', http=403)
    elif reason == 'throttled': failed_detail(tmp_path, universe, status='rate_limited', http=429)
    elif reason == 'challenge': failed_detail(tmp_path, universe, status='http_error', http=503, body=b'captcha challenge')
    elif reason == 'unknown_html': failed_detail(tmp_path, universe, status='schema_error', http=200, body=b'<html>unknown</html>')
    elif reason == 'unexpected_json': failed_detail(tmp_path, universe, status='schema_error', http=200, body=b'({"success":"true"})')
    elif reason == 'restricted_error_field':
        failed_detail(tmp_path, universe, status='schema_error', http=200, body=SYSTEM_ERROR.replace(b'})', b',"captcha":true})'))
    elif reason in {'no_request', 'receipt_malformed', 'repeated_receipt'}:
        summary = tmp_path / 'archive' / 'result.json'
        contents = json.loads(summary.read_text(encoding='utf-8'))
        if reason == 'no_request': contents['source_requests'] = []
        elif reason == 'receipt_malformed': contents['source_requests'] = [None]
        else: contents['source_requests'] *= 2
        dump(summary, contents)
    elif reason == 'no_file': failed_detail(tmp_path, universe).unlink()
    elif reason == 'broken_hash': failed_detail(tmp_path, universe).with_suffix('.raw').write_bytes(b'different')
    elif reason == 'newer': failed_detail(tmp_path, universe, fetched_at='2026-09-12T08:30:00+08:00')
    elif reason == 'other_code': failed_detail(tmp_path, universe, params={'COMPANY_CODE': '688001'})
    result = exchange_industry_snapshot(tmp_path, universe, allow_partial=True)['catalog']
    assert result['complete'] is (reason in {'upstream_error', 'system_exception', 'network'})
    if result['complete']:
        refs = {Path(ref['path']).name for ref in result['file_refs']}
        assert {'result.json', '00025-sse-star-type-689001.json', '00025-sse-star-type-689001.raw'} <= refs


@pytest.mark.parametrize("body", [b'{"code":429,"message":"request quota exceeded"}',
                                  b'<html>Please sign in to access this resource</html>', b'unclassified failure'])
def test_unknown_5xx_response_cannot_establish_an_isolated_gateway_failure(tmp_path, body):
    universe = source_gap(tmp_path)
    failed_detail(tmp_path, universe, status='http_error', http=503, body=body)
    assert not exchange_industry_snapshot(tmp_path, universe, allow_partial=True)['catalog']['complete']


def test_market_summary_does_not_count_unclassified_as_a_missing_ordinary_quote(tmp_path):
    from ashare_daily.premarket.market import market_snapshot
    universe = source_gap(tmp_path)
    quotes = [quote(m) for m in universe['members'] if m['metadata_verified']]
    research = assess_universe_coverage(universe)
    market = market_snapshot(universe=universe, quotes=quotes, market_date=DAY, benchmark={}, research_coverage=research)
    assert market['universe_count'] == 8 and market['sample_count'] == 8
    assert market['missing_count'] == 0 and market['advancing_fraction'] is None
    assert market['components']['breadth'] == 'unavailable'
    # A different (historically verified) universe can have the same code. Only
    # the source snapshot with the missing share class grants this exclusion.
    historical = deepcopy(universe)
    member = next(m for m in historical['members'] if m['code'] == GAP['code'])
    member.update(metadata_verified=True, discovery_classification='ordinary_a', board='star',
                  exchange='SSE', security_type='ordinary_a', listing_status='listed')
    historical.update(ordinary_a_count=9, structural_verified=True, snapshot_id='prior-market-day')
    market = market_snapshot(universe=historical, quotes=quotes, market_date=DAY, benchmark={}, research_coverage=research)
    assert market['universe_count'] == 9 and market['missing_ids'] == [GAP['security_id']]


def test_report_rejects_an_unclassified_security_even_if_the_old_id_differs(tmp_path):
    from ashare_daily.premarket.decisions import decide_stance
    from ashare_daily.premarket.report import build_brief, validate_brief
    from test_premarket_observation_report import observation_inputs, resolve, STAMP
    market, candidates = observation_inputs()
    coverage = assess_universe_coverage(source_gap(tmp_path))
    coverage.update(quote_sample_count=8, quote_missing_count=0, quote_missing_ids=[], halted_count=0,
                    comparison_scope='observed_sample')
    candidates['preselection'].update(rule_version='premarket-observation-v2', research_coverage=coverage)
    for row in candidates['preselection']['directions']:
        row['relative_metrics']['comparison_scope'] = 'observed_sample'
    for row in candidates['watch_candidates']:
        row['relative_observation']['comparison_scope'] = 'observed_sample'
    stance = decide_stance(market, news_ready=False, has_direction=True, independent=True)
    report = build_brief(schedule=resolve(), market=market, stance=stance, candidates=candidates,
        events=[], coverage={'ready': False}, previous=None, generated_at=STAMP)
    visible = report['watch_candidates'][0]
    for conflict in ({'security_id': visible['security_id'], 'code': GAP['code']},
                     {'security_id': 'different-id', 'code': visible['symbol'].split('.')[1]}):
        bad = deepcopy(report)
        bad['research_coverage']['unclassified_members'] = [conflict]
        with pytest.raises(ValueError, match='premarket_coverage_unclassified_identity_conflict'):
            validate_brief(bad)


@pytest.mark.parametrize('taxonomy', [TAXONOMY, 'sina_industry'])
def test_only_exchange_list_replay_can_release_price_requests_for_classified_members(tmp_path, monkeypatch, taxonomy):
    from types import SimpleNamespace
    from ashare_daily import sector_pipeline
    from ashare_daily.providers.sina_sectors import SinaSectorProvider
    universe = source_gap(tmp_path)
    config = {'universe_config': 'universe', 'market_scope': 'sse_szse_a', 'calendar_cache': 'calendar',
              'taxonomy': taxonomy, 'sina': {}, 'timeout_seconds': 1, 'pause_seconds': 0}
    monkeypatch.setattr(sector_pipeline, 'load_universe_config', lambda *a: SimpleNamespace(calendar_cache='calendar'))
    monkeypatch.setattr(sector_pipeline, '_permissions_for_inputs', lambda config: None)
    monkeypatch.setattr(sector_pipeline, '_read_snapshot', lambda *a, **kw: universe)
    monkeypatch.setattr(sector_pipeline, '_cached_calendar', lambda *a: {'calendar_verified': True, 'calendar': {DAY: True}})
    requested = []

    def quotes_only(self, members, target):
        requested.extend(m['code'] for m in members)
        return {'rows': [quote(m) for m in members], 'complete': True, 'evidence': []}

    monkeypatch.setattr(SinaSectorProvider, 'fetch_quotes', quotes_only)
    monkeypatch.setattr(SinaSectorProvider, 'fetch_catalog', lambda *a, **kw: pytest.fail('unverified taxonomy bypass'))
    if taxonomy == TAXONOMY:
        result = sector_pipeline.collect_inputs(tmp_path, config, DAY, tmp_path / 'input', max_seconds=10, allow_partial=True)
        assert len(requested) == 8 and GAP['code'] not in requested and result['catalog']['complete']
    else:
        with pytest.raises(ValueError, match='unclassified_requires_exchange_lists'):
            sector_pipeline.collect_inputs(tmp_path, config, DAY, tmp_path / 'input', max_seconds=10, allow_partial=True)
        assert not requested
