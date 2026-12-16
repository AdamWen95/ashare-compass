"""Supplemental, fixed-membership observations from already published quote snapshots.

Keep this measurement separate from the single-adjustment-window study. It uses
the provider's daily reference price, including when the price scale changes.
"""
from collections import defaultdict
from dataclasses import dataclass
from decimal import Decimal, localcontext
from math import prod
from statistics import mean

from ..sector_selection import digest
from .contracts import EXPERIMENT_SCHEMA, aware
from .industry_shadow_evidence import natural_edition
from .shadow_calendar import sessions, session_time
from .shadow_rank_depths import DEPTHS, HORIZONS, METHODS, rank_study_basis

VERSION = 'premarket-quote-review-v1'
PERIODS = (0, *HORIZONS)
MAX_EDITIONS = 20
MIN_COVERAGE_PCT = 90


@dataclass(frozen=True)
class SessionQuotes:
    prices: dict[str, tuple[Decimal, Decimal, Decimal]]  # open, close, same-day reference
    industries: dict[str, list[str]]
    provenance: dict


def unique_editions(reports, calendar, observed_by):
    """Only one unambiguous natural signal is allowed per target trading day."""
    stamp = aware(observed_by)
    opened = sessions(calendar)
    following = dict(zip(opened, opened[1:]))
    eligible, excluded = defaultdict(dict), []
    for report in reports:
        if report.get('schema_version') != EXPERIMENT_SCHEMA:
            continue
        day = report['target_session_date']
        if (not natural_edition(report, stamp) or rank_study_basis(report)[0] != 'prospective'
                or following.get(report['market_as_of_date']) != day):
            excluded.append({'report_id': report.get('report_id'), 'reason': 'not_registered_natural_edition'})
            continue
        eligible[day][report['report_id']] = report
    selected = []
    for day in sorted(eligible)[-MAX_EDITIONS:]:
        if len(eligible[day]) != 1:
            excluded.extend({'report_id': key, 'reason': 'conflicting_editions'} for key in eligible[day])
        else:
            selected.append(next(iter(eligible[day].values())))
    return selected, excluded


def _changes(path):
    """Exclude a security with any missing day, even if both endpoints exist."""
    if len(path) == 1:
        return {i: (close / opening - 1) * 100 for i, (opening, close, _) in path[0].prices.items()}
    common = set.intersection(*(set(day.prices) for day in path))
    # Dividing first can turn an exactly flat round trip into a tiny positive
    # return. Multiply the price legs and divide just once, including on splits.
    with localcontext() as context:
        context.prec = 160
        result = {}
        for identity in common:
            closes = prod(day.prices[identity][1] for day in path[1:])
            references = prod(day.prices[identity][2] for day in path[1:])
            result[identity] = (closes - references) * 100 / references
        return result


def _basket(ids, changes, *, min_pct=100, expected_count=None):
    values = [changes[key] for key in ids if key in changes]
    count = len(ids) if expected_count is None else expected_count
    if type(count) is not int or count < len(ids):
        raise ValueError('quote_review_denominator_invalid')
    eligible = bool(values) and len(values) * 100 >= count * min_pct
    return {'count': count, 'observed_count': len(values), 'advancing_count': sum(v > 0 for v in values),
            'status': 'observed' if eligible else 'missing_data' if count else 'empty',
            'change_pct': round(float(mean(values)), 10) if eligible else None}


def _excess(value, baseline):
    return round(value - baseline, 10) if value is not None and baseline is not None else None


def _directions(report, signal, changes, market):
    groups = {}
    for key, group in report['industry_shadow']['groups'].items():
        sectors = []
        for row in group['directions']:
            series = signal.industries.get(row['sector_id'], []) if signal else []
            result = _basket(series, changes, min_pct=MIN_COVERAGE_PCT)
            sectors.append({'sector_id': row['sector_id'], 'name': row['name'], **result})
        if group['status'] == 'unavailable':
            status = 'rule_unavailable'
        elif not sectors:
            status = 'no_qualifying_directions'
        elif any(s['status'] != 'observed' for s in sectors):
            status = 'missing_data'
        else:
            status = 'observed'
        value = mean(s['change_pct'] for s in sectors) if status == 'observed' else None
        groups[key] = {'status': status, 'sectors': sectors, 'change_pct': value,
                       'excess_market_pp': _excess(value, market)}
    return groups


def _rankings(report, changes):
    comparisons = []
    for family, ranks in report['shadow_analysis']['rankings'].items():
        for depth in DEPTHS:
            ids = {method: ranks[method][:depth] for method in METHODS}
            complete = all(len(group) == depth for group in ids.values())
            different = set(ids['new_score']) != set(ids['old_score'])
            if not complete:
                status = 'insufficient_cohort'
            elif any(i not in changes for group in ids.values() for i in group):
                status = 'missing_data'
            else:
                status = 'observed'
            values = {key: _basket(group, changes)['change_pct'] if status == 'observed' else None
                      for key, group in ids.items()}
            comparisons.append({'setup': family, 'top_n': depth, 'different_members': different,
                                'status': status, 'methods': values,
                                'new_minus_old_pp': _excess(values['new_score'], values['old_score'])})
    return comparisons


