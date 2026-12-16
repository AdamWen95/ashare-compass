"""A read-only rendering of the checked quote-review attachment."""
from .contracts import aware, decimal
from .presentation_details import paragraphs, text
from .quote_review import PERIODS, VERSION


def _change(value, unit='%'):
    return '—' if value is None else f'{decimal(value):+.2f}{unit}'


def _label(horizon):
    return '当日开盘至收盘' if not horizon else f'收盘后 {horizon} 个交易日'


def _table(headers, rows):
    # Keep native column headers for desktop and screen readers. A narrow card
    # also needs its own labels when the columns stack on mobile.
    parts = ['<div class="pmr-table-wrap"><table><thead><tr>']
    parts.extend(f'<th scope="col">{text(h)}</th>' for h in headers)
    parts.append('</tr></thead><tbody>')
    for row in rows:
        parts.append('<tr>')
        parts.extend(f'<td data-label="{text(h)}">{text(cell)}</td>' for h, cell in zip(headers, row, strict=True))
        parts.append('</tr>')
    parts.append('</tbody></table></div>')
    return ''.join(parts)


def _summary_rows(summary):
    rows = []
    for item in summary:
        paired = item['paired']
        observed = item['observed']
        if not item['matured']:
            status = '日历待补' if item['calendar_incomplete'] else '未到期' if item['not_matured'] else '暂无观察'
        elif not observed:
            status = '缺行情或空名单'
        else:
            status = f"{observed} / {item['matured']}"
        rows.append([_label(item['horizon']), status, _change(item['mean_pct']),
                     f"{item['positive_days']} / {observed}" if observed else '—',
                     _change(item['market_mean_pct']), _change(item['mean_excess_pp'], ''),
                     f"{item['outperform_days']} / {paired}" if paired else '—'])
    return rows


def _details(label, body):
    return '<details class="pmr-nested"><summary>' + text(label) + '</summary>' + body + '</details>'


def _daily_rows(anchors):
    rows = []
    for anchor in reversed(anchors):
        for window in anchor['windows']:
            if window['status'] in {'not_matured', 'calendar_incomplete'}:
                continue
            if window['status'] == 'missing_data':
                rows.append([anchor['anchor_date'], _label(window['horizon']), '缺行情', '—', '—', '—',
                             '缺少 ' + '、'.join(window['missing_sessions']) + ' 的完整截面'])
                continue
            watch = window['watch']
            status = {'missing_data': '缺行情', 'empty': '空名单'}.get(watch['status'], _change(watch['change_pct']))
            members = '、'.join(row['name'] + ' ' + _change(row['change_pct']) for row in watch['members'])
            market = window['market']
            rows.append([anchor['anchor_date'], _label(window['horizon']), status, _change(market['change_pct']),
                         f"{market['observed_count']} / {market['count']}", _change(watch['excess_market_pp'], ''), members])
    return rows


def _comparison_rows(summary):
    scores, industries = [], []
    for period in summary:
        if not period['matured']:
            continue
        label = _label(period['horizon'])
        for group in period['rank_comparisons']:
            count = group['different_groups']
            depth = {1:'第一名', 3:'前三名', 5:'前五名'}[group['top_n']]
            scores.append([label, depth, group['paired_groups'], count,
                           f"{group['new_wins']} / {count}" if count else '—',
                           _change(group['different_mean_pp'], '')])
        for rule, pair in period['industry_comparisons'].items():
            industries.append([label, f'连续 {rule[0]} 日', pair['paired_days'], pair['different_days'],
                               _change(pair['baseline_mean_pct']), _change(pair['rule_mean_pct'])])
    return scores, industries


def review_panel(review):
    if (review.get('schema_version') != VERSION or review.get('ranking_change_allowed') is not False
            or [s['horizon'] for s in review['summary']] != list(PERIODS)):
        raise ValueError('quote_review_contract_invalid')
    last = max(review['sources'], default=None)
    date_text = f'行情截至 {last}' if last else '暂无可核验的收盘截面'
    stamp = aware(review['observed_by'])
    body = ('<div class="pmr" id="pmr-observation-results"><section class="pmr-section">'
            '<header class="pmr-section-heading"><h2>历史观察复盘</h2>'
            f'<p>{text(date_text)} · {stamp:%Y-%m-%d %H:%M} 核对</p></header>')
    notes = ['跟踪已发布的交易日早报。日内从开盘算起，后续区间从报告日收盘算起。名单内股票等权，各期等权。']
    if review.get('source_issues'):
        notes.append('部分日期的来源未通过核验或未能读取，相关窗口标为缺行情。')
    if any(row['calendar_incomplete'] for row in review['summary']):
        notes.append(f"已核验交易日历截至 {review['calendar_through']}。超出范围的窗口等待补齐日历后再确定到期日。")
    if any(row['paired'] < row['observed'] for row in review['summary']):
        notes.append('名单平均使用全部有效期，沪深样本平均和平均超额使用双方均有有效结果的日期。')
    body += paragraphs(notes, 'pmr-muted')
    body += _table(['观察窗口', '有效 / 到期', '名单平均', '上涨期数', '沪深样本平均', '平均超额（百分点）', '跑赢 / 可比'],
                   _summary_rows(review['summary']))
    daily = _daily_rows(review['anchors'])
    scores, industries = _comparison_rows(review['summary'])
    if daily:
        body += _details('查看逐期名单和个股表现', _table(
            ['报告日', '观察窗口', '名单平均', '沪深样本', '可核股票 / 应核', '超额（百分点）', '股票表现'], daily))
    if scores:
        body += _details('同形态评分与行业规则对照',
            paragraphs(['新旧分与 20 日相对强度均足额且有完整行情才算一组。新分领先次数和差值只统计新旧名单不同的组。'])
            + _table(['窗口', '档位', '可比组', '名单不同', '新分领先', '新减旧（百分点）'], scores)
            + paragraphs(['行业按报告发布时的成分计算。单日基线与各连续窗口分别取双方都有完整结果的日期。'])
            + _table(['窗口', '行业条件', '可比期数', '名单不同', '单日基线', '连续强势组'], industries))
    body += paragraphs([
        '使用已冻结的收盘报价，跨日按每日收盘价与当日前收参考价的比率连乘。复权窗口跟踪另列在个股评分附件中。',
        f"完整名单才计算均值。行业及沪深样本要求至少 {review['fixed_member_min_coverage_pct']}% 的成员有完整行情，"
        '平均超额只计算同日可比的观察期。'], 'pmr-muted')
    return body + '</section></div>'
