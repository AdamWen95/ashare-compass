"""Read-only morning research UI with edition freshness independent of data age."""
from datetime import datetime, time
import hashlib
import json
from pathlib import Path
import re

from .premarket.contracts import EXPERIMENT_SCHEMA, SHANGHAI, aware
from .premarket.archive import _read, _safe
from .premarket.presentation import render_body, render_document
from .premarket.presentation_style import STYLE

_FOLLOWUP_SCHEMAS = {
    'shadow_followup': 'premarket-shadow-followup-v2',
    'industry_shadow_followup': 'premarket-industry-followup-v1',
}


def _matches_edition(body, schema, report, run, status):
    study = json.loads(body)
    if (not isinstance(study, dict) or study.get('schema_version') != schema
            or study.get('ranking_change_allowed') is not False
            or not isinstance(status, str) or study.get('status') != status):
        return False
    report_id = report['report_id']
    stamp = aware(study.get('observed_by') if schema == _FOLLOWUP_SCHEMAS['shadow_followup'] else study.get('as_of'))
    if not aware(run.get('started_at')) <= aware(report['published_at']) <= stamp <= aware(run.get('ended_at')):
        return False
    # Earlier v8 runs predate explicit ownership. The run-bound checksum and
    # actual execution window still have to match the edition that produced it.
    if any(key in study for key in ('owner_report_id', 'owner_run_id', 'quote_review')):
        if study.get('owner_report_id') != report_id or study.get('owner_run_id') != run['run_id']:
            return False
    if 'quote_review' in study and study['quote_review'].get('status') != 'unavailable':
        review = study['quote_review']
        if (review.get('calendar_hash') != study.get('verified_calendar_hash')
                or aware(review.get('observed_by')) != stamp or review.get('ranking_change_allowed') is not False):
            return False
        for day, source in review['sources'].items():
            if (day != source.get('market_date') or aware(source.get('published_at')) > stamp
                    or aware(source.get('quote_fetched_at')) > aware(source.get('cutoff_at'))
                    or aware(source.get('cutoff_at')) > aware(source.get('published_at'))):
                return False
    # A valid manual or holiday edition can be listed as excluded from the study.
    for key in ('anchors', 'excluded_reports'):
        rows = study.get(key)
        if not isinstance(rows, list) or not all(isinstance(row, dict) for row in rows):
            return False
    return any(row.get('report_id') == report_id
               for key in ('anchors', 'excluded_reports') for row in study[key])


def followup_exports(output_root, report, runs):
    """Resolve immutable local downloads only through the matching completed run."""
    run_id, report_id = report.get('run_id'), report.get('report_id')
    if (report.get('schema_version') != EXPERIMENT_SCHEMA
            or not isinstance(run_id, str) or not re.fullmatch(r'[0-9]{8}T[0-9]{12}-[a-f0-9]{8}', run_id)
            or not isinstance(report_id, str) or not report_id
            or not isinstance(report.get('task_identity'), str) or not report['task_identity']):
        return
    root = Path(output_root).absolute()
    directory = root / 'research/m4/runs' / run_id
    for run in runs:
        if (not isinstance(run, dict) or run.get('run_id') != run_id
                or run.get('workflow_version') != 'premarket-daily-v1' or run.get('generation_status') != 'ok'
                or run.get('task_identity') != report['task_identity']
                or not isinstance(run.get('report'), dict) or run['report'].get('report_id') != report_id):
            continue
        # scan_runs supplies the actual folder name, read_runs the actual directory.
        # Neither a stored path nor a matching copy in another folder selects a file.
        if 'archive_run_id' in run:
            if run['archive_run_id'] != run_id:
                continue
        elif run.get('run_directory') != str(directory):
            continue
        for key, schema in _FOLLOWUP_SCHEMAS.items():
            filename = key + '.json'
            meta = run.get(key)
            if (not isinstance(meta, dict) or meta.get('artifact') != filename
                    or meta.get('ranking_change_allowed') is not False):
                continue
            path = directory / filename
            try:
                _safe(path, root)
                if not path.is_file() or path.stat().st_size > 25_000_000:
                    continue
                with path.open('rb') as stream:
                    body = stream.read(25_000_001)
                if (len(body) <= 25_000_000 and hashlib.sha256(body).hexdigest() == meta.get('sha256')
                        and _matches_edition(body, schema, report, run, meta.get('status'))):
                    yield filename, body
            except (ValueError, TypeError, AttributeError, KeyError, OSError, OverflowError, RecursionError):
                continue
        return


