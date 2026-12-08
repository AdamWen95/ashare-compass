"""Explicit observed-sample permission; never rewrite the frozen universe verdict."""
from collections import Counter
from datetime import date
import hashlib
import re

from .providers.base import SecurityIdentity
from .universe import _json, KNOWN_OTHER_TYPES


def _star_list_page_hashes(universe):
    """Check the recorded enumeration before the industry reader reopens its raw files."""
    groups = {('sse', 'main_a'), ('sse', 'star'), ('szse', 'a_shares')}
    manifests = universe.get('source_manifests', [])
    pages = universe.get('page_manifest', [])
    if (not isinstance(manifests, list) or len(manifests) != len(groups) or not isinstance(pages, list)
            or any(not isinstance(item, dict) for item in [*manifests, *pages])
            or {(m.get('provider'), m.get('dataset')) for m in manifests} != groups
            or {(p.get('provider'), p.get('dataset')) for p in pages} != groups):
        raise ValueError('partial_universe_source_groups_invalid')
    for manifest in manifests:
        group = [p for p in pages if (p['provider'], p['dataset']) == (manifest['provider'], manifest['dataset'])]
        count = manifest.get('expected_pages')
        if (manifest.get('authoritative') is not True or type(count) is not int or not 1 <= count <= 500
                or type(manifest.get('expected_records')) is not int
                or any(type(p.get('page_number')) is not int for p in group)
                or sorted(p['page_number'] for p in group) != list(range(1, count + 1))
                or any(type(p.get('record_count')) is not int or p['record_count'] < 0
                       or p.get('terminal') is not (p['page_number'] == count) for p in group)
                or sum(p['record_count'] for p in group) != manifest.get('expected_records')):
            raise ValueError('partial_universe_source_enumeration_invalid')
    hashes = [p.get('raw_sha256') for p in pages if p['provider'] == 'sse' and p['dataset'] == 'star']
    if any(not isinstance(value, str) or not re.fullmatch(r'[a-f0-9]{64}', value) for value in hashes):
        raise ValueError('partial_universe_star_page_hash_missing')
    return set(hashes)


def _unclassified_star_members(universe):
    rows = [m for m in universe.get('members', []) if m.get('discovery_classification') == 'metadata_unknown']
    count = universe.get('unknown_metadata_count', 0)
    if type(count) is not int or count != len(rows):
        raise ValueError('partial_universe_unclassified_count_invalid')
    if not rows:
        return []
    page_hashes = _star_list_page_hashes(universe)
    claimed = {'exchange': 'SSE', 'board': 'star', 'security_type': 'unknown', 'listing_status': 'listed'}
    for member in rows:
        raw = member.get('raw')
        listing = raw.get('listing') if isinstance(raw, dict) else None
        code = member.get('code')
        if (member.get('provider') != 'sse' or member.get('metadata_verified') is not False
                or member.get('exchange') != 'UNKNOWN' or member.get('board') != 'unknown'
                or member.get('listing_status') != 'unknown' or member.get('security_type') != 'unknown'
                or member.get('metadata_issues') != ['star_share_class_requires_SEC_TYPE']
                or member.get('metadata_conflict') or member.get('additional_source_records')
                or member.get('unverified_metadata') != claimed or not isinstance(member.get('evidence_id'), str)
                or member['evidence_id'] not in page_hashes
                or not isinstance(member.get('security_id'), str) or not member['security_id']
                or not isinstance(code, str) or not re.fullmatch(r'[0-9]{6}', code)
                or not isinstance(listing, dict) or 'detail' not in raw or raw['detail'] is not None
                or listing.get('A_STOCK_CODE') != code or listing.get('COMPANY_CODE') != code
                or listing.get('STOCK_TYPE') != '8' or listing.get('LIST_BOARD') != '2'):
            raise ValueError('partial_universe_unclassified_star_evidence_invalid')
    return sorted(({'security_id': m['security_id'], 'code': m['code']} for m in rows), key=lambda r: r['code'])


