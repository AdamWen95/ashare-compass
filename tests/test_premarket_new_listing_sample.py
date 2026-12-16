"""A verified first listing has no prior close but remains a current ordinary A share."""
from copy import deepcopy

import pytest

from ashare_daily.premarket.coverage import coverage_notice, market_basis_universe, validate_coverage
from ashare_daily.premarket.industry_shadow_evidence import _industry_row
from ashare_daily.premarket.market import market_snapshot
from ashare_daily.premarket.quote_sample import quote_sample
from ashare_daily.premarket.selection import build_observation_selection
from ashare_daily.sector_selection import digest, evaluate
from test_premarket_observation_selection import CONFIG, fixture, freeze_universe

FRIDAY, MONDAY = '2026-10-16', '2026-10-19'
IPO = {'security_id': 'id-005', 'exchange': 'SSE', 'code': '600005', 'listing_date': MONDAY}


def new_listing_packet(*, placeholder=False):
    packet = fixture([[4, 3, 2, 1, 1, 0], [-4] * 5])
    universe = packet['universe']
    universe.update(requested_date=MONDAY, resolved_trade_date=MONDAY, calendar_verified=True)
    for member in universe['members']:
        member.update(discovery_classification='ordinary_a', listing_date='2020-01-01')
    universe['members'][5].update(**IPO, provider='sse', evidence_id='fixture-ipo', newly_listed=True)
    packet['calendar']['calendar'] = {FRIDAY: True, '2026-10-17': False, '2026-10-18': False, MONDAY: True}
    for quote in packet['quotes']['rows']:
        quote.update(trade_date=FRIDAY, quote_at=FRIDAY + 'T15:01:00+08:00')
    if placeholder:
        packet['quotes']['rows'][5].update(volume_shares=0, amount_cny='0', close=None)
    else:
        packet['quotes']['rows'].pop(5)
    freeze_universe(universe)
    return packet


def select(packet):
    freeze_universe(packet['universe'])
    strict, _ = evaluate(packet['universe'], packet['catalog'], packet['memberships'], packet['quotes'],
        target=FRIDAY, cutoff=MONDAY + 'T08:35:00+08:00', config=CONFIG,
        calendar=packet['calendar'], mode=packet['universe']['mode'])
    return build_observation_selection(strict, packet, allow_partial=True)


@pytest.mark.parametrize('placeholder', [False, True])
def test_first_listing_keeps_current_identity_but_is_not_a_missing_or_halted_quote(placeholder):
    packet = new_listing_packet(placeholder=placeholder)
    before = deepcopy(packet)
    selection = select(packet)
    assert packet == before
    coverage = selection['research_coverage']
    assert coverage['no_history_count'] == 1 and coverage['no_history_members'] == [IPO]
    assert coverage['observed_count'] == coverage['reference_count'] == 11
    assert coverage['quote_eligible_count'] == coverage['quote_sample_count'] == 10
    assert coverage['quote_missing_ids'] == coverage['zero_activity_ids'] == []
    assert coverage['halted_count'] == coverage['quote_missing_count'] == 0
    assert coverage['comparison_scope'] == 'verified_universe'
    assert '上市首日' in coverage_notice(coverage) and '600005' in coverage_notice(coverage)
    assert selection['relative_market_baseline']['sample_count'] == 10
    assert selection['relative_market_baseline']['missing_count'] == 0
    assert selection['catalog_mapped_security_count'] == 10 and selection['unassigned_universe_count'] == 0
    row, = selection['selected_sectors']
    assert row['raw_member_count'] == 6 and row['excluded_count'] == 1
    assert row['scope_member_count'] == row['expected_quote_count'] == row['valid_quote_count'] == 5
    assert row['missing_quotes'] == [] and row['full_day_halted'] == []
    sample = _industry_row(row)
    assert sample['membership_hash'] == sample['sample_hash'] == digest(
        ['id-000', 'id-001', 'id-002', 'id-003', 'id-004'])
    fallback = market_snapshot(universe=market_basis_universe(packet, FRIDAY), market_date=FRIDAY,
        quotes=packet['quotes']['rows'], benchmark={}, research_coverage=coverage)
    assert fallback['universe_count'] == fallback['denominator'] == fallback['sample_count'] == 10
    assert fallback['missing_ids'] == [] and 'universe_denominator_invalid' not in fallback['issues']
    assert fallback['components']['breadth'] == 'unavailable'
    current = market_snapshot(universe=packet['universe'], market_date=FRIDAY,
        quotes=packet['quotes']['rows'], benchmark={}, research_coverage=coverage)
    assert current['components']['breadth'] == 'unavailable'
    # A separate market-day universe already supplies the correct denominator.
    previous = deepcopy(packet['universe'])
    previous['members'].pop(5)
    previous.update(ordinary_a_count=10, requested_date=FRIDAY, resolved_trade_date=FRIDAY)
    freeze_universe(previous)
    market = market_snapshot(universe=previous, market_date=FRIDAY,
        quotes=packet['quotes']['rows'], benchmark={}, research_coverage=coverage)
    assert market['components']['breadth'] == 'ready' and market['denominator'] == 10


@pytest.mark.parametrize('fault', ['calendar_gap', 'intervening_session', 'unknown_calendar',
                                   'not_qualified', 'missing_source'])
