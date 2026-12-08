"""The published report freezes research comparisons independently of the watchlist."""
from copy import deepcopy
import json

import pytest

from ashare_daily.premarket.archive import scan_briefs
from ashare_daily.premarket.presentation import render_body
from ashare_daily.premarket.report import report_sections, validate_brief
from test_premarket_daily import Clock, Services, invoke, setup


def test_regular_job_freezes_experiments_even_with_no_sector_archive(tmp_path):
    clock = Clock()
    services = Services(clock)
    result = invoke(tmp_path, setup(tmp_path), services, clock)
    assert result["generation_status"] == "ok"
    archives, errors = scan_briefs(tmp_path / "outputs", now=clock.now())
    assert not errors
    report = archives[0]["report"]
    assert report["schema_version"] == "premarket-brief-v8"
    assert report["trigger_kind"] == "scheduled" and report["forced_run"] is False
    assert report["rule_versions"]["shadow_rank_depths"] == "premarket-setup-rank-depths-v1"
    assert report["rule_versions"]["industry_persistence"] == "premarket-industry-persistence-v1"
    assert {group["top_n"] for group in report["shadow_rank_depths"]} == {1, 3, 5}
    damaged_ranks = deepcopy(report)
    damaged_ranks["shadow_rank_depths"][0]["methods"]["old_score"] = ["absent-security"]
    with pytest.raises(ValueError, match="premarket_rank_depth_evidence_mismatch"):
        validate_brief(damaged_ranks)
    assert report["industry_shadow"]["status"] == "unavailable"
    assert [c["name"] for c in report["watch_candidates"]]
    assert len(report["watch_candidates"]) == 5
    assert services.calls == ["market", "news", "interpret"]
    rec = result["industry_shadow_followup"]
    output = tmp_path / "outputs/research/m4/runs" / result["run_id"] / rec["artifact"]
    tracked = json.loads(output.read_text(encoding="utf-8"))
    assert tracked["ranking_change_allowed"] is False
    assert "行业连续强势对照" in render_body(report)
    assert "行业连续强势对照" in dict(report_sections(report))
    bad = deepcopy(report)
    bad["industry_shadow"]["groups"]["2d"]["status"] = "ready"
    with pytest.raises(ValueError):
        validate_brief(bad)


def test_industry_sidecar_failure_keeps_published_report_and_single_attempt(tmp_path, monkeypatch):
    from ashare_daily.premarket import industry_shadow_followup
    def damaged(*args, **kwargs):
        raise ValueError("invalid_frozen_section")
    monkeypatch.setattr(industry_shadow_followup, "compare_industry_reports", damaged)
    cfg = setup(tmp_path)
    clock = Clock()
    services = Services(clock)
    result = invoke(tmp_path, cfg, services, clock)
    assert result["generation_status"] == "ok"
    assert result["module_statuses"]["industry_shadow_followup"] == "unavailable"
    assert invoke(tmp_path, cfg, services, clock)["status"] == "reused"
    assert services.calls == ["market", "news", "interpret"]


def test_reader_exports_only_followups_bound_to_selected_edition(tmp_path):
    from ashare_daily.viewer_premarket import followup_exports
    from ashare_daily.operations.daily import read_runs
    cfg = setup(tmp_path)
    clock = Clock()
    result = invoke(tmp_path, cfg, Services(clock), clock)
    root = tmp_path / 'outputs'
    report = scan_briefs(root, now=clock.now())[0][0]['report']
    runs = read_runs(tmp_path / cfg.output_directory)
    files = dict(followup_exports(root, report, runs))
    assert set(files) == {'shadow_followup.json', 'industry_shadow_followup.json'}
    path = tmp_path / cfg.output_directory / 'runs' / result['run_id'] / 'shadow_followup.json'
    path.write_bytes(b'{}')
    assert set(dict(followup_exports(root, report, runs))) == {'industry_shadow_followup.json'}
    assert not list(followup_exports(root, {**report, 'report_id':'unrelated'}, runs))
