"""Prospective industry comparisons using the daily reports' frozen cross-sections."""
from collections import Counter, defaultdict
from decimal import Decimal

from .contracts import EXPERIMENT_SCHEMA, aware, decimal
from .industry_shadow import VERSION, validate_industry_shadow
from .industry_shadow_evidence import natural_edition
from .shadow_calendar import session_time, sessions
from .shadow_followup import HORIZONS

HISTORY_LIMIT = 20
RULES = ('1d', '2d', '3d')
METRICS = ('change_pct', 'market_change_pct', 'excess_market_pp', 'worst_close_change_pct', 'max_close_drawdown_pct')


def _archive_inputs(archives, opened, stamp):
    upcoming = dict(zip(opened, opened[1:]))
    by_target, excluded = defaultdict(dict), []
    for item in archives:
        report = item['report']
        if report.get('schema_version') != EXPERIMENT_SCHEMA or not report.get('industry_shadow'):
            continue
        target = report['target_session_date']
        if (not natural_edition(report, stamp)
                or report.get('rule_versions', {}).get('industry_persistence') != VERSION
                or upcoming.get(report['market_as_of_date']) != target):
            excluded.append({'report_id': report['report_id'], 'reason': 'not_registered_natural_edition'})
            continue
        by_target[target][report['report_id']] = report
    anchors, inputs = [], {}
    for target in sorted(by_target)[-HISTORY_LIMIT:]:
        editions = list(by_target[target].values())
        day = editions[0]['market_as_of_date']
        if len(editions) != 1:
            excluded.extend({'report_id': r['report_id'], 'reason': 'conflicting_editions'} for r in editions)
            inputs[day] = {'issue': 'conflicting_snapshots'}
            continue
        report = editions[0]
        shadow = report['industry_shadow']
        try:
            if aware(shadow['as_of']) > aware(report['generated_at']):
                raise ValueError('postdated_shadow')
            validate_industry_shadow(shadow, market_day=day, target_day=target,
                selection_id=report.get('observation_selection_id'), formal_directions=report['directions'])
        except (KeyError, TypeError, ValueError):
            excluded.append({'report_id': report['report_id'], 'reason': 'invalid_snapshot'})
            inputs[day] = {'issue': 'invalid_snapshot'}
            continue
        anchors.append(report)
        section = shadow['cross_section']
        inputs[day] = ({'section': section, 'report_id': report['report_id']} if section
                       else {'issue': 'missing_snapshot'})
    return anchors, inputs, excluded


def _sector_record(sid, base, path, sources):
    result = {'sector_id': sid, 'name': base['sectors'][sid]['name'], 'status': 'missing_data',
              **dict.fromkeys(METRICS)}
    cohort = base['sectors'][sid]
    if cohort['missing_count'] or not cohort['sample_hash']:
        return {**result, 'issue': 'incomplete_signal_sample', 'issue_date': base['market_as_of_date']}
    value = market = peak = Decimal(1)
    worst = drawdown = Decimal(0)
    for index, day in enumerate(path):
        evidence = sources.get(day, {'issue': 'missing_session'})
        section = evidence.get('section')
        sector = section and section['sectors'].get(sid)
        issue = evidence.get('issue')
        if section:
            if section['method_hash'] != base['method_hash']:
                issue = 'incomparable_method'
            elif not sector or sector['unknown'] or not sector['membership_hash']:
                issue = 'industry_data_incomplete'
            elif cohort['membership_hash'] != sector['membership_hash']:
                issue = 'membership_changed'
            elif sector['missing_count'] or not sector['sample_hash']:
                issue = 'incomplete_observed_sample'
            elif cohort['sample_hash'] != sector['sample_hash']:
                issue = 'sample_changed'
        if issue:
            return {**result, 'issue': issue, 'issue_date': day}
        # The first row establishes the target-session closing cohort; its own change
        # preceded the anchor. Only subsequent daily changes contribute to the measure.
        if index:
            growth = 1 + decimal(sector['mean_change_pct']) / 100
            market_growth = 1 + decimal(section['market']['mean_change_pct']) / 100
            if growth <= 0 or market_growth <= 0:
                return {**result, 'issue': 'invalid_daily_change', 'issue_date': day}
            value *= growth
            market *= market_growth
            peak = max(peak, value)
            worst = min(worst, (value-1)*100)
            drawdown = min(drawdown, (value/peak-1)*100)
    return {**result, 'status': 'observed', 'member_count': cohort['member_count'],
            'membership_hash': cohort['membership_hash'], 'sample_hash': cohort['sample_hash'],
            'change_pct': str((value-1)*100), 'market_change_pct': str((market-1)*100),
            'excess_market_pp': str((value-market)*100), 'worst_close_change_pct': str(worst),
            'max_close_drawdown_pct': str(drawdown)}


