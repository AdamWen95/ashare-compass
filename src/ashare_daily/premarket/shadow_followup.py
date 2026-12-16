"""Frozen, paired forward price descriptions. No trading simulation or promotion."""
from collections import defaultdict
from datetime import date, datetime, time
from decimal import Decimal

from ..reference_strategy import load_reference_inputs, validated_panel
from ..sector_selection import digest
from .contracts import SHANGHAI, SHADOW_SCHEMAS, aware, decimal
from .report import validate_brief
from .shadow_calendar import sessions, session_time
from .shadow_rank_depths import (HORIZONS, METHODS, RANK_DEPTH_VERSION, frozen_rank_depths,
                                 rank_study_basis, summarize_rank_depths)


def read_followup_evidence(directories):
    windows = []
    for directory in directories:
        selection, inputs, observation = load_reference_inputs(directory)
        panel = validated_panel(selection, inputs, observation)
        # The observation is needed to verify the price packet. Its cutoff is
        # checked by validated_panel to be at least as late as the input cutoff.
        windows.append({'source_hash': panel['source_input_hash'], 'input_cutoff_at': inputs['cutoff_at'],
            'observation_hash': panel['source_observation_hash'], 'observed_at': observation['cutoff_at'],
            'mode': selection['mode'], 'dates': panel['dates'], 'members': panel['members'],
            'adjustment_versions': {identity: packet.get('adjustment_window', {}).get('window_id')
                for identity, packet in inputs['securities'].items() if packet.get('adjustment_window')}})
    return windows


def _observation_cutoff(as_of, observed_by):
    day = date.fromisoformat(as_of)
    stamp = datetime.combine(day, time.max, SHANGHAI) if observed_by is None else aware(observed_by)
    if stamp.date().isoformat() != as_of:
        raise ValueError('shadow_followup_observation_date_mismatch')
    return stamp


def _available_windows(windows, stamp):
    visible = [w for w in windows if aware(w['observed_at']) <= stamp]
    # Allow isolated offline studies. Research prices and offline fixtures must
    # never compete for the same path, even in a historical replay.
    return [w for w in visible if w['mode'] == 'research'] or visible


def _verified_sessions(calendar):
    if calendar is None:
        return None
    return sessions(calendar), min(calendar), max(calendar)


def _calendar(windows, anchor, as_of, verified):
    if verified is not None:
        opened, first, last = verified
        if not first <= anchor <= last:
            return [], False
        if anchor not in opened:
            raise ValueError('shadow_followup_anchor_not_session')
        for window in windows:
            dates = window['dates']
            if not dates:
                continue
            start, end = max(dates[0], anchor), min(dates[-1], last, as_of)
            if [d for d in dates if start <= d <= end] != [d for d in opened if start <= d <= end]:
                raise ValueError('shadow_followup_calendar_conflict')
        return [d for d in opened if anchor < d][:max(HORIZONS)], last >= as_of
    relevant = [w['dates'] for w in windows if w['dates'] and w['dates'][0] <= anchor <= w['dates'][-1]]
    if not relevant:
        return [], False
    for left in relevant:
        for right in relevant:
            start, end = max(left[0], right[0]), min(left[-1], right[-1])
            if [d for d in left if start <= d <= end] != [d for d in right if start <= d <= end]:
                raise ValueError('shadow_followup_calendar_conflict')
    longest = max(relevant, key=lambda ds: ds[-1])
    if anchor not in longest:
        raise ValueError('shadow_followup_anchor_not_session')
    return [d for d in longest if anchor < d <= as_of], longest[-1] >= as_of


