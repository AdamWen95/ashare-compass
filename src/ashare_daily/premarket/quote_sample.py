"""Project verified source rows into a premarket sample without editing archived facts."""
from __future__ import annotations

from ..providers.base import SecurityIdentity, iso_date
from ..sector_selection import confirmed_full_day_halt, evaluate, number, quote_issues, symbol_of
from .shadow_calendar import sessions

VERSION = 'premarket-active-quotes-v2'
IDENTITY = ('security_id', 'code', 'exchange', 'board', 'security_type', 'metadata_verified')
LISTING_FIELDS = ('security_id', 'exchange', 'code', 'listing_date')


def _consecutive_sessions(calendar, universe, market_date):
    """Validate the frozen interval without guessing closures or fetching another calendar."""
    observed = universe['requested_date']
    if (not calendar or calendar.get('calendar_verified') is not True
            or universe.get('calendar_verified') is not True or universe.get('resolved_trade_date') != observed):
        return False
    days = calendar.get('calendar', {})
    if not isinstance(days, dict) or days.get(market_date) is not True:
        return False
    try:
        if calendar.get('provider') == 'exchange_calendars':
            # The production packet stores the target date and a hash of the
            # complete reviewed calendar, not a day for each intervening closure.
            from ..providers.exchange_calendar import _reviewed_schedule, digest
            reviewed = dict(_reviewed_schedule())
            if (calendar.get('source_raw_hash') != digest(reviewed)
                    or any(reviewed.get(day) is not opened for day, opened in days.items())):
                return False
            days = reviewed
        elif universe.get('mode') != 'offline_test':
            return False
        interval = {day: opened for day, opened in days.items() if market_date <= day <= observed}
        return sessions(interval) == [market_date, observed]
    except (ValueError, TypeError, OSError, ImportError):
        # Insufficient calendar evidence retains the missing quote in the sample.
        return False


def _listing_source(universe, member):
    """Only a verified first listing may shrink the previous-day quote universe."""
    identity = SecurityIdentity(**{key: member.get(key) for key in IDENTITY})
    provider, evidence = member.get('provider'), member.get('evidence_id')
    if (member.get('metadata_conflict') or member.get('metadata_issues')
            or member.get('listing_status') != 'listed' or member.get('newly_listed') is False
            or provider is not None and provider != identity.exchange.lower()):
        raise ValueError('premarket_first_listing_conflict')
    if not provider or not isinstance(evidence, str) or not evidence:
        return False
    if universe.get('mode') == 'offline_test':
        return True
    from ..providers.exchange_universe import normalize_sse, normalize_szse
    dataset = 'a_shares' if provider == 'szse' else 'star' if identity.board == 'star' else 'main_a'
    if (not any(s.get('provider') == provider and s.get('dataset') == dataset
                and s.get('as_of_date') == member['listing_date'] and s.get('complete') is True
                and s.get('permission_status') == 'approved' and s.get('provenance_mode') == 'online'
                and not s.get('errors') for s in universe.get('source_manifests', []))
            or not any(p.get('provider') == provider and p.get('dataset') == dataset
                and p.get('raw_sha256') == evidence.split(':')[0] for p in universe.get('page_manifest', []))):
        return False
    raw = member.get('raw')
    if not isinstance(raw, dict) or (provider == 'sse' and not isinstance(raw.get('listing'), dict)):
        return False
    source = (normalize_szse(raw, evidence_id=evidence) if provider == 'szse' else
              normalize_sse(raw['listing'], stock_type='8' if dataset == 'star' else '1',
                            detail=raw.get('detail'), evidence_id=evidence))
    if any(source.get(k) != member.get(k) for k in (*IDENTITY[1:], 'listing_date', 'listing_status')):
        raise ValueError('premarket_first_listing_source_conflict')
    return True


def _audit_members(universe, market_date):
    """An audit label alone cannot remove a member from the denominator."""
    inactive, outside_window = {}, {}
    observed = iso_date(universe.get('requested_date', market_date))
    market = iso_date(market_date)
    for member in universe.get('members', []):
        state = member.get('discovery_classification')
        if state == 'ordinary_a' and member.get('listing_date'):
            listed = iso_date(member['listing_date'])
            if listed > observed or (member.get('delisting_date') and iso_date(member['delisting_date']) <= observed):
                raise ValueError('premarket_active_listing_conflict')
            if listed > market:
                outside_window[symbol_of(member)] = member
        if state not in {'not_yet_listed', 'delisted_with_evidence'} or member.get('security_type') != 'ordinary_a':
            continue
        identity = SecurityIdentity(**{key: member.get(key) for key in IDENTITY})
        provider = member.get('provider')
        if (member.get('metadata_conflict') or member.get('metadata_issues')
                or provider is not None and provider != identity.exchange.lower()
                or universe.get('resolved_trade_date', observed.isoformat()) != observed.isoformat()
                or universe.get('mode') == 'research' and (not provider or not member.get('evidence_id')
                    or not any(source.get('provider') == provider and source.get('complete') is True
                        and source.get('permission_status') == 'approved' and source.get('provenance_mode') == 'online'
                        and not source.get('errors') for source in universe.get('source_manifests', [])))):
            raise ValueError('premarket_inactive_source_conflict')
        listed = iso_date(member.get('listing_date'))
        retired = iso_date(member['delisting_date']) if member.get('delisting_date') is not None else None
        if (state == 'not_yet_listed' and (member.get('listing_status') != 'listed' or listed <= observed or retired)
                or state == 'delisted_with_evidence' and (member.get('listing_status') != 'delisted'
                    or not retired or not listed < retired <= observed)):
            raise ValueError('premarket_inactive_listing_conflict')
        inactive[symbol_of(member)] = member
    return inactive, outside_window


