"""Bounded local follow-up attached to the existing job, after publication."""
import hashlib
from pathlib import Path

from ..operations.daily import atomic_json, local_path
from .contracts import SHADOW_SCHEMAS
from .shadow_followup import read_followup_evidence, compare_shadow_reports

MAX_REPORTS = 20
RESEARCH_ERRORS = (ValueError, OSError, KeyError, TypeError, RuntimeError)


def prepare_industry_experiment(project, sector_config, schedule, prepared, archives, *, calendar, as_of):
    from .industry_shadow import build_industry_shadow, unavailable_industry_shadow, validate_industry_shadow
    selection = prepared['preselection']
    try:
        value = build_industry_shadow(project, sector_config, schedule, prepared, archives, calendar=calendar, as_of=as_of)
        validate_industry_shadow(value, market_day=schedule['market_as_of_date'], target_day=schedule['target_session_date'],
                                 selection_id=selection.get('selection_id'), formal_directions=selection.get('directions', []))
        return value
    except RESEARCH_ERRORS:
        return unavailable_industry_shadow(schedule, selection.get('selection_id'), 'industry_evidence_invalid', as_of=as_of)


def track_shadow_history(project, archives, prepared, directory, *, as_of, verified_calendar=None, observed_by=None):
    reports = [a['report'] for a in archives if a['report']['schema_version'] in SHADOW_SCHEMAS][:MAX_REPORTS]
    source = prepared.get('source_paths', {}).get('observation')
    windows = []
    issue = None
    if source and reports:
        path = Path(source)
        if not path.is_absolute():
            path = local_path(project, source)
        if not path.resolve().is_relative_to(Path(project).resolve()):
            raise ValueError('shadow_tracking_source_outside_project')
        try:
            windows = read_followup_evidence([path])
        except (ValueError, KeyError, TypeError, OSError) as exc:
            issue = '冻结后续历史不可用：' + type(exc).__name__
    result = compare_shadow_reports(reports, windows, as_of=as_of, verified_calendar=verified_calendar, observed_by=observed_by)
    result.update(history_limit=MAX_REPORTS, evidence_scope='current_run_frozen_history_only',
                  evidence_issue=issue, collection_expanded=False)
    atomic_json(Path(directory)/'shadow_followup.json', result)
    return {'status': result['status'], 'reports': len(reports), 'evidence_issue': issue,
            'artifact': 'shadow_followup.json', 'ranking_change_allowed': False,
            'sha256': hashlib.sha256((Path(directory)/'shadow_followup.json').read_bytes()).hexdigest()}


def record_followups(project, archives, prepared, directory, published, *, calendar, as_of, record):
    from .archive import read_published_report
    from .industry_shadow_followup import compare_industry_reports
    def failed(stage, error):
        record['module_statuses'][stage] = 'unavailable'
        record.setdefault('errors', []).append({'stage': stage, 'type': type(error).__name__})

    # Only the actual committed edition has an archive identity and publication timestamp.
    try:
        current = read_published_report(project/'outputs', published['directory'])
        history = [{'report': current}, *archives]
    except RESEARCH_ERRORS as exc:
        failed('shadow_followup', exc)
        failed('industry_shadow_followup', exc)
        return
    try:
        tracked = track_shadow_history(project, history, prepared, directory, as_of=as_of.date().isoformat(),
                                       verified_calendar=calendar, observed_by=as_of)
        record['shadow_followup'] = tracked
        record['module_statuses']['shadow_followup'] = tracked['status']
    except RESEARCH_ERRORS as exc:
        failed('shadow_followup', exc)
    try:
        study = compare_industry_reports(history, calendar=calendar, as_of=as_of)
        artifact = 'industry_shadow_followup.json'
        atomic_json(Path(directory)/artifact, study)
        record['industry_shadow_followup'] = {'artifact': artifact, 'status': study['status'], 'ranking_change_allowed': False,
            'sha256': hashlib.sha256((Path(directory)/artifact).read_bytes()).hexdigest()}
        record['module_statuses']['industry_shadow_followup'] = study['status']
    except RESEARCH_ERRORS as exc:
        failed('industry_shadow_followup', exc)
