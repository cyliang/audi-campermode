from contextlib import nullcontext
from datetime import timedelta
from urllib.parse import parse_qs, urlsplit

import pytest

from audi_campermode.auth0 import AUDIENCE, REDIRECT, AudiAuth0
from audi_campermode.controller import BackendError, Observation
from audi_campermode.vehicle import refresh_vehicle, run_single_start, run_single_stop, switch_journal, wait_for
from audi_campermode.market import AUTH0_TOKEN_URL, ConnectionFailure, MarketProfile, discover_market
from audi_campermode.simulation import FakeClock


class FakeTokenTransport:
    def __init__(self):
        self.forms = []

    def request(self, method, url, *, form, headers):
        assert method == "POST" and url == AUTH0_TOKEN_URL
        self.forms.append(form)
        return 200, {"access_token": "fake-access", "refresh_token": "fake-refresh", "expires_in": 3600}


def test_auth0_exchange_and_refresh_are_bound_to_new_issuer(tmp_path):
    transport = FakeTokenTransport()
    auth = AudiAuth0(MarketProfile("TW", "zh", "https://test.bff.cariad.digital", True), tmp_path, transport)
    url, state, verifier = auth.authorization()
    query = parse_qs(urlsplit(url).query)
    assert query["state"] == [state]
    assert query["code_challenge_method"] == ["S256"]
    assert query["ui_locales"] == ["zh-TW"]
    assert "prompt" not in query
    auth.exchange("fake-code", verifier)
    assert transport.forms[0]["redirect_uri"] == REDIRECT
    assert auth.session.get_access_token() == "fake-access"
    auth.session.refresh()
    assert transport.forms[1]["audience"] == AUDIENCE
    assert transport.forms[1]["grant_type"] == "refresh_token"
    assert not (tmp_path / "tokens.json").exists()


def test_open_backend_does_not_rewrite_legacy_auth_evidence(tmp_path, monkeypatch):
    from audi_campermode.vehicle import open_backend
    profile = MarketProfile('TW', 'zh', 'https://test.bff.cariad.digital', True)
    auth = AudiAuth0(profile, tmp_path)
    auth.session.store.save({'binding': auth.session.binding,
                             'block': {'stage': 'vehicle_list', 'code': 'authorization_blocked'},
                             'retired_vehicle_list_block': {'historical': True}})
    before = auth.session.store.path.read_bytes()
    monkeypatch.setattr('audi_campermode.vehicle.configured_vin', lambda _: 'synthetic-car')
    monkeypatch.setattr('audi_campermode.vehicle.discover_market', lambda: profile)
    monkeypatch.setattr('audi_campermode.backend.BodylessTransport.request',
                        lambda *args, **kwargs: pytest.fail('blocked session must not call Audi'))
    # Use an injected transport so only a synthetic identifier is needed.
    from audi_campermode.backend import AudiBackend
    monkeypatch.setattr('audi_campermode.vehicle.AudiBackend',
                        lambda *args, **kwargs: AudiBackend(*args, transport=object(), **kwargs))
    backend = open_backend(tmp_path)
    with pytest.raises(BackendError):
        backend.read_state()
    assert auth.session.store.path.read_bytes() == before


def test_tw_origin_discovery_uses_published_host_without_calling_idk():
    class Transport:
        calls = []

        def request(self, method, url):
            self.calls.append(url)
            if url.endswith("/markets"):
                return 200, {"countries": {"countrySpecifications": {"TW": {"defaultLanguage": "zh"}}}}
            return 200, {"idkLoginServiceConfigurationURLProduction":
                         "https://test.bff.cariad.digital/auth/v1/idk/oidc/openid-configuration"}

    transport = Transport()
    profile = discover_market(transport)
    assert profile.vehicle_base_url == "https://test.bff.cariad.digital"
    assert len(transport.calls) == 2 and "/TW/zh?" in transport.calls[-1]


class FakeVehicle:
    def __init__(self, clock, journal, *, start_unknown=False, charge=80, initial_off_age=0):
        self.clock = clock
        self.journal = journal
        self.state = "off"
        self.commands = []
        self.start_unknown = start_unknown
        self.charge = charge
        self.initial_off_age = initial_off_age

    def read_state(self):
        self.clock.advance(1)
        now = self.clock.utcnow()
        climate_time = now if self.commands else now - timedelta(seconds=self.initial_off_age)
        return Observation(self.state, climate_time, self.charge, now)

    def request_guarded(self, command, guard):
        with guard() if guard is not None else nullcontext():
            state = self.journal.load_unlocked()
            if command == "start":
                assert state["start_consumed"]
            else:
                assert state.get("single_stop") or state.get("cleanup_stop")
            self.commands.append(command)
            self.state = "on" if command == "start" else "off"
            if self.start_unknown and command == "start":
                raise BackendError("network_error", stage="start", retryable=True)

    def request(self, command):
        self.request_guarded(command, None)