def _price_path(identity, dates, windows):
    choices = []
    terminal_close = session_time(dates[-1], 15)
    for window in windows:
        stock = window['members'].get(identity)
        version = window['adjustment_versions'].get(identity)
        observed = aware(window['observed_at'])
        input_cutoff = aware(window.get('input_cutoff_at', window['observed_at']))
        if (input_cutoff < terminal_close or not stock or stock['issues'] or not version
                or not all(d in stock['rows'] for d in dates)):
            continue
        try:
            # One complete version supplies the entire forward path. Never join
            # anchor/future closes from different adjustment windows.
            values = [decimal(stock['rows'][d]['close'], positive=True) for d in dates]
        except (ValueError, KeyError, TypeError):
            continue
        choices.append((observed, window['source_hash'], version, values, window))
    if not choices:
        return None
    latest = max(row[0] for row in choices)
    choices = [r for r in choices if r[0] == latest]
    # Different versions can rescale prices. Compare normalized paths rather
    # than mixing prices or treating consistent corporate-action scales as conflicts.
    normalized = [[p/r[3][0] for p in r[3]] for r in choices]
    if any(any(abs(a-b) > Decimal('0.00000001') for a, b in zip(path, normalized[0])) for path in normalized[1:]):
        return {'status': 'conflicting_data'}
    _, source_hash, version, values, source = sorted(choices, key=lambda r: (r[1], r[4].get('observation_hash', '')))[0]
    changes = [(p/values[0]-1)*100 for p in values]
    peak, drawdown = values[0], Decimal(0)
    for p in values:
        peak = max(peak, p)
        drawdown = min(drawdown, (p/peak-1)*100)
    return {'status': 'observed', 'change_pct': str(changes[-1]),
        'worst_close_change_pct': str(min(changes)), 'max_close_drawdown_pct': str(drawdown),
        'source_hash': source_hash, 'input_cutoff_at': source.get('input_cutoff_at'),
        'observation_hash': source.get('observation_hash'),
        'observation_cutoff_at': None if source.get('published_source_id') else latest.isoformat(),
        'available_at': latest.isoformat(),
        'published_source_id': source.get('published_source_id'),
        'adjustment_version': version}


def observe_shadow_report(report, windows, *, as_of, verified_calendar=None, observed_by=None):
    stamp = _observation_cutoff(as_of, observed_by)
    return _observe(report, _available_windows(windows, stamp), stamp, _verified_sessions(verified_calendar))


def _observe(report, windows, stamp, verified):
    validate_brief(report)
    if report['schema_version'] not in SHADOW_SCHEMAS:
        raise ValueError('shadow_followup_requires_v6')
    as_of = stamp.date().isoformat()
    anchor = report['target_session_date']
    anchor_close = session_time(anchor, 15)
    published = report.get('published_at')
    basis, registration_issue = rank_study_basis(report)
    blocked = None
    if not published:
        blocked = 'unpublished'
    elif aware(published) >= anchor_close:
        blocked = 'published_after_anchor_close'
    elif aware(published) > stamp:
        blocked = 'report_not_yet_available'
    elif registration_issue:
        blocked = registration_issue
    elif basis == 'historical_replay' and report.get('historical_run') is True:
        blocked = 'historical_run'
    elif basis == 'historical_replay' and aware(published) >= session_time(anchor, 9, 30):
        blocked = 'published_outside_premarket'
    usable = windows
    pending_status = 'calendar_incomplete'
    if basis == 'prospective':
        research = [w for w in usable if w['mode'] == 'research']
        if usable and not research:
            pending_status = 'missing_research_evidence'
        usable = research
    days, complete = _calendar(usable, anchor, as_of, verified) if not blocked else ([], False)
    if complete or as_of <= anchor:
        pending_status = 'not_matured'
    groups = report['shadow_analysis']['rankings']
    identities = set(report['shadow_analysis']['actual_watch_ids'])
    for group in groups.values():
        for method in METHODS:
            identities.update(group[method])
    records = []
    for horizon in HORIZONS:
        target = days[horizon-1] if len(days) >= horizon else None
        path_dates = [anchor, *days[:horizon]]
        matured = target is not None and session_time(target, 15) <= stamp
        waiting = 'calendar_incomplete' if verified is not None and not target else pending_status
        for identity in sorted(identities):
            row = {'security_id': identity, 'horizon': horizon, 'anchor_date': anchor, 'target_date': target,
                'status': blocked or ('not_matured' if target and not matured else waiting),
                'change_pct': None, 'worst_close_change_pct': None, 'max_close_drawdown_pct': None,
                'industry_relative_status': 'unavailable_no_independent_sector_series',
                'industry_excess_pct': None}
            if not blocked and matured:
                row.update(_price_path(identity, path_dates, usable) or {'status': 'missing_data'})
            records.append(row)
    return {'report_id': report.get('report_id'), 'report_date': report['report_date'],
        'on_target_session': report.get('is_trading_day') is True and report['report_date'] == anchor,
        'report_hash': digest(report), 'anchor_date': anchor, 'published_at': published,
        'market_state': report['market_state']['state'], 'rankings': groups, 'sample_basis': basis,
        'rank_depths': report.get('shadow_rank_depths') or frozen_rank_depths(groups),
        'actual_watch_ids': report['shadow_analysis']['actual_watch_ids'], 'records': records,
        'excluded_reason': blocked, 'analysis_status': report['shadow_analysis']['status']}


