"""Read one content-addressed industry cross-section identified by a premarket edition."""
from __future__ import annotations

import json
from pathlib import Path
import re

from ..sector_pipeline import selection_directory
from ..sector_selection import digest, verify_selection
from .archive import _safe
from .contracts import EXPERIMENT_SCHEMA, aware, decimal
from .quote_sample import VERSION as QUOTE_SAMPLE_VERSION
from .selection import PARAMETERS, RULE_VERSION
from .shadow_calendar import session_time


def natural_edition(report, as_of, *, allow_legacy_source=False):
    # Old editions did not record the trigger. Their bound inputs can establish a past
    # signal-day fact, but they are never counted as prospective experiment anchors.
    trigger = report.get('trigger_kind')
    target = report.get('target_session_date')
    legacy = allow_legacy_source and report.get('schema_version') != EXPERIMENT_SCHEMA
    if (report.get('purpose') != 'production' or report.get('historical_run') is not False
            or report.get('is_trading_day') is not True or report.get('report_date') != target
            or trigger != 'scheduled' and not (legacy and trigger is None)
            or report.get('forced_run') is not False and not (legacy and 'forced_run' not in report)
            or not report.get('run_id') or not report.get('task_identity')):
        return False
    try:
        published = aware(report.get('published_at'))
        generated = aware(report.get('generated_at'))
        return (published.date().isoformat() == target and published <= as_of
                and generated.date() == published.date()
                and max(generated, aware(report.get('publication_due_at'))) <= published
                and published < session_time(target, 9, 30))
    except (TypeError, ValueError):
        return False


def _industry_row(row):
    ids = set(row['member_security_ids'])
    halted = set(row['full_day_halted'])
    missing = {quote['security_id'] for quote in row['missing_quotes']}
    if (len(ids) != row['scope_member_count'] or len(ids) != len(row['member_security_ids'])
            or not halted.isdisjoint(missing) or not (halted | missing) <= ids):
        raise ValueError('invalid_snapshot')
    stats = row.get('relative_metrics') or {}
    count = stats.get('member_count', 0)
    observed = ids - halted - missing
    rank = row['pre_rank']
    if type(count) is not int or not 0 <= count <= len(ids):
        raise ValueError('invalid_snapshot')
    if rank is not None and (type(rank) is not int or rank < 1 or count < PARAMETERS['min_sector_members']
            or decimal(stats['excess_market_pp']) <= 0
            or decimal(stats['advancing_fraction']) < decimal(stats['market_advancing_fraction'])):
        raise ValueError('invalid_snapshot')
    membership_known = row['membership_complete'] is True
    return {'name': row['name'], 'rank': rank, 'mean_change_pct': stats.get('mean_change_pct'),
            'advancing_fraction': stats.get('advancing_fraction'), 'member_count': count,
            'scope_member_count': len(ids), 'missing_count': len(missing), 'halted_count': len(halted),
            'membership_hash': digest(sorted(ids)) if membership_known else None,
            'sample_hash': digest(sorted(observed)) if membership_known and len(observed) == count else None,
            'unknown': not membership_known or bool(ids and not stats and not row['comparison_not_applicable'])}


def _project_selection(project, config, previous):
    """Recompute only from the previous publication's frozen, source-bound inputs."""
    from ..sector_pipeline import read_selection_packet
    from ..sector_selection import evaluate
    from .selection import build_observation_selection

    old, frozen_config, source = read_selection_packet(project, config, previous['selection_id'])
    if (old['content_hash'] != previous['selection_hash'] or old['target_date'] != previous['market_as_of_date']
            or old['rule_version'] != 'premarket-relative-observation-v2' or 'quote_sample_version' in old
            or old.get('observation_only') is not True or old.get('selection_verified') is not True
            or old['evidence_hashes'] != previous['source_hashes']
            or old['universe_content_hash'] != previous['universe_hash']
            or aware(old['cutoff_at']) != aware(previous['cutoff_at'])):
        raise ValueError('projection_input_mismatch')
    strict = evaluate(source['universe'], source['catalog'], source['memberships'], source['quotes'],
        target=old['target_date'], cutoff=old['cutoff_at'], config=frozen_config, calendar=source['calendar'])[0]
    if (strict['selection_id'] != old['basis_selection_id']
            or strict['content_hash'] != old['basis_selection_content_hash']
            or strict['content_hash'] != previous['basis_selection_hash']):
        raise ValueError('projection_basis_mismatch')
    return build_observation_selection(strict, source, allow_partial=True,
        security_events=old['research_coverage'].get('security_events', []))


def _summary(project, config, selection_id):
    path = selection_directory(project, config, selection_id) / 'sector_selection.json'
    _safe(path, project)
    if path.stat().st_size > 25_000_000:
        raise ValueError('invalid_snapshot')
    with path.open('rb') as stream:
        raw = stream.read(25_000_001)
    if len(raw) > 25_000_000:
        raise ValueError('invalid_snapshot')
    return json.loads(raw)


