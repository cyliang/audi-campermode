"""Narrow Audi BFF adapter: telemetry plus bodyless climate switches only.

Paths and telemetry field names derive from CarConnectivity Audi connector
cb3f53e3289da1d92b247a0d4e2fb996118ce1fb (MIT; see vendor license).
HTTP acceptance alone does not confirm vehicle execution.
"""
from __future__ import annotations

import json
import math
import re
from contextlib import nullcontext
from datetime import datetime, timezone
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

from audi_campermode.controller import BackendError, DispatchCancelled, Observation, valid_remaining
from audi_campermode.market import MYAUDI_API_HEADERS, ConnectionFailure


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class BodylessTransport:
    """One bounded HTTP attempt. Never follows redirects or logs raw data."""

    def __init__(self, timeout: float = 20):
        if not 1 <= timeout <= 60:
            raise ValueError("invalid request timeout")
        self.timeout = timeout
        self.opener = build_opener(_NoRedirect())

    def request(self, method: str, url: str, *, headers: dict):
        # Intentionally no data/json/form argument: POST has no settings body.
        request = Request(url, method=method, headers=headers)
        try:
            response = self.opener.open(request, timeout=self.timeout)
        except HTTPError as exc:
            response = exc
        except (URLError, TimeoutError, OSError):
            raise BackendError("network_error", retryable=True) from None
        with response:
            status = response.code
            raw = response.read(1024 * 1024 + 1)
        if len(raw) > 1024 * 1024:
            raise BackendError("response_too_large")
        if not raw:
            return status, {}
        try:
            payload = json.loads(raw)
        except (ValueError, UnicodeError):
            if 200 <= status < 300 and method == "GET":
                raise BackendError("invalid_response") from None
            return status, {}
        return status, payload if isinstance(payload, dict) else {}


def validate_vehicle_base_url(value: str) -> str:
    """Accept only official BFF roots, selected from market discovery."""
    parts = urlsplit(value)
    if (
        parts.scheme != "https"
        or not re.fullmatch(r"[a-z0-9-]+\.bff\.cariad\.digital", parts.hostname or "")
        or parts.username or parts.password
        or parts.port not in (None, 443)
        or parts.query or parts.fragment
        or parts.path.rstrip("/") not in ("", "/vehicle/v1")
    ):
        raise ValueError("invalid discovered vehicle service URL")
    return f"https://{parts.hostname}/vehicle/v1"


def _value(payload, *path):
    current = payload
    for key in path:
        current = current.get(key, {}) if isinstance(current, dict) else {}
    if not isinstance(current, dict):
        return {}
    value = current.get("value", current)
    return value if isinstance(value, dict) else {}


def _timestamp(value):
    if not isinstance(value, str):
        return None
    try:
        result = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if result.tzinfo is None:
            return None
        return result.astimezone(timezone.utc)
    except ValueError:
        return None


def _percentage(value):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value) if math.isfinite(value) and 0 <= value <= 100 else None


def parse_observation(payload: dict) -> Observation:
    """Missing provider timestamps remain missing; never replace with now()."""
    climate = _value(payload, "climatisation", "climatisationStatus")
    state = climate.get("climatisationState")
    if state in ("on", "heating", "cooling", "ventilation"):
        normalized = "on"
    elif state == "off":
        normalized = "off"
    else:
        normalized = "unknown"

    # Each battery candidate carries its own timestamp. Choose the newest
    # available timestamp; never attach a climate timestamp to a battery value.
    candidates = []
    ranges = _value(payload, "fuelStatus", "rangeStatus")
    for name in ("primaryEngine", "secondaryEngine"):
        engine = ranges.get(name, {})
        if isinstance(engine, dict) and engine.get("type") == "electric":
            candidates.append((engine.get("currentSOC_pct"), ranges.get("carCapturedTimestamp")))
    for group, key in (("measurements", "fuelLevelStatus"), ("charging", "batteryStatus")):
        value = _value(payload, group, key)
        candidates.append((value.get("currentSOC_pct"), value.get("carCapturedTimestamp")))
    parsed = [(_percentage(level), _timestamp(stamp)) for level, stamp in candidates]
    valid = [(level, stamp) for level, stamp in parsed if level is not None and stamp is not None]
    if valid:
        level, stamp = max(valid, key=lambda item: item[1])
    else:
        level, stamp = None, None
    remaining = climate.get("remainingClimatisationTime_min")
    return Observation(normalized, _timestamp(climate.get("carCapturedTimestamp")), level, stamp,
                       float(remaining) if valid_remaining(remaining) else None)


