"""A carried-forward close without trades is neither a flat move nor proof of a halt."""
from copy import deepcopy

import pytest

from ashare_daily.premarket.industry_shadow_evidence import _industry_row
from ashare_daily.premarket.coverage import coverage_notice, validate_coverage
from ashare_daily.premarket.market import market_snapshot
from ashare_daily.premarket.selection import build_observation_selection
from test_premarket_observation_selection import DAY, fixture, strict


def zero_packet(changes=(4, 3, 2, 1, 1, 0)):
    packet = fixture([list(changes), [-4] * 5])
    quote = packet['quotes']['rows'][len(changes) - 1]
    quote.update(volume_shares=0, amount_cny='0.00', close='10', reference_price='10', change_pct='0',
                 tradestatus=None, source_fields=['name', '0', '10', '10', '0', '0'])
    return packet, quote


def market(packet):
    return market_snapshot(universe=packet['universe'], quotes=packet['quotes']['rows'],
                           benchmark={}, market_date=DAY,
                           research_coverage={'quote_sample_version': 'premarket-active-quotes-v2'})


def test_zero_activity_is_a_gap_in_the_same_market_and_industry_samples():
    packet, _ = zero_packet()
    original, _ = strict(packet)
    before = deepcopy((original, packet))
    selection = build_observation_selection(original, packet, allow_partial=True)
    baseline = selection['relative_market_baseline']
    assert baseline['sample_count'] == 10 and baseline['halted_count'] == 0
    assert baseline['missing_ids'] == ['id-005'] and baseline['scope'] == 'observed_sample'
    assert baseline['advancing_fraction'] == 0.5 and baseline['mean_change_pct'] == -0.9
    row, = selection['selected_sectors']
    stats = row['relative_metrics']
    assert stats['member_count'] == row['valid_quote_count'] == 5
    assert stats['mean_change_pct'] == 2.2 and stats['advancing_fraction'] == 1
    assert row['scope_member_count'] == row['expected_quote_count'] == 6
    assert row['missing_quotes'][0]['security_id'] == 'id-005'
    assert 'premarket_zero_activity' in row['missing_quotes'][0]['issues']
    sample = _industry_row(row)
    assert sample['member_count'] == 5 and sample['missing_count'] == 1 and sample['sample_hash']
    result = market(packet)
    assert result['flat_count'] == result['halted_count'] == 0 and result['missing_ids'] == ['id-005']
    assert result['sample_advancing_fraction'] == '0.5' and result['advancing_fraction'] is None
    assert result['components']['breadth'] == 'unavailable'
    assert selection['research_coverage']['quote_missing_ids'] == ['id-005']
    assert selection['research_coverage']['zero_activity_ids'] == ['id-005']
    assert '成交量或成交额为零' in coverage_notice(selection['research_coverage'])
    assert selection['quote_sample_version'] == 'premarket-active-quotes-v2'
    assert selection['research_coverage']['quote_sample_version'] == selection['quote_sample_version']
    assert selection['evidence_hashes'] == original['evidence_hashes']
    assert original['sectors'][0]['valid_quote_count'] == 6
    assert before == (original, packet)


def test_a_fifth_zero_activity_placeholder_cannot_make_a_direction_qualify():
    packet, _ = zero_packet((4, 3, 2, 1, 0))
    result = build_observation_selection(strict(packet)[0], packet, allow_partial=True)
    assert result['selection_verified'] and result['selected_sectors'] == []
    assert result['sectors'][0]['relative_metrics']['member_count'] == 4
    assert result['members'] == []


@pytest.mark.parametrize('verified', [True, False])
def test_only_verified_halts_remove_the_zero_row_from_the_denominator(verified):
    packet, quote = zero_packet()
    quote['full_day_halt_evidence'] = {'value': True, 'verified': verified, 'full_day': True,
        'as_of_date': DAY, 'source': 'fixture', 'evidence_id': 'proof'}
    result = build_observation_selection(strict(packet)[0], packet, allow_partial=True)
    row = result['selected_sectors'][0]
    assert row['full_day_halted'] == (['id-005'] if verified else [])
    assert len(row['missing_quotes']) == (0 if verified else 1)
    assert row['relative_metrics']['member_count'] == 5
    snapshot = market(packet)
    assert snapshot['sample_count'] == 10 and snapshot['denominator'] == (10 if verified else 11)
    assert snapshot['components']['breadth'] == ('ready' if verified else 'unavailable')
    assert result['research_coverage']['zero_activity_ids'] == ([] if verified else ['id-005'])


@pytest.mark.parametrize('claimed', [['id-005', 'id-005'], ['id-001'], 'id-005'])
def test_zero_activity_claim_must_be_a_unique_subset_of_the_missing_ids(claimed):
    packet, _ = zero_packet()
    selection = build_observation_selection(strict(packet)[0], packet, allow_partial=True)
    with pytest.raises(ValueError):
        validate_coverage({**selection['research_coverage'], 'zero_activity_ids': claimed})


def test_a_flat_quote_with_real_activity_still_counts_in_breadth():
    packet, quote = zero_packet()
    quote.update(amount_cny='1000', volume_shares=100)
    result = build_observation_selection(strict(packet)[0], packet, allow_partial=True)
    assert result['relative_market_baseline']['sample_count'] == 11
    assert result['selected_sectors'][0]['relative_metrics']['member_count'] == 6
    assert market(packet)['flat_count'] == 1


def test_legacy_calls_retain_their_original_sample_and_unversioned_coverage():
    packet, _ = zero_packet()
    result = build_observation_selection(strict(packet)[0], packet)
    assert result['relative_market_baseline']['sample_count'] == 11
    assert 'quote_sample_version' not in result and 'research_coverage' not in result
    previous = market_snapshot(universe=packet['universe'], quotes=packet['quotes']['rows'],
                               benchmark={}, market_date=DAY, research_coverage={'schema_version': 'premarket-coverage-v1'})
    assert previous['sample_count'] == 11 and previous['flat_count'] == 1