def _activity_issue(row):
    try:
        amount = number(row.get('amount_cny'))
        volume = number(row['volume_shares']) if row.get('volume_shares') is not None else None
    except ValueError:
        return 'premarket_activity_invalid'
    if amount == 0 or volume == 0:
        return 'premarket_zero_activity'
    if volume is not None and volume < 0:
        return 'premarket_activity_invalid'
    if row.get('tradestatus') in (False, '0'):
        return 'premarket_trading_status_conflict'
    return None


def quote_sample(universe, rows, market_date, *, calendar=None):
    """A verified full-day halt still takes precedence over any quote quality issue."""
    inactive, new_listings = _audit_members(universe, market_date)
    restricted = {**inactive, **new_listings}
    if new_listings:
        aligned = _consecutive_sessions(calendar, universe, market_date)
        for symbol, member in new_listings.items():
            if confirmed_full_day_halt(member, market_date):
                raise ValueError('premarket_prelisting_halt_conflict')
            if (member['listing_date'] == universe['requested_date']
                    and _listing_source(universe, member) and aligned):
                inactive[symbol] = member
    restricted_ids = {member['security_id'] for member in restricted.values()}
    seen, projected = set(), []
    for row in rows:
        symbol = row.get('symbol')
        issue = _activity_issue(row)
        if symbol in restricted or row.get('security_id') in restricted_ids:
            member = restricted.get(symbol)
            if (not member or symbol in seen or row.get('security_id') != member['security_id']
                    or not isinstance(row.get('identity'), dict)
                    or any(row['identity'].get(key) != member[key] for key in IDENTITY)):
                raise ValueError('premarket_inactive_quote_identity_conflict')
            seen.add(symbol)
            halt = row.get('full_day_halt_evidence')
            if (symbol in new_listings and isinstance(halt, dict)
                    and confirmed_full_day_halt({'statuses': {'suspended': halt}}, market_date)):
                raise ValueError('premarket_prelisting_halt_conflict')
            # A stock retired on the report date may still have traded on the
            # preceding market day. It is outside the report-day research set.
            if (not issue and not quote_issues(row, market_date)
                    and (market_date < member['listing_date'] or
                         member.get('delisting_date') and market_date >= member['delisting_date'])):
                raise ValueError('premarket_trade_outside_listing_interval')
        if issue:
            row = {**row, 'issues': [*row.get('issues', []), issue]}
        if row.get('full_day_halt_evidence') and row.get('trade_date') != market_date:
            row = {**row, 'full_day_halt_evidence': None}
        projected.append(row)
    return inactive, projected


def observation_sample(selection, packet):
    """Reuse the same evaluator for counts, halted/missing rows and sector statistics.

    The strict selection and all source identities remain bound to the original
    packet. The projected packet is transient and is never used as source evidence.
    """
    rows = packet['quotes'].get('rows', [])
    inactive, projected = quote_sample(packet['universe'], rows, selection['target_date'], calendar=packet['calendar'])
    new_listings = [{key: member[key] for key in LISTING_FIELDS} for _, member in sorted(inactive.items())
                    if member['discovery_classification'] == 'ordinary_a']
    if not inactive and all(a is b for a, b in zip(rows, projected)):
        return selection, packet, new_listings
    quotes = {**packet['quotes'], 'rows': projected}
    memberships = packet['memberships']
    if inactive:
        memberships = {sid: {**source, 'rows': [r for r in source.get('rows', []) if r.get('symbol') not in inactive]}
                       for sid, source in memberships.items()}
    scoped = evaluate(packet['universe'], packet['catalog'], memberships, quotes,
        target=selection['target_date'], cutoff=selection['cutoff_at'],
        config={'taxonomy': selection['taxonomy'], 'parameters': selection['parameters']},
        calendar=packet['calendar'], mode=selection['mode'])[0]
    for row, original in zip(scoped['sectors'], selection['sectors'], strict=True):
        row['excluded_count'] += original['raw_member_count'] - row['raw_member_count']
        row['raw_member_count'] = original['raw_member_count']
    fields = ('sectors', 'valid_ranking_count', 'comparison_industry_count', 'industry_comparison_complete',
              'catalog_mapped_security_count', 'unassigned_universe_count')
    scoped['unassigned_universe_count'] -= len(new_listings)
    return {**selection, **{key: scoped[key] for key in fields}}, {**packet, 'quotes': quotes}, new_listings
