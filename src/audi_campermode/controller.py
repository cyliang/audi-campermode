"""Deterministic, bodyless climate control with vehicle-confirmed transitions.

HTTP receipts never update vehicle state. Only a timestamp captured by the car,
strictly newer than both the command and the previous observation, can confirm
that command. Runtime owners call tick() at a bounded cadence; no hidden loops
or sleeping threads live in this module.
"""

from __future__ import annotations

from dataclasses import dataclass
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
import math
import threading
import time
import uuid
from typing import Protocol

from .status_messages import describe, MESSAGES


@dataclass(frozen=True)
class Observation:
    state: str
    captured_at: datetime | None
    battery_percent: float | None
    battery_captured_at: datetime | None
    remaining_minutes: float | None = None


class BackendError(Exception):
    """Safe machine-readable failure; never store an HTTP body in this error."""

    def __init__(self, code: str, stage: str = "backend", *,
                 retryable: bool = False, authorization: bool = False):
        self.code = code
        self.stage = stage
        self.retryable = retryable
        self.authorization = authorization
        super().__init__("backend operation failed")


class DispatchCancelled(Exception):
    """Private control signal: a prepared request must not reach transport."""


class Backend(Protocol):
    def request(self, command: str) -> None: ...
    def read_state(self) -> Observation: ...

    # Live adapters must perform token acquisition / other preparation first,
    # then use `with dispatch_guard():` immediately around the actual transport
    # request. The guard must not be caught or converted to a network failure.
    def request_guarded(self, command: str, dispatch_guard) -> None: ...
    def request_current_data_guarded(self, dispatch_guard) -> None: ...


class Clock:
    def monotonic(self) -> float:
        return time.monotonic()

    def utcnow(self) -> datetime:
        return datetime.now(timezone.utc)


@dataclass(frozen=True)
class ControllerConfig:
    confirmation_timeout: float = 120
    retry_delay: float = 10
    max_read_failures: int = 3
    max_status_age: float = 180
    max_battery_age: float = 300

    def __post_init__(self):
        for field in ("confirmation_timeout", "retry_delay",
                      "max_status_age", "max_battery_age"):
            value = getattr(self, field)
            if not math.isfinite(value) or value <= 0:
                raise ValueError("controller durations must be finite and positive")
        if not 1 <= self.max_read_failures <= 5:
            raise ValueError("max_read_failures must be 1..5")


# Shared with the single-switch polling path. Slots are measured from HTTP receipt.
CONFIRMATION_READ_OFFSETS = (*range(15, 61, 5), 90, 120)


def valid_battery_threshold(value):
    return value is None or (type(value) in (int, float) and math.isfinite(value) and 0 <= value <= 100)


def valid_remaining(value):
    return (type(value) in (int, float) and math.isfinite(value)
            and 0 <= value <= 1440)