def edition_status(report, runs, *, now):
    now = aware(now)
    if report and report.get("report_date") == now.date().isoformat() and report.get("published_at"):
        if aware(report["published_at"]) <= now:
            return {"status": "ready", "message": "今日早报已发布" if report.get("publication_status") == "on_time" else "今日早报迟到发布，已保留实际时间"}
    today = [r for r in runs if r.get("report_date") == now.date().isoformat()
             and r.get("status") not in {"dry_run", "not_due", "reused"}]
    if today and today[0].get("status") == "running" and now.time() < time(9):
        return {"status": "preparing", "message": "今日早报正在准备，计划09:00发布"}
    if now.time() < time(9):
        return {"status": "pending", "message": "今日早报尚未发布；历史报告保留原日期"}
    return {"status": "missing_today", "message": "今日早报未生成或已超时；下方历史报告不代表今日已更新"}


def render_morning(st, archives, output_root, *, now=None, runs=None):
    now = aware(now or datetime.now(SHANGHAI))
    state = edition_status(archives[0]["report"] if archives else None, runs or [], now=now)
    (st.warning if state["status"] == "missing_today" else st.info)(state["message"])
    if not archives:
        st.caption("暂无可阅读的盘前简报。早报计划09:00发布；实际执行状态请查看任务记录。")
        return
    index = st.selectbox("选择盘前早报", range(len(archives)),
        format_func=lambda i: archives[i]["report"]["report_date"] + " · " + archives[i]["report"]["published_at"],
        key="premarket_edition")
    archive = _read(output_root.absolute(), archives[index]["directory"])
    report = archive["report"]
    st.html(STYLE)
    st.html(render_body(report))
    studies = dict(followup_exports(output_root, report, runs or []))
    if 'shadow_followup.json' in studies:
        from .premarket.quote_review_view import review_panel
        study = json.loads(studies['shadow_followup.json'])
        if 'quote_review' in study:
            try:
                review = study['quote_review']
                if not isinstance(review, dict) or review.get('observed_by') != study.get('observed_by'):
                    raise ValueError('quote_review_cutoff_mismatch')
                st.html(review_panel(review))
            except (AttributeError, KeyError, TypeError, ValueError, ArithmeticError):
                st.caption('本期历史观察复盘暂不可用。')
    with st.container(key="premarket_export"):
        with st.expander("导出本期报告"):
            st.caption("HTML采用与网站一致的新版排版；本期事实、时间和风险保持不变，其他格式保留原始内容。")
            labels = {"premarket_brief.json": "JSON", "premarket_brief.md": "Markdown", "premarket_brief.html": "HTML"}
            for name, label in labels.items():
                data = render_document(report).encode("utf-8") if name.endswith(".html") else archive["files"][name]
                st.download_button(label,data,file_name=report["report_date"]+"-"+name,key="premarket_download_"+name)
            if report['schema_version'] == EXPERIMENT_SCHEMA:
                for name, label in [('shadow_followup.json','个股评分跟踪'),('industry_shadow_followup.json','行业连续强势跟踪')]:
                    if name in studies:
                        st.download_button(label+' JSON', studies[name], file_name=report['report_date']+'-'+name,
                                           key='premarket_download_'+name)
                    else:
                        st.caption(label+'的本期核验文件暂不可用。')
