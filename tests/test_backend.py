"""Wire contract and privacy tests with synthetic, non-VIN identifiers."""
import ast
from datetime import datetime, timezone
from enum import Enum
from pathlib import Path
from types import SimpleNamespace
import unittest

from audi_campermode.backend import AudiBackend, BodylessTransport, parse_observation
from audi_campermode.controller import BackendError
from audi_campermode.market import ConnectionFailure


STAMP = "2026-01-01T00:00:00Z"
BASE = "https://emea.bff.cariad.digital/vehicle/v1"


class FakeTransport:
    def __init__(self, status=202, payload=None):
        self.calls = []
        self.status, self.payload = status, payload or {}

    def request(self, method, url, **kwargs):
        self.calls.append((method, url, kwargs))
        return self.status, self.payload


class BackendTests(unittest.TestCase):
    def backend(self, transport, **kwargs):
        return AudiBackend("synthetic-car", BASE, lambda: "fake-bearer", transport=transport, **kwargs)

    def test_bodyless_switch_contract(self):
        transport = FakeTransport()
        backend = self.backend(transport, live_controls_enabled=True)
        backend.request("stop")
        backend.request("start")
        self.assertEqual([call[0] for call in transport.calls], ["POST", "POST"])
        self.assertTrue(transport.calls[0][1].endswith("/climatisation/stop"))
        self.assertTrue(transport.calls[1][1].endswith("/climatisation/start"))
        for _, _, kwargs in transport.calls:
            self.assertEqual(set(kwargs), {"headers"})
            self.assertNotIn("Content-Type", kwargs["headers"])

    def test_wire_request_has_no_payload_even_empty_settings(self):
        seen = []
        class Response:
            code = 204
            def read(self, size): return b""
            def __enter__(self): return self
            def __exit__(self, *args): return False
        class Opener:
            def open(self, request, timeout):
                seen.append((request, timeout))
                return Response()
        transport = BodylessTransport(timeout=5)
        transport.opener = Opener()
        transport.request("POST", BASE + "/synthetic/start", headers={})
        self.assertIsNone(seen[0][0].data)
        self.assertEqual(seen[0][0].method, "POST")
        self.assertEqual(seen[0][1], 5)

    def test_live_control_disabled_without_explicit_boolean(self):
        for flag in (False, "true", 1):
            transport = FakeTransport()
            with self.assertRaises(BackendError):
                self.backend(transport, live_controls_enabled=flag).request("start")
            self.assertFalse(transport.calls)

    def test_no_other_controls_or_settings(self):
        transport = FakeTransport()
        backend = self.backend(transport, live_controls_enabled=True)
        for command in ("settings", "temperature", "window", "START", "../start", None):
            with self.assertRaises(BackendError):
                backend.request(command)
        self.assertFalse(transport.calls)

    def test_state_carries_provider_timestamps_separately(self):
        state = parse_observation({
            "climatisation": {"climatisationStatus": {"value": {
                "climatisationState": "heating", "carCapturedTimestamp": STAMP}}},
            "fuelStatus": {"rangeStatus": {"value": {
                "carCapturedTimestamp": "2025-12-31T23:55:00Z",
                "primaryEngine": {"type": "electric", "currentSOC_pct": 75}}}}})
        self.assertEqual(state.state, "on")
        self.assertEqual(state.captured_at, datetime(2026, 1, 1, tzinfo=timezone.utc))
        self.assertLess(state.battery_captured_at, state.captured_at)
        self.assertEqual(state.battery_percent, 75)

    def test_missing_invalid_naive_timestamps_never_become_fresh(self):
        for stamp in (None, "bad", "2026-01-01T00:00:00"):
            state = parse_observation({
                "climatisation": {"climatisationStatus": {"value": {
                    "climatisationState": "off", "carCapturedTimestamp": stamp}}},
                "charging": {"batteryStatus": {"value": {"currentSOC_pct": 80}}}})
            self.assertIsNone(state.captured_at)
            self.assertIsNone(state.battery_captured_at)
            self.assertIsNone(state.battery_percent)

    def test_invalid_soc_and_unknown_climate_fail_closed(self):
        for percentage in (True, float("nan"), float("inf"), -1, 101, "80"):
            state = parse_observation({"charging": {"batteryStatus": {"value": {
                "currentSOC_pct": percentage, "carCapturedTimestamp": STAMP}}}})
            self.assertIsNone(state.battery_percent)
            self.assertEqual(state.state, "unknown")

    def test_auth_http_rejection_latches_without_relogin(self):
        for status in (401, 403):
            transport = FakeTransport(status, {"message": "must never be printed"})
            backend = self.backend(transport, live_controls_enabled=True)
            for _ in range(3):
                with self.assertRaises(BackendError) as failure:
                    backend.request("start")
                self.assertTrue(failure.exception.authorization)
                self.assertNotIn("synthetic-car", str(failure.exception))
            self.assertEqual(len(transport.calls), 1)

    def test_network_failure_is_single_attempt_and_sanitized(self):
        class Broken(FakeTransport):
            def request(self, method, url, **kwargs):
                self.calls.append(method)
                raise OSError("fake-bearer synthetic-car secret")
        transport = Broken()
        backend = self.backend(transport, live_controls_enabled=True)
        with self.assertRaises(BackendError) as failure:
            backend.request("stop")
        self.assertTrue(failure.exception.retryable)
        self.assertNotIn("secret", str(failure.exception))
        self.assertEqual(len(transport.calls), 1)

    def test_auth_error_stage_preserved(self):
        def blocked():
            raise ConnectionFailure("token_refresh", "invalid_assertion_headers", blocked=True)
        transport = FakeTransport()
        backend = AudiBackend("synthetic-car", BASE, blocked, transport=transport)
        with self.assertRaises(BackendError) as failure:
            backend.read_state()
        self.assertEqual(failure.exception.stage, "token_refresh")
        self.assertTrue(failure.exception.authorization)
        self.assertFalse(transport.calls)

    def test_endpoint_allowlist_and_private_representation(self):
        for url in ("http://emea.bff.cariad.digital", "https://evil.example/vehicle/v1",
                    "https://emea.bff.cariad.digital.evil.example", "https://user@emea.bff.cariad.digital",
                    "https://emea.bff.cariad.digital/vehicle/v1?redirect=evil"):
            with self.assertRaises(ValueError):
                AudiBackend("synthetic-car", url, lambda: "fake", transport=FakeTransport())
        self.assertNotIn("synthetic-car", repr(self.backend(FakeTransport())))


