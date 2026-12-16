"""Exercise the production viewer's run scanner and Streamlit download bytes."""
import hashlib
import json

import pytest
from streamlit.runtime.memory_media_file_storage import MemoryMediaFileStorage

from ashare_daily.premarket.archive import scan_briefs
from ashare_daily.viewer import scan_runs
from ashare_daily.viewer_premarket import followup_exports
from test_m4_viewer import app
from test_premarket_daily import Clock, Services, invoke, setup


@pytest.fixture
def edition(tmp_path):
    clock = Clock()
    cfg = setup(tmp_path)
    result = invoke(tmp_path, cfg, Services(clock), clock)
    root = tmp_path / 'outputs'
    directory = tmp_path / cfg.output_directory / 'runs' / result['run_id']
    archives, problems = scan_briefs(root, now=clock.now())
    assert not problems
    return root, archives[0]['report'], directory


def test_web_reader_binds_downloads_to_the_scanned_run(edition, monkeypatch):
    root, report, directory = edition
    runs, problems = scan_runs(root)
    assert not problems
    files = {name: (directory / name).read_bytes() for name in
             ('shadow_followup.json', 'industry_shadow_followup.json')}
    assert dict(followup_exports(root, report, runs)) == files

    # Capture what Streamlit registers under each real download button's URL.
    media = {}
    get_url = MemoryMediaFileStorage.get_url

    def capture(storage, file_id):
        url = get_url(storage, file_id)
        media[url] = storage.get_file(file_id)
        return url

    monkeypatch.setattr(MemoryMediaFileStorage, 'get_url', capture)
    page = app(root)
    for section in ('最新简报', '盘前简报历史'):
        if section != '最新简报':
            page.selectbox(key='archive_section').select(section).run()
        assert not page.exception
        assert not any('报告在读取时发生变化' in item.value for item in page.warning)
        assert len(page.download_button) == 5
        for name, body in files.items():
            button = page.download_button(key='premarket_download_' + name)
            download = media[button.proto.url]
            assert download.filename == report['report_date'] + '-' + name
            assert download.content == body
    page.download_button(key='premarket_download_shadow_followup.json').click().run()
    assert not page.exception and len(page.download_button) == 5


def test_bad_metadata_hides_only_the_unverified_download(edition):
    root, report, directory = edition
    path = directory / 'result.json'
    run = json.loads(path.read_bytes())
    run['shadow_followup'] = None
    path.write_text(json.dumps(run), encoding='utf-8')
    page = app(root)
    assert not page.exception
    assert len(page.download_button) == 4
    assert page.download_button(key='premarket_download_industry_shadow_followup.json')
    assert any('个股评分跟踪的本期核验文件暂不可用' in item.value for item in page.caption)
    assert not any('报告在读取时发生变化' in item.value for item in page.warning)


def test_holiday_exclusions_are_downloadable_from_main_reader(tmp_path):
    clock = Clock("2026-10-11T09:02:00+08:00")
    result = invoke(tmp_path, setup(tmp_path), Services(clock), clock)
    root = tmp_path / 'outputs'
    report = scan_briefs(root, now=clock.now())[0][0]['report']
    assert report['is_trading_day'] is False
    files = dict(followup_exports(root, report, scan_runs(root)[0]))
    assert set(files) == {'shadow_followup.json', 'industry_shadow_followup.json'}
    for body in files.values():
        excluded = json.loads(body)['excluded_reports']
        assert [row['report_id'] for row in excluded] == [result['report']['report_id']]
    page = app(root)
    assert not page.exception and len(page.download_button) == 5


def test_ambiguous_or_malformed_run_never_selects_another_directory(edition):
    root, report, directory = edition
    run = scan_runs(root)[0][0]
    for changes in ({'archive_run_id': 'another-run', 'run_directory': str(directory)},
                    {'report': []}, {'report': None}, {'task_identity': None},
                    {'generation_status': 'not_run'}, {'workflow_version': 'sector-observation-daily-v1'}):
        assert not list(followup_exports(root, report, [{**run, **changes}]))
    forged = {**run, 'run_id': '../other', 'archive_run_id': '../other'}
    assert not list(followup_exports(root, {**report, 'run_id': '../other'}, [forged]))


def test_valid_checksum_cannot_bind_another_edition_to_this_report(edition):
    root, report, directory = edition
    run = scan_runs(root)[0][0]
    path = directory / 'shadow_followup.json'
    study = json.loads(path.read_bytes())
    study['anchors'][0]['report_id'] = 'brief-' + 'e' * 24
    path.write_text(json.dumps(study), encoding='utf-8')
    run['shadow_followup']['sha256'] = hashlib.sha256(path.read_bytes()).hexdigest()
    assert set(dict(followup_exports(root, report, [run]))) == {'industry_shadow_followup.json'}


@pytest.mark.parametrize('key', ['shadow_followup', 'industry_shadow_followup'])
@pytest.mark.parametrize('problem', ['owner', 'legacy_future', 'partial_identity', 'legacy_valid'])
def test_rolling_results_cannot_expose_a_later_editions_observations(edition, key, problem):
    root, report, directory = edition
    run = scan_runs(root)[0][0]
    path = directory / (key + '.json')
    study = json.loads(path.read_bytes())
    assert study['owner_report_id'] == report['report_id']
    assert study['owner_run_id'] == report['run_id']
    if problem == 'owner':
        study['owner_report_id'] = 'brief-' + '1' * 24
    elif problem == 'partial_identity':
        del study['owner_run_id']
    else:
        del study['owner_report_id'], study['owner_run_id']
        study.pop('quote_review', None)
        if problem == 'legacy_future':
            stamp = 'observed_by' if key == 'shadow_followup' else 'as_of'
            study[stamp] = '2026-10-13T09:00:01+08:00'
    path.write_text(json.dumps(study), encoding='utf-8')
    run[key]['sha256'] = hashlib.sha256(path.read_bytes()).hexdigest()
    assert (path.name in dict(followup_exports(root, report, [run]))) is (problem == 'legacy_valid')
