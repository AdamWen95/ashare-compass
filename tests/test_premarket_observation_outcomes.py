"""Hand-calculated outcomes from immutable, independently dated quote samples."""
from copy import deepcopy
from datetime import datetime, timedelta
from decimal import Decimal

import pytest

from ashare_daily.premarket import shadow_tracking
from ashare_daily.premarket.contracts import EXPERIMENT_SCHEMA
from ashare_daily.premarket.shadow_rank_depths import RANK_DEPTH_VERSION

START = datetime.fromisoformat('2026-12-08T09:00:00+08:00')
CALENDAR = {(START + timedelta(days=i)).date().isoformat(): i not in (4, 5, 11, 12) for i in range(16)}
AS_OF = '2026-12-15T09:00:01+08:00'
DATES = [day for day, opened in CALENDAR.items() if opened]


def signal(day, serial):
    prev = DATES[DATES.index(day) - 1]
    return {'schema_version': EXPERIMENT_SCHEMA, 'report_id': f'brief-{serial}', 'purpose': 'production',
            'trigger_kind': 'scheduled', 'forced_run': False, 'run_id': f'run-{serial}', 'task_identity': str(serial),
            'report_date': day, 'target_session_date': day, 'market_as_of_date': prev,
            'historical_run': False, 'is_trading_day': True, 'rule_versions': {'shadow_rank_depths': RANK_DEPTH_VERSION},
            'generated_at': day + 'T08:56:00+08:00', 'published_at': day + 'T09:00:00+08:00',
            'publication_due_at': day + 'T09:00:00+08:00',
            'watch_candidates': [{'security_id': 'a', 'name': '甲', 'symbol': 'sh.600001'},
                                 {'security_id': 'b', 'name': '乙', 'symbol': 'sz.000002'}],
            'industry_shadow': {'groups': {
                '1d': {'status':'ready', 'directions':[{'sector_id':'food', 'name':'餐饮'}]},
                '2d': {'status':'ready', 'directions':[]},
                '3d': {'status':'unavailable', 'directions':[]}}},
            'shadow_analysis': {'rankings': {'rebound_watch': {
                'cohort_ids': ['a', 'b'], 'old_score': ['b','a'], 'new_score':['a','b'], 'relative_strength':['b','a']}}}}


def examples():
    from ashare_daily.premarket.quote_review import SessionQuotes
    reports = [signal(day, i) for i,day in enumerate(DATES[1:6])]
    sessions = {}
    for i,day in enumerate(DATES[:5]):
        # A 50% split before the second post-signal close is already reflected
        # in the source's reference: 11 -> 5.50 -> 6.05, not a 45% crash.
        a = [('10','10','10'),('10','10','9'),('10','11','10'),('5.50','6.05','5.50'),('6.05','6.05','6.05')][i]
        b = ('10','9','10') if i==1 else ('9','9','9')
        prices = {'a':tuple(map(Decimal,a)), 'b':tuple(map(Decimal,b)), 'c':(Decimal(10),)*3}
        sessions[day] = SessionQuotes(prices=prices, industries={'food':['a','b'] if i==0 else ['c']},
                                      provenance={'market_date':day,'quote_eligible_count':3,'halted_count':0})
    return reports,sessions


def replay(reports, quotes, as_of=AS_OF):
    from ashare_daily.premarket.quote_review import calculate_review
    return calculate_review(reports,quotes,calendar=CALENDAR,observed_by=as_of)


def period(result, day='2026-12-09', horizon=3):
    row=next(a for a in result['anchors'] if a['anchor_date']==day)
    return next(p for p in row['windows'] if p['horizon']==horizon)


def test_quote_observations_recover_prices_outside_the_latest_pool_and_fix_signal_members():
    reports,quotes=examples()
    reports[-1]['watch_candidates']=[]
    result=replay(reports,quotes)
    d0=period(result,horizon=0)
    assert d0['watch']['status']=='observed' and d0['watch']['change_pct']==pytest.approx(-5)
    assert d0['market']['change_pct']==pytest.approx(-10/3)
    assert period(result)['target_date']=='2026-12-14'
    assert period(result)['watch']['change_pct']==pytest.approx(10.5)
    assert period(result)['industry']['1d']['change_pct']==pytest.approx(10.5)
    assert period(result)['industry']['2d']['status']=='no_qualifying_directions'
    assert period(result)['industry']['3d']['status']=='rule_unavailable'
    assert period(result)['market']['change_pct']==pytest.approx(7)
    assert period(result)['watch']['excess_market_pp']==pytest.approx(3.5)
    rank=next(x for x in period(result)['rankings'] if x['top_n']==1)
    assert rank['new_minus_old_pp']==pytest.approx(21) and rank['different_members']
    assert all(x['status']=='insufficient_cohort' for x in period(result)['rankings'] if x['top_n']>1)
    assert period(result,horizon=5)['status']=='not_matured'
    assert period(result,day='2026-12-15',horizon=0)['status']=='not_matured'
    assert result['ranking_change_allowed'] is False