class VendorGuardTests(unittest.TestCase):
    """Execute actual fork methods with fake framework objects, no login/deps."""
    def setUp(self):
        path = Path(__file__).parents[1] / "vendor/carconnectivity-connector-audi/src/carconnectivity_connectors/audi/connector.py"
        tree = ast.parse(path.read_text())
        selected = {"set_switch_only_backend", "_is_switch_only_vin", "_send_switch_only",
                    "__on_air_conditioning_start_stop", "__on_air_conditioning_settings_change",
                    "__on_window_heating_start_stop"}
        original = next(node for node in tree.body if isinstance(node, ast.ClassDef) and node.name == "Connector")
        methods = [node for node in original.body if isinstance(node, ast.FunctionDef) and node.name in selected]
        module = ast.Module(body=[ast.ImportFrom(module="__future__", names=[ast.alias(name="annotations")], level=0),
                                 ast.ClassDef(name="Connector", bases=[], keywords=[], body=methods, decorator_list=[])], type_ignores=[])
        class Command(Enum):
            START = "start"
            STOP = "stop"
        class Vehicle: pass
        class Settings: pass
        self.Command, self.Vehicle, self.Settings = Command, Vehicle, Settings
        namespace = {"ClimatizationStartStopCommand": SimpleNamespace(Command=Command),
                     "AudiVehicle": Vehicle, "AudiClimatization": SimpleNamespace(Settings=Settings),
                     "CommandError": RuntimeError, "SetterError": RuntimeError}
        exec(compile(ast.fix_missing_locations(module), str(path), "exec"), namespace)
        self.connector = namespace["Connector"]()
        self.connector._switch_only_vins = {"synthetic-car"}
        self.connector._switch_only_backends = {}
        self.vehicle = Vehicle()
        self.vehicle.vin = SimpleNamespace(value="synthetic-car")
        # Deliberately no climatization.settings exists: early guard must not
        # inspect or populate any of the original default-setting values.
        self.command = SimpleNamespace(parent=SimpleNamespace(parent=SimpleNamespace(parent=self.vehicle)))

    def test_selected_vin_bypasses_every_default(self):
        calls = []
        self.connector.set_switch_only_backend("synthetic-car", SimpleNamespace(request=calls.append))
        method = self.connector._Connector__on_air_conditioning_start_stop
        for command in (self.Command.STOP, self.Command.START):
            method(self.command, {"command": command})
        self.assertEqual(calls, ["stop", "start"])

    def test_selected_vin_refuses_detail_arguments_and_missing_backend(self):
        method = self.connector._Connector__on_air_conditioning_start_stop
        with self.assertRaisesRegex(RuntimeError, "Detailed"):
            method(self.command, {"command": self.Command.START, "target_temperature": 22})
        with self.assertRaisesRegex(RuntimeError, "not been attached"):
            method(self.command, {"command": self.Command.START})

    def test_settings_and_window_heating_blocked_before_access(self):
        settings = self.Settings()
        settings.parent = SimpleNamespace(parent=self.vehicle)
        attribute = SimpleNamespace(parent=settings)
        with self.assertRaisesRegex(RuntimeError, "prohibited"):
            self.connector._Connector__on_air_conditioning_settings_change(attribute, 22)
        with self.assertRaisesRegex(RuntimeError, "prohibited"):
            self.connector._Connector__on_window_heating_start_stop(self.command, {"command": self.Command.START})


if __name__ == "__main__":
    unittest.main()
