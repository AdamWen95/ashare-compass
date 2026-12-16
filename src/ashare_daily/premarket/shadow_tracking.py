"""Bounded local follow-up attached to the existing job, after publication."""
import hashlib
from pathlib import Path

from ..operations.daily import atomic_json, local_path
from ..sector_selection import digest
from .contracts import EXPERIMENT_SCHEMA, SHADOW_SCHEMAS, aware
from .industry_shadow_evidence import natural_edition
from .shadow_calendar import sessions
from .shadow_followup import read_followup_evidence, compare_shadow_reports

MAX_REPORTS = 20
RESEARCH_ERRORS = (ValueError, OSError, KeyError, TypeError, RuntimeError)


def archived_price_windows(reports, *, observed_by, verified_calendar=None):
    """Reuse indivisible 120-bar windows from editions validated by the archive reader.

    An archived window first becomes available here at its actual publication.
    Its price-series fingerprint identifies one adjustment version. No bar is
    spliced in from another run or from a different day of the review.
    """
    stamp = aware(observed_by)
    opened = sessions(verified_calendar) if verified_calendar is not None else None
    windows = []
    for report in reports[:MAX_REPORTS]:
        if not natural_edition(report, stamp):
            continue
        source = report['shadow_inputs']
        market_day = report['market_as_of_date']
        if (source['status'] != 'ready' or source['market_as_of_date'] != market_day
                or source['selection_id'] != report['observation_selection_id']
                or digest(source) != report['input_hashes']['shadow']):
            continue
        dates = []
        members, versions = {}, {}
        for row in source['records']:
            bars = row['bars']
            if len(bars) != 120 or row['issues'] or row['window_hash'] != digest(bars):
                continue
            sequence = [b['trade_date'] for b in bars]
            if (sequence != sorted(set(sequence)) or sequence[-1] != market_day
                    or dates and sequence != dates):
                continue
            if opened is not None:
                start, end = max(sequence[0], min(verified_calendar)), min(market_day, max(verified_calendar))
                if [d for d in sequence if start <= d <= end] != [d for d in opened if start <= d <= end]:
                    continue
            dates = sequence
            identity = row['security_id']
            members[identity] = {'issues': [], 'rows': {b['trade_date']: b for b in bars}}
            versions[identity] = 'frozen-120-sha256:' + row['window_hash']
        if members:
            hashes = source['source_hashes']
            windows.append({'source_hash': hashes['inputs'], 'observation_hash': hashes['observation'],
                            'published_source_id': report['report_id'], 'observed_at': report['published_at'],
                            'mode': 'research', 'dates': dates,
                            'members': members, 'adjustment_versions': versions})
    return windows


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


def track_shadow_history(project, archives, prepared, directory, *, as_of, verified_calendar=None, observed_by=None,
                         sector_config=None):
    all_reports = [a['report'] for a in archives if a['report']['schema_version'] in SHADOW_SCHEMAS]
    reports = all_reports[:MAX_REPORTS]
    exclusions = []
    if observed_by is not None and verified_calendar is not None:
        from .quote_review import unique_editions
        registered, exclusions = unique_editions(all_reports, verified_calendar, observed_by)
        historical = [r for r in all_reports if r['schema_version'] != EXPERIMENT_SCHEMA]
        reports = [*reversed(registered), *historical][:MAX_REPORTS]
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
    if observed_by is not None:
        # Keep the current source's original timestamps and adjustment IDs.
        current_hashes = {w['source_hash'] for w in windows}
        previous = archived_price_windows(reports, observed_by=observed_by, verified_calendar=verified_calendar)
        windows.extend(w for w in previous if w['source_hash'] not in current_hashes)
    result = compare_shadow_reports(reports, windows, as_of=as_of, verified_calendar=verified_calendar, observed_by=observed_by)
    result['excluded_reports'].extend(exclusions)
    if archives:
        owner = archives[0]['report']
        result.update(owner_report_id=owner['report_id'], owner_run_id=owner['run_id'])
    result.update(history_limit=MAX_REPORTS, evidence_scope='current_and_published_frozen_windows',
                  evidence_issue=issue, collection_expanded=False)
    if verified_calendar is not None and observed_by is not None and sector_config is not None:
        from .quote_review_evidence import published_quote_review
        try:
            # Resolve holidays, corrections and duplicated session dates before
            # limiting the number of signal dates in the cross-sectional review.
            result['quote_review'] = published_quote_review(project, sector_config, all_reports,
                calendar=verified_calendar, observed_by=observed_by)
        except RESEARCH_ERRORS as exc:
            result['quote_review'] = {'status': 'unavailable', 'error_type': type(exc).__name__}
    atomic_json(Path(directory)/'shadow_followup.json', result)
    return {'status': result['status'], 'reports': len(reports), 'evidence_issue': issue,
            'quote_review_status': result.get('quote_review', {}).get('status', 'unavailable'),
            'artifact': 'shadow_followup.json', 'ranking_change_allowed': False,
            'sha256': hashlib.sha256((Path(directory)/'shadow_followup.json').read_bytes()).hexdigest()}


def record_followups(project, archives, prepared, directory, published, *, calendar, as_of, record, sector_config=None):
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
                                       verified_calendar=calendar, observed_by=as_of, sector_config=sector_config)
        record['shadow_followup'] = tracked
        record['module_statuses']['shadow_followup'] = tracked['status']
        record['module_statuses']['quote_review'] = tracked['quote_review_status']
    except RESEARCH_ERRORS as exc:
        failed('shadow_followup', exc)
    try:
        study = compare_industry_reports(history, calendar=calendar, as_of=as_of)
        study.update(owner_report_id=current['report_id'], owner_run_id=current['run_id'])
        artifact = 'industry_shadow_followup.json'
        atomic_json(Path(directory)/artifact, study)
        record['industry_shadow_followup'] = {'artifact': artifact, 'status': study['status'], 'ranking_change_allowed': False,
            'sha256': hashlib.sha256((Path(directory)/artifact).read_bytes()).hexdigest()}
        record['module_statuses']['industry_shadow_followup'] = study['status']
    except RESEARCH_ERRORS as exc:
        failed('industry_shadow_followup', exc)
