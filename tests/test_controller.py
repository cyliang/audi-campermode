"""Synthetic vehicle snapshots and clocks; no Audi requests."""
from dataclasses import replace
from datetime import timedelta
import threading

import pytest

from audi_campermode.controller import BackendError, Controller, Observation
from audi_campermode.backend import AudiBackend, parse_observation
from audi_campermode.market import ConnectionFailure
from audi_campermode.simulation import FakeClock, SimulatedBackend
from audi_campermode.token_store import TokenStore


@pytest.fixture
def rig():
    clock = FakeClock()
    backend = SimulatedBackend(clock)
    controller = Controller(backend, clock=clock)
    return clock, backend, controller


def step(rig, seconds=0):
    clock, _, controller = rig
    clock.advance(seconds)
    controller.tick()


def running(rig):
    _, backend, controller = rig
    controller.start(7200)
    step(rig)
    assert backend.commands == ['start']
    assert controller.status()['cycles_confirmed'] == 0
    step(rig, 15)
    assert controller.status()['phase'] == 'running'


def due(rig):
    controller = rig[2]
    step(rig, controller.status()['next_check_seconds'])
    assert controller.status()['phase'] == 'wait_refresh'


def finish_cleanup(rig):
    step(rig)
    step(rig, 15)


def update_limits(controller, seconds=7200, battery=30, **kwargs):
    controller.update_limits(session_id=controller.status()['session_id'],
                             total_seconds=seconds, min_battery_percent=battery, **kwargs)


def test_edit_limits_preserves_original_start_and_cycle_schedule(rig):
    clock, backend, c = rig
    running(rig)
    clock.advance(600)
    before, events = c.status(), list(backend.events)
    update_limits(c, seconds=10800, battery=40)
    status = c.status()
    assert status['remaining_seconds'] == 10800 - clock.elapsed
    assert status['next_check_at'] == before['next_check_at']
    assert status['session_id'] == before['session_id']
    assert status['cycles_confirmed'] == before['cycles_confirmed']
    assert status['active'] and status['min_battery_percent'] == 40
    assert backend.events == events  # no stale-cache stop, read or switch
    update_limits(c, seconds=3600, battery=None)
    assert c.status()['remaining_seconds'] == 3600 - clock.elapsed


@pytest.mark.parametrize('change,reason', [('duration', 'duration'), ('battery', 'battery')])
def test_edit_limits_can_end_session_with_confirmed_cleanup(rig, change, reason):
    _, backend, c = rig
    running(rig)
    update_limits(c, seconds=10 if change == 'duration' else 7200,
                  battery=80 if change == 'battery' else 30)
    assert not c.status()['active'] and c.status()['reason'] == reason
    with pytest.raises(ValueError, match='session_not_editable'):
        update_limits(c, seconds=86400, battery=None)
    finish_cleanup(rig)
    assert c.status()['stop_confirmed']
    assert backend.commands == ['start', 'stop']


def test_disabled_threshold_can_be_enabled_and_disabled_without_restart(rig):
    _, backend, c = rig
    running(rig)
    update_limits(c, battery=None)
    assert c.status()['min_battery_percent'] is None
    update_limits(c, battery=50)
    assert c.status()['active'] and c.status()['min_battery_percent'] == 50
    assert backend.commands == ['start']


def test_settings_validation_is_atomic_and_cannot_target_another_session(rig):
    _, _, c = rig
    running(rig)
    before = c.status()
    for values in ({'total_seconds': 0}, {'total_seconds': float('nan')},
                   {'min_battery_percent': 101}, {'session_id': 'old-session'}):
        params = dict(session_id=before['session_id'], total_seconds=9000, min_battery_percent=40)
        params.update(values)
        with pytest.raises(ValueError):
            c.update_limits(**params)
        assert c.status() == before


def test_elapsed_deadline_cannot_be_extended_to_revive_session(rig):
    clock, _, c = rig
    running(rig)
    clock.advance(7200)
    with pytest.raises(ValueError, match='session_not_editable'):
        update_limits(c, seconds=86400)
    assert c.status()['reason'] == 'duration'