def read_cross_section(project, config, selection_id, market_day, as_of, *, projection_source=None):
    """The verified brief (or this run) supplies the ID, never a free-form historical path.

    The relative selection was built by replaying the strict evaluation against its
    source packet. Its content hash binds every industry, rank and source hash. Reading
    this smaller hash-verified summary avoids loading the entire original quote packet daily.
    """
    if not selection_id:
        raise ValueError('missing_snapshot')
    project = Path(project).resolve()
    try:
        if projection_source is None:
            data = _summary(project, config, selection_id)
        else:
            if projection_source['selection_id'] != selection_id:
                raise ValueError('projection_input_mismatch')
            _safe(selection_directory(project, config, selection_id), project)
            data = _project_selection(project, config, projection_source)
            selection_id = data['selection_id']
        if not isinstance(data, dict):
            raise ValueError('invalid_snapshot')
        verify_selection(data)
        if (data['selection_id'] != selection_id or data['target_date'] != market_day
                or data['mode'] != 'research' or data.get('purpose', 'production') != 'production'
                or data.get('production_eligible') is False or data.get('observation_only') is not True
                or data.get('rule_version') not in {RULE_VERSION, 'premarket-relative-observation-v2'}
                or data['parameters'] != PARAMETERS):
            raise ValueError('invalid_snapshot')
        if data['selection_verified'] is not True or data.get('blockers'):
            raise ValueError('unverified_selection')
        cutoff = aware(data['cutoff_at'])
        if not session_time(market_day, 15) <= cutoff <= as_of or aware(data['universe_observed_at']) > cutoff:
            raise ValueError('after_cutoff')
        baseline = data['relative_market_baseline']
        if (baseline.get('status') != 'ready' or baseline.get('market_as_of_date') != market_day
                or baseline.get('basis') != 'equal_weight_verified_ordinary_a_daily_change'
                or not baseline['sample_count'] or baseline.get('scope') not in {'sse_szse_a', 'observed_sample'}):
            raise ValueError('unverified_selection')
        hashes = data['evidence_hashes']
        basis_hash = data['basis_selection_content_hash']
        if (set(hashes) != {'quotes', 'memberships', 'catalog', 'calendar'} or not all(
                re.fullmatch('[0-9a-f]{64}', v) for v in [*hashes.values(), data['universe_content_hash'], basis_hash])
                or data['basis_selection_id'] != 'sector-' + market_day + '-' + basis_hash[:20]):
            raise ValueError('invalid_snapshot')
        sectors = {row['sector_id']: _industry_row(row) for row in data['sectors']
                   if row['kind'] == 'industry' and row['taxonomy'] == data['taxonomy']}
        ranks = sorted((row['rank'], key) for key, row in sectors.items() if row['rank'] is not None)
        formal = [s['sector_id'] for s in data['selected_sectors']]
        if (len(sectors) != data['catalog_count'] or len(ranks) != data['preselected_count']
                or [rank for rank, _ in ranks] != list(range(1, len(ranks) + 1))
                or [key for _, key in ranks[:PARAMETERS['sector_limit']]] != formal):
            raise ValueError('invalid_snapshot')
        coverage = data.get('research_coverage') or {}
        method = {'taxonomy': data['taxonomy'], 'selection_rule': data['rule_version'],
                  'parameters': data['parameters'], 'market_basis': baseline['basis']}
        if 'quote_sample_version' in data or 'quote_sample_version' in coverage:
            if (data.get('quote_sample_version') != QUOTE_SAMPLE_VERSION
                    or coverage.get('quote_sample_version') != QUOTE_SAMPLE_VERSION):
                raise ValueError('invalid_snapshot')
            method['quote_sample_version'] = QUOTE_SAMPLE_VERSION
        section = {'market_as_of_date': market_day, 'cutoff_at': cutoff.isoformat(),
                   'selection_id': selection_id, 'selection_hash': data['content_hash'],
                   'source_hashes': hashes, 'basis_selection_hash': basis_hash, 'universe_hash': data['universe_content_hash'],
                   'method': method, 'method_hash': digest(method), 'sectors': sectors,
                   'market': {key: baseline[key] for key in ('mean_change_pct', 'advancing_fraction',
                       'sample_count', 'missing_count', 'halted_count')},
                   'coverage_scope': coverage.get('comparison_scope') or (
                       'verified_universe' if baseline['scope'] == 'sse_szse_a' else 'observed_sample'),
                   'universe_missing_count': coverage.get('missing_count', 0),
                   'unclassified_count': coverage.get('unclassified_count', 0)}
        section['content_hash'] = digest(section)
        return section
    except FileNotFoundError:
        raise ValueError('missing_snapshot') from None
    except (AttributeError, KeyError, TypeError, OSError, ValueError) as error:
        if str(error) in {'after_cutoff', 'unverified_selection', 'missing_snapshot'}:
            raise
        raise ValueError('invalid_snapshot') from error


def verify_cross_section(section, *, market_day, selection_id, as_of):
    if (not isinstance(section, dict) or section.get('market_as_of_date') != market_day
            or section.get('selection_id') != selection_id
            or not isinstance(section.get('sectors'), dict)
            or any(not isinstance(row, dict) for row in section['sectors'].values())
            or section.get('content_hash') != digest({k: v for k, v in section.items() if k != 'content_hash'})
            or section.get('method_hash') != digest(section.get('method'))
            or not isinstance(section.get('selection_hash'), str)
            or selection_id != 'sector-' + market_day + '-' + section['selection_hash'][:20]):
        raise ValueError('invalid_snapshot')
    if not session_time(market_day, 15) <= aware(section.get('cutoff_at')) <= as_of:
        raise ValueError('after_cutoff')
    return section