def test_missing_intermediate_quote_cannot_become_a_zero_or_a_smaller_complete_watchlist():
    reports,quotes=examples()
    del quotes['2026-12-11'].prices['a']
    p=period(replay(reports,quotes))
    assert p['watch']['observed_count']==1 and p['watch']['count']==2
    assert p['watch']['change_pct'] is None and p['watch']['status']=='missing_data'
    assert p['industry']['1d']['status']=='missing_data'
    assert next(x for x in p['rankings'] if x['top_n']==1)['new_minus_old_pp'] is None


def test_market_coverage_counts_missing_quotes_on_anchor_date_and_excludes_confirmed_halts():
    reports,quotes=examples()
    quotes['2026-12-09'].provenance.update(verified_ordinary_count=5002,quote_eligible_count=5000,halted_count=1)
    result=replay(reports,quotes)
    for horizon in (0,3):
        p=period(result,horizon=horizon)
        assert p['market']['count']==4999 and p['market']['observed_count']==3
        assert p['market']['change_pct'] is None and p['watch']['excess_market_pp'] is None
        assert p['watch']['status']=='observed'
    assert result['summary'][1]['paired']==0


def test_return_to_the_anchor_close_is_flat_even_after_nonterminating_decimal_ratios():
    reports,quotes=examples()
    for day,close,reference in [('2026-12-10','9.60','10.00'),('2026-12-11','9.64','9.60'),
                                ('2026-12-14','10.00','9.64')]:
        quotes[day].prices['a']=(Decimal(reference),Decimal(close),Decimal(reference))
    result=replay(reports,quotes)
    p=period(result)
    assert p['watch']['change_pct']==0 and p['watch']['advancing_count']==0
    assert result['summary'][1]['positive_days']==result['summary'][1]['outperform_days']==0
    assert result['summary'][1]['rank_comparisons'][0]['new_wins']==0


def test_duplicate_natural_editions_cannot_supply_a_price_window_to_another_signal():
    reports,_=examples()
    from ashare_daily.premarket.quote_review import unique_editions
    duplicate={**reports[0],'report_id':'conflict'}
    same, _=unique_editions([*reports,*reports],CALENDAR,AS_OF)
    assert len(same)==5
    eligible, issues=unique_editions([*reports,duplicate],CALENDAR,AS_OF)
    assert len(eligible)==4 and len(issues)==2


def test_do_not_count_two_disagreeing_editions_or_promote_manual_or_late_reports():
    from ashare_daily.premarket.quote_review import unique_editions
    reports,_=examples()
    duplicate={**reports[0],'report_id':'other'}
    reports[2]['forced_run']=True
    reports[3]['published_at']='2026-12-14T09:30:00+08:00'
    reports[-1]['trigger_kind']='manual'
    good,excluded=unique_editions([*reports, duplicate],CALENDAR,AS_OF)
    assert [r['report_date'] for r in good]==['2026-12-10']
    assert sum(x['reason']=='conflicting_editions' for x in excluded)==2


def test_missing_session_and_future_cutoff_cannot_yield_an_observed_change():
    reports,quotes=examples()
    del quotes['2026-12-10']
    assert period(replay(reports,quotes))['status']=='missing_data'
    result=replay(reports,quotes,'2026-12-14T14:59:59+08:00')
    assert period(result)['status']=='not_matured'
    assert period(result,horizon=0)['watch']['change_pct']==pytest.approx(-5)