def test_changed_limit_cancels_start_during_restart_stop(rig):
    _, backend, c = rig
    running(rig)
    due(rig)
    original = backend.request_guarded
    def request(command, guard):
        original(command, guard)
        if command == 'stop':
            update_limits(c, battery=80)
    backend.request_guarded = request
    step(rig, 15)
    assert backend.commands == ['start', 'stop']
    assert c.status()['reason'] == 'battery'


def test_new_threshold_is_used_when_pending_refresh_returns(rig):
    _, backend, c = rig
    running(rig)
    due(rig)
    original = backend.read_state
    def read():
        update_limits(c, battery=85)  # Existing cached SOC is stale at this point.
        return original()
    backend.read_state = read
    step(rig, 15)
    assert c.status()['reason'] == 'battery'
    assert backend.commands == ['start']  # No renewal admitted under old threshold.


def test_remaining_time_drives_each_cycle_without_intermediate_off(rig):
    clock, backend, c = rig
    running(rig)
    # START at t=0, capture t=2, read t=15: due t=1502, not t=1515.
    assert c.status()['next_check_seconds'] == 1487
    before = len(backend.events)
    for _ in range(10):
        step(rig, 100)
    assert len(backend.events) == before  # no Audi polling during the wait
    backend.cycle_minutes = 20
    due(rig)
    step(rig, 15)
    assert backend.events[-3:] == ['read', 'stop', 'start']
    assert c.status()['phase'] == 'wait_start'
    step(rig, 15)
    assert c.status()['cycles_confirmed'] == 2
    assert c.status()['next_check_seconds'] == 887
    assert backend.commands == ['start', 'stop', 'start']


def test_new_external_off_is_normal_end_without_another_command(rig):
    _, backend, c = rig
    running(rig)
    backend.state, backend.end = 'off', None
    due(rig)
    step(rig, 15)
    assert c.status()['phase'] == 'stopped'
    assert c.status()['reason'] == 'vehicle_stopped'
    assert c.status()['stop_confirmed']
    assert backend.commands == ['start']


def test_only_new_soc_does_not_authorize_old_on_or_old_off(rig):
    clock, backend, c = rig
    running(rig)
    old = backend.read_state()
    due(rig)
    for state in ('off', 'on'):
        backend.read_state = lambda: replace(old, state=state, battery_captured_at=clock.utcnow())
        step(rig, 15 if state == 'off' else 5)
        assert c.status()['phase'] == 'wait_refresh'
        assert backend.commands == ['start']
    step(rig, 100)
    assert c.status()['error'] == 'confirmation_timeout'
    finish_cleanup(rig)
    assert backend.commands.count('start') == 1


def test_refresh_can_wait_for_soc_to_update(rig):
    clock, backend, c = rig
    running(rig)
    old = backend.read_state()
    actual = backend.read_state
    due(rig)
    backend.read_state = lambda: old
    step(rig, 15)
    assert c.status()['phase'] == 'wait_refresh'
    backend.read_state = actual
    step(rig, 5)
    assert backend.commands[-2:] == ['stop', 'start']


def test_intermediate_off_after_pair_is_not_external_stop(rig):
    clock, backend, c = rig
    running(rig); due(rig); step(rig, 15)
    original = backend.read_state
    backend.read_state = lambda: Observation('off', clock.utcnow(), 80, clock.utcnow(), 0)
    step(rig, 15)
    assert c.status()['phase'] == 'wait_start'
    # A newer ON can arrive later; regression behind the observed OFF cannot confirm.
    backend.read_state = lambda: Observation('on', clock.utcnow(), 80, clock.utcnow(), 29)
    step(rig, 5)
    assert c.status()['cycles_confirmed'] == 2


@pytest.mark.parametrize('remaining', [None, True, -1, float('nan'), float('inf'), 1441])
def test_invalid_remaining_cannot_confirm_or_schedule(rig, remaining):
    clock, backend, c = rig
    c.start(7200); step(rig)
    backend.read_state = lambda: Observation('on', clock.utcnow(), 80, clock.utcnow(), remaining)
    step(rig, 15)
    assert c.status()['cycles_confirmed'] == 0
    assert c.status()['next_check_at'] is None
    step(rig, 105)
    assert c.status()['error'] == 'confirmation_timeout'
    assert backend.commands == ['start']


