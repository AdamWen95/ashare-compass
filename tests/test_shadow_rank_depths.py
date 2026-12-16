from copy import deepcopy
from datetime import date, timedelta
from decimal import Decimal

import pytest

from ashare_daily.premarket.report import validate_brief
from ashare_daily.premarket.shadow_analysis import attach_shadow_analysis
from ashare_daily.premarket.shadow_followup import compare_shadow_reports
from ashare_daily.premarket.shadow_presentation import shadow_panel, shadow_sections
from ashare_daily.sector_selection import digest
from test_shadow_analysis import fixture
from test_shadow_followup import DAYS, sample


def ranked_sample(relatives=('0.01', '0.05', '0.15', '0.14', '0.20')):
    # All five have equal old scores. Three reach the new relative-strength cap,
    # breaking that tie by security ID; the raw 20-day baseline remains distinct.
    report, source = fixture()
    raw = source['records'][0]
    audit = report['screening_audit'][0]
    inputs, rows = [], []
    report['watch_candidates'][0]['metrics']['relative_return_20'] = relatives[-1]
    for idx, (identity, relative) in enumerate(zip(('a', 'b', 'c', 'd', 'watch-id'), relatives)):
        symbol = raw['symbol'] if identity == 'watch-id' else f'sh.60000{idx + 1}'
        item = deepcopy(raw)
        item.update(security_id=identity, symbol=symbol)
        inputs.append(item)
        row = deepcopy(audit)
        row.update(security_id=identity, symbol=symbol, metrics={'relative_return_20': relative})
        if identity != 'watch-id':
            row['name'] = f'旁路样本{identity}'
        rows.append(row)
    source['records'] = inputs
    report['screening_audit'] = rows
    report = attach_shadow_analysis(report, source)
    report.update(schema_version='premarket-brief-v6', published_at='2026-10-12T09:00:00+08:00',
                  publication_status='on_time')
    report['rule_versions']['shadow'] = 'premarket-setup-score-v1'
    report['input_hashes']['shadow'] = digest(source)
    validate_brief(report)
    _, windows = sample()
    for identity, gain in zip(('a', 'b', 'c', 'd', 'watch-id'), (1, 2, 6, 8, 10)):
        windows[0]['members'][identity] = {'issues': [], 'rows': {
            day: {'close': '100' if day == DAYS[0] else str(100 + gain)} for day in DAYS}}
        windows[0]['adjustment_versions'][identity] = 'frozen-version'
    return report, windows


def groups(result, family='trend_continuation', horizon=3):
    return {g['top_n']: g for g in result.get('rank_depth_groups', [])
            if g['setup'] == family and g['horizon'] == horizon}


def test_prefix_returns_use_ordered_frozen_members_and_all_three_paired_paths():
    report, windows = ranked_sample()
    before = deepcopy(report)
    result = compare_shadow_reports([report], windows, as_of=DAYS[-1])
    assert report == before
    frozen = next(entry for entry in result['anchors'][0]['rank_depths']
                  if entry['setup'] == 'trend_continuation' and entry['top_n'] == 3)
    assert frozen['methods'] == {'old_score': ['a', 'b', 'c'], 'new_score': ['c', 'd', 'watch-id'],
                                 'relative_strength': ['watch-id', 'c', 'd']}
    for horizon in (3, 5, 10):
        by_depth = groups(result, horizon=horizon)
        assert set(by_depth) == {1, 3, 5}
        first, three, five = (by_depth[n] for n in (1, 3, 5))
        assert all(g['sample_basis'] == 'historical_replay' for g in by_depth.values())
        assert all(g['included_anchors'] == 1 for g in by_depth.values())
        assert [Decimal(first['methods'][m]['change_pct']) for m in ('old_score', 'new_score', 'relative_strength')] == [1, 6, 10]
        assert Decimal(three['methods']['old_score']['change_pct']) == 3
        assert Decimal(three['methods']['new_score']['change_pct']) == 8
        assert three['methods']['new_score'] == three['methods']['relative_strength']
        assert Decimal(three['new_minus_old_pp']['change_pct']) == 5
        assert Decimal(three['new_minus_relative_strength_pp']['change_pct']) == 0
        assert five['methods']['old_score'] == five['methods']['new_score'] == five['methods']['relative_strength']
        assert five['identical_member_anchors'] == 1 and five['identical_order_anchors'] == 0
    assert all(g['included_anchors'] == 0 for g in groups(result, family='rebound_watch').values())
    assert result['prospective_status'] == 'insufficient_evidence'


