"""Prospective tests use source-bound industry rows, including sectors outside future top threes."""
from copy import deepcopy
from decimal import Decimal

from test_industry_shadow import CALENDAR, OPEN, build, freeze_day


def editions(root):
    history = []
    for day in OPEN[:11]:
        changes = [1, -3] if day < '2026-10-20' else [-1, 3]
        selection, edition = freeze_day(root, day, changes)
        edition['report']['industry_shadow'] = build(root, selection, history)
        study = edition['report']['industry_shadow']
        edition['report'].update(schema_version='premarket-brief-v8', trigger_kind='scheduled', forced_run=False,
                                 rule_versions={'industry_persistence': study['version']})
        history.append(edition)
    return history


def compare(archives, as_of='2026-10-29T09:10:00+08:00'):
    from ashare_daily.premarket.industry_shadow_followup import compare_industry_reports
    return compare_industry_reports(archives, calendar=CALENDAR, as_of=as_of)


def horizon(result, anchor='2026-10-19', days=3):
    row = next(item for item in result['anchors'] if item['anchor_date'] == anchor)
    return next(h for h in row['horizons'] if h['horizon'] == days)


def test_uses_future_frozen_sector_changes_including_losses_after_leaving_the_rankings(tmp_path):
    history = editions(tmp_path)
    result = compare(history)
    sample = horizon(result)
    assert sample['target_date'] == '2026-10-22'
    for method in ('1d','2d','3d'):
        row = sample['methods'][method]
        assert row['direction_count'] == row['observed_count'] == 1
        assert row['status'] == 'observed'
        # One percent down on each of Tue/Wed/Thu; the anchor Monday's +1% is excluded.
        assert Decimal(row['change_pct']) == Decimal('-2.9701')
        assert Decimal(row['market_change_pct']) == Decimal('3.0301')
        assert Decimal(row['excess_market_pp']) == Decimal('-6.0002')
    assert result['status'] == 'observed' and result['ranking_change_allowed'] is False
    assert any(row['paired_anchors'] > 0 for row in result['comparisons'])
    matched = next(row for row in result['comparisons'] if row['rule'] == '3d' and row['horizon'] == 3)
    assert matched['different_member_anchors'] == 0 and matched['contrast_status'] == 'identical_members'
    assert horizon(result, days=10)['methods']['2d']['status'] == 'not_matured'


def test_missing_session_never_uses_another_date_or_counts_a_partial_basket(tmp_path):
    history = editions(tmp_path)
    result = compare([row for row in history if row['report']['market_as_of_date'] != '2026-10-21'])
    sample = horizon(result)
    assert sample['methods']['1d']['status'] == 'missing_data'
    assert sample['methods']['1d']['change_pct'] is None
    assert sample['sectors'][0]['issue'] == 'missing_session'
    assert sample['sectors'][0]['issue_date'] == '2026-10-21'
    # The full three-day window has closed on Thursday, but the Thursday packet
    # is first bound by Friday's research edition. Friday's report is still future.
    assert horizon(compare(history, as_of='2026-10-22T16:00:00+08:00'))['methods']['3d']['status'] == 'missing_data'


def test_reclassification_of_one_member_invalidates_the_fixed_industry_sample(tmp_path):
    from ashare_daily.sector_selection import digest
    history = editions(tmp_path)
    report = next(row['report'] for row in history if row['report']['market_as_of_date'] == '2026-10-21')
    shadow = report['industry_shadow']
    section = shadow['cross_section']
    sector = section['sectors']['sector-0']
    sector['membership_hash'] = digest(['changed classification'])
    section['content_hash'] = digest({k: v for k,v in section.items() if k != 'content_hash'})
    shadow['evidence'][-1]['cross_section_hash'] = section['content_hash']
    sample = horizon(compare(history))
    assert sample['sectors'][0]['issue'] == 'membership_changed'
    assert sample['methods']['2d']['observed_count'] == 0


def test_only_unique_scheduled_trading_editions_count_as_prospective_anchors(tmp_path):
    history = editions(tmp_path)
    anchor = next(row for row in history if row['report']['target_session_date'] == '2026-10-19')
    for change in ({'historical_run': True}, {'trigger_kind': 'manual'}, {'is_trading_day': False},
                   {'published_at': '2026-10-19T09:30:00+08:00'}, {'trigger_kind': None},
                   {'forced_run': True}, {'forced_run': None}, {'run_id': ''}, {'task_identity': ''},
                   {'generated_at': '2026-10-19T09:05:00+08:00'}, {'schema_version': 'premarket-brief-v7'}):
        altered = deepcopy(anchor)
        altered['report'].update(change)
        result = compare([row for row in history if row is not anchor]+[altered])
        assert all(row['anchor_date'] != '2026-10-19' for row in result['anchors'])
    duplicate = deepcopy(anchor)
    duplicate['report']['report_id'] += '-second'
    result = compare([*history, duplicate])
    assert all(row['anchor_date'] != '2026-10-19' for row in result['anchors'])
    assert any(row['reason'] == 'conflicting_editions' for row in result['excluded_reports'])