@pytest.mark.parametrize('stamp_kind', ['old', 'missing', 'future', 'regressing'])
def test_on_must_be_captured_after_start_and_not_regress(rig, stamp_kind):
    clock, backend, c = rig
    c.start(7200); step(rig)
    old = clock.utcnow()
    if stamp_kind == 'regressing':
        backend.read_state = lambda: Observation('off', clock.utcnow(), 80, clock.utcnow(), 0)
        step(rig, 15)
    stamp = {'old': old, 'missing': None, 'future': old + timedelta(days=1),
             'regressing': old + timedelta(seconds=10)}[stamp_kind]
    backend.read_state = lambda: Observation('on', stamp, 80, clock.utcnow(), 30)
    step(rig, 5 if stamp_kind == 'regressing' else 15)
    assert c.status()['cycles_confirmed'] == 0


def test_first_start_accepts_timestamped_old_off_with_fresh_soc(rig):
    clock, backend, c = rig
    backend.read_state = lambda: Observation('off', clock.utcnow()-timedelta(hours=2), 80, clock.utcnow())
    c.start(7200); step(rig)
    assert backend.commands == ['start']


def test_initial_stale_soc_is_refreshed_before_start(rig):
    clock, backend, c = rig
    clock.advance(400)
    c.start(7200); step(rig)
    assert backend.events == ['read', 'refresh']
    step(rig, 15)
    assert backend.commands == ['start']


@pytest.mark.parametrize('battery,reason', [(20, 'battery'), (None, 'battery_unknown')])
def test_battery_blocks_restart(rig, battery, reason):
    _, backend, c = rig
    running(rig); due(rig)
    backend.battery_percent = battery
    step(rig, 15)
    assert c.status()['reason'] == reason
    assert backend.commands == ['start']


def test_short_restart_waits_for_zero_then_starts_without_stop(rig):
    _, backend, c = rig
    running(rig); due(rig)
    backend.cycle_minutes = 4
    step(rig, 15); step(rig, 15)
    assert c.status()['phase'] == 'waiting_expiry'
    assert c.status()['error'] is None
    before = list(backend.events)
    step(rig, c.status()['next_check_seconds'] - 1)
    assert backend.events == before
    backend.cycle_minutes = 30
    step(rig, 1)
    assert backend.commands == ['start', 'stop', 'start', 'start']
    step(rig, 15)
    assert c.status()['phase'] == 'running'
    assert c.status()['next_check_seconds'] == 1487


@pytest.mark.parametrize('phase', ['preflight', 'wait_start', 'running', 'wait_refresh'])
def test_manual_cancel_in_every_wait_phase(rig, phase):
    _, backend, c = rig
    if phase in ('running', 'wait_refresh'):
        running(rig)
        if phase == 'wait_refresh':
            due(rig)
    else:
        c.start(7200)
        if phase == 'wait_start':
            step(rig)
    starts = backend.commands.count('start')
    c.stop()
    assert not c.status()['active']
    assert c.status()['next_check_at'] is None
    finish_cleanup(rig)
    assert c.status()['stop_confirmed']
    assert c.status()['reason'] == 'manual'
    assert backend.commands.count('start') == starts


def test_cancel_while_stop_in_flight_prevents_paired_start(rig):
    _, backend, c = rig
    running(rig); due(rig)
    entered, release = threading.Event(), threading.Event()
    original = backend.request
    def request(command):
        original(command)
        if command == 'stop':
            entered.set()
            assert release.wait(2)
    backend.request = request
    rig[0].advance(15)
    worker = threading.Thread(target=c.tick); worker.start()
    assert entered.wait(2)
    c.stop()  # must not block behind network I/O
    assert not c.status()['active']
    release.set(); worker.join(2)
    assert not worker.is_alive()
    assert backend.commands == ['start', 'stop']
    finish_cleanup(rig)
    assert c.status()['stop_confirmed']