def test_rank_depth_pairing_does_not_replace_a_missing_member_or_block_a_narrower_rank():
    report, windows = ranked_sample()
    del windows[0]['members']['b']['rows'][DAYS[3]]
    by_depth = groups(compare_shadow_reports([report], windows, as_of=DAYS[-1]))
    assert set(by_depth) == {1, 3, 5}
    assert by_depth[1]['included_anchors'] == 1
    for depth in (3, 5):
        group = by_depth[depth]
        assert group['included_anchors'] == 0 and group['excluded_anchors'] == 1
        assert group['exclusion_reasons'] == {'missing_data': 1}
        assert group['methods'] == dict.fromkeys(('old_score', 'new_score', 'relative_strength'))
        assert group['new_minus_old_pp'] is None


def test_only_the_strength_baseline_changes_while_old_and_new_prefixes_are_indistinguishable():
    report, windows = ranked_sample(('0.13', '0.14', '0.15', '0.16', '0.20'))
    result = compare_shadow_reports([report], windows, as_of=DAYS[-1])
    first = groups(result)[1]
    assert first['identical_order_anchors'] == 0
    pairs = first.get('method_pairs', {})
    assert 'new_vs_old' in pairs
    assert pairs['new_vs_old']['distinguishable_anchors'] == 0
    assert pairs['new_vs_old']['identical_order_anchors'] == pairs['new_vs_old']['identical_member_anchors'] == 1
    assert pairs['new_vs_relative_strength']['distinguishable_anchors'] == 1
    frozen = next(g for g in result['anchors'][0]['rank_depths'] if g['setup'] == 'trend_continuation' and g['top_n'] == 3)
    assert frozen['method_pairs']['new_vs_old'] == {'shared_count': 3, 'identical_members': True, 'identical_order': True}
    assert frozen['method_pairs']['new_vs_relative_strength']['shared_count'] == 1
    assert Decimal(first['new_minus_old_pp']['change_pct']) == 0
    for rendered in (shadow_panel(report), str(shadow_sections(report))):
        assert '新旧评分的成员和顺序完全相同' in rendered


def test_small_shape_reports_exact_depth_shortfall_and_keeps_up_to_five_legacy_measure():
    report, windows = sample()
    result = compare_shadow_reports([report], windows, as_of=DAYS[-1])
    by_depth = groups(result)
    assert set(by_depth) == {1, 3, 5}
    assert by_depth[1]['identical_order_anchors'] == 1
    assert by_depth[3]['exclusion_reasons'] == {'insufficient_cohort': 1}
    assert by_depth[5]['included_anchors'] == 0
    existing = next(g for g in result['groups'] if g['setup'] == 'trend_continuation' and g['horizon'] == 3)
    assert existing['included_anchors'] == 1 and Decimal(existing['methods']['old_score']['change_pct']) == 5
    empty = groups(result, family='rebound_watch')[1]
    assert empty['exclusion_reasons'] == {'empty_cohort': 1} and empty['identical_order_anchors'] == 0


def test_report_formats_distinguish_pool_only_members_and_rank_overlap():
    report, _ = ranked_sample()
    html = shadow_panel(report)
    sections = str(shadow_sections(report))
    for rendered in (html, sections):
        for fragment in ('第一名', '前三名', '前五名', '20日相对强度', '旁路样本b', '公司待核',
                         '成员相同，顺序不同', '历史回放'):
            assert fragment in rendered
    assert [r['security_id'] for r in report['watch_candidates']] == ['watch-id']
    report, _ = sample()
    for rendered in (shadow_panel(report), str(shadow_sections(report))):
        assert '三种排序完全相同' in rendered and '仅有 1 只' in rendered


def publication():
    from ashare_daily.premarket.shadow_rank_depths import frozen_rank_depths
    report, _ = sample()
    report.update(schema_version='premarket-brief-v8', trigger_kind='scheduled', forced_run=False,
                  run_id='20261012T083000000000-example', task_identity='a' * 64)
    report['rule_versions']['shadow_rank_depths'] = 'premarket-setup-rank-depths-v1'
    report['shadow_rank_depths'] = frozen_rank_depths(report['shadow_analysis']['rankings'])
    return report


def test_legacy_weekend_preview_does_not_replace_the_session_day_replay():
    monday, windows = sample()
    weekend = deepcopy(monday)
    weekend.update(report_date='2026-10-10', is_trading_day=False, generated_at='2026-10-10T08:59:00+08:00',
                   publication_due_at='2026-10-10T09:00:00+08:00', published_at='2026-10-10T09:00:00+08:00')
    study = compare_shadow_reports([weekend, monday], windows, as_of=DAYS[-1])
    assert [a['report_date'] for a in study['anchors']] == ['2026-10-12']
    assert study['excluded_reports'][0]['reason'] == 'duplicate_target_session'


