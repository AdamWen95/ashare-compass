"""Read-only morning research UI with edition freshness independent of data age."""
from datetime import datetime, time
import hashlib
from pathlib import Path

from .premarket.contracts import EXPERIMENT_SCHEMA, SHANGHAI, aware
from .premarket.archive import _read, _safe
from .premarket.presentation import render_body, render_document
from .premarket.presentation_style import STYLE


def followup_exports(output_root, report, runs):
    """Resolve immutable local downloads only through the matching completed run."""
    if report.get('schema_version') != EXPERIMENT_SCHEMA:
        return
    for run in runs:
        if (run.get('run_id') != report.get('run_id') or run.get('generation_status') != 'ok'
                or run.get('task_identity') != report.get('task_identity')
                or run.get('report', {}).get('report_id') != report.get('report_id')):
            continue
        directory = Path(run['run_directory'])
        if '..' in directory.parts or directory.name != run['run_id'] or directory.parent.name != 'runs':
            return
        for key in ('shadow_followup', 'industry_shadow_followup'):
            filename = key + '.json'
            meta = run.get(key, {})
            if meta.get('artifact') != filename or meta.get('ranking_change_allowed') is not False:
                continue
            path = directory / filename
            try:
                _safe(path, output_root.absolute())
                if not path.is_file() or path.stat().st_size > 25_000_000:
                    continue
                with path.open('rb') as stream:
                    body = stream.read(25_000_001)
                if len(body) <= 25_000_000 and hashlib.sha256(body).hexdigest() == meta.get('sha256'):
                    yield filename, body
            except (ValueError, OSError):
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
    with st.container(key="premarket_export"):
        with st.expander("导出本期报告"):
            st.caption("HTML采用与网站一致的新版排版；本期事实、时间和风险保持不变，其他格式保留原始内容。")
            labels = {"premarket_brief.json": "JSON", "premarket_brief.md": "Markdown", "premarket_brief.html": "HTML"}
            for name, label in labels.items():
                data = render_document(report).encode("utf-8") if name.endswith(".html") else archive["files"][name]
                st.download_button(label,data,file_name=report["report_date"]+"-"+name,key="premarket_download_"+name)
            if report['schema_version'] == EXPERIMENT_SCHEMA:
                studies = dict(followup_exports(output_root, report, runs or []))
                for name, label in [('shadow_followup.json','个股评分跟踪'),('industry_shadow_followup.json','行业连续强势跟踪')]:
                    if name in studies:
                        st.download_button(label+' JSON', studies[name], file_name=report['report_date']+'-'+name,
                                           key='premarket_download_'+name)
                    else:
                        st.caption(label+'的本期核验文件暂不可用。')