def test_cancel_during_read_discards_result(rig):
    _, backend, c = rig
    running(rig); due(rig)
    original = backend.read_state
    def read():
        o = original(); c.stop(); return o
    backend.read_state = read
    step(rig, 15)
    assert backend.commands == ['start']
    assert c.status()['reason'] == 'manual'


@pytest.mark.parametrize('cancel', ['manual', 'duration', 'battery_stale'])
def test_real_transport_guard_after_token_preparation(rig, cancel):
    clock, sim, c = rig
    running(rig); due(rig)
    calls = []
    def token():
        calls.append('token')
        if len(calls) == 2:  # STOP, then START; reads are synthetic.
            if cancel == 'manual': c.stop()
            else: clock.advance(7201 if cancel == 'duration' else 301)
        return 'synthetic-access'
    class Transport:
        def request(self, method, url, *, headers):
            sim.request(url.rsplit('/', 1)[-1]); return 200, {}
    backend = AudiBackend('selected-vehicle', 'https://emea.bff.cariad.digital', token,
                          transport=Transport(), live_controls_enabled=True)
    backend.read_state = sim.read_state
    c.backend = backend
    step(rig, 15)
    assert sim.commands == ['start', 'stop']
    assert c.status()['reason'] == cancel


def test_duration_crossed_during_read_cancels_restart(rig):
    clock, backend, c = rig
    running(rig); due(rig)
    original = backend.read_state
    def read():
        clock.advance(7200); return original()
    backend.read_state = read
    step(rig, 15)
    assert backend.commands == ['start']
    assert c.status()['reason'] == 'duration'


def test_wall_clock_jump_does_not_move_monotonic_schedule(rig):
    clock, backend, c = rig
    running(rig)
    remaining = c.status()['next_check_seconds']
    clock.epoch += timedelta(hours=1)
    assert c.status()['next_check_seconds'] == remaining
    before = len(backend.events)
    step(rig, remaining-1)
    assert len(backend.events) == before
    step(rig, 1)
    assert backend.events[-1] == 'refresh'


def test_suspend_only_triggers_one_refresh_not_catchup_switches(rig):
    _, backend, c = rig
    running(rig)
    step(rig, 2500)
    assert backend.events.count('refresh') == 1
    step(rig, 15)  # simulator reports natural expiry OFF
    assert c.status()['reason'] == 'vehicle_stopped'
    assert backend.commands == ['start']


def test_slots_and_last_response_are_bounded_and_accepted(rig):
    clock, backend, c = rig
    c.start(7200); step(rig)
    times = []
    def read():
        times.append(clock.monotonic())
        captured = clock.utcnow()
        if len(times) == 12:
            clock.advance(3)  # the final slot's HTTP result remains usable
            return Observation('on', captured, 80, captured, 30)
        return Observation('off', captured, 80, captured, 0)
    backend.read_state = read
    for _ in range(120): step(rig, 1)
    assert times == [*range(15, 61, 5), 90, 120]
    assert c.status()['phase'] == 'running'


def test_slow_read_skips_missed_slots(rig):
    clock, backend, c = rig
    c.start(7200); step(rig)
    calls = []
    def read():
        calls.append(clock.monotonic()); clock.advance(12)
        return Observation('off', clock.utcnow(), 80, clock.utcnow(), 0)
    backend.read_state = read
    for _ in range(100): step(rig, 1)
    assert calls[:3] == [15, 30, 45]
    assert backend.commands.count('start') == 1


def test_ambiguous_start_never_replays_and_requires_final_off(rig):
    _, backend, c = rig
    original = backend.request
    def request(command):
        original(command)
        if command == 'start': raise BackendError('network_error', retryable=True)
    backend.request = request
    c.start(7200); step(rig)
    finish_cleanup(rig)
    assert backend.commands == ['start', 'stop']
    assert c.status()['error'] == 'command_uncertain'
    assert c.status()['stop_confirmed']


def test_ambiguous_restart_stop_does_not_send_start(rig):
    _, backend, c = rig
    running(rig); due(rig)
    original = backend.request
    def request(command):
        original(command)
        if command == 'stop': raise BackendError('network_error', retryable=True)
    backend.request = request
    step(rig, 15); finish_cleanup(rig)
    assert backend.commands == ['start', 'stop', 'stop']
    assert c.status()['stop_confirmed']