def assess_universe_coverage(universe):
    """Permit enumerated missing members and source-bound, unclassified STAR listings.

    Source bytes are additionally revalidated by exchange_industry_snapshot.
    The strict universe flags and its persisted coverage baseline stay unchanged.
    """
    partial = not (universe.get('structural_verified') is True
        or universe.get('universe_verified') is True and universe.get('collection_ready') is True)
    missing = universe.get('changes', {}).get('missing_unexplained', [])
    unclassified = []
    if partial:
        body = {k:v for k,v in universe.items() if k not in {'content_hash','snapshot_id'}}
        hashed = hashlib.sha256(_json(body).encode()).hexdigest()
        day = universe.get('requested_date')
        if (universe.get('scope') != 'sse_szse_a' or universe.get('mode') not in {'research','offline_test'}
                or universe.get('calendar_verified') is not True or universe.get('resolved_trade_date') != day
                or universe.get('content_hash') != hashed
                or universe.get('snapshot_id') != 'universe-'+str(day)+'-'+hashed[:20]):
            raise ValueError('partial_universe_scope_date_or_hash_invalid')
        date.fromisoformat(day)
        unclassified = _unclassified_star_members(universe)
        if (not isinstance(missing,list) or any(not isinstance(key,str) or not key for key in missing)
                or len(missing)!=len(set(missing)) or not (missing or unclassified)
                or missing and not universe.get('changes',{}).get('coverage_baseline_snapshot_id')):
            raise ValueError('partial_universe_missing_identity_invalid')
        blockers = universe.get('blockers', [])
        required = set()
        if missing:
            required.add('previous_members_missing_unexplained:' + str(len(missing)))
        if unclassified:
            required.add('unclassified_metadata:' + str(len(unclassified)))
        possible_boards = ('sse_main', 'szse_main', 'star', 'chinext') if missing else ('star',)
        drops = {'board_count_drop_unexplained:' + board for board in possible_boards}
        if (not isinstance(blockers, list) or any(not isinstance(b, str) for b in blockers)
                or len(blockers) != len(set(blockers)) or not required <= set(blockers) <= required | drops
                or set(blockers) & drops and not universe.get('changes',{}).get('coverage_baseline_snapshot_id')):
            raise ValueError('partial_universe_hard_blocker')
        sources = universe.get('source_manifests', [])
        provenance = 'online' if universe['mode']=='research' else 'offline_test'
        if not sources or any(s.get('complete') is not True or s.get('permission_status')!='approved'
                or s.get('provenance_mode')!=provenance or s.get('errors') for s in sources):
            raise ValueError('partial_universe_source_unverified')
        ids, symbols, counts = set(), set(), Counter()
        unknown_ids = {r['security_id'] for r in unclassified}
        for member in universe.get('members', []):
            identity = member.get('security_id')
            listed_exchange = 'SSE' if identity in unknown_ids else member.get('exchange')
            symbol = (listed_exchange, member.get('code'))
            if not isinstance(identity, str) or not identity or identity in ids or identity in missing or symbol in symbols:
                raise ValueError('partial_universe_identity_unverified')
            ids.add(identity)
            symbols.add(symbol)
            if identity in unknown_ids:
                continue
            if member.get('metadata_verified') is not True or member.get('metadata_conflict'):
                raise ValueError('partial_universe_identity_unverified')
            if member.get('security_type') in KNOWN_OTHER_TYPES:
                continue
            SecurityIdentity(**{k:member[k] for k in
                ('security_id','code','exchange','board','security_type','metadata_verified')})
            classification=member.get('discovery_classification')
            if classification=='delisted_with_evidence':
                if (member.get('listing_status')!='delisted' or not member.get('delisting_date')
                        or date.fromisoformat(member['delisting_date'])>date.fromisoformat(day)):
                    raise ValueError('partial_universe_exit_date_unverified')
                continue
            if classification=='not_yet_listed':
                if not member.get('listing_date') or date.fromisoformat(member['listing_date'])<=date.fromisoformat(day):
                    raise ValueError('partial_universe_listing_date_unverified')
                continue
            if (member.get('listing_status')!='listed' or not member.get('listing_date')
                    or date.fromisoformat(member['listing_date'])>date.fromisoformat(day)):
                raise ValueError('partial_universe_listing_unverified')
            counts[member['board']]+=1
        if not counts or dict(counts)!=universe.get('board_counts') or sum(counts.values())!=universe.get('ordinary_a_count'):
            raise ValueError('partial_universe_count_invalid')
    elif missing or universe.get('blockers') or universe.get('unknown_metadata_count'):
        raise ValueError('partial_universe_verdict_conflict')
    count=universe.get('ordinary_a_count',0)
    result = {'schema_version':'premarket-coverage-v1', 'status':'partial' if partial else 'complete',
        'scope':'observed_sample' if partial else 'verified_universe',
        'universe_snapshot_id':universe.get('snapshot_id'), 'observed_count':count,
        'missing_count':len(missing), 'missing_ids':sorted(missing),
        'reference_count':count+len(missing), 'reference_basis':'observed_plus_unexplained_prior_members',
        'universe_date':universe.get('requested_date'),
        'notice':'仅分析已取得且独立核验的证券；未解释缺失保留，不将样本统计称为全市场统计。' if partial else
                 '名单已核验；行情有效性与报告日证券资格仍分别核验。'}
    if unclassified:
        # The historical missing IDs can refer to the same source code. An unidentified
        # listing is neither another verified ordinary A share nor a confirmed exit.
        result.update(schema_version='premarket-coverage-v2', unclassified_count=len(unclassified),
                      unclassified_members=unclassified)
    return result
