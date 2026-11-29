"""Local control API tests: authorization and explicit start/stop intent."""
from datetime import datetime, timedelta, timezone
from http.client import HTTPConnection
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import threading
import unittest
from unittest.mock import patch
from urllib.parse import urlencode

from audi_campermode.controller import BackendError, Observation
from audi_campermode.service import Service, VehicleService
from audi_campermode.web import make_server


class SpyController:
    def __init__(self):
        self.starts, self.stops = [], []
        self.active = False
        self.ticks = 0
        self.fail = False

    def start(self, **kwargs):
        if self.fail:
            raise RuntimeError("private provider response must never appear")
        if self.active:
            raise ValueError("already active")
        self.starts.append(kwargs)
        self.active = True

    def stop(self, reason):
        self.stops.append(reason)
        self.active = False

    def tick(self):
        self.ticks += 1

    def status(self):
        return {"active": self.active, "phase": "preflight" if self.active else "idle",
                "cycles_confirmed": 2, "vehicle_state": "unknown", "remaining_seconds": 0}


class ServiceTests(unittest.TestCase):
    def setUp(self):
        self.controller = SpyController()
        self.service = Service(self.controller, backend_name="simulated", controls_enabled=True)

    def test_immediate_start_uses_exact_parameters(self):
        self.service.start({"total_minutes": 90, "min_battery_percent": 35})
        self.service.tick()
        self.service.tick()
        self.assertEqual(self.controller.starts, [{"total_seconds": 5400, "min_battery_percent": 35}])

    def test_manual_stop_does_not_restart_on_tick(self):
        self.service.start({})
        self.service.stop()
        self.service.tick()
        self.assertEqual(len(self.controller.starts), 1)
        self.assertEqual(self.controller.stops, ["manual"])

    def test_total_duration_allows_exactly_24_hours(self):
        self.service.start({"total_minutes": 1440, "min_battery_percent": None})
        self.assertEqual(self.controller.starts, [{"total_seconds": 86400, "min_battery_percent": None}])

    def test_invalid_and_unsupported_controls_never_reach_controller(self):
        for payload in ({"target_temperature": 22}, {"window_heating": False},
                        {"total_minutes": float("nan")}, {"total_minutes": True},
                        {"min_battery_percent": -1}, {"total_minutes": 1441},
                        {"start_at": "2099-01-01T00:00:00Z"}):
            with self.assertRaises(ValueError):
                self.service.start(payload)
        self.assertFalse(self.controller.starts)

    def test_disabled_control_cannot_start(self):
        self.service.controls_enabled = False
        with self.assertRaises(ValueError):
            self.service.start({})
        self.assertFalse(self.controller.starts)

    def test_recreated_service_stays_idle_without_implicit_start(self):
        self.service.start({})
        fresh_controller = SpyController()
        fresh = Service(fresh_controller, backend_name="simulated", controls_enabled=True)
        fresh.tick()
        self.assertFalse(fresh.status()["active"])
        self.assertNotIn("schedule", fresh.status())
        self.assertFalse(fresh_controller.starts)


