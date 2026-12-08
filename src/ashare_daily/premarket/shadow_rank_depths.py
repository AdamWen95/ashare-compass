"""Registered prefixes of the original same-setup rankings and paired summaries."""
from collections import Counter, defaultdict
from datetime import time
from decimal import Decimal

from .contracts import EXPERIMENT_SCHEMA, REVIEW_SCHEMA, SHADOW_SCHEMA, aware, decimal


RANK_DEPTH_VERSION = 'premarket-setup-rank-depths-v1'
METHODS = ('old_score', 'new_score', 'relative_strength')
METHOD_PAIRS = {'new_vs_old': ('new_score', 'old_score'),
                'new_vs_relative_strength': ('new_score', 'relative_strength'),
                'old_vs_relative_strength': ('old_score', 'relative_strength')}
DEPTHS = (1, 3, 5)
HORIZONS = (3, 5, 10)
METRICS = ('change_pct', 'worst_close_change_pct', 'max_close_drawdown_pct')


def rank_study_basis(report):
    """An old archive can replay its prefixes, but cannot register a new hypothesis."""
    if report['schema_version'] in {SHADOW_SCHEMA, REVIEW_SCHEMA}:
        return 'historical_replay', None
    if (report['schema_version'] != EXPERIMENT_SCHEMA
            or report.get('rule_versions', {}).get('shadow_rank_depths') != RANK_DEPTH_VERSION):
        return 'ineligible', 'rank_depth_rule_unregistered'
    if report.get('historical_run') is not False:
        return 'ineligible', 'historical_run'
    if report.get('trigger_kind') != 'scheduled':
        return 'ineligible', 'not_scheduled'
    if report.get('forced_run') is True:
        return 'ineligible', 'forced_run'
    if report.get('forced_run') is not False or not report.get('run_id') or not report.get('task_identity'):
        return 'ineligible', 'run_provenance_incomplete'
    if report.get('is_trading_day') is not True or report['target_session_date'] != report['report_date']:
        return 'ineligible', 'not_target_session_edition'
    if not report.get('published_at'):
        return 'ineligible', 'unpublished'
    published = aware(report['published_at'])
    generated = aware(report['generated_at'])
    if (published.date().isoformat() != report['target_session_date'] or generated.date() != published.date()
            or published < max(generated, aware(report['publication_due_at'])) or published.time() >= time(9, 30)):
        return 'ineligible', 'published_outside_premarket'
    return 'prospective', None


def frozen_rank_depths(rankings):
    """Slice the archived order, including its original tie breaks, without reranking."""
    selections = []
    for family in sorted(rankings):
        ranking = rankings[family]
        cohort_size = len(ranking['cohort_ids'])
        for top_n in DEPTHS:
            methods = {method: ranking[method][:top_n] for method in METHODS}
            actual = min(top_n, cohort_size)
            status = 'empty_cohort' if not actual else 'insufficient_cohort' if actual < top_n else 'full'
            pairs = {}
            for key, (first, second) in METHOD_PAIRS.items():
                left, right = methods[first], methods[second]
                shared = len(set(left).intersection(right))
                pairs[key] = {'shared_count': shared, 'identical_members': bool(actual) and shared == actual,
                              'identical_order': bool(actual) and left == right}
            selections.append({'setup': family, 'top_n': top_n, 'cohort_size': cohort_size,
                'selected_count': actual, 'status': status, 'methods': methods, 'method_pairs': pairs,
                'identical_order': all(p['identical_order'] for p in pairs.values()),
                'identical_members': all(p['identical_members'] for p in pairs.values())})
    return selections


def _empty_group():
    return {'included_anchors': 0, 'excluded_anchors': 0, 'exclusion_reasons': Counter(),
            'identical_member_anchors': 0, 'identical_order_anchors': 0,
            'method_pairs': {key: {'identical_member_anchors': 0, 'identical_order_anchors': 0,
                                   'distinguishable_anchors': 0, 'shared_member_observations': 0} for key in METHOD_PAIRS},
            'totals': {method: dict.fromkeys(METRICS, Decimal(0)) for method in METHODS}}


def _include(group, selection, rows, horizon):
    group['included_anchors'] += 1
    group['identical_member_anchors'] += int(selection['identical_members'])
    group['identical_order_anchors'] += int(selection['identical_order'])
    for key, pair in selection['method_pairs'].items():
        counts = group['method_pairs'][key]
        counts['identical_member_anchors'] += int(pair['identical_members'])
        counts['identical_order_anchors'] += int(pair['identical_order'])
        counts['distinguishable_anchors'] += int(not pair['identical_members'])
        counts['shared_member_observations'] += pair['shared_count']
    for method, identities in selection['methods'].items():
        # Equal-weight arithmetic is independent of rank order. Use canonical
        # member order so even Decimal accumulation rounds identical sets alike.
        chosen = [rows[identity, horizon] for identity in sorted(identities)]
        for metric in METRICS:
            group['totals'][method][metric] += sum(decimal(row[metric]) for row in chosen) / len(chosen)


def _final_group(key, group):
    basis, market, family, horizon, top_n = key
    count = group['included_anchors']
    totals = group.pop('totals')
    methods = {method: {metric: str(value / count) for metric, value in values.items()} if count else None
               for method, values in totals.items()}
    def difference(other):
        if not count:
            return None
        return {metric: str((totals['new_score'][metric] - totals[other][metric]) / count) for metric in METRICS}
    if not count:
        comparison = 'insufficient_evidence'
    elif count == group['identical_order_anchors']:
        comparison = 'identical_front_ranks'
    elif count == group['identical_member_anchors']:
        comparison = 'identical_members'
    else:
        comparison = 'different_members_observed'
    return {'sample_basis': basis, 'market_state': market, 'setup': family, 'horizon': horizon,
            'top_n': top_n, **group, 'exclusion_reasons': dict(sorted(group['exclusion_reasons'].items())),
            'comparison': comparison, 'methods': methods,
            'new_minus_old_pp': difference('old_score'),
            'new_minus_relative_strength_pp': difference('relative_strength')}


def summarize_rank_depths(anchors, *, exact_depth):
    """Give every method the same complete anchor dates within each comparison."""
    groups = defaultdict(_empty_group)
    for anchor in anchors:
        rows = {(r['security_id'], r['horizon']): r for r in anchor['records']}
        for selection in anchor['rank_depths']:
            if not exact_depth and selection['top_n'] != 5:
                continue
            needed = set().union(*selection['methods'].values())
            for horizon in HORIZONS:
                group = groups[(anchor['sample_basis'], anchor['market_state'], selection['setup'],
                                horizon, selection['top_n'])]
                if anchor['analysis_status'] != 'ready':
                    gaps = {'ranking_evidence_unavailable'}
                elif selection['status'] == 'empty_cohort' or exact_depth and selection['status'] != 'full':
                    gaps = {selection['status']}
                else:
                    gaps = {rows[identity, horizon]['status'] for identity in needed} - {'observed'}
                if gaps:
                    group['excluded_anchors'] += 1
                    group['exclusion_reasons'].update(gaps)
                else:
                    _include(group, selection, rows, horizon)
    return [_final_group(key, value) for key, value in sorted(groups.items())]
