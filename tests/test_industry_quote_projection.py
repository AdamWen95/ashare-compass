"""Only a new edition may re-evaluate an older day's original, hash-bound quote sample."""
from copy import deepcopy
import json

import pytest

from ashare_daily.premarket.industry_comparison_view import industry_section
from ashare_daily.premarket.industry_shadow import validate_industry_shadow
from ashare_daily.premarket.selection import build_observation_selection
from ashare_daily.sector_pipeline import archive_selection, selection_directory
from ashare_daily.sector_selection import digest, evaluate
from test_industry_shadow import CONFIG, CONFIG_PATH, OPEN, build, names
from test_premarket_observation_selection import fixture, freeze_universe


def edition(root, day, *, legacy, placeholder=False, history=()):
    target = OPEN[OPEN.index(day) + 1]
    packet = fixture([[4, 3, 2, 1, 0], [1] * 5, [-5] * 5])
    universe = packet['universe']
    universe.update(requested_date=day, mode='research', observed_at=day + 'T18:00:00+08:00')
    freeze_universe(universe)
    for source in [packet['catalog'], packet['quotes'], *packet['memberships'].values()]:
        source['provenance_mode'] = 'online'
    for row in packet['catalog']['rows']:
        row['taxonomy'] = CONFIG['taxonomy']
    for quote in packet['quotes']['rows']:
        quote.update(trade_date=day, quote_at=day + 'T15:02:00+08:00')
    if placeholder:
        packet['quotes']['rows'][4].update(volume_shares=0, amount_cny='0')
    packet['calendar']['calendar'] = {day: True}
    strict, memberships = evaluate(universe, packet['catalog'], packet['memberships'], packet['quotes'],
        target=day, cutoff=target + 'T08:40:00+08:00', config=CONFIG, calendar=packet['calendar'])
    selection = build_observation_selection(strict, packet, allow_partial=not legacy)
    if legacy:
        # The original v2 and v1 scored the same complete sample before the new
        # quality check. Recreate v2's observation identity on the original rows.
        selection.update(rule_version='premarket-relative-observation-v2',
            research_coverage={'comparison_scope': 'verified_universe', 'missing_count': 0, 'security_events': []})
        for row in selection['selected_sectors']:
            row['relative_metrics']['comparison_scope'] = 'verified_universe'
        selection.pop('selection_id')
        selection.pop('content_hash')
        selection['content_hash'] = digest(selection)
        selection['selection_id'] = 'sector-' + day + '-' + selection['content_hash'][:20]
    (root / CONFIG_PATH).write_text(json.dumps(CONFIG), encoding='utf-8')
    archive_selection(root, CONFIG, selection, memberships, packet)
    shadow = build(root, selection, history)
    report = {'schema_version': 'premarket-brief-v8', 'purpose': 'production', 'report_id': 'r-' + day,
        'market_as_of_date': day, 'target_session_date': target, 'report_date': target,
        'published_at': target + 'T09:00:00+08:00', 'generated_at': target + 'T08:59:00+08:00',
        'publication_due_at': target + 'T09:00:00+08:00', 'is_trading_day': True, 'historical_run': False,
        'trigger_kind': 'scheduled', 'forced_run': False, 'run_id': 'run-' + day, 'task_identity': 'c'*64,
        'observation_selection_id': selection['selection_id'], 'rule_versions': {'industry_persistence': shadow['version']},
        'directions': [{**s, 'kind': 'relative_strength'} for s in selection['selected_sectors']], 'industry_shadow': shadow}
    return selection, {'report': report}


def validate(report):
    validate_industry_shadow(report['industry_shadow'], market_day=report['market_as_of_date'],
        target_day=report['target_session_date'], selection_id=report['observation_selection_id'],
        formal_directions=report['directions'])