def _method_result(group, records, maturity):
    ids = [row['sector_id'] for row in group['directions']]
    observed = [records[sid] for sid in ids if sid in records and records[sid]['status'] == 'observed']
    result = {'rule_status': group['status'], 'sector_ids': ids, 'direction_count': len(ids),
              'observed_count': len(observed), **dict.fromkeys(METRICS)}
    if group['status'] == 'unavailable':
        status = 'rule_unavailable'
    elif not ids:
        status = 'no_qualifying_directions'
    elif maturity:
        status = maturity
    elif len(observed) != len(ids):
        status = 'missing_data'
    else:
        status = 'observed'
        for metric in METRICS:
            result[metric] = str(sum(decimal(row[metric]) for row in observed) / len(observed))
    return {**result, 'status': status}


def _anchor(report, opened, sources, stamp, calendar_end):
    anchor = report['target_session_date']
    shadow = report['industry_shadow']
    start = opened.index(anchor)
    sids = {row['sector_id'] for group in shadow['groups'].values() for row in group['directions']}
    horizons = []
    for horizon in HORIZONS:
        path = opened[start:start+horizon+1]
        target = path[-1] if len(path) == horizon+1 else None
        maturity = None
        if not target:
            maturity = 'not_matured' if calendar_end >= stamp.date().isoformat() else 'calendar_incomplete'
        elif session_time(target, 15) > stamp:
            maturity = 'not_matured'
        records = {} if maturity else {
            sid: _sector_record(sid, shadow['cross_section'], path, sources) for sid in sorted(sids)}
        horizons.append({'horizon': horizon, 'target_date': target, 'sessions': path,
                         'methods': {rule: _method_result(shadow['groups'][rule], records, maturity) for rule in RULES},
                         'sectors': list(records.values())})
    return {'report_id': report['report_id'], 'anchor_date': anchor, 'published_at': report['published_at'],
            'selection_id': shadow['selection_id'], 'horizons': horizons}


def _paired(anchors):
    comparisons = []
    for horizon in HORIZONS:
        for rule in RULES[1:]:
            counts = Counter()
            identical = 0
            pairs = []
            for anchor in anchors:
                methods = next(row['methods'] for row in anchor['horizons'] if row['horizon'] == horizon)
                base, other = methods['1d'], methods[rule]
                if base['status'] == other['status'] == 'observed':
                    pairs.append((base, other))
                    identical += int(set(base['sector_ids']) == set(other['sector_ids']))
                else:
                    counts[base['status'] if base['status'] != 'observed' else other['status']] += 1
            row = {'baseline': '1d', 'rule': rule, 'horizon': horizon, 'paired_anchors': len(pairs),
                   'identical_member_anchors': identical, 'different_member_anchors': len(pairs) - identical,
                   'contrast_status': ('no_paired_anchors' if not pairs else 'identical_members'
                                       if identical == len(pairs) else 'different_members_observed'),
                   'excluded_anchors': sum(counts.values()),
                   'exclusion_reasons': dict(sorted(counts.items()))}
            for method, idx in [('baseline_means', 0), ('rule_means', 1)]:
                row[method] = {metric: str(sum(decimal(pair[idx][metric]) for pair in pairs)/len(pairs))
                               for metric in METRICS} if pairs else None
            row['change_difference_pp'] = (str(decimal(row['rule_means']['change_pct'])
                                               - decimal(row['baseline_means']['change_pct'])) if pairs else None)
            comparisons.append(row)
    return comparisons


def compare_industry_reports(archives, *, calendar, as_of):
    """Pair each longer rule with the baseline only on jointly observable anchor dates."""
    stamp = aware(as_of)
    opened = sessions(calendar)
    reports, sources, excluded = _archive_inputs(archives, opened, stamp)
    anchors = [_anchor(report, opened, sources, stamp, max(calendar)) for report in reports]
    comparisons = _paired(anchors)
    provenance = {}
    for day, item in sorted(sources.items()):
        section = item.get('section')
        provenance[day] = ({'report_id': item['report_id'], 'selection_id': section['selection_id'],
            'cross_section_hash': section['content_hash'], 'source_hashes': section['source_hashes'],
            'cutoff_at': section['cutoff_at'], 'coverage_scope': section['coverage_scope'],
            'universe_missing_count': section['universe_missing_count'], 'unclassified_count': section['unclassified_count'],
            'market_sample': section['market']}
            if section else item)
    return {'schema_version': 'premarket-industry-followup-v1', 'rule_version': VERSION,
            'as_of': stamp.isoformat(), 'history_limit': HISTORY_LIMIT, 'anchors': anchors,
            'excluded_reports': excluded, 'comparisons': comparisons, 'evidence_by_session': provenance,
            'measure': 'fixed_verified_sector_sample_compounded_equal_weight_daily_reference_price_changes',
            'market_measure': 'compounded_equal_weight_changes_of_each_days_verified_sse_szse_sample',
            'measure_notice': '从目标交易日收盘起，逐日连乘核验成分的等权涨跌幅。各日按行情源参考价计算，'
                '剔除行业成员或有效样本变化及资料缺失的观察。沪深对照使用各日可核验样本。'
                '组内各方向等权，最低变化及最大回撤取各方向指标的平均值。结果为行业研究描述，不代表账户收益。',
            'status': 'observed' if any(r['paired_anchors'] for r in comparisons) else 'insufficient_evidence',
            'conclusion': 'evidence_insufficient_for_promotion', 'ranking_change_allowed': False,
            'network_requests': 0, 'model_calls': 0}
