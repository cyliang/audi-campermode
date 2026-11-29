"""Single-process owner of explicitly started controller sessions."""

import math
from contextlib import nullcontext
import threading

from .controller import BackendError, Controller, valid_battery_threshold
from .status_messages import describe, MESSAGES
from .market import ConnectionFailure
from .vehicle import (configured_vin, error_summary, exclusive_runtime, open_backend, refresh_vehicle,
                      run_single_start, run_single_stop, summary, switch_journal)


class Service:
    def __init__(self, controller, *, backend_name, controls_enabled):
        self.controller = controller
        self.backend_name = backend_name
        self.controls_enabled = controls_enabled
        self._lock = threading.RLock()

    @staticmethod
    def parameters(payload):
        if set(payload) - {"total_minutes", "min_battery_percent"}:
            raise ValueError("unsupported_control")
        duration = payload.get("total_minutes", 120)
        battery = payload.get("min_battery_percent", 30)
        if type(duration) not in {int, float} or not math.isfinite(duration) or not 1 <= duration <= 1440:
            raise ValueError("invalid_duration")
        if not valid_battery_threshold(battery):
            raise ValueError("invalid_battery_threshold")
        return {"total_seconds": duration * 60, "min_battery_percent": battery}

    def start(self, payload):
        if not self.controls_enabled:
            raise ValueError("live_controls_disabled")
        params = self.parameters(payload)
        with self._lock:
            self.controller.start(**params)

    def stop(self):
        self.controller.stop("manual")

    def tick(self):
        self.controller.tick()

    def status(self):
        with self._lock:
            return {**self.controller.status(), "backend": self.backend_name,
                    "controls_enabled": self.controls_enabled, "market": "TW/zh"}


