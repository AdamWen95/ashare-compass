"""Freeze one-, two- and three-session industry research rules alongside the daily brief."""
from __future__ import annotations

from ..sector_pipeline import load_config
from ..sector_selection import digest
from .contracts import EXPERIMENT_SCHEMA, aware
from .industry_shadow_evidence import natural_edition, read_cross_section, verify_cross_section
from .quote_sample import VERSION as QUOTE_SAMPLE_VERSION
from .selection import PARAMETERS
from .shadow_calendar import sessions

VERSION = 'premarket-industry-persistence-v1'
DIRECTION_FIELDS = ('name', 'rank', 'mean_change_pct', 'advancing_fraction', 'member_count')
ISSUE_LABELS = {
    'missing_session': '缺少该交易日已发布的冻结截面',
    'missing_snapshot': '该期没有可读取的冻结行业截面',
    'conflicting_snapshots': '同一行情日有不同的已发布截面',
    'after_cutoff': '来源观察时间与发报截点不符',
    'invalid_snapshot': '冻结行业截面未通过来源或完整性核验',
    'unverified_selection': '该期行业或沪深样本未通过原规则核验',
    'incomparable_method': '行业分类或相对强弱规则版本不同',
    'calendar_incomplete': '已核验日历不足以覆盖连续交易日',
    'industry_data_incomplete': '部分行业缺少可比资料',
    'observed_sample': '资料仅覆盖已核验的沪深样本',
    'historical_reconstruction': '补跑时点的资料不能作为盘前观察依据',
    'formal_directions_mismatch': '行业截面与本期正式方向不一致',
    'industry_evidence_invalid': '行业旁路资料未通过审核',
}


def _evidence(day, section, *, report_id=None):
    sectors = section['sectors']
    ranked = sorted((row['rank'], sid) for sid, row in sectors.items() if row['rank'] is not None)
    return {'market_as_of_date': day, 'report_id': report_id, 'status': 'verified',
            'selection_id': section['selection_id'], 'selection_hash': section['selection_hash'],
            'cross_section_hash': section['content_hash'], 'cutoff_at': section['cutoff_at'],
            'method_hash': section['method_hash'], 'coverage_scope': section['coverage_scope'],
            'market_sample_count': section['market']['sample_count'], 'sector_ids': sorted(sectors),
            'ranked_ids': [sid for _, sid in ranked],
            'unknown_ids': sorted(sid for sid, row in sectors.items() if row['unknown'])}


def _gap(day, reason):
    return {'market_as_of_date': day, 'status': 'unavailable', 'issue': reason}


def _history_section(project, config, day, edition, archives, as_of, current):
    relevant = [item['report'] for item in archives if item['report'].get('market_as_of_date') == day
                and item['report'].get('target_session_date') == edition
                and natural_edition(item['report'], as_of, allow_legacy_source=True)]
    if not relevant:
        return _gap(day, 'missing_session')
    # Align with the follow-up's unique scheduled edition per target session.
    # Two reports can share selection inputs but freeze different availability.
    ids = {(r['report_id'], r.get('observation_selection_id')) for r in relevant}
    if len(ids) != 1:
        return _gap(day, 'conflicting_snapshots')
    report = min(relevant, key=lambda r: (aware(r['published_at']), r['report_id']))
    published = aware(report['published_at'])
    selection_id = report.get('observation_selection_id')
    try:
        previous = report.get('industry_shadow')
        if report.get('schema_version') == EXPERIMENT_SCHEMA:
            validate_industry_shadow(previous, market_day=day, target_day=edition,
                                     selection_id=selection_id, formal_directions=report['directions'])
            if aware(previous['as_of']) > aware(report['generated_at']):
                raise ValueError('after_cutoff')
            section = previous['cross_section']
            if section is None:
                # An explicit gap frozen at publication cannot become a stronger
                # historical signal after the underlying archive is restored/rebuilt.
                return _gap(day, previous['groups']['1d']['issues'][0])
        else:
            section = read_cross_section(project, config, selection_id, day, published)
        evidence = _evidence(day, section, report_id=report['report_id'])
    except (ValueError, TypeError, KeyError) as error:
        return _gap(day, str(error) if str(error) in ISSUE_LABELS else 'invalid_snapshot')
    # A method transition can be bridged for a new signal only. Retain the
    # published ranks and hashes separately from the explicitly dated replay.
    if (current and current['method'].get('quote_sample_version') == QUOTE_SAMPLE_VERSION
            and 'quote_sample_version' not in section['method']
            and {**section['method'], 'quote_sample_version': QUOTE_SAMPLE_VERSION} == current['method']):
        try:
            projected = read_cross_section(project, config, selection_id, day, published, projection_source=section)
            if projected['method_hash'] == current['method_hash']:
                evidence['sample_projection'] = {
                    **_evidence(day, projected, report_id=report['report_id']),
                    'quote_sample_version': QUOTE_SAMPLE_VERSION, 'projected_at': as_of.isoformat(),
                    'source_published_at': published.isoformat(),
                    'source_cross_section_hash': section['content_hash'], 'source_selection_hash': section['selection_hash']}
        except (ValueError, TypeError, KeyError, OSError, RuntimeError):
            # Keep the validated older method so _groups records incomparable_method.
            evidence['projection_issue'] = 'incomparable_method'
    return evidence