def test_cleanup_read_failures_and_repeated_stop_are_finite(rig):
    _, backend, c = rig
    running(rig); c.stop(); step(rig)
    calls = []
    def read():
        calls.append(1); raise BackendError('network_error', retryable=True)
    backend.read_state = read
    for _ in range(30):
        if c.status()['phase'] != 'error': c.stop()
        step(rig, 5)
    assert len(calls) == 3
    assert backend.commands == ['start', 'stop']
    assert c.status()['phase'] == 'error'


def test_auth_failure_is_redacted_and_not_retried(rig):
    _, backend, c = rig
    calls = []
    def read():
        calls.append(1); raise BackendError('private-response', 'private-response', authorization=True)
    backend.read_state = read
    c.start(7200)
    for _ in range(10): step(rig, 5)
    assert calls == [1]
    assert backend.commands == []
    assert 'private-response' not in repr(c.status())


def test_crash_journal_prevents_replay_after_restart(rig, tmp_path):
    clock, backend, _ = rig
    journal = TokenStore(tmp_path/'switch.json')
    with journal.locked():
        c = Controller(backend, clock=clock, journal=journal)
        original = backend.request
        def request(command):
            record = journal.load_unlocked()
            assert record['start_consumed'] and record['single_start'] == 'outcome_unknown'
            original(command)
        backend.request = request
        c.start(7200); c.tick()
        new = Controller(backend, clock=clock, journal=journal)
        assert new.status()['phase'] == 'idle'
        new.tick()
        with pytest.raises(ValueError, match='confirm_stop'): new.start(7200)
        assert backend.commands == ['start']


def test_pending_cleanup_cannot_be_bypassed(rig):
    c = rig[2]
    running(rig); c.stop()
    with pytest.raises(ValueError): c.start(7200)
    step(rig)
    with pytest.raises(ValueError): c.start(7200)


@pytest.mark.parametrize('value', [None, True, '30', -1, float('nan'), float('inf'), 1441, 0, 25])
def test_parser_keeps_remaining_with_climate_snapshot(value):
    stamp = '2026-01-01T00:00:00Z'
    o = parse_observation({'climatisation': {'climatisationStatus': {'value': {
        'climatisationState': 'on', 'carCapturedTimestamp': stamp,
        'remainingClimatisationTime_min': value}}}})
    assert o.remaining_minutes == (float(value) if type(value) is int and 0 <= value <= 1440 else None)


@pytest.mark.parametrize('duration', [0, -1, True, float('inf'), float('nan'), 86401])
def test_invalid_duration_rejected(rig, duration):
    with pytest.raises(ValueError): rig[2].start(duration)


@pytest.mark.parametrize('battery', [-1, 101, True, float('nan')])
def test_invalid_threshold_rejected(rig, battery):
    with pytest.raises(ValueError): rig[2].start(120, battery)


def test_capture_during_token_preparation_cannot_confirm_start(rig):
    clock, sim, c = rig
    captured = clock.utcnow() + timedelta(seconds=2)
    def token():
        clock.advance(5)
        return 'synthetic-access'
    class Transport:
        def request(self, method, url, *, headers):
            sim.request(url.rsplit('/', 1)[-1])
            return 200, {}
    backend = AudiBackend('selected-vehicle', 'https://emea.bff.cariad.digital', token,
                          transport=Transport(), live_controls_enabled=True)
    backend.read_state = sim.read_state
    c.backend = backend
    c.start(7200); step(rig)
    backend.read_state = lambda: Observation('on', captured, 80, clock.utcnow(), 30)
    step(rig, 15)
    assert c.status()['cycles_confirmed'] == 0


def test_failed_journal_save_prevents_wire_start(rig, tmp_path):
    clock, backend, _ = rig
    journal = TokenStore(tmp_path/'switch.json')
    journal.save_unlocked = lambda _: (_ for _ in ()).throw(OSError('private-path'))
    with journal.locked():
        c = Controller(backend, clock=clock, journal=journal)
        c.start(7200); c.tick(); c.tick()
    assert backend.commands == []
    assert c.status()['phase'] == 'error'
    assert 'private-path' not in repr(c.status())