def compare_shadow_reports(reports, windows, *, as_of, verified_calendar=None, observed_by=None):
    stamp = _observation_cutoff(as_of, observed_by)
    windows = _available_windows(windows, stamp)
    verified = _verified_sessions(verified_calendar)
    anchors, excluded, seen = [], [], set()
    inspected = [_observe(report, windows, stamp, verified) for report in reports]
    registered = defaultdict(set)
    for row in inspected:
        if row['sample_basis'] == 'prospective' and not row['excluded_reason']:
            registered[row['anchor_date']].add(row['report_id'] or row['report_hash'])
    # A holiday edition aimed at the next session must not displace its natural
    # session-day edition. Inside the same study retain the first publication.
    for result in sorted(inspected, key=lambda r: (r['anchor_date'], r['sample_basis'] != 'prospective', not r['on_target_session'],
                                                    aware(r['published_at']) if r['published_at'] else stamp, r['report_hash'])):
        key = result['anchor_date']
        reason = result['excluded_reason']
        if not reason and len(registered[key]) > 1:
            reason = 'conflicting_editions'
        if not reason and key in seen:
            reason = 'duplicate_target_session'
        if reason:
            excluded.append({'report_id': result['report_id'], 'anchor_date': key,
                             'sample_basis': result['sample_basis'], 'reason': reason})
        else:
            seen.add(key)
            anchors.append(result)
    stability, previous = [], None
    for anchor in anchors:
        ids = set(anchor['actual_watch_ids'])
        if previous is not None:
            union = ids | previous
            stability.append({'anchor_date': anchor['anchor_date'], 'retained_count': len(ids & previous),
                'added_count': len(ids-previous), 'removed_count': len(previous-ids),
                'jaccard': str(Decimal(len(ids & previous))/len(union)) if union else None})
        previous = ids
    summary = summarize_rank_depths(anchors, exact_depth=True)
    def status(basis):
        return ('observed' if any(g['sample_basis'] == basis and g['included_anchors'] for g in summary)
                else 'insufficient_evidence')
    return {'schema_version': 'premarket-shadow-followup-v2', 'as_of': as_of, 'rank_depth_version': RANK_DEPTH_VERSION,
        'observed_by': stamp.isoformat(), 'verified_calendar_hash': digest(verified_calendar) if verified is not None else None,
        'mode': 'research' if windows and all(w['mode'] == 'research' for w in windows) else 'offline_or_no_evidence',
        'measure': 'post_publication_anchor_close_changes_not_executable_returns',
        'status': status('prospective'), 'prospective_status': status('prospective'),
        'historical_replay_status': status('historical_replay'),
        'anchors': anchors, 'excluded_reports': excluded, 'rank_depth_groups': summary,
        'groups': summarize_rank_depths(anchors, exact_depth=False), 'watchlist_stability': stability,
        'evidence_hashes': sorted({w['source_hash'] for w in windows}), 'ranking_change_allowed': False,
        'conclusion': 'evidence_insufficient_for_promotion',
        'limitations': ['每档只汇总同形态、足额且三种方法均有完整后续收盘路径的日期，任一缺失均整组排除',
            '旧报告的前一、前三和前五单列历史回放，原最多五只的描述保留在 groups', '未建模交易成本或成交可行性，不是账户收益',
            '仅检验原观察池，不能识别池外机会；行业独立价格序列尚未取得',
            '重叠观察周期不构成独立试验；无有效性自动晋级或胜率校准'],
        'network_requests': 0, 'model_calls': 0}
