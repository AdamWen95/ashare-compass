"""Inactive listing records are audit evidence, not missing ordinary-A quotes."""
from copy import deepcopy

import pytest

from ashare_daily.premarket.industry_shadow_evidence import _industry_row
from ashare_daily.premarket.market import market_snapshot
from ashare_daily.premarket.selection import build_observation_selection
from ashare_daily.sector_selection import digest, evaluate
from test_premarket_observation_selection import CONFIG, DAY, fixture, freeze_universe, strict


def packet_with_inactive(kind):
    packet = fixture([[4, 3, 2, 1, 1, 0], [-4] * 5])
    universe = packet['universe']
    universe.update(resolved_trade_date=DAY, ordinary_a_count=10)
    for member in universe['members']:
        member.update(discovery_classification='ordinary_a', listing_date='2020-01-01')
    inactive = universe['members'][5]
    inactive.update(discovery_classification=kind, provider='sse', evidence_id='listed-source')
    if kind == 'not_yet_listed':
        inactive['listing_date'] = '2026-10-16'
    else:
        inactive.update(listing_status='delisted', delisting_date=DAY)
    packet['quotes']['rows'].pop(5)
    return packet


def breadth(packet):
    return market_snapshot(universe=packet['universe'], quotes=packet['quotes']['rows'],
                           benchmark={}, market_date=DAY,
                           research_coverage={'quote_sample_version': 'premarket-active-quotes-v2'})


@pytest.mark.parametrize('kind', ['not_yet_listed', 'delisted_with_evidence'])
def test_verified_inactive_rows_cannot_erase_complete_breadth(kind):
    result = breadth(packet_with_inactive(kind))
    assert result['components']['breadth'] == 'ready'
    assert result['universe_count'] == result['denominator'] == result['sample_count'] == 10
    assert result['missing_ids'] == []
    assert result['advancing_fraction'] == '0.5'


@pytest.mark.parametrize('kind', ['not_yet_listed', 'delisted_with_evidence'])
def test_premarket_industry_sample_excludes_audit_rows_without_changing_the_strict_source(kind):
    packet = packet_with_inactive(kind)
    original, _ = strict(packet)
    before = deepcopy((original, packet))
    result = build_observation_selection(original, packet, allow_partial=True)
    assert result['basis_selection_id'] == original['selection_id']
    assert result['catalog_mapped_security_count'] == 10 and result['unassigned_universe_count'] == 0
    assert result['relative_market_baseline']['sample_count'] == 10
    row, = result['selected_sectors']
    assert row['raw_member_count'] == 6 and row['excluded_count'] == 1
    assert row['scope_member_count'] == row['expected_quote_count'] == row['valid_quote_count'] == 5
    assert row['missing_quotes'] == [] and row['quote_complete']
    assert row['advancing_fraction'] == row['relative_metrics']['advancing_fraction'] == 1
    sample = _industry_row(row)
    assert sample['missing_count'] == 0
    assert sample['membership_hash'] == sample['sample_hash'] == digest(
        ['id-000', 'id-001', 'id-002', 'id-003', 'id-004'])
    assert (original, packet) == before
    assert original['sectors'][0]['scope_member_count'] == 6
    assert original['sectors'][0]['missing_quotes'][0]['security_id'] == 'id-005'


@pytest.mark.parametrize('kind,change', [
    ('not_yet_listed', {'listing_date': DAY}),
    ('not_yet_listed', {'listing_date': None}),
    ('not_yet_listed', {'listing_status': 'delisted'}),
    ('not_yet_listed', {'provider': 'szse'}),
    ('not_yet_listed', {'board': 'szse_main'}),
    ('delisted_with_evidence', {'delisting_date': '2026-10-16'}),
    ('delisted_with_evidence', {'listing_date': '2026-10-16'}),
    ('delisted_with_evidence', {'listing_status': 'listed'}),
])
def test_inactive_label_cannot_conceal_a_date_or_source_conflict(kind, change):
    packet = packet_with_inactive(kind)
    packet['universe']['members'][5].update(change)
    with pytest.raises(ValueError):
        build_observation_selection(strict(packet)[0], packet, allow_partial=True)
    assert breadth(packet)['components']['breadth'] == 'unavailable'


@pytest.mark.parametrize('kind', ['not_yet_listed', 'delisted_with_evidence'])
def test_valid_trade_outside_the_listing_interval_is_a_conflict(kind):
    packet = packet_with_inactive(kind)
    packet['quotes']['rows'].append(fixture([[4] * 6])['quotes']['rows'][5])
    with pytest.raises(ValueError):
        build_observation_selection(strict(packet)[0], packet, allow_partial=True)
    assert breadth(packet)['components']['breadth'] == 'unavailable'


def test_inactive_filter_preserves_real_missing_quotes_and_verified_halts():
    packet = packet_with_inactive('not_yet_listed')
    packet['quotes']['rows'].pop()
    packet['quotes']['rows'][-1]['full_day_halt_evidence'] = {
        'as_of_date': DAY, 'full_day': True, 'source': 'fixture', 'evidence_id': 'proof',
        'verified': True, 'value': True}
    result = build_observation_selection(strict(packet)[0], packet, allow_partial=True)
    market = breadth(packet)
    assert market['denominator'] == 9 and market['sample_count'] == 8
    assert market['missing_ids'] == ['id-010'] and market['halted_count'] == 1
    assert market['components']['breadth'] == 'unavailable'
    assert result['research_coverage']['comparison_scope'] == 'observed_sample'
    assert result['research_coverage']['quote_missing_ids'] == ['id-010']
    assert result['selected_sectors'][0]['missing_quotes'] == []


def test_a_report_day_listing_cannot_have_a_verified_prior_day_trade():
    packet = fixture()
    universe = packet['universe']
    universe.update(requested_date='2026-10-16', resolved_trade_date='2026-10-16')
    universe['members'][0].update(discovery_classification='ordinary_a', listing_date='2026-10-16')
    freeze_universe(universe)
    original, _ = evaluate(universe, packet['catalog'], packet['memberships'], packet['quotes'],
        target=DAY, cutoff='2026-10-16T08:40:00+08:00', config=CONFIG,
        calendar=packet['calendar'], mode='offline_test')
    with pytest.raises(ValueError):
        build_observation_selection(original, packet, allow_partial=True)