class Controller:
    """One remaining-time-driven session; tick owns I/O, stop only cancels intent.

    Journal, when supplied, must be locked by the runtime owner for the session.
    A dispatch guard linearizes a request before transport; cancellation can
    interrupt preparation and reads, but cannot retract an admitted request.
    No network call holds the state lock. There is no persistent resume intent.
    """

    def __init__(self, backend, *, clock=None, config=None, journal=None):
        self.backend = backend
        self.clock = clock or Clock()
        self.config = config or ControllerConfig()
        self.journal = journal
        self._lock = threading.RLock()
        self._tick_lock = threading.Lock()
        self._generation = 0
        self._active = False
        self._phase = "idle"
        self._reason = self._error = self._error_stage = None
        self._cleanup_error = self._cleanup_error_stage = self._authorization_code = None
        self._deadline = self._next_check = self._climate_end = None
        self._min_battery = 30
        self._latest = None
        self._watermark = self._baseline = self._command_wall = None
        self._slots = []
        self._next_attempt = 0
        self._read_failures = self._cycles = 0
        self._stop_confirmed = False
        self._record = {}
        self._error_detail = self._cleanup_detail = self._confirmation_problem = None
        self._adopted = False
        self._total_seconds = 0
        self._started_at = None
        self._session_id = None

    def start(self, total_seconds, min_battery_percent=30):
        if (type(total_seconds) not in (int, float) or not math.isfinite(total_seconds)
                or not 1 <= total_seconds <= 86400):
            raise ValueError("invalid_duration")
        if not valid_battery_threshold(min_battery_percent):
            raise ValueError("invalid_battery_threshold")
        with self._lock:
            if self._active or self._phase in {"stopping", "wait_final_stop"}:
                raise ValueError("session_already_active")
            previous = self.journal.load_unlocked() if self.journal else self._record
            if (previous.get("single_stop") in {"outcome_unknown", "unconfirmed"}
                    or (previous.get("start_consumed") and previous.get("single_start") != "confirmed_on"
                        and previous.get("cleanup_stop") != "confirmed")):
                raise ValueError("confirm_stop_before_retry")
            self._record = dict(previous)
            stamp = previous.get("final_observation", {}).get("climate_captured_at")
            self._watermark = datetime.fromisoformat(stamp) if stamp else None
            self._generation += 1
            self._active = True
            self._phase = "preflight"
            self._reason = self._error = self._error_stage = None
            self._cleanup_error = self._cleanup_error_stage = self._authorization_code = None
            self._error_detail = self._cleanup_detail = self._confirmation_problem = None
            self._adopted = False
            self._total_seconds = total_seconds
            self._started_at = self.clock.monotonic()
            self._session_id = uuid.uuid4().hex
            self._deadline = self._started_at + total_seconds
            self._next_check = self._climate_end = None
            self._min_battery = min_battery_percent
            self._latest = None
            self._cycles = self._read_failures = 0
            self._next_attempt = 0
            self._stop_confirmed = False

    def update_limits(self, *, session_id, total_seconds, min_battery_percent):
        if (type(total_seconds) not in (int, float) or not math.isfinite(total_seconds)
                or not 1 <= total_seconds <= 86400):
            raise ValueError("invalid_duration")
        if not valid_battery_threshold(min_battery_percent):
            raise ValueError("invalid_battery_threshold")
        with self._lock:
            if session_id != self._session_id or not self._active or self._expired():
                raise ValueError("session_not_editable")
            changed_battery = min_battery_percent != self._min_battery
            self._total_seconds = total_seconds
            self._deadline = self._started_at + total_seconds
            self._min_battery = min_battery_percent
            if self._expired():
                return
            # Settings edits do not turn a stale cache into an extra stop.
            # Pending reads and dispatch guards use the new limit; otherwise
            # stale SOC is evaluated at the existing scheduled vehicle update.
            if (changed_battery and self._latest is not None
                    and self._fresh_time(self._latest.battery_captured_at, self.config.max_battery_age)):
                issue = self._battery_issue(self._latest)
                if issue:
                    self._cancel(issue)

    def stop(self, reason="manual"):
        with self._lock:
            # Repeated clicks must not reset the finite cleanup window.
            if self._phase in {"stopping", "wait_final_stop"}:
                return
            self._cancel(reason if reason in {"manual", "shutdown"} else "manual")

    def _cancel(self, reason):
        self._generation += 1
        self._active = False
        self._reason = reason
        self._next_check = None
        self._phase = "stopping"
        self._stop_confirmed = False
        self._read_failures = 0

    def _save(self):
        if self.journal:
            try:
                self.journal.save_unlocked(self._record)
            except Exception:
                raise BackendError("journal_write_failed", stage="local_state") from None

    def _snapshot(self):
        o = self._latest
        battery = o.battery_percent if o else None
        if type(battery) not in (int, float) or not math.isfinite(battery) or not 0 <= battery <= 100:
            battery = None
        return {} if o is None else {
            "climate": o.state,
            "climate_captured_at": o.captured_at.isoformat() if o.captured_at else None,
            "battery_percent": battery,
            "battery_captured_at": o.battery_captured_at.isoformat() if o.battery_captured_at else None,
            "remaining_climate_minutes": o.remaining_minutes if valid_remaining(o.remaining_minutes) else None,
        }

    def status(self):
        with self._lock:
            now = self.clock.monotonic()
            return {
                "active": self._active, "phase": self._phase, "reason": self._reason,
                "error": self._error, "error_stage": self._error_stage,
                "cleanup_error": self._cleanup_error, "cleanup_error_stage": self._cleanup_error_stage,
                "authorization_code": self._authorization_code,
                "cycles_confirmed": self._cycles, "stop_confirmed": self._stop_confirmed,
                "min_battery_percent": self._min_battery, "total_seconds": self._total_seconds,
                "session_id": self._session_id,
                "adopted_existing": self._adopted,
                "error_detail": self._error_detail, "cleanup_error_detail": self._cleanup_detail,
                "reason_text": describe(self._error or self._reason, self._error_stage,
                                        self._error_detail, self._min_battery),
                "cleanup_text": describe(self._cleanup_error, self._cleanup_error_stage, self._cleanup_detail),
                "remaining_seconds": max(0, round(self._deadline - now)) if self._active else 0,
                "next_check_seconds": max(0, round(self._next_check - now)) if self._next_check is not None else None,
                "next_check_at": (self.clock.utcnow() + timedelta(seconds=self._next_check - now)).isoformat()
                    if self._next_check is not None else None,
                "climate_remaining_seconds": max(0, round(self._climate_end - now))
                    if self._active and self._climate_end is not None else None,
                "vehicle_state": self._latest.state if self._latest else "unknown",
                "battery_percent": self._snapshot().get("battery_percent"),
                "observation": self._snapshot(), "verification": "vehicle_confirmation_required",
            }

    def _fresh_time(self, stamp, limit):
        return (isinstance(stamp, datetime) and stamp.tzinfo is not None
                and 0 <= (self.clock.utcnow() - stamp).total_seconds() <= limit)

    def _battery_issue(self, o):
        if self._min_battery is None:
            return None
        value = o.battery_percent
        if type(value) not in (int, float) or not math.isfinite(value) or not 0 <= value <= 100:
            return "battery_unknown"
        if value <= self._min_battery:
            return "battery"
        if not self._fresh_time(o.battery_captured_at, self.config.max_battery_age):
            return "battery_stale"
        return None

    def _fail(self, code, stage, *, cleanup=True, detail=None):
        # Preserve the cause of ending the session even if final STOP fails.
        detail = detail if detail in MESSAGES else None
        closing = self._phase in {"stopping", "wait_final_stop"} and (self._reason or self._error)
        original_reason = self._reason if closing else "error"
        if closing:
            self._cleanup_error, self._cleanup_error_stage, self._cleanup_detail = code, stage, detail
        else:
            self._error, self._error_stage, self._error_detail = code, stage, detail
        self._cancel(original_reason)
        if not cleanup:
            self._phase = "error"

    def _timeout(self, phase):
        self._fail("confirmation_timeout", phase, cleanup=phase != "wait_final_stop",
                   detail=self._confirmation_problem)

    def _auth_failure(self, exc, stage):
        if not isinstance(exc, BackendError) or not exc.authorization:
            return False
        stages = {"markets", "market_config", "token_exchange", "token_store", "token_response",
                  "refresh", "session", "read_state", "start", "stop", "authentication", "backend", "vehicle_refresh"}
        codes = {"unauthorized_client", "invalid_assertion_headers", "invalid_grant", "invalid_client",
                 "access_denied", "authorization_blocked", "authentication_failed", "login_required",
                 "atomic_save_failed", "service_profile_changed", "refresh_outcome_unknown"}
        code = {"invalid assertion headers": "invalid_assertion_headers"}.get(exc.code, exc.code)
        self._authorization_code = code if code in codes else "authorization_blocked"
        self._fail("authorization_blocked", exc.stage if exc.stage in stages else stage,
                   cleanup=False, detail=self._authorization_code)
        return True

    def _expired(self):
        if self._active and self.clock.monotonic() >= self._deadline:
            self._cancel("duration")
            return True
        return False

    @contextmanager
    def _guard(self, command, generation):
        with self._lock:
            if generation != self._generation or self._expired():
                raise DispatchCancelled()
            if command != "stop" and not self._active:
                raise DispatchCancelled()
            if command == "start":
                issue = self._battery_issue(self._latest)
                if issue:
                    self._cancel(issue)
                    raise DispatchCancelled()
                self._record.update(start_consumed=True, single_start="outcome_unknown")
                self._record.pop("single_stop", None)
                self._record.pop("cleanup_stop", None)
            elif command == "stop":
                self._record["single_stop"] = "outcome_unknown"
            if command in {"start", "stop"}:
                self._save()  # Durable before the request may reach the car.
            self._command_wall = self.clock.utcnow()
            self._baseline = self._watermark
        yield

    def _send(self, command, generation, *, final=False, initial_refresh=False, expiry_refresh=False):
        with self._lock:
            if generation != self._generation or self._expired():
                return False
            # Also bound reconciliation when preparation fails before dispatch.
            # The guard replaces this with the actual dispatch watermark.
            self._command_wall = self.clock.utcnow()
            self._baseline = self._watermark
        try:
            guard = lambda: self._guard(command, generation)
            if command == "refresh":
                self.backend.request_current_data_guarded(guard)
            else:
                self.backend.request_guarded(command, guard)
        except DispatchCancelled:
            return False
        except Exception as exc:
            with self._lock:
                if generation != self._generation:
                    return False
                if self._auth_failure(exc, command):
                    return False
                # No START replay; ambiguous final STOP is still reconciled by reading.
                if final and isinstance(exc, BackendError) and exc.retryable:
                    self._begin_wait("wait_final_stop")
                else:
                    code = "command_uncertain" if isinstance(exc, BackendError) and exc.retryable else "command_failed"
                    if isinstance(exc, BackendError) and exc.code == "journal_write_failed":
                        code = "journal_write_failed"
                    self._fail(code, command, cleanup=not final,
                               detail=exc.code if isinstance(exc, BackendError) else None)
            return False
        with self._lock:
            if generation != self._generation:
                return False
            if command == "refresh":
                self._begin_wait("wait_initial_refresh" if initial_refresh else
                                 "wait_expiry_refresh" if expiry_refresh else "wait_refresh")
            elif command == "start":
                self._begin_wait("wait_start")
            elif final:
                self._begin_wait("wait_final_stop")
            return True

    def _begin_wait(self, phase):
        self._phase = phase
        self._confirmation_problem = {"wait_start": "on_not_confirmed",
                                      "wait_final_stop": "off_not_confirmed"}.get(phase, "climate_not_updated")
        now = self.clock.monotonic()
        offsets = [t for t in CONFIRMATION_READ_OFFSETS if t < self.config.confirmation_timeout]
        offsets.append(self.config.confirmation_timeout)
        self._slots = [now + t for t in offsets]
        self._read_failures = 0

    def _finish_off(self, reason):
        self._active = False
        self._generation += 1
        self._next_check = None
        self._stop_confirmed = True
        self._reason = reason
        self._phase = "error" if self._error else "stopped"
        self._record = {"single_stop": "confirmed_off", "final_observation": self._snapshot()}
        self._save()

    def _new_climate(self, o):
        return (self._fresh_time(o.captured_at, self.config.max_status_age)
                and self._command_wall is not None
                and o.captured_at > self._command_wall
                and (self._baseline is None or o.captured_at > self._baseline)
                and (self._watermark is None or o.captured_at >= self._watermark))

    def _climate_problem(self, o):
        if not isinstance(o.captured_at, datetime) or o.captured_at.tzinfo is None:
            return "climate_timestamp_missing"
        if o.captured_at > self.clock.utcnow():
            return "climate_timestamp_future"
        if self._watermark is not None and o.captured_at < self._watermark:
            return "climate_timestamp_regressed"
        if not self._fresh_time(o.captured_at, self.config.max_status_age):
            return "climate_data_stale"
        if not self._new_climate(o):
            return "climate_not_updated"
        if o.state not in {"on", "off"}:
            return "climate_state_unknown"
        return None

    def _accept_on(self, o, *, adopted=False):
        seconds = max(0, o.remaining_minutes * 60 - (self.clock.utcnow() - o.captured_at).total_seconds())
        self._climate_end = self.clock.monotonic() + seconds
        # A newly confirmed short cycle waits for natural expiry. Taking over
        # an existing short cycle follows the normal <=5-minute renewal check.
        short_restart = self._cycles > 0 and not adopted and seconds <= 300
        self._phase = "waiting_expiry" if short_restart else "running"
        self._next_check = self._climate_end if short_restart else self.clock.monotonic() + max(0, seconds - 300)
        self._cycles += 1
        self._adopted = self._adopted or adopted
        self._record.update(single_start="confirmed_on", final_observation=self._snapshot())
        self._save()

    def tick(self):
        if not self._tick_lock.acquire(blocking=False):
            return
        try:
            self._tick()
        except BackendError as error:
            with self._lock:
                self._fail("journal_write_failed" if error.code == "journal_write_failed" else "operation_failed",
                           "local_state", cleanup=self._phase not in {"stopping", "wait_final_stop"})
        except Exception:
            # Includes local journal failures; never leak exception text or loop forever.
            with self._lock:
                self._fail("operation_failed", "local_state",
                           cleanup=self._phase not in {"stopping", "wait_final_stop"})
        finally:
            self._tick_lock.release()

    def _tick(self):
        with self._lock:
            if self._phase in {"idle", "stopped", "error"}:
                return
            self._expired()
            generation = self._generation
            phase = self._phase
            if phase in {"running", "waiting_expiry"} and self.clock.monotonic() < self._next_check:
                return
            if phase.startswith("wait_"):
                now = self.clock.monotonic()
                # Skip missed slots after slow I/O or suspend; permit <=1s scheduler jitter.
                while self._slots and now > self._slots[0] + 1:
                    self._slots.pop(0)
                if not self._slots:
                    self._timeout(phase)
                    return
                if now < self._slots[0]:
                    return
                self._slots.pop(0)
            if phase == "preflight" and self.clock.monotonic() < self._next_attempt:
                return
        if phase == "stopping":
            self._send("stop", generation, final=True)
            return
        if phase == "waiting_expiry":
            with self._lock:
                if generation != self._generation or self._expired():
                    return
                issue = self._battery_issue(self._latest)
                self._next_check = None
                if issue and issue != "battery_stale":
                    self._cancel(issue)
                    return
                self._phase = "starting"
            if issue == "battery_stale":
                self._send("refresh", generation, expiry_refresh=True)
            else:
                self._send("start", generation)
            return
        if phase == "running":
            with self._lock:
                self._next_check = None
            self._send("refresh", generation)
            return
        try:
            o = self.backend.read_state()
            if not isinstance(o, Observation):
                raise BackendError("invalid_observation")
        except Exception as exc:
            with self._lock:
                if generation != self._generation:
                    return
                if self._auth_failure(exc, "read_state"):
                    return
                self._read_failures += 1
                if (isinstance(exc, BackendError) and exc.retryable
                        and self._read_failures < self.config.max_read_failures
                        and (phase == "preflight" or self._slots)):
                    self._next_attempt = self.clock.monotonic() + self.config.retry_delay
                else:
                    self._fail("status_unavailable", "read_state", cleanup=phase != "wait_final_stop",
                               detail=exc.code if isinstance(exc, BackendError) else None)
            return
        action = None
        with self._lock:
            if generation != self._generation or self._expired():
                return
            self._read_failures = 0
            self._latest = o
            new_climate = self._new_climate(o) if phase.startswith("wait_") else False
            if phase.startswith("wait_"):
                self._confirmation_problem = self._climate_problem(o) or (
                    "off_not_confirmed" if phase == "wait_final_stop" else "on_not_confirmed")
            stamp_valid = (isinstance(o.captured_at, datetime) and o.captured_at.tzinfo is not None
                           and o.captured_at <= self.clock.utcnow())
            regressed = stamp_valid and self._watermark is not None and o.captured_at < self._watermark
            if stamp_valid and not regressed:
                self._watermark = o.captured_at
            issue = self._battery_issue(o)
            if phase == "wait_final_stop":
                if new_climate and o.state == "off":
                    self._finish_off(self._reason)
            elif phase == "wait_refresh" and new_climate and o.state == "off":
                self._finish_off("vehicle_stopped")
            elif phase in {"preflight", "wait_initial_refresh"}:
                usable_off = stamp_valid and not regressed and o.state == "off"
                usable_on = (stamp_valid and not regressed and o.state == "on"
                             and self._fresh_time(o.captured_at, self.config.max_status_age)
                             and valid_remaining(o.remaining_minutes)
                             and (phase == "preflight" or new_climate))
                if issue in {"battery", "battery_unknown"}:
                    self._cancel(issue)
                elif not (usable_off or usable_on) or issue == "battery_stale":
                    if phase == "preflight":
                        action = "initial_refresh"
                    elif issue:
                        self._confirmation_problem = issue
                    elif new_climate and o.state == "on" and not valid_remaining(o.remaining_minutes):
                        self._confirmation_problem = "remaining_time_missing"
                elif usable_on:
                    self._accept_on(o, adopted=True)
                else:
                    self._phase = "starting"
                    action = "start"
            elif issue == "battery_stale" and phase in {"wait_refresh", "wait_expiry_refresh"} and self._slots:
                self._confirmation_problem = issue
            elif issue:
                self._cancel(issue)
            elif phase == "wait_expiry_refresh":
                if new_climate and o.state in {"on", "off"}:
                    self._phase = "starting"
                    action = "start"
            elif phase == "wait_refresh":
                if new_climate and o.state == "on":
                    self._phase = "restarting"
                    action = "restart"
            elif phase == "wait_start" and new_climate and o.state == "on":
                if valid_remaining(o.remaining_minutes):
                    self._accept_on(o)
                else:
                    self._confirmation_problem = "remaining_time_missing"
            if phase.startswith("wait_") and self._phase == phase and not self._slots and action is None:
                self._timeout(phase)
        if action == "initial_refresh":
            self._send("refresh", generation, initial_refresh=True)
        elif action == "start":
            self._send("start", generation)
        elif action == "restart":
            # One pair: no intervening read, no wait for OFF; guard again before START.
            if self._send("stop", generation):
                self._send("start", generation)