def test_historical_intraday_rebuild_cannot_supply_an_opening_edition():
    rebuild, windows = sample()
    rebuild.update(historical_run=True, published_at='2026-10-12T11:05:00+08:00')
    study = compare_shadow_reports([rebuild], windows, as_of=DAYS[-1])
    assert not study['anchors']
    assert study['excluded_reports'][0]['reason'] == 'historical_run'


def test_two_different_registered_natural_editions_are_conflicting_even_if_the_price_rank_matches():
    from ashare_daily.premarket.industry_shadow import unavailable_industry_shadow
    current = publication()
    current['report_id'] = 'brief-first'
    industry = unavailable_industry_shadow(current, current['observation_selection_id'], 'missing_history',
                                          as_of=current['generated_at'])
    current['industry_shadow'] = industry
    current['rule_versions']['industry_persistence'] = industry['version']
    current['input_hashes']['industry_shadow'] = digest(industry)
    other = {**current, 'report_id': 'brief-second', 'run_id': 'another-run'}
    study = compare_shadow_reports([current, other], [], as_of='2026-10-12')
    assert study['anchors'] == []
    assert [x['reason'] for x in study['excluded_reports']] == ['conflicting_editions'] * 2


@pytest.mark.parametrize('change, reason', [
    ({'forced_run': True}, 'forced_run'), ({'historical_run': True}, 'historical_run'),
    ({'trigger_kind': 'manual'}, 'not_scheduled'), ({'is_trading_day': False}, 'not_target_session_edition'),
    ({'published_at': '2026-10-12T09:30:00+08:00'}, 'published_outside_premarket'),
    ({'published_at': None}, 'unpublished'),
])
def test_natural_session_boundary_for_registered_prefixes(change, reason):
    from ashare_daily.premarket.shadow_rank_depths import rank_study_basis as study_basis
    initially = publication()
    assert study_basis(initially) == ('prospective', None)
    assert study_basis({**initially, 'published_at': '2026-10-12T09:29:59+08:00'}) == ('prospective', None)
    assert study_basis({**initially, **change}) == ('ineligible', reason)
    old, _ = sample()
    assert study_basis(old) == ('historical_replay', None)


def test_registered_report_uses_research_evidence_and_has_priority_over_weekend_replay():
    from ashare_daily.premarket.industry_shadow import unavailable_industry_shadow
    current = publication()
    industry = unavailable_industry_shadow(current, current['observation_selection_id'], 'missing_history',
                                          as_of=current['generated_at'])
    current['industry_shadow'] = industry
    current['rule_versions']['industry_persistence'] = industry['version']
    current['input_hashes']['industry_shadow'] = digest(industry)
    validate_brief(current)
    previous, windows = sample()
    previous.update(report_date='2026-10-11', is_trading_day=False, published_at='2026-10-11T09:00:00+08:00',
                    generated_at='2026-10-11T08:59:00+08:00', publication_due_at='2026-10-11T09:00:00+08:00')
    study = compare_shadow_reports([previous, current], windows, as_of=DAYS[-1])
    assert [a['sample_basis'] for a in study['anchors']] == ['prospective']
    assert study['excluded_reports'][0]['reason'] == 'duplicate_target_session'
    assert study['prospective_status'] == 'insufficient_evidence'
    assert groups(study)[1]['exclusion_reasons'] == {'missing_research_evidence': 1}
    research = deepcopy(windows[0])
    research['mode'] = 'research'
    research['source_hash'] = 'c' * 64
    # A conflicting offline window at the same instant must not pollute real paths.
    windows[0]['members']['watch-id']['rows'][DAYS[3]]['close'] = '200'
    observed = compare_shadow_reports([current], [research, *windows], as_of=DAYS[-1])
    assert observed['prospective_status'] == 'observed' and observed['historical_replay_status'] == 'insufficient_evidence'
    assert Decimal(groups(observed)[1]['methods']['new_score']['change_pct']) == 5
    assert groups(observed)[1]['sample_basis'] == 'prospective'


def calendar_between(first=DAYS[0], last=DAYS[-1]):
    start = date.fromisoformat(first)
    length = (date.fromisoformat(last) - start).days + 1
    labels = [(start + timedelta(days=i)).isoformat() for i in range(length)]
    return {day: day in DAYS for day in labels}