def test_cleanup_error_does_not_erase_original_failure(rig):
    _, backend, c = rig
    def read(): raise RuntimeError('private-payload')
    def request(command): raise RuntimeError('private-payload')
    backend.read_state, backend.request = read, request
    c.start(7200); step(rig); step(rig)
    status = c.status()
    assert status['error'] == 'status_unavailable'
    assert status['cleanup_error'] == 'command_failed'
    assert status['phase'] == 'error'
    assert 'private-payload' not in repr(status)


def test_authorization_failure_on_restart_stop_never_dispatches_start(rig):
    _, backend, c = rig
    running(rig); due(rig)
    def blocked(command):
        raise BackendError('invalid_assertion_headers', 'refresh', authorization=True)
    backend.request = blocked
    step(rig, 15)
    assert c.status()['authorization_code'] == 'invalid_assertion_headers'
    assert c.status()['error_stage'] == 'refresh'
    assert c.status()['phase'] == 'error'
    assert backend.commands == ['start']


def test_unknown_or_nonfinite_battery_keeps_status_json_safe(rig):
    import json
    clock, backend, c = rig
    backend.read_state = lambda: Observation('off', clock.utcnow(), float('nan'), clock.utcnow())
    c.start(7200); step(rig)
    assert c.status()['reason'] == 'battery_unknown'
    assert c.status()['battery_percent'] is None
    json.dumps(c.status(), allow_nan=False)


def test_initially_on_is_adopted_without_extra_command(rig):
    clock, backend, c = rig
    backend.read_state = lambda: Observation('on', clock.utcnow(), 80, clock.utcnow(), 25)
    c.start(7200); step(rig)
    assert c.status()['error'] is None
    assert c.status()['adopted_existing']
    assert c.status()['next_check_seconds'] == 1200
    assert backend.commands == []


@pytest.mark.parametrize('battery', [0, 1, 20, 30, 90, 100, None])
def test_user_battery_threshold_accepts_full_range_or_off(rig, battery):
    rig[2].start(7200, battery)
    assert rig[2].status()['min_battery_percent'] == battery


@pytest.mark.parametrize('value', [0, None, float('nan')])
def test_disabled_battery_protection_ignores_low_missing_and_stale_soc(rig, value):
    clock, backend, c = rig
    c.start(7200, None)
    read = backend.read_state
    backend.read_state = lambda: replace(read(), battery_percent=value,
                                         battery_captured_at=clock.utcnow()-timedelta(hours=1))
    step(rig); step(rig, 15)
    assert c.status()['phase'] == 'running'
    due(rig); step(rig, 15); step(rig, 15)
    assert backend.commands == ['start', 'stop', 'start']
    assert c.status()['phase'] == 'running'


@pytest.mark.parametrize('remaining', [0, 2, 5])
def test_takeover_at_five_minutes_or_less_runs_normal_restart(rig, remaining):
    clock, backend, c = rig
    backend._snapshot = Observation('on', clock.utcnow(), 80, clock.utcnow(), remaining)
    backend.state = 'on'
    # The synthetic car still reports ON at the renewal check.
    backend.end = clock.monotonic() + max(60, remaining * 60)
    c.start(7200); step(rig)
    assert c.status()['adopted_existing']
    assert c.status()['next_check_seconds'] == 0
    assert backend.commands == []
    step(rig); step(rig, 15)
    assert backend.commands == ['stop', 'start']
    step(rig, 15)
    assert c.status()['phase'] == 'running'


def test_stale_takeover_snapshot_is_refreshed_not_rejected(rig):
    clock, backend, c = rig
    backend.request('start'); clock.advance(200)
    c.start(7200); step(rig)
    assert c.status()['phase'] == 'wait_initial_refresh'
    step(rig, 15)
    assert c.status()['adopted_existing']
    assert c.status()['phase'] == 'running'
    assert backend.commands == ['start']  # only the pre-existing command


