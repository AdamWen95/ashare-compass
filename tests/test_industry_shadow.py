"""Industry persistence uses every eligible sector in the source-bound daily selection."""
from copy import deepcopy
from datetime import date, timedelta
import json
from pathlib import Path

import pytest

from ashare_daily.premarket.selection import build_observation_selection
from ashare_daily.sector_pipeline import selection_directory
from ashare_daily.sector_selection import digest, evaluate
from test_premarket_observation_selection import fixture, freeze_universe


OPEN = ['2026-10-14', '2026-10-15', '2026-10-16', '2026-10-19', '2026-10-20',
        '2026-10-21', '2026-10-22', '2026-10-23', '2026-10-26', '2026-10-27',
        '2026-10-28', '2026-10-29', '2026-10-30', '2026-11-02', '2026-11-03',
        '2026-11-04', '2026-11-05', '2026-11-06']
START = date.fromisoformat(OPEN[0])
CALENDAR = {(START + timedelta(days=i)).isoformat(): (START + timedelta(days=i)).isoformat() in OPEN
            for i in range((date.fromisoformat(OPEN[-1]) - START).days + 1)}
CONFIG = json.loads((Path(__file__).parents[1]/'config/sector_first.json').read_bytes())
CONFIG_PATH = 'sector.json'


def freeze_day(root, day, changes, *, cutoff=None, taxonomy=None):
    edition = OPEN[OPEN.index(day) + 1]
    packet = fixture([[value]*5 for value in changes])
    packet['universe'].update(requested_date=day, mode='research', observed_at=day+'T18:00:00+08:00')
    freeze_universe(packet['universe'])
    for source in [packet['catalog'], packet['quotes'], *packet['memberships'].values()]:
        source['provenance_mode'] = 'online'
    config = {**CONFIG, 'taxonomy': taxonomy or CONFIG['taxonomy']}
    for item in packet['catalog']['rows']:
        item['taxonomy'] = config['taxonomy']
    for quote in packet['quotes']['rows']:
        quote.update(trade_date=day, quote_at=day+'T15:01:00+08:00')
    packet['calendar']['calendar'] = {day: True}
    strict, _ = evaluate(packet['universe'], packet['catalog'], packet['memberships'], packet['quotes'],
        target=day, cutoff=cutoff or edition+'T08:40:00+08:00', config=config, calendar=packet['calendar'])
    selection = build_observation_selection(strict, packet)
    (root/CONFIG_PATH).write_text(json.dumps(CONFIG), encoding='utf-8')
    directory = selection_directory(root, CONFIG, selection['selection_id'])
    directory.mkdir(parents=True)
    (directory/'sector_selection.json').write_text(json.dumps(selection), encoding='utf-8')
    # A verified report fixes this selection identity even when it shows only three directions.
    return selection, {'report': {
        'report_id': 'report-'+selection['selection_id'], 'market_as_of_date': day, 'report_date': edition,
        'target_session_date': edition, 'published_at': edition+'T09:00:00+08:00', 'purpose': 'production',
        'is_trading_day': True, 'historical_run': False, 'schema_version': 'premarket-brief-v7',
        'run_id': edition.replace('-', '') + 'T083000123456-a1b2c3d4', 'task_identity': 'c'*64,
        'generated_at': edition+'T08:59:00+08:00', 'publication_due_at': edition+'T09:00:00+08:00',
        'observation_selection_id': selection['selection_id'],
        'directions': [{**row, 'kind': 'relative_strength'} for row in selection['selected_sectors']]}}


def build(root, selection, archives=(), *, calendar=CALENDAR):
    from ashare_daily.premarket.industry_shadow import build_industry_shadow
    day = selection['target_date']
    edition = OPEN[OPEN.index(day) + 1]
    schedule = {'market_as_of_date': day, 'target_session_date': edition, 'report_date': edition,
                'is_trading_day': True, 'historical_run': False}
    prepared = {'preselection': {'selection_id': selection['selection_id'],
                'directions': selection['selected_sectors']}, 'selection_id': selection['selection_id']}
    return build_industry_shadow(root, CONFIG_PATH, schedule, prepared, archives,
                                 calendar=calendar, as_of=edition+'T08:57:00+08:00')


def sample(root):
    _, thursday = freeze_day(root, '2026-10-15', [5, -5, -6, 1, -2])
    _, friday = freeze_day(root, '2026-10-16', [4, 3, 2, 1, -15])
    monday, report = freeze_day(root, '2026-10-19', [1, -5, 4, 5, 3])
    return monday, report, [thursday, friday]


def names(group):
    return [r['sector_id'] for r in group['directions']]


def test_all_industries_can_qualify_across_a_weekend_without_changing_formal_directions(tmp_path):
    monday, report, history = sample(tmp_path)
    before = deepcopy((monday, report, history))
    assert 'sector-3' not in [d['sector_id'] for d in history[1]['report']['directions']]
    value = build(tmp_path, monday, history)
    groups = value['groups']
    assert groups['3d']['sessions'] == ['2026-10-15', '2026-10-16', '2026-10-19']
    assert [names(groups[key]) for key in ('1d', '2d', '3d')] == [
        ['sector-3','sector-2','sector-4'], ['sector-3','sector-2'], ['sector-3']]
    assert value['status'] == 'ready' and len(value['cross_section']['sectors']) == 5
    assert value['network_requests'] == value['model_calls'] == 0
    assert (monday, report, history) == before


