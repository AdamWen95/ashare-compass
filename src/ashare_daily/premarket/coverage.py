"""Coverage contracts and reader-facing wording for partial research editions."""
from copy import deepcopy
import hashlib
import re

from ..providers.base import iso_date
from .quote_sample import VERSION as QUOTE_SAMPLE_VERSION


def market_basis_universe(packet, market_date):
    """A report-day universe cannot silently become a historical market denominator."""
    from ..universe import _json
    if 'market_universe' in packet:
        previous=packet['market_universe']
        body={k:v for k,v in previous.items() if k not in {'content_hash','snapshot_id'}}
        hashed=hashlib.sha256(_json(body).encode()).hexdigest()
        if (previous.get('requested_date')!=market_date or previous.get('resolved_trade_date')!=market_date
                or previous.get('scope')!='sse_szse_a' or previous.get('structural_verified') is not True
                or previous.get('calendar_verified') is not True or previous.get('blockers')
                or previous.get('mode')!=packet['universe'].get('mode')
                or previous.get('mode') not in {'research','offline_test'}
                or previous.get('mode')=='research' and (previous.get('universe_verified') is not True
                    or previous.get('collection_ready') is not True)
                or previous.get('content_hash')!=hashed
                or previous.get('snapshot_id')!='universe-'+market_date+'-'+hashed[:20]):
            raise ValueError('premarket_historical_universe_invalid')
        sources=previous.get('source_manifests',[])
        provenance='online' if previous['mode']=='research' else 'offline_test'
        if not sources or any(s.get('complete') is not True or s.get('permission_status')!='approved'
                or s.get('provenance_mode')!=provenance or s.get('errors') for s in sources):
            raise ValueError('premarket_historical_source_invalid')
        return previous
    value=deepcopy(packet['universe'])
    if value.get('requested_date')!=market_date:
        value['structural_verified']=False
    return value


def _quote_eligible_count(value, studied):
    """Retain the historical denominator for reports predating the listing split."""
    if not any(key in value for key in ('quote_eligible_count', 'no_history_count', 'no_history_members')):
        return value['observed_count']
    rows, count = value.get('no_history_members'), value.get('no_history_count')
    eligible = value.get('quote_eligible_count')
    if (value.get('quote_sample_version') != QUOTE_SAMPLE_VERSION or not isinstance(rows, list)
            or type(count) is not int or count != len(rows) or type(eligible) is not int or eligible < 0
            or eligible + count != value['observed_count']):
        raise ValueError('premarket_coverage_first_listing_denominator_invalid')
    if not rows:
        return eligible
    if iso_date(value.get('market_as_of_date')) >= iso_date(value.get('universe_date')):
        raise ValueError('premarket_coverage_first_listing_date_invalid')
    ids, symbols = set(), set()
    for row in rows:
        if (not isinstance(row, dict) or not isinstance(row.get('security_id'), str) or not row['security_id']
                or row.get('exchange') not in {'SSE', 'SZSE'} or not isinstance(row.get('code'), str)
                or not re.fullmatch(r'[0-9]{6}', row['code']) or row.get('listing_date') != value['universe_date']):
            raise ValueError('premarket_coverage_first_listing_invalid')
        ids.add(row['security_id'])
        symbols.add(('sh.' if row['exchange'] == 'SSE' else 'sz.') + row['code'])
    if (len(ids) != count or len(symbols) != count or ids.intersection(value['missing_ids'])
            or ids.intersection(value['quote_missing_ids'])
            or any(row.get('security_id') in ids or row.get('symbol') in symbols for row in studied)
            or any(row.get('security_id') in ids or 'sh.' + row['code'] in symbols
                   for row in value.get('unclassified_members', []))
            or any(row.get('security_id') in ids for row in value.get('security_events', []))):
        raise ValueError('premarket_coverage_first_listing_identity_conflict')
    return eligible