@pytest.mark.parametrize('remaining', [0, 1, 5])
def test_short_restart_including_zero_is_not_a_stop_reason(rig, remaining):
    clock, backend, c = rig
    running(rig); due(rig)
    backend.cycle_minutes = remaining
    step(rig, 15)
    # Explicit ON+0 is valid provider input even though the simulator models expiry.
    read = backend.read_state
    backend.read_state = lambda: replace(read(), state='on', remaining_minutes=remaining)
    step(rig, 15)
    assert c.status()['phase'] == 'waiting_expiry'
    assert c.status()['reason'] is None
    backend.read_state = read
    backend.cycle_minutes = 30
    step(rig, c.status()['next_check_seconds'])
    assert backend.commands == ['start', 'stop', 'start', 'start']
    step(rig, 15)
    assert c.status()['phase'] == 'running'


@pytest.mark.parametrize('reason', ['manual', 'duration', 'shutdown'])
def test_stop_or_deadline_during_expiry_wait_prevents_start(rig, reason):
    clock, backend, c = rig
    running(rig); due(rig); backend.cycle_minutes = 4
    step(rig, 15); step(rig, 15)
    assert c.status()['phase'] == 'waiting_expiry'
    if reason == 'duration':
        step(rig, 7200)
    else:
        c.stop(reason)
    finish_cleanup(rig)
    assert backend.commands.count('start') == 2
    assert c.status()['reason'] == reason
    assert c.status()['stop_confirmed']


def test_expiry_refresh_for_stale_soc_does_not_treat_natural_off_as_external_stop(rig):
    clock, backend, c = rig
    running(rig); due(rig); backend.cycle_minutes = 5
    step(rig, 15)
    read = backend.read_state
    backend.read_state = lambda: replace(read(), battery_captured_at=clock.utcnow()-timedelta(seconds=100))
    step(rig, 15)
    backend.read_state = read
    step(rig, c.status()['next_check_seconds'])
    assert c.status()['phase'] == 'wait_expiry_refresh'
    backend.cycle_minutes = 30
    step(rig, 15)  # fresh OFF at natural expiry authorizes the scheduled START
    assert backend.commands == ['start', 'stop', 'start', 'start']
    step(rig, 15)
    assert c.status()['phase'] == 'running'


def test_reason_survives_cleanup_timeout_and_shows_both_explanations(rig):
    clock, backend, c = rig
    running(rig); c.stop(); step(rig)
    old = backend._snapshot
    backend.read_state = lambda: old
    step(rig, 120)
    status = c.status()
    assert status['reason'] == 'manual'
    assert status['error'] is None
    assert status['cleanup_error'] == 'confirmation_timeout'
    assert '使用者已停止' in status['reason_text']
    assert '最後關閉確認' in status['cleanup_text']
    assert not status['stop_confirmed']


def test_missing_remaining_reason_is_visible_and_preserved_through_cleanup(rig):
    clock, backend, c = rig
    c.start(7200); step(rig)
    read = backend.read_state
    backend.read_state = lambda: replace(read(), remaining_minutes=None)
    step(rig, 120)
    assert c.status()['error_detail'] == 'remaining_time_missing'
    assert '缺少有效剩餘時間' in c.status()['reason_text']
    finish_cleanup(rig)
    assert c.status()['stop_confirmed']
    assert '缺少有效剩餘時間' in c.status()['reason_text']


@pytest.mark.parametrize('reason,words', [('manual','使用者'), ('duration','總時長'), ('shutdown','服務'),
                                         ('battery','停止門檻'), ('battery_unknown','有效電量'),
                                         ('battery_stale','5 分鐘'), ('vehicle_stopped','輔助空調已關閉')])
def test_stop_reasons_remain_visible_after_off_confirmation(rig, reason, words):
    _, _, c = rig
    running(rig)
    c._cancel(reason)
    finish_cleanup(rig)
    assert words in c.status()['reason_text']
    assert c.status()['stop_confirmed']


def test_unrecognized_backend_details_are_not_exposed(rig):
    _, backend, c = rig
    backend.read_state = lambda: (_ for _ in ()).throw(BackendError('private-provider-payload'))
    c.start(7200); step(rig)
    assert 'private-provider-payload' not in repr(c.status())
    assert '無法讀取車況' in c.status()['reason_text']
