"""Exercise the live owner using a synthetic backend and private temp journal."""
import threading
from unittest.mock import Mock

import pytest

from audi_campermode.controller import Controller
from audi_campermode.market import ConnectionFailure
from audi_campermode.service import VehicleService
from audi_campermode.simulation import FakeClock, SimulatedBackend
from audi_campermode.vehicle import exclusive_runtime, switch_journal


@pytest.fixture
def owner(tmp_path, monkeypatch):
    clock = FakeClock()
    backend = SimulatedBackend(clock)
    factory = Mock(return_value=backend)
    monkeypatch.setattr('audi_campermode.service.open_backend', factory)
    monkeypatch.setattr('audi_campermode.service.Controller',
                        lambda b, **kw: Controller(b, clock=clock, **kw))
    service = VehicleService(tmp_path, camper_enabled=True)
    service._wait = clock.advance
    yield service, backend, factory
    service.shutdown()


def test_live_camper_disabled_by_default_and_fields_fail_closed(tmp_path, owner):
    service, backend, factory = owner
    with pytest.raises(ValueError): VehicleService(tmp_path).camper_start({})
    for body in ({'vin': 'synthetic'}, {'target_temperature': 22}, {'start_at': 'future'},
                 {'min_battery_percent': 101}, {'total_minutes': True}):
        with pytest.raises(ValueError): service.camper_start(body)
    assert factory.call_count == 0
    assert backend.events == []


def test_full_session_persists_final_off_without_restoring_schedule(owner):
    service, backend, factory = owner
    service.camper_start({'total_minutes': 55})
    service._worker.join(5)
    assert not service._worker.is_alive()
    status = service.status()
    assert status['camper']['cycles_confirmed'] == 3
    assert status['camper']['reason'] == 'duration'
    assert status['camper']['stop_confirmed']
    assert status['operation'] is None
    assert backend.commands == ['start', 'stop', 'start', 'stop', 'start', 'stop']
    record = switch_journal(service.directory).load()
    assert record['single_stop'] == 'confirmed_off'
    assert 'start_consumed' not in record
    recreated = VehicleService(service.directory, camper_enabled=True)
    assert recreated.status()['camper'] is None
    assert recreated.status()['operation'] is None
    factory.assert_called_once_with(service.directory, controls=True)


@pytest.mark.parametrize('operation', ['camper_stop', 'vehicle_stop', 'shutdown'])
def test_stop_owns_cancellation_and_runtime_lock_for_whole_session(owner, operation):
    service, backend, _ = owner
    clock = backend.clock
    entered, release = threading.Event(), threading.Event()
    def wait(seconds):
        if service.status()['camper']['phase'] == 'running':
            entered.set()
            assert release.wait(3)
        clock.advance(seconds)
    service._wait = wait
    service.camper_start({})
    assert entered.wait(3)
    try:
        assert service.status()['camper']['next_check_at']
        with pytest.raises(ConnectionFailure):
            with exclusive_runtime(service.directory): pass
        for command in ('read', 'refresh', 'start'):
            with pytest.raises(ValueError, match='vehicle_busy'): service.submit(command, {})
        with pytest.raises(ValueError): service.camper_start({})
        if operation == 'camper_stop': service.camper_stop({})
        elif operation == 'vehicle_stop': service.submit('stop', {})
        else:
            thread = threading.Thread(target=service.shutdown)
            thread.start()
        # shutdown signals cancellation before join; wait for that signal only.
        assert service._cancel_start.wait(1)
        status = service.status()
        assert not status['camper']['active']
        assert status['camper']['next_check_at'] is None
    finally:
        release.set()
    service._worker.join(3)
    if operation == 'shutdown': thread.join(3)
    assert not service._worker.is_alive()
    assert backend.commands == ['start', 'stop']
    assert service.status()['camper']['stop_confirmed']
    with exclusive_runtime(service.directory): pass


def test_cancel_before_backend_preparation_finishes(owner):
    service, backend, factory = owner
    entered, release = threading.Event(), threading.Event()
    def open_backend(*args, **kwargs):
        entered.set()
        assert release.wait(3)
        return backend
    factory.side_effect = open_backend
    service.camper_start({})
    assert entered.wait(3)
    service.camper_stop({})
    release.set()
    service._worker.join(3)
    assert backend.commands == ['stop']
    assert service.status()['camper']['stop_confirmed']


