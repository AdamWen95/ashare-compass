"""Read the frozen experimental lists for both the viewer and Markdown export."""
from .presentation_details import paragraphs, table


def industry_section(shadow):
    from .industry_shadow import ISSUE_LABELS
    rows = []
    for days in (1, 2, 3):
        group = shadow['groups'][f'{days}d']
        names = '、'.join(row['name'] for row in group['directions'])
        status = '；'.join(ISSUE_LABELS.get(issue, '该窗口的行业资料未通过核验') for issue in group['issues'])
        if group.get('projected_sessions'):
            dates = '、'.join(group['projected_sessions'])
            note = f'{dates} 使用原报告冻结的行情按本期样本口径重算，原报告排名保留。'
            status = '；'.join(filter(None, [status, note]))
        available = group['status'] != 'unavailable'
        rows.append([f'{days} 个交易日', names or ('已核验样本中无符合行业' if available else '暂无可列行业'),
                     status or '按已核验样本计算'])
    return '行业连续强势对照', [
        ('paragraph', '旁路逐日比较行业和市场样本的平均涨跌幅与上涨家数占比，按最近一个交易日的顺序最多列出三个方向。'),
        ('table', (['连续窗口', '入选行业', '资料范围'], rows)),
    ]


def industry_panel(shadow):
    title, items = industry_section(shadow)
    body = paragraphs([items[0][1]], 'pmr-muted') + table(*items[1][1])
    return '<section class="pmr-section" aria-labelledby="pmr-industry-shadow"><h2 id="pmr-industry-shadow">' + title + '</h2>' + body + '</section>'