class VehicleService:
    """Run explicitly requested operations independently of HTTP connections."""

    def __init__(self, directory, *, camper_enabled=False):
        self.directory = directory
        try:
            configured_vin(directory)
            self.vehicle_configured = True
        except (ConnectionFailure, OSError, UnicodeError):
            self.vehicle_configured = False
        self._lock = threading.Lock()
        self._cancel_start = threading.Event()
        self._closing = False
        self._stop_pending = False
        self._worker = None
        self._operation = None
        self._result = None
        self._observation = None
        self._observation_restored = False
        self.camper_enabled = camper_enabled
        self._camper = None
        self._camper_done = False
        self._camper_params = None
        self._wait = threading.Event().wait
        self.on_complete = None
        self.completion_lock = nullcontext()
        self.capture_full = False
        self.snapshots = None
        self.snapshot_id = None

    def camper_start(self, payload):
        if not self.camper_enabled or set(payload) - {"total_minutes", "min_battery_percent"}:
            raise ValueError("camper_unavailable")
        params = Service.parameters(payload)
        self.submit("camper", params)

    def camper_update(self, payload):
        if not self.camper_enabled or set(payload) != {"session_id", "total_minutes", "min_battery_percent"}:
            raise ValueError("camper_unavailable")
        params = Service.parameters({key: payload[key] for key in ("total_minutes", "min_battery_percent")})
        with self._lock:
            if (self._closing or self._stop_pending or self._operation != "camper"
                    or self._camper is None or self._camper_done):
                raise ValueError("session_not_editable")
            self._camper.update_limits(session_id=payload["session_id"], **params)

    def camper_stop(self, payload):
        if payload:
            raise ValueError("unsupported_control")
        with self._lock:
            if self._operation == "camper":
                self._stop_pending = True
                self._cancel_start.set()
                if self._camper is not None and not self._camper_done:
                    self._camper.stop()

    def submit(self, command, payload):
        if command == "camper":
            if not self.camper_enabled:
                raise ValueError("camper_unavailable")
        elif command not in {"read", "refresh", "start", "stop"} or payload:
            raise ValueError("unsupported_control")
        with self._lock:
            if self._closing:
                raise ValueError("service_stopping")
            if self._operation is not None and command == "stop":
                self._stop_pending = self._operation != "stop"
                self._cancel_start.set()
                if self._operation == "camper" and self._camper is not None and not self._camper_done:
                    self._camper.stop()
                return
            if self._operation is not None:
                raise ValueError("vehicle_busy")
            self._cancel_start.clear()
            self._operation = command
            self._result = None
            if command == "camper":
                self._camper = None
                self._camper_done = False
                self._camper_params = payload
            self._worker = threading.Thread(target=self._run, args=(command,), daemon=False)
            try:
                self._worker.start()
            except RuntimeError:
                self._worker = self._operation = None
                raise

    def _execute(self, command):
        report = {"command": command}
        try:
            with exclusive_runtime(self.directory):
                backend = open_backend(self.directory, controls=command != "read")
                if command == "camper":
                    self._execute_camper(backend, report)
                elif command == "start":
                    run_single_start(backend, switch_journal(self.directory), report,
                                     cancelled=self._cancel_start.is_set)
                elif command == "stop":
                    run_single_stop(backend, switch_journal(self.directory), report)
                else:
                    if self.capture_full:
                        from .backend import parse_observation
                        if command == "refresh":
                            report["observation"] = summary(refresh_vehicle(backend, cancelled=self._cancel_start.is_set))
                        full = backend.read_full(self._cancel_start.is_set)
                        if command == "read":
                            report["observation"] = summary(parse_observation(full['data'].get('selectivestatus', {})))
                        snapshot_id = self.snapshots.put(full)
                        with self._lock:
                            self.snapshot_id = snapshot_id
                        report["snapshot_id"] = snapshot_id
                        report["snapshot_complete"] = full.get("complete", False)
                        if not full["data"]:
                            report["error"] = {"code":"status_unavailable", "stage":"read_full"}
                        if self._cancel_start.is_set():
                            report["error"] = {"code":"cancelled"}
                    else:
                        observed = backend.read_state() if command == "read" else refresh_vehicle(backend, cancelled=self._cancel_start.is_set)
                        report["observation"] = summary(observed)
        except (BackendError, ConnectionFailure) as error:
            report["error"] = error_summary(error)
        except ValueError as error:
            code = str(error)
            report["error"] = {"code": code if code in MESSAGES else "operation_failed_check_status"}
        except Exception:
            report["error"] = {"code": "operation_failed_check_status"}
        if report.get("error"):
            report["error"]["message"] = describe(report["error"]["code"], report["error"].get("stage"))
        return report

    def _execute_camper(self, backend, report):
        # Hold both process and journal locks for the whole session. Other CLI
        # operations cannot interleave a switch or replace its safety evidence.
        journal = switch_journal(self.directory)
        with journal.locked():
            controller = Controller(backend, journal=journal)
            with self._lock:
                controller.start(**self._camper_params)
                self._camper = controller
                if self._cancel_start.is_set():
                    controller.stop("shutdown" if self._closing else "manual")
            while True:
                controller.tick()
                with self._lock:
                    status = controller.status()
                    if status["observation"]:
                        self._observation = status["observation"]
                        self._observation_restored = False
                    if status["phase"] in {"stopped", "error"}:
                        # Earlier stop intent has been handled. A new stop in
                        # the short worker-finalization gap is a separate request.
                        self._camper_done = True
                        self._stop_pending = False
                if self.snapshots is not None and status['observation']:
                    self.snapshots.save_observation(status['observation'])
                if status["phase"] in {"stopped", "error"}:
                    report["camper"] = status
                    report["final_observation"] = status["observation"]
                    if status["error"]:
                        report["error"] = {"code": status["error"], "stage": status["error_stage"]}
                    return
                self._wait(0.25)

    def _run(self, command):
        interrupted = None
        while True:
            report = self._execute(command)
            observed = report.get('final_observation') or report.get('observation')
            if observed and self.snapshots is not None:
                self.snapshots.save_observation(observed)
            # Serialize finalization with facade submissions. Callback happens
            # outside the vehicle lock but before another operation is accepted.
            with self.completion_lock:
                with self._lock:
                    final = report.get("final_observation", {})
                    if observed:
                        self._observation_restored = False
                    if "climate" in final:
                        self._observation = final
                    elif "observation" in report:
                        self._observation = report["observation"]
                    if command == "camper":
                        if self._stop_pending and not report.get("camper", {}).get("stop_confirmed"):
                            self._stop_pending = False
                            interrupted = report
                            command = self._operation = "stop"
                            continue
                        self._stop_pending = False
                    elif self._stop_pending:
                        self._stop_pending = False
                        interrupted = report
                        if report.get("cleanup_stop") != "confirmed":
                            command = self._operation = "stop"
                            continue
                        report = {"command": "stop", "single_stop": "confirmed_off"}
                    if interrupted is not None:
                        report["interrupted_operation"] = interrupted
                    self._result = report
                    self._operation = None
                    callback = self.on_complete
                if callback is not None:
                    callback(report)
            return

    def status(self):
        with self._lock:
            return {"vehicle_configured": self.vehicle_configured, "snapshot_id": self.snapshot_id, "operation": self._operation, "stop_pending": self._stop_pending,
                    "result": self._result, "observation": self._observation,
                    "observation_restored":self._observation_restored,
                    "camper_enabled": self.camper_enabled,
                    "camper": self._camper.status() if self._camper else None}

    def shutdown(self):
        with self._lock:
            self._closing = True
            self._cancel_start.set()
            if self._operation == "camper" and self._camper is not None and not self._camper_done:
                self._camper.stop("shutdown")
            worker = self._worker
        if worker is not None:
            worker.join()