def test_across_weekend_projection_replays_bound_quotes_without_rewriting_old_ranks(tmp_path):
    _, thursday = edition(tmp_path, '2026-10-15', legacy=True)
    old, friday = edition(tmp_path, '2026-10-16', legacy=True, placeholder=True, history=[thursday])
    original = deepcopy(friday)
    source = selection_directory(tmp_path, CONFIG, old['selection_id']) / 'source_inputs.json'
    before = source.read_bytes()
    _, monday = edition(tmp_path, '2026-10-19', legacy=False, history=[thursday, friday])
    shadow = monday['report']['industry_shadow']
    prior = friday['report']['industry_shadow']
    assert prior['cross_section']['method_hash'] != shadow['cross_section']['method_hash']
    assert names(prior['groups']['1d']) == ['sector-0', 'sector-1']
    assert names(shadow['groups']['1d']) == ['sector-0', 'sector-1']
    assert names(shadow['groups']['2d']) == names(shadow['groups']['3d']) == ['sector-1']
    assert shadow['groups']['3d']['projected_sessions'] == ['2026-10-15', '2026-10-16']
    assert 'projected_sessions' not in shadow['groups']['1d']
    evidence = shadow['evidence'][1]
    assert evidence['selection_id'] == old['selection_id'] and evidence['selection_hash'] == old['content_hash']
    assert evidence['cross_section_hash'] == prior['cross_section']['content_hash']
    assert evidence['market_sample_count'] == 15 and evidence['sample_projection']['market_sample_count'] == 14
    assert evidence['ranked_ids'] == ['sector-0', 'sector-1']
    assert evidence['sample_projection']['ranked_ids'] == ['sector-1']
    assert '2026-10-16' in str(industry_section(shadow)) and '重算' in str(industry_section(shadow))
    assert friday == original and source.read_bytes() == before
    validate(friday['report'])
    validate(monday['report'])
    evidence['sample_projection']['source_cross_section_hash'] = '0' * 64
    with pytest.raises(ValueError):
        validate(monday['report'])


@pytest.mark.parametrize('problem', ['absent', 'mismatched_quotes', 'invalid_config'])
def test_bad_original_inputs_keep_the_incomparable_window_local(tmp_path, problem):
    old, friday = edition(tmp_path, '2026-10-16', legacy=True, placeholder=True)
    directory = selection_directory(tmp_path, CONFIG, old['selection_id'])
    source = directory / 'source_inputs.json'
    if problem == 'absent':
        source.rename(directory / 'unavailable.json')
    elif problem == 'mismatched_quotes':
        packet = json.loads(source.read_bytes())
        packet['quotes']['rows'][4]['volume_shares'] = 1000
        source.write_text(json.dumps(packet), encoding='utf-8')
    else:
        (directory / 'frozen_config.json').write_text('{}', encoding='utf-8')
    _, monday = edition(tmp_path, '2026-10-19', legacy=False, history=[friday])
    shadow = monday['report']['industry_shadow']
    assert shadow['groups']['1d']['status'] == 'ready'
    assert shadow['groups']['2d']['status'] == 'unavailable'
    assert 'incomparable_method' in shadow['groups']['2d']['issues']
    assert 'sample_projection' not in shadow['evidence'][-2]
    validate(monday['report'])


def test_distinct_scheduled_reports_for_one_session_conflict_even_with_the_same_selection(tmp_path):
    _, friday = edition(tmp_path, '2026-10-16', legacy=True)
    other = deepcopy(friday)
    other['report']['report_id'] = 'second-natural-edition'
    selection, monday = edition(tmp_path, '2026-10-19', legacy=False, history=[friday, other])
    group = monday['report']['industry_shadow']['groups']['2d']
    assert group['status'] == 'unavailable' and 'conflicting_snapshots' in group['issues']
    repeated = build(tmp_path, selection, [friday, deepcopy(friday)])
    assert repeated['groups']['2d']['status'] == 'ready'
    other['report']['trigger_kind'] = 'manual'
    assert build(tmp_path, selection, [friday, other])['groups']['2d']['status'] == 'ready'


def test_replay_binds_its_actual_time_and_cannot_use_a_future_edition(tmp_path):
    _, friday = edition(tmp_path, '2026-10-16', legacy=True)
    selection, monday = edition(tmp_path, '2026-10-19', legacy=False, history=[friday])
    shadow = monday['report']['industry_shadow']
    projection = shadow['evidence'][-2]['sample_projection']
    assert projection['source_published_at'] == friday['report']['published_at']
    projection['source_published_at'] = '2026-10-20T09:00:00+08:00'
    with pytest.raises(ValueError):
        validate(monday['report'])
    friday['report']['published_at'] = '2026-10-20T09:00:00+08:00'
    assert 'missing_session' in build(tmp_path, selection, [friday])['groups']['2d']['issues']