class WebTests(unittest.TestCase):
    def setUp(self):
        self.controller = SpyController()
        self.service = Service(self.controller, backend_name="simulated", controls_enabled=True)
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.vehicle = VehicleService(Path(directory.name))
        self.addCleanup(self.vehicle.shutdown)
        self.directory = Path(directory.name)
        self.start_server(live=True)

    def start_server(self, *, live):
        self.server = make_server(None if live else self.service, self.directory, port=0,
                                  https_origin="https://camp.example.invalid", audi_enabled=live,
                                  vehicle=self.vehicle if live else None)
        self.thread = threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True)
        self.thread.start()
        self.port = self.server.server_address[1]

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(2)

    def use_simulation(self):
        self.tearDown()
        self.start_server(live=False)

    def request(self, method, path, body=None, headers=None):
        connection = HTTPConnection("127.0.0.1", self.port, timeout=2)
        outgoing = {"Content-Type": "application/json"}
        outgoing.update(headers or {})
        if isinstance(body, dict):
            body = json.dumps(body)
        connection.request(method, path, body, outgoing)
        response = connection.getresponse()
        result = response.status, dict(response.getheaders()), response.read().decode()
        connection.close()
        return result

    def control_headers(self):
        status, headers, raw = self.request("GET", "/api/status")
        self.assertEqual(status, 200)
        self.assertNotIn("Set-Cookie", headers)
        return {"X-CSRF-Token": json.loads(raw)["csrf"]}

    def test_status_and_health_are_available_without_login(self):
        self.assertEqual(self.request("GET", "/health")[0], 200)
        self.assertEqual(self.request("GET", "/api/status")[0], 200)
        self.assertEqual(self.request("GET", "/api/status", headers={"Host": "other.invalid"})[0], 400)
        self.assertEqual(self.request("POST", "/api/vehicle/start", {})[0], 403)
        self.assertFalse(self.controller.starts)

    def test_real_server_exposes_no_simulation_routes_or_status(self):
        headers = self.control_headers()
        status = json.loads(self.request('GET', '/api/status')[2])
        self.assertEqual(status['backend'], 'audi')
        self.assertNotIn('phase', status)
        self.assertNotIn('controls_enabled', status)
        for path in ('/api/start', '/api/stop'):
            self.assertEqual(self.request('POST', path, {}, headers)[0], 404)
        self.assertFalse(self.controller.starts)
        self.assertFalse(self.controller.stops)

    def test_simulation_server_has_separate_page_and_no_vehicle_routes(self):
        self.use_simulation()
        page = self.request('GET', '/')[2]
        self.assertIn('id="dashboard"', page)
        self.assertNotIn('id="liveCamper"', page)
        self.assertEqual(json.loads(self.request('GET', '/api/status')[2])['backend'], 'simulated')
        self.assertEqual(self.request('POST', '/api/vehicle/start', {}, self.control_headers())[0], 403)

    def test_legacy_start_field_is_rejected_without_vehicle_work(self):
        with patch('audi_campermode.service.open_backend') as backend:
            for value in (True, False):
                self.assertEqual(self.request('POST', '/api/vehicle/start', {'allow_stale_off': value},
                                              self.control_headers())[0], 409)
            backend.assert_not_called()

    def test_csrf_and_cross_origin_controls_denied(self):
        headers = self.control_headers()
        self.assertEqual(self.request("POST", "/api/vehicle/start", {}, {**headers, "Sec-Fetch-Site": "cross-site"})[0], 403)
        self.assertEqual(self.request("POST", "/api/vehicle/start", {}, {**headers, "Origin": "https://other.invalid"})[0], 403)
        self.assertEqual(self.request("POST", "/api/vehicle/start", {}, {**headers, "X-CSRF-Token": "é"})[0], 403)
        self.assertFalse(self.controller.starts)

    def test_start_and_stop_use_limited_fields(self):
        self.use_simulation()
        headers = self.control_headers()
        self.assertEqual(self.request("POST", "/api/start", {"target_temperature": 22}, headers)[0], 409)
        status, _, raw = self.request("POST", "/api/start", {"total_minutes": 60}, headers)
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(raw)["cycles_confirmed"], 2)
        self.assertEqual(self.request("POST", "/api/stop", {}, headers)[0], 200)
        self.assertEqual(self.controller.stops, ["manual"])

    def test_provider_exception_cannot_leak_into_response(self):
        self.use_simulation()
        headers = self.control_headers()
        self.controller.fail = True
        status, _, raw = self.request("POST", "/api/start", {}, headers)
        self.assertEqual(status, 503)
        self.assertEqual(json.loads(raw), {"error": "operation_failed_check_status",
                                          "message": "操作未完成，請確認車況後再試。"})
        self.assertNotIn("private provider", raw)

    def test_audi_entry_and_pasted_callback_behind_https_proxy(self):
        proxy = {"Host": "camp.example.invalid"}
        with patch("audi_campermode.login_web.discover_market") as discover, \
                patch("audi_campermode.login_web.AudiAuth0") as auth_class:
            status, _, page = self.request("GET", "/audi", headers=proxy)
            self.assertEqual(status, 200)
            self.assertIn('href="/audi/start"', page)
            discover.assert_not_called()

            auth = auth_class.return_value
            target = "https://group.identity.vwgroup.io/authorize?state=test-state"
            auth.authorization.return_value = (target, "test-state", "test-verifier")
            status, headers, _ = self.request("GET", "/audi/start", headers=proxy)
            self.assertEqual(status, 303)
            self.assertEqual(headers["Location"], target)
            self.assertIn("Secure", headers["Set-Cookie"])

            headers = {**proxy, "Content-Type": "application/x-www-form-urlencoded", "Origin": "null"}
            callback = "localhost:8080/myaudi-callback?code=test-code&state="
            invalid = urlencode({"callback": callback + "wrong-state"})
            valid = urlencode({"callback": callback + "test-state"})
            self.assertEqual(self.request("POST", "/audi/callback", invalid, headers)[0], 400)
            auth.exchange.assert_not_called()
            status, response_headers, _ = self.request("POST", "/audi/callback", valid, headers)
            self.assertEqual(status, 303)
            self.assertEqual(response_headers["Location"], "/audi")
            self.assertEqual(self.request("POST", "/audi/callback", valid, headers)[0], 409)
            auth.exchange.assert_called_once_with("test-code", "test-verifier", replace=True)

    def test_dashboard_uses_actual_controller_status_keys(self):
        status, headers, page = self.request("GET", "/")
        self.assertEqual(status, 200)
        self.assertEqual(headers["Cache-Control"], "no-store")
        self.assertIn('href="/audi"', page)
        self.assertIn("c.cycles_confirmed", page)
        self.assertNotIn('id="dashboard"', page)
        self.assertIn("wait_final_stop", page)
        self.assertIn("preflight", page)
        self.assertNotIn("allowStaleOff", page)
        self.assertNotIn("target_temperature", page)
        self.assertNotIn("seat_heating", page)
        self.assertNotIn('datetime-local', page)
        self.assertNotIn('id="schedule"', page)

    def test_removed_future_start_route_and_field_cannot_start_anything(self):
        headers = self.control_headers()
        payload = {'start_at': '2099-01-01T00:00:00Z', 'total_minutes': 120}
        with patch('audi_campermode.service.open_backend') as backend:
            self.assertEqual(self.request('POST', '/api/schedule', payload, headers)[0], 404)
            self.assertEqual(self.request('POST', '/api/start', payload, headers)[0], 404)
            self.vehicle.camper_enabled = True
            self.assertEqual(self.request('POST', '/api/camper/start', payload, headers)[0], 409)
            self.assertFalse(self.controller.starts)
            backend.assert_not_called()

    def test_real_read_is_explicit_and_preserves_both_vehicle_timestamps(self):
        climate_time = datetime(2026, 1, 1, tzinfo=timezone.utc)
        battery_time = climate_time + timedelta(minutes=4)
        path = "/api/vehicle/read"
        with patch("audi_campermode.service.open_backend") as open_backend:
            headers = self.control_headers()
            self.assertEqual(self.request("GET", path)[0], 404)
            self.assertEqual(self.request("POST", path, {})[0], 403)
            self.assertEqual(self.request("POST", path, {"vin": "synthetic-car"}, headers)[0], 409)
            open_backend.assert_not_called()

            backend = open_backend.return_value
            backend.read_state.return_value = Observation("off", climate_time, 79, battery_time)
            self.assertEqual(self.request("POST", path, {}, headers)[0], 202)
            self.vehicle.shutdown()
            status = json.loads(self.request("GET", "/api/status")[2])["vehicle"]
            self.assertEqual(status["observation"], {"climate": "off", "battery_percent": 79,
                              "climate_captured_at": climate_time.isoformat(),
                              "battery_captured_at": battery_time.isoformat(),
                              "remaining_climate_minutes": None})
            self.assertEqual(status["result"]["command"], "read")
            open_backend.assert_called_once_with(self.vehicle.directory, controls=False)
            backend.read_state.assert_called_once()
            backend.request.assert_not_called()
            backend.request_current_data.assert_not_called()

    def test_stop_cancels_a_pending_real_start_and_runs_a_single_stop(self):
        preflight = threading.Event()
        checked = threading.Event()

        def start(backend, journal, report, *, cancelled):
            preflight.set()
            self.assertTrue(checked.wait(2))
            self.assertTrue(cancelled())
            raise BackendError("switch_cancelled", stage="start")

        def stop(backend, journal, report):
            report["single_stop"] = "confirmed_off"

        with patch("audi_campermode.service.open_backend"), \
                patch("audi_campermode.service.run_single_start", side_effect=start) as run_start, \
                patch("audi_campermode.service.run_single_stop", side_effect=stop) as run_stop:
            headers = self.control_headers()
            self.assertEqual(self.request("POST", "/api/vehicle/start", {}, headers)[0], 202)
            self.assertTrue(preflight.wait(2))
            self.assertEqual(self.request("POST", "/api/vehicle/read", {}, headers)[0], 409)
            self.assertEqual(self.request("POST", "/api/vehicle/stop", {}, headers)[0], 202)
            self.assertTrue(self.vehicle.status()["stop_pending"])
            checked.set()
            self.vehicle.shutdown()
            result = self.vehicle.status()["result"]
            self.assertEqual(result["command"], "stop")
            self.assertEqual(result["single_stop"], "confirmed_off")
            self.assertEqual(result["interrupted_operation"]["error"]["code"], "switch_cancelled")
            run_start.assert_called_once()
            run_stop.assert_called_once()

    def test_camper_routes_require_csrf_and_explicit_enablement(self):
        headers = self.control_headers()
        with patch("audi_campermode.service.open_backend") as backend:
            self.assertEqual(self.request("POST", "/api/camper/start", {})[0], 403)
            self.assertEqual(self.request("POST", "/api/camper/start", {}, headers)[0], 409)
            self.assertEqual(self.request("POST", "/api/camper/stop", {}, headers)[0], 202)
            backend.assert_not_called()
        with patch.object(self.vehicle, "camper_start") as start, patch.object(self.vehicle, "camper_stop") as stop:
            params = {"total_minutes": 90, "min_battery_percent": 35}
            self.assertEqual(self.request("POST", "/api/camper/start", params, headers)[0], 202)
            start.assert_called_once_with(params)
            self.assertEqual(self.request("POST", "/api/camper/stop", {}, headers)[0], 202)
            stop.assert_called_once_with({})
            bad = {**headers, "Origin": "https://other.example.invalid"}
            self.assertEqual(self.request("POST", "/api/camper/start", params, bad)[0], 403)
            self.assertEqual(start.call_count, 1)

    def test_invalid_threshold_is_explained_without_starting(self):
        self.vehicle.camper_enabled = True
        with patch("audi_campermode.service.open_backend") as backend:
            status, _, raw = self.request("POST", "/api/camper/start",
                                          {"min_battery_percent": 101}, self.control_headers())
            self.assertEqual(status, 409)
            self.assertIn("0 至 100%", json.loads(raw)["message"])
            backend.assert_not_called()

    def test_camper_update_route_requires_csrf_origin_and_passes_session(self):
        headers = self.control_headers()
        body = {'session_id': 'synthetic-session', 'total_minutes': 180, 'min_battery_percent': None}
        with patch.object(self.vehicle, 'camper_update') as update:
            self.assertEqual(self.request('POST', '/api/camper/update', body)[0], 403)
            self.assertEqual(self.request('POST', '/api/camper/update', body,
                                         {**headers, 'Origin': 'https://other.example.invalid'})[0], 403)
            update.assert_not_called()
            self.assertEqual(self.request('POST', '/api/camper/update', body, headers)[0], 202)
            update.assert_called_once_with(body)


if __name__ == "__main__":
    unittest.main()