def test_uncertain_ipo_status_never_shrinks_a_denominator_or_loses_other_quotes(fault):
    packet = new_listing_packet()
    if fault == 'calendar_gap':
        packet['calendar']['calendar'].pop('2026-10-17')
    elif fault == 'intervening_session':
        packet['calendar']['calendar']['2026-10-17'] = True
    elif fault == 'unknown_calendar':
        packet['universe']['calendar_verified'] = False
    elif fault == 'not_qualified':
        packet['universe']['members'][5]['listing_date'] = FRIDAY
        packet['universe']['members'][5]['newly_listed'] = False
    else:
        packet['universe']['members'][5].pop('evidence_id')
    coverage = select(packet)['research_coverage']
    assert coverage['no_history_count'] == 0 and coverage['quote_eligible_count'] == 11
    assert coverage['quote_sample_count'] == 10 and coverage['quote_missing_ids'] == ['id-005']
    assert coverage['comparison_scope'] == 'observed_sample'


@pytest.mark.parametrize('fault', ['identity', 'status', 'provider', 'traded', 'halted'])
def test_ipo_exclusion_cannot_hide_conflicting_source_or_trading_facts(fault):
    packet = new_listing_packet(placeholder=True)
    member = packet['universe']['members'][5]
    quote = packet['quotes']['rows'][5]
    if fault == 'identity':
        quote['identity']['security_id'] = 'changed'
    elif fault == 'status':
        member['listing_status'] = 'delisted'
    elif fault == 'provider':
        member['provider'] = 'szse'
    elif fault == 'traded':
        quote.update(volume_shares=100, amount_cny='1000', close='10')
    else:
        quote['full_day_halt_evidence'] = {'value': True, 'verified': True, 'full_day': True,
            'as_of_date': FRIDAY, 'evidence_id': 'proof', 'source': 'fixture'}
    with pytest.raises(ValueError):
        select(packet)


@pytest.mark.parametrize('mutation', [
    {'no_history_count': 0}, {'quote_eligible_count': 11}, {'no_history_members': [{**IPO, 'listing_date': FRIDAY}]},
    {'no_history_members': [IPO, IPO]}, {'no_history_members': [{**IPO, 'security_id': 'id-010'}]},
])
def test_coverage_separates_genuine_gaps_and_rejects_inconsistent_ipo_identity(mutation):
    packet = new_listing_packet()
    packet['quotes']['rows'].pop()
    coverage = select(packet)['research_coverage']
    assert coverage['quote_missing_ids'] == ['id-010'] and coverage['quote_sample_count'] == 9
    validate_coverage(coverage)
    with pytest.raises(ValueError):
        validate_coverage({**coverage, **mutation})
    with pytest.raises(ValueError):
        validate_coverage(coverage, studied=[{'security_id': 'id-005'}])


def test_hash_bound_single_day_calendar_can_verify_the_previous_session():
    from ashare_daily.providers.exchange_calendar import _reviewed_schedule, digest as calendar_hash

    packet = new_listing_packet()
    calendar = {**packet['calendar'], 'calendar': {FRIDAY: True}, 'provider': 'exchange_calendars',
        'source_raw_hash': calendar_hash(dict(_reviewed_schedule()))}
    inactive, _ = quote_sample(packet['universe'], packet['quotes']['rows'], FRIDAY, calendar=calendar)
    assert inactive['sh600005']['security_id'] == 'id-005'
    calendar['source_raw_hash'] = '0' * 64
    inactive, _ = quote_sample(packet['universe'], packet['quotes']['rows'], FRIDAY, calendar=calendar)
    assert 'sh600005' not in inactive


@pytest.mark.parametrize('exchange', ['SSE', 'SZSE'])
def test_first_listing_is_bound_to_the_original_exchange_record_and_page(exchange):
    from ashare_daily.providers.exchange_calendar import _reviewed_schedule, digest as calendar_hash
    from ashare_daily.providers.exchange_universe import normalize_sse, normalize_szse

    provider, evidence = exchange.lower(), 'a' * 64
    if exchange == 'SSE':
        member = normalize_sse({'A_STOCK_CODE': IPO['code'], 'LIST_DATE': MONDAY},
                               stock_type='1', evidence_id=evidence)
        dataset, symbol = 'main_a', 'sh600005'
    else:
        member = normalize_szse({'agdm': '000005', 'agssrq': MONDAY, 'bk': '主板'}, evidence_id=evidence)
        dataset, symbol = 'a_shares', 'sz000005'
    member.update(security_id=IPO['security_id'], discovery_classification='ordinary_a', newly_listed=True)
    manifest = {'provider': provider, 'dataset': dataset, 'as_of_date': MONDAY, 'complete': True,
                'permission_status': 'approved', 'provenance_mode': 'online'}
    page = {'provider': provider, 'dataset': dataset, 'raw_sha256': evidence}
    universe = {'mode': 'research', 'calendar_verified': True, 'requested_date': MONDAY,
                'resolved_trade_date': MONDAY, 'source_manifests': [manifest], 'page_manifest': [page],
                'members': [member]}
    calendar = {'calendar_verified': True, 'calendar': {FRIDAY: True}, 'provider': 'exchange_calendars',
                'source_raw_hash': calendar_hash(dict(_reviewed_schedule()))}
    assert symbol in quote_sample(universe, [], FRIDAY, calendar=calendar)[0]
    page['raw_sha256'] = 'b' * 64
    assert symbol not in quote_sample(universe, [], FRIDAY, calendar=calendar)[0]
    page['raw_sha256'] = evidence
    if exchange == 'SSE':
        member['raw']['listing']['LIST_DATE'] = FRIDAY
    else:
        member['raw']['agssrq'] = FRIDAY
    with pytest.raises(ValueError):
        quote_sample(universe, [], FRIDAY, calendar=calendar)
