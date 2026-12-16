"""Read bounded, source-bound cross-sections for the optional morning review."""
from datetime import datetime
from time import monotonic

from ..sector_pipeline import load_config, read_selection_packet
from ..sector_selection import quote_issues
from .contracts import EXPERIMENT_SCHEMA, SHANGHAI, aware, decimal
from .industry_shadow_evidence import verify_cross_section
from .quote_review import SessionQuotes, calculate_review, unique_editions
from .quote_sample import quote_sample
from .selection import _market_quotes, _ordinary_members
from .shadow_calendar import session_time, sessions

MAX_READ_SECONDS = 60


def closing_prices(row, day, cutoff):
    """The archived Sina snapshot preserves the opening and high/low as raw fields."""
    if (row.get('provider') != 'sina' or row.get('normalization_version') != 'sina-dated-light-quote-v2'
            or row.get('after_close') is not True or row.get('date_verified') is not True
            or row.get('percentage_basis') != 'source_reference_price' or quote_issues(row, day)):
        return None
    fields = row.get('source_fields')
    if not isinstance(fields, list) or not 32 <= len(fields) <= 40 or fields[30] != day:
        return None
    try:
        stamp = datetime.fromisoformat(day + 'T' + fields[31]).replace(tzinfo=SHANGHAI)
        fetched = aware(row['fetched_at'])
        if (stamp != aware(row['quote_at']) or not stamp <= fetched <= cutoff
                or fetched < session_time(day, 15, 30)):
            return None
        opening, reference, close, high, low = (decimal(x, positive=True) for x in fields[1:6])
        if (not low <= opening <= high or not low <= close <= high
                or decimal(row['close']) != close or decimal(row['reference_price']) != reference
                or decimal(fields[8], positive=True) != row['volume_shares']
                or decimal(fields[9], positive=True) != decimal(row['amount_cny'])):
            return None
    except (KeyError, ValueError, TypeError):
        return None
    return opening, close, reference


def read_session(project, config, report):
    """The actual report binds the exact selection, quote batch and memberships."""
    day = report['market_as_of_date']
    sid = report['observation_selection_id']
    section = report['industry_shadow'].get('cross_section')
    if not section:
        raise ValueError('missing_section')
    verify_cross_section(section, market_day=day, selection_id=sid, as_of=aware(report['generated_at']))
    selection, _, data = read_selection_packet(project, config, sid)
    quote_packet = data['quotes']
    cutoff = aware(selection['cutoff_at'])
    if (selection['target_date'] != day or selection['content_hash'] != section['selection_hash']
            or selection.get('selection_verified') is not True or selection.get('observation_only') is not True
            or selection['evidence_hashes'] != section['source_hashes']
            or selection['universe_content_hash'] != section['universe_hash']
            or cutoff != aware(section['cutoff_at']) or quote_packet['target_date'] != day
            or quote_packet['provider'] != 'sina' or quote_packet.get('provenance_mode') != 'online'
            or quote_packet.get('verification_kind') != 'live_network' or not quote_packet.get('evidence')
            or aware(quote_packet['fetched_at']) > cutoff):
        raise ValueError('unverified_source')
    excluded = {row['security_id'] for row in selection['research_coverage'].get('unclassified_members', [])}
    members = _ordinary_members(data['universe'], excluded)
    excluded_quotes, active = quote_sample(data['universe'], quote_packet['rows'], day, calendar=data['calendar'])
    no_history = {m['security_id'] for m in excluded_quotes.values() if m['discovery_classification'] == 'ordinary_a'}
    eligible = {i: m for i, m in members.items() if i not in no_history}
    valid, baseline, _, _ = _market_quotes(selection, {'universe': data['universe'], 'quotes': {'rows': active}},
                                          eligible, allow_partial=True)
    prices = {i: price for i, row in valid.items() if (price := closing_prices(row, day, cutoff)) is not None}
    if not prices:
        raise ValueError('no_traded_prices')
    industries = {}
    for sector in selection['sectors']:
        key = sector['sector_id']
        ids = sector['member_security_ids']
        if (sector.get('membership_complete') is not True or key not in section['sectors']
                or len(set(ids)) != len(ids) or not set(ids) <= members.keys()):
            continue
        industries[key] = [i for i in ids if i not in no_history]
    provenance = {'market_date': day, 'report_id': report['report_id'], 'published_at': report['published_at'],
                  'source_edition': 'trading_day' if report['is_trading_day'] else 'holiday_prices_only',
                  'selection_id': sid, 'selection_hash': selection['content_hash'], 'cutoff_at': cutoff.isoformat(),
                  'quote_hash': selection['evidence_hashes']['quotes'], 'quote_fetched_at': quote_packet['fetched_at'],
                  'membership_hash': selection['evidence_hashes']['memberships'],
                  'verified_ordinary_count': len(members), 'no_history_count': len(no_history),
                  'quote_eligible_count': len(eligible), 'halted_count': baseline['halted_count'],
                  'excluded_count': len(eligible) - baseline['halted_count'] - len(prices), 'traded_count': len(prices)}
    return SessionQuotes(prices, industries, provenance)


def _holiday_prices(reports, calendar, stamp):
    """A Saturday edition may be the first to contain Friday's closing prices."""
    today = stamp.date().isoformat()
    if calendar.get(today) is not False:
        return None
    opened = sessions(calendar)
    before = [d for d in opened if d < today]
    after = [d for d in opened if d > today]
    if not before or not after:
        return None
    compatible = {}
    for row in reports:
        if (row.get('schema_version') != EXPERIMENT_SCHEMA or row.get('purpose') != 'production'
                or row.get('report_date') != today or row.get('is_trading_day') is not False
                or row.get('forced_run') is not False or row.get('historical_run') is not False
                or row.get('trigger_kind') != 'scheduled' or not row.get('run_id') or not row.get('task_identity')
                or row.get('target_session_date') != after[0] or row.get('market_as_of_date') != before[-1]):
            continue
        published = aware(row['published_at'])
        generated = aware(row['generated_at'])
        if (generated.date() == stamp.date() and published.date() == stamp.date()
                and max(generated, aware(row['publication_due_at'])) <= published <= stamp):
            compatible[row['report_id']] = row
    return next(iter(compatible.values())) if len(compatible) == 1 else None


def published_quote_review(project, sector_config, reports, *, calendar, observed_by):
    """Bound work to one packet per natural edition. A bad day stays a dated gap."""
    config = load_config(project, sector_config)
    eligible, _ = unique_editions(reports, calendar, observed_by)
    holiday = _holiday_prices(reports, calendar, aware(observed_by))
    if eligible and holiday:
        eligible.append(holiday)  # Pricing only. calculate_review independently admits signal editions.
    quotes, issues = {}, []
    deadline = monotonic() + MAX_READ_SECONDS
    for report in reversed(eligible):
        day = report['market_as_of_date']
        if monotonic() >= deadline:
            issues.append({'date': day, 'status': 'read_budget_exhausted'})
            continue
        try:
            quotes[day] = read_session(project, config, report)
        except (ValueError, TypeError, OSError, KeyError, AttributeError, ArithmeticError) as exc:
            reason = str(exc) if str(exc) in {'missing_section', 'unverified_source', 'no_traded_prices'} else 'archive_unverified'
            issues.append({'date': day, 'status': reason, 'error_type': type(exc).__name__})
    result = calculate_review(reports, quotes, calendar=calendar, observed_by=observed_by)
    result['source_issues'] = issues
    return result