class AudiBackend:
    """Explicit one-vehicle adapter; it cannot write detailed settings."""

    def __init__(self, vin: str, vehicle_base_url: str, get_access_token, *,
                 transport=None, live_controls_enabled: bool = False, on_rejection=None):
        # Non-VIN synthetic identifiers are permitted for injected offline
        # transports, so tests never contain complete vehicle identification.
        if not isinstance(vin, str) or not vin or len(vin) > 64 or not re.fullmatch(r"[A-Za-z0-9_-]+", vin):
            raise ValueError("invalid private vehicle identifier")
        if transport is None and not re.fullmatch(r"[A-HJ-NPR-Z0-9]{17}", vin):
            raise ValueError("live backend requires a VIN in private configuration")
        self._vin = vin
        self._base_url = validate_vehicle_base_url(vehicle_base_url)
        self._get_access_token = get_access_token
        self._transport = transport or BodylessTransport()
        self._live_controls_enabled = live_controls_enabled is True
        self._authorization_blocked = False
        self._on_rejection = on_rejection

    def __repr__(self):
        return "AudiBackend(vehicle=<private>)"

    def _call(self, method: str, suffix: str, stage: str, *, dispatch_guard=None, collection="vehicles"):
        if self._authorization_blocked:
            raise BackendError("authorization_blocked", stage=stage, authorization=True)
        try:
            token = self._get_access_token()
        except ConnectionFailure as exc:
            self._authorization_blocked = exc.blocked
            raise BackendError(exc.code, stage=exc.stage,
                               retryable=exc.code == "network_error" and not exc.blocked,
                               authorization=exc.blocked) from None
        except Exception:
            # Never stringify arbitrary upstream exceptions: they may contain
            # credentials, bearer tokens, or the full vehicle URL.
            self._authorization_blocked = True
            raise BackendError("authentication_failed", stage="authentication", authorization=True) from None
        if not isinstance(token, str) or not token or "\r" in token or "\n" in token:
            self._authorization_blocked = True
            raise BackendError("authentication_failed", stage="authentication", authorization=True)
        url = f"{self._base_url}/{collection}/{quote(self._vin, safe='')}/{suffix}"
        headers = {**MYAUDI_API_HEADERS, "Authorization": f"Bearer {token}"}
        try:
            # Credential refresh above may be slow. Recheck cancellation,
            # duration and SOC immediately before handing the request to HTTP.
            with dispatch_guard() if dispatch_guard is not None else nullcontext():
                status, payload = self._transport.request(method, url, headers=headers)
        except DispatchCancelled:
            raise
        except BackendError as exc:
            raise BackendError(exc.code, stage=stage, retryable=exc.retryable,
                               authorization=exc.authorization) from None
        except (OSError, TimeoutError):
            raise BackendError("network_error", stage=stage, retryable=True) from None
        except Exception:
            raise BackendError("transport_error", stage=stage) from None
        # Explicit refusal is latched in this backend; token refresh/login is
        # never attempted automatically after an API authorization rejection.
        error = str(payload.get("error", "")) if isinstance(payload, dict) else ""
        description = str(payload.get("error_description", "")) if isinstance(payload, dict) else ""
        if (status in (401, 403) or error == "unauthorized_client"
                or "invalid assertion headers" in description.lower()):
            self._authorization_blocked = True
            if self._on_rejection is not None:
                self._on_rejection(stage)
            raise BackendError("authorization_blocked", stage=stage, authorization=True)
        if not 200 <= status < 300:
            raise BackendError("service_unavailable" if status >= 500 or status == 429 else "request_rejected",
                               stage=stage, retryable=status >= 500 or status == 429)
        return payload

    def read_full(self, cancelled=lambda: False):
        from .telemetry import read_full
        return read_full(self, cancelled)

    def read_trip(self, period: str):
        if period not in ("shortterm", "longterm"):
            raise ValueError("invalid trip period")
        return self._call("GET", f"{period}/last", "read_full", collection="trips")

    def read_state(self) -> Observation:
        payload = self._call("GET", "selectivestatus?jobs=climatisation,fuelStatus,measurements,charging", "read_state")
        return parse_observation(payload)

    def request_current_data(self) -> None:
        self.request_current_data_guarded(None)

    def request_current_data_guarded(self, dispatch_guard) -> None:
        if not self._live_controls_enabled:
            raise BackendError("live_controls_disabled", stage="vehicle_refresh")
        self._call("POST", "vehiclewakeup", "vehicle_refresh", dispatch_guard=dispatch_guard)

    def request(self, command: str) -> None:
        self.request_guarded(command, None)

    def request_guarded(self, command: str, dispatch_guard) -> None:
        if command not in ("start", "stop"):
            raise BackendError("unsupported_command", stage="command")
        if not self._live_controls_enabled:
            raise BackendError("live_controls_disabled", stage=command)
        self._call("POST", f"climatisation/{command}", command, dispatch_guard=dispatch_guard)