def test_camper_stop_when_idle_does_not_touch_car(owner):
    service, backend, factory = owner
    service.camper_stop({})
    assert backend.events == []
    factory.assert_not_called()


def test_update_running_session_keeps_worker_and_rejects_updates_after_stop(owner):
    service, backend, factory = owner
    entered, release = threading.Event(), threading.Event()
    def wait(seconds):
        if service.status()['camper']['phase'] == 'running':
            entered.set()
            assert release.wait(3)
        backend.clock.advance(seconds)
    service._wait = wait
    service.camper_start({})
    assert entered.wait(3)
    try:
        worker = service._worker
        body = {'session_id': service.status()['camper']['session_id'],
                'total_minutes': 180, 'min_battery_percent': None}
        events = list(backend.events)
        service.camper_update(body)
        assert service._worker is worker
        assert backend.events == events
        assert service.status()['camper']['total_seconds'] == 10800
        assert service.status()['camper']['min_battery_percent'] is None
        service.camper_stop({})
        with pytest.raises(ValueError, match='session_not_editable'):
            service.camper_update(body)
    finally:
        release.set()
    service._worker.join(3)
    assert service.status()['camper']['stop_confirmed']
    factory.assert_called_once()


def test_update_requires_ready_session_and_explicit_valid_fields(owner):
    service, backend, factory = owner
    for body in ({}, {'total_minutes': 180},
                 {'session_id': 'old', 'total_minutes': 180, 'min_battery_percent': None},
                 {'session_id': 'old', 'total_minutes': True, 'min_battery_percent': 30}):
        with pytest.raises(ValueError):
            service.camper_update(body)
    factory.assert_not_called()
    assert backend.events == []


def test_stop_in_worker_finalization_gap_is_not_lost(owner, monkeypatch):
    service, backend, _ = owner
    # An explicit authorization failure ends without claiming the car stopped.
    from audi_campermode.controller import BackendError
    backend.read_state = lambda: (_ for _ in ()).throw(BackendError('authorization_blocked', authorization=True))
    entered, release = threading.Event(), threading.Event()
    execute = service._execute
    def delayed_execute(command):
        report = execute(command)
        if command == 'camper':
            assert service._camper_done
            entered.set()
            assert release.wait(3)
        return report
    service._execute = delayed_execute
    def single_stop(backend, journal, report):
        backend.request('stop')
        report['single_stop'] = 'confirmed_off'
    monkeypatch.setattr('audi_campermode.service.run_single_stop', single_stop)
    service.camper_start({})
    assert entered.wait(3)
    service.camper_stop({})
    release.set()
    service._worker.join(3)
    assert not service._worker.is_alive()
    assert backend.commands == ['stop']
    assert service.status()['result']['single_stop'] == 'confirmed_off'


@pytest.mark.parametrize('threshold', [None, 15, 0])
def test_live_owner_accepts_disabled_or_lower_threshold(owner, threshold):
    service, backend, _ = owner
    service.camper_start({'total_minutes': 1, 'min_battery_percent': threshold})
    service._worker.join(3)
    assert not service._worker.is_alive()
    status = service.status()['camper']
    assert status['min_battery_percent'] == threshold
    assert status['reason'] == 'duration'
    assert '總時長' in status['reason_text']
    assert status['stop_confirmed']


def test_setup_failure_has_public_reason_without_a_controller(owner):
    service, _, factory = owner
    factory.side_effect = ConnectionFailure('vehicle', 'configure_vehicle_first')
    service.camper_start({})
    service._worker.join(3)
    status = service.status()
    assert status['camper'] is None
    assert '尚未設定' in status['result']['error']['message']


def test_pending_journal_block_is_explained(owner):
    service, backend, _ = owner
    switch_journal(service.directory).save({'start_consumed': True, 'single_start': 'outcome_unknown'})
    service.camper_start({})
    service._worker.join(3)
    result = service.status()['result']
    assert result['error']['code'] == 'confirm_stop_before_retry'
    assert '上次操作結果' in result['error']['message']
    assert backend.commands == []