def test_missing_day_ambiguity_and_hindsight_never_become_no_matching_directions(tmp_path):
    monday, _, history = sample(tmp_path)
    older, friday = history
    missing = build(tmp_path, monday, [older])['groups']
    assert missing['1d']['status'] == 'ready'
    assert missing['2d']['status'] == missing['3d']['status'] == 'unavailable'
    assert 'missing_session' in missing['2d']['issues']
    _, replacement = freeze_day(tmp_path, '2026-10-16', [1, 3, 2, 4, -15])
    conflict = build(tmp_path, monday, [*history, replacement])['groups']['2d']
    assert conflict['directions'] == [] and 'conflicting_snapshots' in conflict['issues']
    future = deepcopy(replacement)
    future['report']['published_at'] = '2026-10-20T11:00:00+08:00'
    assert names(build(tmp_path, monday, [*history, future])['groups']['3d']) == ['sector-3']
    _, late = freeze_day(tmp_path, '2026-10-16', [1, 4, 2, 3, -15],
                         cutoff='2026-10-19T09:03:00+08:00')
    assert 'after_cutoff' in build(tmp_path, monday, [older, late])['groups']['2d']['issues']
    weekend = deepcopy(friday)
    weekend['report'].update(report_date='2026-10-17', is_trading_day=False,
                             published_at='2026-10-17T09:00:00+08:00')
    assert build(tmp_path, monday, [older, weekend])['groups']['2d']['status'] == 'unavailable'


def test_unbound_source_and_calendar_gap_are_visible(tmp_path):
    monday, _, history = sample(tmp_path)
    source = selection_directory(tmp_path, CONFIG, monday['selection_id'])/'sector_selection.json'
    forged = deepcopy(monday)
    forged['sectors'][0]['pre_rank'] = 1
    source.write_text(json.dumps(forged), encoding='utf-8')
    value = build(tmp_path, monday, history)
    assert value['status'] == 'unavailable' and 'invalid_snapshot' in value['groups']['1d']['issues']
    cal = CALENDAR.copy()
    del cal['2026-10-18']
    assert 'calendar_incomplete' in build(tmp_path, monday, history, calendar=cal)['groups']['3d']['issues']


def test_readable_envelope_binds_formal_directions_and_multisession_groups(tmp_path):
    from ashare_daily.premarket.industry_shadow import validate_industry_shadow
    monday, report, history = sample(tmp_path)
    result = build(tmp_path, monday, history)
    kwargs = dict(market_day='2026-10-19', target_day='2026-10-20',
                  selection_id=monday['selection_id'], formal_directions=report['report']['directions'])
    validate_industry_shadow(result, **kwargs)
    with pytest.raises(ValueError):
        validate_industry_shadow(result, **{**kwargs, 'formal_directions': []})
    result['groups']['3d']['directions'] = deepcopy(result['groups']['1d']['directions'])
    with pytest.raises(ValueError):
        validate_industry_shadow(result, **kwargs)


def test_unchanged_or_empty_qualified_set_is_distinct_from_an_incomparable_classification(tmp_path):
    _, thursday = freeze_day(tmp_path, '2026-10-15', [-1, -1], taxonomy='sina_industry')
    _, friday = freeze_day(tmp_path, '2026-10-16', [-1, -1])
    monday, _ = freeze_day(tmp_path, '2026-10-19', [-1, -1])
    result = build(tmp_path, monday, [thursday, friday])['groups']
    assert result['1d']['directions'] == result['2d']['directions'] == []
    assert result['1d']['status'] == result['2d']['status'] == 'ready'
    assert result['3d']['status'] == 'unavailable' and 'incomparable_method' in result['3d']['issues']


def test_a_rehashed_selection_cannot_drop_the_binding_to_its_source_evaluation(tmp_path):
    monday, _, history = sample(tmp_path)
    monday.pop('basis_selection_id')
    monday.pop('selection_id')
    monday.pop('content_hash')
    monday['content_hash'] = digest(monday)
    monday['selection_id'] = 'sector-'+monday['target_date']+'-'+monday['content_hash'][:20]
    directory = selection_directory(tmp_path, CONFIG, monday['selection_id'])
    directory.mkdir()
    (directory/'sector_selection.json').write_text(json.dumps(monday), encoding='utf-8')
    assert 'invalid_snapshot' in build(tmp_path, monday, history)['groups']['1d']['issues']


def test_new_editions_keep_the_original_unavailable_verdict_even_when_old_files_can_be_read(tmp_path):
    from ashare_daily.premarket.industry_shadow import unavailable_industry_shadow
    monday, _, history = sample(tmp_path)
    edition = history[-1]['report']
    edition.update(schema_version='premarket-brief-v8', trigger_kind='scheduled', forced_run=False)
    edition['industry_shadow'] = unavailable_industry_shadow(edition, edition['observation_selection_id'],
        'conflicting_snapshots', as_of=edition['generated_at'])
    assert 'conflicting_snapshots' in build(tmp_path, monday, history)['groups']['2d']['issues']


def test_invalid_json_shape_in_optional_source_cannot_stop_the_daily_edition(tmp_path):
    monday, _, history = sample(tmp_path)
    original = selection_directory(tmp_path, CONFIG, monday['selection_id'])/'sector_selection.json'
    original.write_text('[]', encoding='utf-8')
    result = build(tmp_path, monday, history)
    assert result['status'] == 'unavailable' and 'invalid_snapshot' in result['groups']['1d']['issues']
