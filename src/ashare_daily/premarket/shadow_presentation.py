"""Read-only view of experimental classifications, separate from the watchlist."""
from .contracts import decimal
from .presentation_details import text, paragraphs, table, list_block
from .shadow_rank_depths import METHODS, frozen_rank_depths, rank_study_basis
from .shadow_scoring import LABELS, RISK_LABELS, DIMENSION_LABELS


DEPTH_LABELS = {1: '第一名', 3: '前三名', 5: '前五名'}
EXCLUSION_LABELS = {'rank_depth_rule_unregistered': '缺少本次实验的规则版本',
    'historical_run': '属于历史补跑或缺少历史任务标识', 'not_scheduled': '属于手动任务或缺少定时任务标识',
    'forced_run': '属于强制重跑', 'run_provenance_incomplete': '运行来源记录不完整',
    'not_target_session_edition': '刊期与目标交易日不一致', 'unpublished': '尚待正式发布',
    'published_outside_premarket': '实际生成或发布时间超出目标交易日盘前窗口'}


def _rows(report):
    # Detailed company cards retain the official five-stock review boundary.
    shown = set(report['shadow_analysis']['actual_watch_ids'])
    return [r for r in report['shadow_analysis']['records'] if r['security_id'] in shown]


def _rank_label(row, method):
    symbol = row['symbol']
    name = f"{row['name']}（{symbol}）" if row.get('name') else symbol
    if method == 'relative_strength':
        value = f"{decimal(row['relative_return_20']) * 100:+.2f} 个百分点"
    else:
        value = str(row['old_score'] if method == 'old_score' else row['score']) + ' 分'
    mark = ' *' if row['company_status'] != 'reviewed' else ''
    return f'{name} {value}{mark}'


def _rank_blocks(report):
    analysis = report['shadow_analysis']
    basis, issue = rank_study_basis(report)
    note = {'historical_replay': '历史回放。这份早报发布时已冻结前五顺序，本次由原顺序提取各档，单列为历史样本。',
            'prospective': '本期已按预注册规则在目标交易日开盘前冻结。以目标交易日收盘为起点，跟踪后续第 3、5、10 个交易日。',
            'ineligible': f'本期仅展示排序。{EXCLUSION_LABELS.get(issue, "")}，不计入前瞻样本。'}[basis]
    blocks = [('paragraph', note)]
    if analysis['status'] != 'ready':
        return blocks + [('paragraph', '冻结评分资料不足，本期无法生成同形态名次。')]
    blocks.append(('paragraph', '每种形态单独比较。各档按名次依次列出。* 表示公司待核，观察池内的旁路样本可能尚未纳入正式观察名单。'))
    records = {r['security_id']: r for r in analysis['records']}
    selections = report.get('shadow_rank_depths') or frozen_rank_depths(analysis['rankings'])
    for family, ranking in analysis['rankings'].items():
        size = len(ranking['cohort_ids'])
        blocks.append(('subheading', f'{LABELS[family]}（可比 {size} 只）'))
        if not size:
            blocks.append(('paragraph', '本形态没有符合三种排序共同条件的股票。'))
            continue
        rows = []
        for selection in selections:
            if selection['setup'] != family:
                continue
            if selection['identical_order']:
                overlap = '三种排序完全相同，等权观察变化相同'
            elif selection['identical_members']:
                overlap = '成员相同，顺序不同，等权观察变化相同'
            else:
                overlap = '三种排序选中的成员有差异'
            if not selection['identical_order']:
                pair = selection['method_pairs']['new_vs_old']
                if pair['identical_order']:
                    overlap += '。新旧评分的成员和顺序完全相同'
                elif pair['identical_members']:
                    overlap += '。新旧评分选中相同成员，顺序有差异'
                else:
                    overlap += f"。新旧评分共同选中 {pair['shared_count']} 只，成员构成不同"
            if selection['status'] == 'insufficient_cohort':
                overlap += f'。仅有 {size} 只，本档样本不足'
            cells = ['、'.join(_rank_label(records[i], method) for i in selection['methods'][method]) for method in METHODS]
            rows.append([DEPTH_LABELS[selection['top_n']], *cells, overlap])
        blocks.append(('table', (['名次范围', '旧技术分', '新分类分', '20日相对强度', '名单对照'], rows)))
    return blocks


def shadow_panel(report):
    analysis = report['shadow_analysis']
    body = '<h2 id="pmr-shadow-title">观察形态与分类评分 · 试运行</h2>' + paragraphs([analysis['notice']], 'pmr-muted')
    rows = _rows(report)
    if not rows:
        body += '<p class="pmr-empty">本期没有可展示的分类结果；资料不足不会用默认分补齐。</p>'
    body += paragraphs(analysis['issues'], 'pmr-muted')
    for row in rows:
        label = row['name'] or row['symbol']
        score = '未形成评分' if row['score'] is None else str(row['score']) + ' 分（仅同类比较）'
        state = '已观察到价格形态，其他核查仍需确认' if row['confirmation'] == 'price_pattern_observed' else '等待条件确认'
        body += '<details class="pmr-nested"><summary>' + text(label + ' · ' + row['label'] + ' · ' + score) + '</summary>'
        body += paragraphs([state, '公司资料已在所查范围核查' if row['company_status'] == 'reviewed' else '公司资料仍待核查'])
        body += table(['维度', '得分'], [[DIMENSION_LABELS[k], v] for k, v in row['dimensions'].items()])
        body += list_block('待确认条件', row['conditions'])
        body += list_block('风险', [RISK_LABELS[k] for k in row['risk_flags']])
        body += list_block('数据缺口', row['issues'] + row['source_issues']) + '</details>'
    body += '<details class="pmr-nested"><summary>同形态排序对照 · 第一名、前三名、前五名</summary>'
    for kind, value in _rank_blocks(report):
        if kind == 'table':
            body += table(*value)
        elif kind == 'subheading':
            body += '<h4>' + text(value) + '</h4>'
        else:
            body += paragraphs([value], 'pmr-muted')
    body += '</details>' + paragraphs([analysis['pool_audit'].get('notice', '仅分析已取得证据的原观察池'),
        '排序效果仍待验证。'], 'pmr-muted')
    return '<section class="pmr-section" aria-labelledby="pmr-shadow-title">' + body + '</section>'


def shadow_sections(report):
    analysis = report['shadow_analysis']
    contents = [('paragraph', analysis['notice'])]
    contents.extend(('paragraph', issue) for issue in analysis['issues'])
    for row in _rows(report):
        contents.append(('subheading', (row['name'] or row['symbol']) + '：' + row['label']))
        contents.append(('paragraph', '分类分：' + ('未形成评分' if row['score'] is None else str(row['score']) + '，仅同类比较')))
        contents.append(('table', (['维度', '得分'], [[DIMENSION_LABELS[k], v] for k, v in row['dimensions'].items()])))
        contents.extend(('paragraph', v) for v in row['conditions'] + [RISK_LABELS[k] for k in row['risk_flags']]
                        + row['issues'] + row['source_issues'])
    contents.append(('subheading', '同形态排序对照'))
    contents.extend(_rank_blocks(report))
    contents.append(('paragraph', '排序效果仍待验证。'))
    return [('观察形态与分类评分（试运行）', contents)]
