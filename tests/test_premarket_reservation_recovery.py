"""Use an isolated persisted ledger and the scheduled morning orchestration."""
import pytest

from ashare_daily.operations.budget import BudgetLedger
from ashare_daily.operations.daily import atomic_json
from test_premarket_daily import Clock, Services, invoke, setup


class CaptureModelGate(Services):
    def interpret(self, news, prepared, schedule, directory, run_id, seconds, skip_model):
        self.skipped = skip_model
        return super().interpret(news, prepared, schedule, directory, run_id, seconds, skip_model)


def recover(root, *, reservation='reserved', changes=None, same_identity=False, skip_model=False, force=False):
    cfg = setup(root)
    clock = Clock()
    services = CaptureModelGate(clock)
    old = invoke(root, cfg, services, clock, dry_run=True)
    old.update(status='interrupted', exit_code=2)
    for key, value in (changes or {}).items():
        if value is None:
            old.pop(key)
        else:
            old[key] = value
    atomic_json(root / cfg.output_directory / 'runs' / old['run_id'] / 'result.json', old)
    ledger = BudgetLedger(root / 'data/operations/runtime.sqlite3')
    if reservation:
        entry = ledger.reserve('2026-10-12', old['run_id'], 6)
        if reservation != 'reserved':
            ledger.record_usage(entry, None, reservation)
    before = ledger.summary('2026-10-12')
    if not same_identity:
        # Even a whitespace-only deployment changes the release-specific digest.
        path = root / cfg.premarket_config
        path.write_bytes(path.read_bytes() + b'\n')
    result = invoke(root, cfg, services, clock, skip_model=skip_model, force=force)
    assert result['generation_status'] == 'ok'
    assert (old['task_identity'] == result['task_identity']) is same_identity
    assert ledger.summary('2026-10-12') == before
    return services.skipped, result['model_suppressed_after_uncertain_attempt']


@pytest.mark.parametrize('reservation', ['reserved', 'timeout', 'network_error', 'unknown', 'error'])
def test_prior_uncertain_model_request_survives_release_change(tmp_path, reservation):
    assert recover(tmp_path, reservation=reservation) == (True, True)


@pytest.mark.parametrize('status', ['running', 'failed', 'interrupted'])
def test_legacy_run_without_report_date_uses_shanghai_day_and_target(tmp_path, status):
    changes = {'status': status, 'report_date': None, 'target_session_date': None,
               'started_at': '2026-10-11T23:59:00+00:00'}
    assert recover(tmp_path, changes=changes, force=True) == (True, True)


@pytest.mark.parametrize('changes', [
    {'workflow_version': 'sector-observation-daily-v1'},
    {'report_date': '2026-10-11'},
    {'target_trade_date': '2026-10-13', 'target_session_date': '2026-10-13'},
    {'report_date': None, 'started_at': '2026-10-11T08:30:00+08:00'},
    {'status': 'partial', 'generation_status': 'ok'},
])
def test_unrelated_or_resolved_runs_do_not_block_current_edition(tmp_path, changes):
    assert recover(tmp_path, changes=changes) == (False, False)


@pytest.mark.parametrize('reservation', [None, 'completed', 'ok'])
def test_changed_edition_does_not_confuse_known_outcomes_with_pending(tmp_path, reservation):
    assert recover(tmp_path, reservation=reservation) == (False, False)


def test_same_task_preserves_original_no_reissue_rule(tmp_path):
    assert recover(tmp_path, same_identity=True, reservation='ok')[0] is True


def test_operator_skip_is_not_an_uncertain_attempt(tmp_path):
    assert recover(tmp_path, same_identity=True, reservation=None, skip_model=True) == (True, False)