@pytest.mark.parametrize('day, clock, expected', [
    (DAYS[0], '09:00:01', 'not_matured'), (DAYS[2], '09:00:00', 'not_matured'),
    (DAYS[3], '14:59:59', 'not_matured'), (DAYS[3], '15:00:00', 'missing_data'),
    (DAYS[3], '15:16:00', 'observed'),
])
def test_verified_calendar_sets_horizon_at_the_close_and_observes_only_available_windows(day, clock, expected):
    report, windows = sample()
    # Today's price file is first observed after close. Neither an old edition nor
    # knowing today's trading date grants early access to its closing price.
    windows[0].update(dates=DAYS[:4], observed_at=f'{DAYS[3]}T15:15:00+08:00')
    stamp = f'{day}T{clock}+08:00'
    result = compare_shadow_reports([report], windows, as_of=day, verified_calendar=calendar_between(), observed_by=stamp)
    rows = {r['horizon']: r for r in result['anchors'][0]['records']}
    assert rows[3]['target_date'] == DAYS[3] and rows[3]['status'] == expected
    assert rows[5]['target_date'] == DAYS[5] and rows[5]['status'] == 'not_matured'
    assert rows[10]['status'] == 'not_matured'
    assert result['observed_by'] == stamp
    assert result['evidence_hashes'] == (['a' * 64] if expected == 'observed' else [])
    if expected == 'observed':
        assert Decimal(rows[3]['change_pct']) == 5
    else:
        assert rows[3]['change_pct'] is None


def test_calendar_evidence_binding_and_intraday_cutoff_reject_inconsistent_window_dates():
    from ashare_daily.premarket.shadow_followup import observe_shadow_report
    report, windows = sample()
    with pytest.raises(ValueError, match='observation_date_mismatch'):
        observe_shadow_report(report, windows, as_of=DAYS[3], observed_by=f'{DAYS[4]}T09:00:00+08:00')
    with pytest.raises(ValueError, match='timezone_required'):
        observe_shadow_report(report, windows, as_of=DAYS[3], observed_by=f'{DAYS[3]}T09:00:00')
    early = {**windows[0], 'dates': DAYS[:4], 'observed_at': f'{DAYS[3]}T14:59:00+08:00'}
    result = observe_shadow_report(report, [early], as_of=DAYS[3], verified_calendar=calendar_between())
    assert result['records'][0]['status'] == 'missing_data'
    windows[0]['dates'] = [d for d in DAYS if d != DAYS[2]]
    with pytest.raises(ValueError, match='calendar_conflict'):
        observe_shadow_report(report, windows, as_of=DAYS[-1], verified_calendar=calendar_between())
    uncovered = observe_shadow_report(report, [], as_of=DAYS[-1], verified_calendar=calendar_between(DAYS[4]))
    assert all(r['status'] == 'calendar_incomplete' for r in uncovered['records'])


def test_offline_prices_cannot_override_research_prices_during_an_archive_replay():
    report, windows = sample()
    official = deepcopy(windows[0])
    official.update(mode='research', source_hash='c' * 64)
    windows[0]['members']['watch-id']['rows'][DAYS[3]]['close'] = '200'
    result = compare_shadow_reports([report], [official, *windows], as_of=DAYS[-1])
    assert result['mode'] == 'research' and result['evidence_hashes'] == ['c' * 64]
    assert Decimal(groups(result)[1]['methods']['old_score']['change_pct']) == 5


def test_study_cannot_see_bound_observation_files_before_the_later_snapshot_cutoff(tmp_path):
    from ashare_daily.premarket.contracts import aware
    from ashare_daily.premarket.shadow_followup import read_followup_evidence
    from test_reference_strategy import freeze, observed, sample as reference_sample
    selection, inputs, observation = reference_sample(tmp_path)
    prices = aware(inputs['cutoff_at'])
    final_stamp = prices + timedelta(minutes=10)
    eligibility = observation['eligibility']
    eligibility['cutoff_at'] = final_stamp.isoformat()
    observation = observed(selection, inputs, eligibility)
    archive = tmp_path / 'frozen'
    freeze(archive, selection, inputs, observation)
    windows = read_followup_evidence([archive])
    before = compare_shadow_reports([], windows, as_of=prices.date().isoformat(), observed_by=prices)
    assert before['evidence_hashes'] == []
    after = compare_shadow_reports([], windows, as_of=prices.date().isoformat(), observed_by=final_stamp)
    assert after['evidence_hashes'] == [inputs['input_hash']]
    assert windows[0]['input_cutoff_at'] == inputs['cutoff_at'] and windows[0]['observation_hash'] == observation['content_hash']