def _groups(dates, evidence, section):
    by_day = {item['market_as_of_date']: item for item in evidence}
    result = {}
    for width in (1, 2, 3):
        days = dates[-width:]
        items = [by_day[day].get('sample_projection', by_day[day]) for day in days]
        blockers = {item['issue'] for item in items if item['status'] != 'verified'}
        if len(days) < width:
            blockers.add('calendar_incomplete')
        if len({item['method_hash'] for item in items if item['status'] == 'verified'}) > 1:
            blockers.add('incomparable_method')
        group = {'status': 'unavailable', 'sessions': days, 'issues': sorted(blockers), 'directions': []}
        projected = [day for day in days if 'sample_projection' in by_day[day]]
        if projected:
            group['projected_sessions'] = projected
        result[str(width)+'d'] = group
        if blockers:
            continue
        issues = set()
        if any(item['coverage_scope'] == 'observed_sample' for item in items):
            issues.add('observed_sample')
        ranked = items[-1]['ranked_ids']
        eligible = set(ranked)
        for item in items:
            if item['unknown_ids'] or not set(ranked) <= set(item['sector_ids']):
                issues.add('industry_data_incomplete')
            eligible.intersection_update(item['ranked_ids'])
        selected = [sid for sid in ranked if sid in eligible][:PARAMETERS['sector_limit']]
        group.update(status='partial' if issues else 'ready', issues=sorted(issues), directions=[
            {'sector_id': sid, **{key: section['sectors'][sid][key] for key in DIRECTION_FIELDS}} for sid in selected])
    return result


def _status(groups):
    statuses = {group['status'] for group in groups.values()}
    return statuses.pop() if len(statuses) == 1 else 'partial'


def _envelope(schedule, selection_id, as_of):
    return {'version': VERSION, 'market_as_of_date': schedule['market_as_of_date'],
            'target_session_date': schedule['target_session_date'], 'selection_id': selection_id,
            'as_of': aware(as_of).isoformat(), 'network_requests': 0, 'model_calls': 0,
            'ranking_change_allowed': False}


def unavailable_industry_shadow(schedule, selection_id, reason, *, as_of):
    return {**_envelope(schedule, selection_id, as_of), 'status': 'unavailable', 'evidence': [],
            'cross_section': None, 'calendar_hash': None, 'groups': {str(width)+'d': {
                'status': 'unavailable', 'sessions': [], 'issues': [reason], 'directions': []} for width in (1, 2, 3)}}


def build_industry_shadow(project, sector_config_path, schedule, prepared, archives, *, calendar, as_of):
    """Use the current observation and at most two previously published cross-sections."""
    day = schedule['market_as_of_date']
    preselection = prepared.get('preselection', {})
    selection_id = preselection.get('selection_id')
    stamp = aware(as_of)
    if schedule.get('historical_run'):
        return unavailable_industry_shadow(schedule, selection_id, 'historical_reconstruction', as_of=stamp)
    try:
        opened = sessions(calendar)
        index = opened.index(day)
        if opened[index+1:index+2] != [schedule['target_session_date']]:
            raise ValueError('calendar_incomplete')
    except (ValueError, TypeError):
        return unavailable_industry_shadow(schedule, selection_id, 'calendar_incomplete', as_of=stamp)
    dates = opened[max(0, index-2):index+1]
    result = _envelope(schedule, selection_id, stamp)
    config = load_config(project, sector_config_path)
    current = None
    try:
        if prepared.get('selection_id', selection_id) != selection_id:
            raise ValueError('invalid_snapshot')
        section = read_cross_section(project, config, selection_id, day, stamp)
        inputs = _evidence(day, section)
        formal = [s['sector_id'] for s in preselection.get('directions', [])]
        if inputs['ranked_ids'][:PARAMETERS['sector_limit']] != formal:
            raise ValueError('formal_directions_mismatch')
        # A second version of today's trading edition cannot silently replace the first.
        if any(item['report'].get('market_as_of_date') == day
               and item['report'].get('target_session_date') == schedule['target_session_date']
               and natural_edition(item['report'], stamp, allow_legacy_source=True)
               and item['report'].get('observation_selection_id') != selection_id for item in archives):
            raise ValueError('conflicting_snapshots')
        current = section
    except (KeyError, ValueError, TypeError) as error:
        inputs = _gap(day, str(error) if str(error) in ISSUE_LABELS else 'invalid_snapshot')
    history = [_history_section(project, config, old, following, archives, stamp, current)
               for old, following in zip(dates, dates[1:])]
    evidence = [*history, inputs]
    groups = _groups(dates, evidence, current)
    return {**result, 'status': _status(groups), 'calendar_hash': digest(calendar), 'evidence': evidence,
            'cross_section': current, 'groups': groups}