def test_single_start_dispatches_before_read_and_confirms_fresh_on(tmp_path):
    journal = switch_journal(tmp_path)
    clock = FakeClock()
    backend = FakeVehicle(clock, journal)
    read = backend.read_state
    def check_order():
        assert backend.commands == ["start"]
        return read()
    backend.read_state = check_order
    run_single_start(backend, journal, {}, clock=clock)
    assert journal.load()["single_start"] == "confirmed_on"


@pytest.mark.parametrize('previous', [
    {'start_consumed': True, 'single_start': 'unconfirmed'},
    {'single_stop': 'unconfirmed'},
])
def test_new_single_start_dispatches_after_unconfirmed_operation(tmp_path, previous):
    journal = switch_journal(tmp_path)
    journal.save(previous)
    backend = FakeVehicle(FakeClock(), journal)
    run_single_start(backend, journal, {}, clock=backend.clock)
    assert backend.commands == ['start']
    assert journal.load()['single_start'] == 'confirmed_on'


def test_uncertain_start_is_not_replayed_and_confirms_cleanup(tmp_path):
    journal = switch_journal(tmp_path)
    clock = FakeClock()
    clock.sleep = clock.advance
    backend = FakeVehicle(clock, journal, start_unknown=True)
    report = {}
    with pytest.raises(BackendError) as error:
        run_single_start(backend, journal, report, clock=clock)
    assert error.value.code == "network_error"
    assert report["cleanup_stop"] == "confirmed"
    assert backend.commands == ["start", "stop"]


@pytest.mark.parametrize("charge", [0, 20, 30, None])
def test_single_start_does_not_apply_a_battery_threshold(tmp_path, charge):
    journal = switch_journal(tmp_path)
    clock = FakeClock()
    backend = FakeVehicle(clock, journal, charge=charge)
    run_single_start(backend, journal, {}, clock=clock)
    assert backend.commands == ["start"]
    assert journal.load()["single_start"] == "confirmed_on"


@pytest.mark.parametrize("action", ["refresh", "on", "off"])
def test_live_confirmation_polls_at_fixed_times_after_http_response(action):
    clock = FakeClock()
    clock.sleep = clock.advance
    sent_at = clock.utcnow()
    reads = []

    class StaleVehicle:
        def request_current_data(self):
            clock.advance(2)

        def read_state(self):
            reads.append(clock.monotonic())
            return Observation("off", sent_at, 79, sent_at)

    backend = StaleVehicle()
    with pytest.raises(BackendError) as error:
        if action == "refresh":
            refresh_vehicle(backend, clock=clock)
        else:
            clock.advance(2)  # Time spent waiting for the command HTTP response.
            wait_for(backend, action, clock.utcnow(), sent_at, clock)
    assert error.value.code == "vehicle_confirmation_timeout"
    assert reads == [17, 22, 27, 32, 37, 42, 47, 52, 57, 62, 92, 122]
    assert clock.monotonic() == 122


def test_slow_reads_skip_missed_slots_and_final_read_can_confirm():
    clock = FakeClock()
    clock.sleep = clock.advance
    baseline = clock.utcnow()
    reads = []

    class SlowVehicle:
        def read_state(self):
            started = clock.monotonic()
            reads.append(started)
            captured = clock.utcnow()
            clock.advance(6)
            if started == 120:
                return Observation("on", captured, 79, captured)
            return Observation("off", baseline, 79, baseline)

    confirmed = wait_for(SlowVehicle(), "on", baseline, baseline, clock)
    assert reads == [15, 25, 35, 45, 55, 90, 120]
    assert confirmed.state == "on"
    assert clock.monotonic() == 126


def test_cancel_during_start_confirmation_delay_never_reads_vehicle():
    clock = FakeClock()
    clock.sleep = clock.advance

    class UnreadVehicle:
        def read_state(self):
            pytest.fail("cancelled confirmation should not read vehicle status")

    with pytest.raises(BackendError) as error:
        wait_for(UnreadVehicle(), "on", clock.utcnow(), None, clock,
                 cancelled=lambda: clock.monotonic() >= 2)
    assert error.value.code == "switch_cancelled"
    assert clock.monotonic() == 2
