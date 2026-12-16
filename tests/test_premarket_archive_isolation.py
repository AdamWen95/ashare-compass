"""A broken edition must not eclipse valid history or stop the daily job."""
import hashlib
from pathlib import Path

import pytest

from ashare_daily.premarket import archive
from test_m4_viewer import app
from test_premarket_daily import Clock, Services, invoke, setup
from test_premarket_report import DUE, make_brief


def malformed_edition(root, kind):
    report = make_brief()
    report.update(published_at=DUE.isoformat(), publication_status='on_time', run_id='offline-broken')
    if kind == 'coverage':
        report['coverage'] = None
    elif kind == 'event':
        report['overnight_events'] = [None]
    elif kind == 'watermark':
        report['news_successful_cutoff_at'] = 'broken'
    elif kind == 'report':
        report = []
    identity = 'brief-' + hashlib.sha256(archive.encoded(report)).hexdigest()[:24]
    if isinstance(report, dict):
        report['report_id'] = identity
    directory = root / archive.RELATIVE_ROOT / '2026-10-12' / identity
    directory.mkdir(parents=True)
    files = {}
    for name in archive.FILES:
        body = archive.encoded(report) if name.endswith('.json') else b'offline'
        (directory / name).write_bytes(body)
        files[name] = hashlib.sha256(body).hexdigest()
    manifest = {'schema_version': 'premarket-brief-v2', 'report_id': identity, 'files': files}
    if kind == 'manifest':
        manifest = []
    elif kind == 'file_list':
        manifest['files'] = list(files)
    (directory / 'manifest.json').write_bytes(archive.encoded(manifest))
    return directory


@pytest.mark.parametrize('kind', ['manifest', 'file_list', 'report', 'coverage', 'event', 'watermark'])
def test_one_malformed_edition_is_identified_and_isolated(tmp_path, kind):
    root = tmp_path / 'outputs'
    valid = archive.publish_brief(tmp_path, make_brief(), now=DUE)
    damaged = malformed_edition(root, kind)
    with pytest.raises(ValueError):
        archive.read_published_report(root, damaged)
    reports, problems = archive.scan_briefs(root, now=DUE)
    assert [row['directory'] for row in reports] == [Path(valid['directory'])]
    assert len(problems) == 1
    assert problems[0]['report_id'] == damaged.name
    assert problems[0]['problem'] == 'archive_validation_failed'


@pytest.mark.parametrize('kind', ['manifest', 'watermark'])
def test_damaged_history_does_not_disable_publication_reuse_or_viewer(tmp_path, kind):
    root = tmp_path / 'outputs'
    malformed_edition(root, kind)
    clock = Clock('2026-10-12T09:02:00+08:00' if kind == 'watermark' else '2026-10-12T08:30:00+08:00')
    cfg = setup(tmp_path)
    services = Services(clock)
    result = invoke(tmp_path, cfg, services, clock)
    assert result['generation_status'] == 'ok'
    assert invoke(tmp_path, cfg, services, clock)['status'] == 'reused'
    assert services.calls == ([] if kind == 'watermark' else ['market', 'news', 'interpret'])
    page = app(root)
    assert not page.exception and len(page.download_button) == 5
    assert any('部分盘前早报未通过完整性检查' in message.value for message in page.warning)


@pytest.mark.parametrize('cutoff', ['broken', '2026-10-12T08:54:00', '2026-10-12T08:55:01+08:00'])
def test_invalid_coverage_watermark_never_reaches_publication(tmp_path, cutoff):
    report = {**make_brief(), 'news_successful_cutoff_at': cutoff}
    with pytest.raises(ValueError):
        archive.publish_brief(tmp_path, report, now=DUE)
    assert not (tmp_path / 'outputs').exists()


@pytest.mark.parametrize('cutoff', [None, '2026-10-08T08:55:00+08:00', '2026-10-12T00:55:00+00:00'])
def test_coverage_watermark_can_be_unknown_carried_forward_or_current(tmp_path, cutoff):
    report = {**make_brief(), 'news_successful_cutoff_at': cutoff}
    archive.publish_brief(tmp_path, report, now=DUE)
    reports, problems = archive.scan_briefs(tmp_path / 'outputs', now=DUE)
    assert not problems and reports[0]['report']['news_successful_cutoff_at'] == cutoff


def test_scanner_does_not_silence_unexpected_runtime_errors(tmp_path, monkeypatch):
    archive.publish_brief(tmp_path, make_brief(), now=DUE)

    def failing_validator(report):
        raise RuntimeError('validator failed')

    monkeypatch.setattr(archive, 'validate_brief', failing_validator)
    with pytest.raises(RuntimeError, match='validator failed'):
        archive.scan_briefs(tmp_path / 'outputs', now=DUE)