def validate_coverage(value, *, studied=()):
    version = value.get('schema_version')
    if version not in {'premarket-coverage-v1', 'premarket-coverage-v2'}:
        raise ValueError('premarket_coverage_schema_invalid')
    for key in ('observed_count','reference_count','missing_count','quote_sample_count','quote_missing_count','halted_count'):
        if type(value.get(key)) is not int or value[key]<0:
            raise ValueError('premarket_coverage_count_invalid')
    for count,ids in (('missing_count','missing_ids'),('quote_missing_count','quote_missing_ids')):
        rows=value.get(ids)
        if not isinstance(rows,list) or len(rows)!=value[count] or len(rows)!=len(set(rows)):
            raise ValueError('premarket_coverage_ids_invalid')
    if (value['reference_count']!=value['observed_count']+value['missing_count']
            or value['quote_sample_count']+value['quote_missing_count']+value['halted_count']!=_quote_eligible_count(value, studied)):
        raise ValueError('premarket_coverage_denominator_invalid')
    if 'quote_sample_version' in value or 'zero_activity_ids' in value:
        zero = value.get('zero_activity_ids')
        if (value.get('quote_sample_version') != QUOTE_SAMPLE_VERSION or not isinstance(zero, list)
                or any(not isinstance(key, str) or not key for key in zero)
                or len(zero) != len(set(zero)) or not set(zero) <= set(value['quote_missing_ids'])):
            raise ValueError('premarket_coverage_zero_activity_invalid')
    if version == 'premarket-coverage-v2':
        unclassified = value.get('unclassified_members')
        count = value.get('unclassified_count')
        if (value.get('status') != 'partial' or type(count) is not int or count < 1
                or not isinstance(unclassified, list) or count != len(unclassified)
                or any(not isinstance(row, dict) or not isinstance(row.get('security_id'), str)
                       or not row['security_id'] or not isinstance(row.get('code'), str)
                       or not re.fullmatch(r'[0-9]{6}', row['code']) for row in unclassified)):
            raise ValueError('premarket_coverage_unclassified_invalid')
        ids = {row['security_id'] for row in unclassified}
        codes = {row['code'] for row in unclassified}
        symbols = {'sh.' + code for code in codes}
        if (len(ids) != count or len(codes) != count or ids.intersection(value['missing_ids'])
                or ids.intersection(value['quote_missing_ids'])
                or any(row.get('security_id') in ids or row.get('symbol') in symbols for row in studied)
                or any(event.get('security_id') in ids or event.get('exchange') == 'SSE' and event.get('code') in codes
                       for event in value.get('security_events', []))):
            raise ValueError('premarket_coverage_unclassified_identity_conflict')
    elif 'unclassified_members' in value or 'unclassified_count' in value:
        raise ValueError('premarket_coverage_schema_invalid')
    sample=value['missing_count']>0 or value['quote_missing_count']>0 or version == 'premarket-coverage-v2'
    if value.get('comparison_scope')!=('observed_sample' if sample else 'verified_universe'):
        raise ValueError('premarket_coverage_scope_invalid')
    from .security_events import validate_security_event
    for event in value.get('security_events',[]):
        validate_security_event(event)
    confirmed=value.get('confirmed_exit_ids',[])
    expected=sorted(set(value['missing_ids']) & {e['security_id'] for e in value.get('security_events',[])})
    if confirmed!=expected:
        raise ValueError('premarket_coverage_exit_binding_invalid')


def coverage_notice(value):
    validate_coverage(value)
    confirmed=len(value.get('confirmed_exit_ids',[]))
    unclassified = value.get('unclassified_members', [])
    zero_count = len(value.get('zero_activity_ids', []))
    zero_note = (f'其中{zero_count}只成交量或成交额为零，全日停牌未核实，未计入涨跌统计。'
                 if zero_count else '')
    new_listings = value.get('no_history_members', [])
    listing_note = ''
    if new_listings:
        codes = '、'.join(row['code'] for row in new_listings)
        listing_note = (f'{len(new_listings)}只证券处于上市首日（{codes}），没有上一交易日行情，单列在当前名单中。'
                        f'上一交易日应核对行情的证券共{value["quote_eligible_count"]}只。')
    excluded_note = ''
    if unclassified:
        codes = '、'.join(row['code'] for row in unclassified)
        excluded_note = f"科创板名单有{len(unclassified)}只证券的股份类别待核实，按未分类处理（{codes}），已从行情及选股样本排除。"
    return (f"证券覆盖：当前名单{value['observed_count']}只，相对历史基线退出或缺失{value['missing_count']}只，"
        f"其中已核实退出{confirmed}只、仍待解释{value['missing_count']-confirmed}只；"
        + excluded_note
        + listing_note
        + f"有效行情样本{value['quote_sample_count']}只，已核验全日停牌{value['halted_count']}只，"
        f"行情缺失或未通过校验{value['quote_missing_count']}只。"
        + zero_note
        + ('方向和股票的相对表现仅在已核验样本中比较，不代表全市场排名；缺失证券可能改变结果。'
           if value['comparison_scope']=='observed_sample' else '相对表现基于本期已核验证券范围。'))


def comparison_label(facts):
    return '已核验样本' if facts.get('comparison_scope')=='observed_sample' else '全市场'
