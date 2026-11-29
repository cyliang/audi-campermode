"""Protocol-independent token persistence and rotation."""
from __future__ import annotations

import hashlib
import json
import math
import time

from .market import ConnectionFailure
from .token_store import TokenStore

AuthError = ConnectionFailure
PERMANENT_ERRORS = {"unauthorized_client", "invalid_client", "invalid assertion headers", "invalid_grant"}


class TokenSession:
    def __init__(self, binding: dict, store: TokenStore, refresh_request,
                 clock=time.time):
        # Binding must identify provider, market, client and API endpoints.
        if not all(isinstance(binding.get(key), str) and binding[key]
                   for key in ("provider", "country", "client_id", "token_endpoint", "vehicle_base_url")):
            raise AuthError("token_store", "invalid_service_binding", blocked=True)
        self.store = store
        self.refresh_request = refresh_request
        self.clock = clock
        self._storage_failed = False
        self.binding = hashlib.sha256(json.dumps(binding, sort_keys=True).encode()).hexdigest()

    def _check(self, state: dict) -> None:
        if self._storage_failed:
            raise AuthError("token_store", "atomic_save_failed", blocked=True)
        if state.get("binding") not in (None, self.binding):
            raise AuthError("token_store", "service_profile_changed", blocked=True)
        if state.get("block"):
            block = state["block"]
            raise AuthError(block["stage"], block["code"], blocked=True)
        if state.get("refresh_in_progress"):
            raise AuthError("refresh", "refresh_outcome_unknown", blocked=True)
        if state.get("exchange_in_progress"):
            raise AuthError("token_exchange", "exchange_outcome_unknown", blocked=True)

    def _save(self, state: dict) -> None:
        state["binding"] = self.binding
        try:
            self.store.save_unlocked(state)
        except (OSError, ValueError, TypeError):
            self._storage_failed = True
            raise AuthError("token_store", "atomic_save_failed", blocked=True) from None

    def _error(self, state, stage, status, response, *, persist=True):
        # Normalize known codes; never pass an untrusted body into an exception.
        raw_code = response.get("error", "")
        if not isinstance(raw_code, str):
            raw_code = ""
        description = response.get("error_description", "")
        text = f"{raw_code} {description}".lower()
        if "invalid assertion headers" in text:
            code = "invalid assertion headers"
        elif raw_code in PERMANENT_ERRORS:
            code = raw_code
        elif raw_code in {"expired_token", "access_denied"}:
            code = raw_code
        else:
            code = f"http_{status}" if status != 200 else "invalid_oauth_response"
        blocked = code in PERMANENT_ERRORS or code == "access_denied" or status in (401, 403)
        if blocked and persist:
            state["block"] = {"stage": stage, "code": code}
            self._save(state)
        raise AuthError(stage, code, blocked=blocked)

    def _tokens(self, response, previous=None):
        previous = previous or {}
        access = response.get("access_token")
        refresh = response.get("refresh_token") or previous.get("refresh_token")
        try:
            expires = float(response["expires_in"])
        except (KeyError, TypeError, ValueError):
            raise AuthError("token_response", "invalid_expiry") from None
        if not isinstance(access, str) or not access or not isinstance(refresh, str) or not refresh:
            raise AuthError("token_response", "required_token_missing")
        if not math.isfinite(expires) or expires <= 0 or expires > 31_536_000:
            raise AuthError("token_response", "invalid_expiry")
        tokens = {"access_token": access, "refresh_token": refresh,
                  "expires_at": self.clock() + expires, "token_type": "Bearer"}
        # Identity tokens can contain personal data; only preserve if actually returned.
        if isinstance(response.get("id_token"), str):
            tokens["id_token"] = response["id_token"]
        return tokens

    def _persist_rotation(self, state, response):
        """Preserve a newly issued refresh credential even if metadata is malformed."""
        if isinstance(response.get("refresh_token"), str) and response["refresh_token"]:
            candidate = dict(state.get("tokens", {}))
            candidate["refresh_token"] = response["refresh_token"]
            # Keep a fail-closed marker until the entire response is validated.
            state["tokens"] = candidate
            state["refresh_in_progress"] = True
            self._save(state)

    def _refresh_locked(self, state):
        previous = state.get("tokens", {})
        if not previous.get("refresh_token"):
            raise AuthError("refresh", "login_required")
        # Persist intent first: after an ambiguous outcome/crash we must not replay
        # a possibly consumed rotating refresh token.
        state["refresh_in_progress"] = True
        self._save(state)
        try:
            status, response = self.refresh_request(previous["refresh_token"])
        except ConnectionFailure as error:
            raise AuthError("refresh", error.code) from None
        if status != 200 or not response.get("access_token"):
            self._error(state, "refresh", status, response)
        self._persist_rotation(state, response)
        state["tokens"] = self._tokens(response, previous)
        state.pop("refresh_in_progress", None)
        state["refresh_succeeded_at"] = self.clock()
        self._save(state)

    def refresh(self) -> None:
        with self.store.locked():
            state = self.store.load_unlocked()
            self._check(state)
            self._refresh_locked(state)

    def has_session(self) -> bool:
        with self.store.locked():
            state = self.store.load_unlocked()
            self._check(state)
            return bool(state.get("tokens", {}).get("access_token"))

    def exchange(self, request, *, replace=False) -> None:
        with self.store.locked():
            original = self.store.load_unlocked()
            state = dict(original)
            if replace:
                for key in ("tokens", "block", "refresh_in_progress", "exchange_in_progress",
                            "login_succeeded_at", "refresh_succeeded_at"):
                    state.pop(key, None)
            else:
                self._check(state)
                if state.get("tokens"):
                    raise AuthError("token_exchange", "session_already_exists")
            # The prior session remains in the file until a new response is
            # accepted. A crash marker prevents use during an unknown outcome.
            self._save({**original, "exchange_in_progress": True})
            state["exchange_in_progress"] = True
            try:
                status, response = request()
            except ConnectionFailure as error:
                raise AuthError("token_exchange", error.code, blocked=True) from None
            if status != 200 or not response.get("access_token"):
                if replace and 400 <= status < 500:
                    self.store.save_unlocked(original)
                    self._error(state, "token_exchange", status, response, persist=False)
                self._error(state, "token_exchange", status, response)
            self._persist_rotation(state, response)
            state["tokens"] = self._tokens(response)
            state.pop("exchange_in_progress", None)
            state.pop("refresh_in_progress", None)
            state["login_succeeded_at"] = self.clock()
            self._save(state)

    def record_rejection(self, stage: str) -> None:
        with self.store.locked():
            state = self.store.load_unlocked()
            self._check(state)
            state["block"] = {"stage": stage, "code": "authorization_blocked"}
            self._save(state)

    def get_access_token(self) -> str:
        with self.store.locked():
            state = self.store.load_unlocked()
            self._check(state)
            tokens = state.get("tokens", {})
            if not tokens.get("access_token"):
                raise AuthError("session", "login_required")
            if float(tokens.get("expires_at", 0)) <= self.clock() + 60:
                self._refresh_locked(state)
            return state["tokens"]["access_token"]

    def status(self) -> dict:
        state = self.store.load()
        tokens = state.get("tokens", {})
        return {"has_tokens": bool(tokens.get("access_token")),
                "expires_at": tokens.get("expires_at"),
                "block": state.get("block"),
                "login_succeeded_at": state.get("login_succeeded_at"),
                "refresh_succeeded_at": state.get("refresh_succeeded_at"),
                "refresh_outcome_unknown": bool(state.get("refresh_in_progress"))}