def test_sina_after_close_price_check_rejects_late_bars_and_zero_activity():
    from ashare_daily.premarket.quote_review_evidence import closing_prices
    from test_premarket_observation_selection import DAY, fixture
    row=fixture()['quotes']['rows'][0]
    row.update(provider='sina', after_close=True, date_verified=True, volume_shares=1000,
               fetched_at=DAY+'T15:31:00+08:00', normalization_version='sina-dated-light-quote-v2')
    row['source_fields']=['甲','10','10','9.90','10.10','9.80']+['']*24+[DAY,'15:01:00']
    row['source_fields'][8:10]=['1000','60000000']
    cutoff = datetime.fromisoformat(DAY+'T17:00:00+08:00')
    assert closing_prices(row,DAY,cutoff)==(Decimal('10'),Decimal('9.9'),Decimal('10'))
    for field,value in [('fetched_at',DAY+'T18:00:00+08:00'), ('volume_shares',0),
                        ('close','20'), ('provider','other'),('after_close',False)]:
        assert closing_prices({**row,field:value},DAY,cutoff) is None
    for pos,value in [(1,'0'),(4,'9.80'),(8,'2000'),(30,'2026-10-16'),(31,'14:50:00')]:
        bad=deepcopy(row)
        bad['source_fields'][pos]=value
        assert closing_prices(bad,DAY,cutoff) is None


def test_new_daily_job_includes_supplement_and_keeps_intraday_window_open(tmp_path):
    import json
    from test_premarket_daily import Clock, Services, invoke, setup
    clock=Clock()
    cfg=setup(tmp_path)
    services=Services(clock)
    response=invoke(tmp_path,cfg,services,clock)
    assert response["generation_status"]=="ok"
    body=json.loads((tmp_path/cfg.output_directory/'runs'/response['run_id']/'shadow_followup.json').read_bytes())
    supplement=body['quote_review']
    assert supplement['schema_version']=='premarket-quote-review-v1'
    assert supplement['observed_by']==response['ended_at']
    assert not supplement['ranking_change_allowed'] and not supplement['network_requests']
    assert supplement['anchors'][0]['windows'][0]['status']=='not_matured'
    assert supplement['sources']=={}
    assert len(supplement['source_issues'])==1
    assert services.calls==['market','news','interpret']


def test_review_panel_states_paired_denominators_and_missing_outcomes_and_escapes_names():
    from ashare_daily.premarket.quote_review_view import review_panel
    reports,quotes=examples()
    reports[0]['watch_candidates'][0]['name']='<img src=x>'
    result=replay(reports,quotes)
    body=review_panel(result)
    assert '历史观察复盘' in body and '2026-12-14' in body
    assert '开盘至收盘' in body and '+10.50%' in body and '+3.50' in body
    assert '第一名' in body and '前三名' in body and '名单不同' in body
    assert '连续 2 日' in body and '连续 3 日' in body
    assert '<img' not in body and '&lt;img src=x&gt;' in body
    assert '未到期' in body and '至少 90%' in body
    assert 'data-label="股票表现"' in body and 'data-label="沪深样本平均"' in body
    assert 'data-label="名单平均"' in body and 'data-label="新减旧（百分点）"' in body
    del quotes['2026-12-10']
    assert '缺行情' in review_panel(replay(reports,quotes))


def test_no_completed_window_with_unknown_calendar_is_not_mislabeled_immature():
    from ashare_daily.premarket.quote_review import calculate_review
    from ashare_daily.premarket.quote_review_view import review_panel
    reports,quotes=examples()
    short_calendar={k:v for k,v in CALENDAR.items() if k<='2026-12-15'}
    result=calculate_review(reports,quotes,calendar=short_calendar,observed_by=AS_OF)
    assert period(result,horizon=5)['status']=='calendar_incomplete'
    assert '日历待补' in review_panel(result)


def test_saturday_prices_can_close_friday_but_do_not_create_a_monday_signal(tmp_path, monkeypatch):
    from ashare_daily.premarket import quote_review_evidence as source
    from test_premarket_daily import setup
    cfg = setup(tmp_path)
    reports, quotes = examples()
    saturday = {**reports[3], 'report_date':'2026-12-12','report_id':'saturday',
                'published_at':'2026-12-12T09:00:00+08:00','generated_at':'2026-12-12T08:55:00+08:00',
                'publication_due_at':'2026-12-12T09:00:00+08:00','is_trading_day':False}
    def frozen_day(project, config, report):
        return quotes[report['market_as_of_date']]
    monkeypatch.setattr(source, 'read_session', frozen_day)
    def review(latest):
        return source.published_quote_review(tmp_path,cfg.sector_config,[latest,*reports[:3]],
            calendar=CALENDAR,observed_by='2026-12-12T09:00:01+08:00')
    result=review(saturday)
    assert [a['anchor_date'] for a in result['anchors']]==DATES[1:4]
    assert period(result, day='2026-12-11', horizon=0)['watch']['status']=='observed'
    for override in ({'forced_run':True},{'trigger_kind':'manual'},{'published_at':'2026-12-12T09:03:00+08:00'},
                     {'historical_run':True},{'target_session_date':'2026-12-15'}):
        assert period(review({**saturday,**override}),day='2026-12-11',horizon=0)['status']=='missing_data'