def _window(report, horizon, opened, quotes, stamp):
    start = opened.index(report['target_session_date'])
    dates = opened[start:start + horizon + 1]
    end = dates[-1] if len(dates) == horizon + 1 else None
    result = {'horizon': horizon, 'target_date': end, 'sessions': dates}
    if not end:
        return {**result, 'status': 'calendar_incomplete'}
    if session_time(end, 15) > stamp:
        return {**result, 'status': 'not_matured'}
    missing = [day for day in dates if day not in quotes]
    if missing:
        return {**result, 'status': 'missing_data', 'missing_sessions': missing}
    path = [quotes[day] for day in dates]
    changes = _changes(path)
    scope = path[0].provenance
    # Stocks that had not listed and verified full-day halts are outside
    # the expected sample. Missing prices still count against coverage.
    market = _basket(path[0].prices, changes, min_pct=MIN_COVERAGE_PCT,
                     expected_count=scope['quote_eligible_count'] - scope['halted_count'])
    benchmark = market['change_pct']
    stocks = report['watch_candidates']
    watch = _basket([s['security_id'] for s in stocks], changes)
    watch['excess_market_pp'] = _excess(watch['change_pct'], benchmark)
    watch['members'] = [{'security_id': s['security_id'], 'name': s['name'], 'symbol': s['symbol'],
                         'change_pct': float(changes[s['security_id']]) if s['security_id'] in changes else None}
                        for s in stocks]
    return {**result, 'status': 'calculated', 'market': market, 'watch': watch,
            'industry': _directions(report, quotes.get(report['market_as_of_date']), changes, benchmark),
            'rankings': _rankings(report, changes)}


def _summary(anchors, horizon):
    rows = [row for a in anchors for row in a['windows'] if row['horizon'] == horizon]
    closed = [row for row in rows if row['status'] in {'calculated', 'missing_data'}]
    complete = [row for row in closed if row.get('watch', {}).get('change_pct') is not None]
    paired = [row for row in complete if row['watch']['excess_market_pp'] is not None]
    rank_groups = []
    for n in DEPTHS:
        ranks = [rank for row in closed for rank in row.get('rankings', [])
                 if rank['top_n'] == n and rank['status'] == 'observed']
        differences = [r['new_minus_old_pp'] for r in ranks if r['different_members']]
        rank_groups.append({'top_n': n, 'paired_groups': len(ranks), 'different_groups': len(differences),
                            'new_wins': sum(v > 0 for v in differences),
                            'different_mean_pp': mean(differences) if differences else None})
    comparisons = {}
    for rule in ('2d', '3d'):
        matches = [r['industry'] for r in closed if 'industry' in r and
                   all(r['industry'][key]['status'] == 'observed' for key in ('1d', rule))]
        comparisons[rule] = {
            'paired_days': len(matches),
            'baseline_mean_pct': mean(v['1d']['change_pct'] for v in matches) if matches else None,
            'rule_mean_pct': mean(v[rule]['change_pct'] for v in matches) if matches else None,
            'different_days': sum({s['sector_id'] for s in v['1d']['sectors']} !=
                                  {s['sector_id'] for s in v[rule]['sectors']} for v in matches),
        }
    return {'horizon': horizon, 'matured': len(closed), 'observed': len(complete), 'paired': len(paired),
            'calendar_incomplete': sum(row['status'] == 'calendar_incomplete' for row in rows),
            'not_matured': sum(row['status'] == 'not_matured' for row in rows),
            'mean_pct': mean(r['watch']['change_pct'] for r in complete) if complete else None,
            'positive_days': sum(r['watch']['change_pct'] > 0 for r in complete),
            'market_mean_pct': mean(r['market']['change_pct'] for r in paired) if paired else None,
            'mean_excess_pp': mean(r['watch']['excess_market_pp'] for r in paired) if paired else None,
            'outperform_days': sum(r['watch']['excess_market_pp'] > 0 for r in paired),
            'rank_comparisons': rank_groups, 'industry_comparisons': comparisons}


def calculate_review(reports, quotes, *, calendar, observed_by):
    stamp = aware(observed_by)
    opened = sessions(calendar)
    eligible, excluded = unique_editions(reports, calendar, stamp)
    anchors = [{'report_id': r['report_id'], 'anchor_date': r['target_session_date'],
                'published_at': r['published_at'], 'signal_date': r['market_as_of_date'],
                'windows': [_window(r, h, opened, quotes, stamp) for h in PERIODS]} for r in eligible]
    summary = [_summary(anchors, h) for h in PERIODS]
    return {'schema_version': VERSION, 'observed_by': stamp.isoformat(), 'calendar_hash': digest(calendar),
            'calendar_through': max(calendar),
            'status': 'observed' if any(x['observed'] for x in summary) else 'insufficient_evidence',
            'measure': 'session_open_to_close_or_compounded_source_reference_changes',
            'fixed_member_min_coverage_pct': MIN_COVERAGE_PCT, 'history_limit': MAX_EDITIONS,
            'sources': {day: day_quotes.provenance for day, day_quotes in sorted(quotes.items())},
            'ranking_change_allowed': False, 'network_requests': 0, 'model_calls': 0,
            'anchors': anchors, 'summary': summary, 'excluded_reports': excluded}