def validate_industry_shadow(value, *, market_day, target_day, selection_id, formal_directions=None):
    if (not isinstance(value, dict) or value.get('version') != VERSION or value.get('market_as_of_date') != market_day
            or value.get('target_session_date') != target_day or value.get('selection_id') != selection_id
            or value.get('ranking_change_allowed') is not False
            or any(type(value.get(k)) is not int or value[k] != 0 for k in ('network_requests', 'model_calls'))):
        raise ValueError('industry_shadow_report_binding_invalid')
    stamp = aware(value['as_of'])
    groups = value['groups']
    if (not isinstance(groups, dict) or set(groups) != {'1d', '2d', '3d'}
            or any(not isinstance(g, dict) for g in groups.values()) or value['status'] != _status(groups)):
        raise ValueError('industry_shadow_groups_invalid')
    section = value.get('cross_section')
    evidence = value['evidence']
    if not isinstance(evidence, list) or any(not isinstance(item, dict) for item in evidence):
        raise ValueError('industry_shadow_evidence_invalid')
    if not evidence:
        if (section is not None or value.get('calendar_hash') is not None or any(group['status'] != 'unavailable'
                or group['sessions'] or group['directions'] or not group['issues'] for group in groups.values())):
            raise ValueError('industry_shadow_missing_inputs_invalid')
        return
    dates = [r['market_as_of_date'] for r in evidence]
    if not 1 <= len(dates) <= 3 or dates != sorted(set(dates)) or dates[-1] != market_day:
        raise ValueError('industry_shadow_evidence_dates_invalid')
    for item in evidence:
        if 'sample_projection' in item:
            projected = item['sample_projection']
            if (not isinstance(projected, dict) or not section or item is evidence[-1]
                    or item.get('status') != 'verified' or projected.get('status') != 'verified'
                    or section['method'].get('quote_sample_version') != QUOTE_SAMPLE_VERSION
                    or projected.get('quote_sample_version') != QUOTE_SAMPLE_VERSION
                    or projected.get('method_hash') != section['method_hash']
                    or projected.get('source_cross_section_hash') != item['cross_section_hash']
                    or projected.get('source_selection_hash') != item['selection_hash']
                    or aware(projected.get('projected_at')) != stamp
                    or not aware(item['cutoff_at']) <= aware(projected.get('source_published_at')) <= stamp
                    or any(projected.get(key) != item[key] for key in
                           ('market_as_of_date', 'report_id', 'cutoff_at', 'sector_ids'))
                    or len(projected['ranked_ids']) != len(set(projected['ranked_ids']))
                    or not set(projected['ranked_ids']) <= set(item['sector_ids'])):
                raise ValueError('industry_shadow_projection_binding_invalid')
        if item.get('status') == 'verified':
            if aware(item['cutoff_at']) > stamp or len(item['ranked_ids']) != len(set(item['ranked_ids'])):
                raise ValueError('industry_shadow_evidence_invalid')
        elif item.get('status') != 'unavailable' or not item.get('issue'):
            raise ValueError('industry_shadow_evidence_invalid')
    if section is not None:
        verify_cross_section(section, market_day=market_day, selection_id=selection_id, as_of=stamp)
        if _evidence(market_day, section) != evidence[-1]:
            raise ValueError('industry_shadow_snapshot_binding_invalid')
        formal = [s['sector_id'] for s in (formal_directions or []) if s.get('kind') in {'industry', 'relative_strength'}]
        if formal_directions is not None and formal != evidence[-1]['ranked_ids'][:PARAMETERS['sector_limit']]:
            raise ValueError('industry_shadow_formal_directions_mismatch')
    elif evidence[-1]['status'] == 'verified':
        raise ValueError('industry_shadow_current_snapshot_missing')
    if groups != _groups(dates, evidence, section):
        raise ValueError('industry_shadow_rule_replay_mismatch')