def test_verified_calendar_without_terminal_date_is_an_explicit_gap_for_both_studies(tmp_path):
    from ashare_daily.premarket.shadow_followup import observe_shadow_report
    from ashare_daily.premarket.industry_shadow_followup import compare_industry_reports
    from test_shadow_followup import sample
    from test_shadow_rank_depths import calendar_between
    from test_industry_shadow_followup import editions,horizon
    from test_industry_shadow import CALENDAR as industry_calendar
    report, _ = sample()
    study = observe_shadow_report(report, [], as_of='2026-10-13', verified_calendar=calendar_between(last='2026-10-14'))
    assert all(row['status']=='calendar_incomplete' for row in study['records'])
    days = {key:v for key,v in industry_calendar.items() if key<='2026-10-20'}
    industry = compare_industry_reports(editions(tmp_path),calendar=days,as_of='2026-10-20T09:05:00+08:00')
    assert horizon(industry)['methods']['1d']['status']=='calendar_incomplete'


def test_web_reader_renders_the_archived_supplement_and_keeps_prior_downloads(tmp_path):
    from test_premarket_daily import Clock, Services, invoke, setup
    from test_m4_viewer import app
    clock=Clock()
    invoke(tmp_path,setup(tmp_path),Services(clock),clock)
    page=app(tmp_path/'outputs')
    assert not page.exception
    assert any('历史观察复盘' in e.proto.body and '未到期' in e.proto.body for e in page.get('html'))
    assert len(page.download_button)==5


def test_stock_study_keeps_a_verified_window_when_its_stock_leaves_the_pool():
    from test_shadow_rank_depths import publication
    from ashare_daily.premarket.industry_shadow import unavailable_industry_shadow
    from ashare_daily.sector_selection import digest
    from ashare_daily.premarket.report import validate_brief
    report=publication()
    industry=unavailable_industry_shadow(report,report['observation_selection_id'],'missing_history',as_of=report['generated_at'])
    report['industry_shadow']=industry
    report['rule_versions']['industry_persistence']=industry['version']
    report['input_hashes']['industry_shadow']=digest(industry)
    report['report_id']='brief-test'
    validate_brief(report)
    witness=deepcopy(report)
    witness.update(report_id='brief-later', report_date='2026-10-16', target_session_date='2026-10-16',
                   market_as_of_date='2026-10-15', published_at='2026-10-16T09:00:00+08:00',
                   generated_at='2026-10-16T08:55:00+08:00',publication_due_at='2026-10-16T09:00:00+08:00')
    bars=witness['shadow_inputs']['records'][0]['bars']
    for i,row in enumerate(bars):
        row['trade_date']=(datetime.fromisoformat('2026-10-15')-timedelta(days=len(bars)-i-1)).date().isoformat()
    for j,value in enumerate(['100','101','102','105']):
        bars[j-4]['close']=value
    witness['shadow_inputs']['records'][0]['window_hash']=digest(bars)
    witness['shadow_inputs']['market_as_of_date']='2026-10-15'
    witness['input_hashes']['shadow']=digest(witness['shadow_inputs'])
    # The helper accepts only source packets already admitted by the archive reader.
    windows=shadow_tracking.archived_price_windows([witness],observed_by='2026-10-16T09:00:01+08:00')
    assert len(windows)==1 and windows[0]['mode']=='research'
    assert shadow_tracking.archived_price_windows([witness],observed_by='2026-10-16T08:59:00+08:00')==[]
    from ashare_daily.premarket.shadow_followup import observe_shadow_report
    observed=observe_shadow_report(report,windows,as_of='2026-10-16')
    assert Decimal(observed['records'][0]['change_pct'])==5
    bars[-1]['close']='110'
    assert not shadow_tracking.archived_price_windows([witness],observed_by='2026-10-16T09:00:01+08:00')
