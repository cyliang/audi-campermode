"""AudiConnect #905 Auth0 protocol with a user-operated browser."""
import base64
import hashlib
import secrets
from urllib.parse import urlencode

from .market import AUTH0_TOKEN_URL, MYAUDI_API_HEADERS, ConnectionFailure, JsonTransport
from .token_session import TokenSession
from .token_store import TokenStore
from .account_reset import reset_pending

# #905 uses this public identifier for its Auth0 issuer when the market omits it.
PUBLIC_CLIENT = "09b6cbec-cd19-4589-82fd-363dfa8c24da@apps_vw-dilab_com"
AUTHORIZE = "https://group.identity.vwgroup.io/authorize"
LOGOUT = "https://group.identity.vwgroup.io/v2/logout?federated"
REDIRECT = "http://localhost:8080/myaudi-callback"
AUDIENCE = "https://api.cariad.com"
SCOPE = "openid profile offline_access"


class AudiAuth0:
    def __init__(self, profile, directory, transport=None):
        if (profile.country, profile.language) != ("TW", "zh"):
            raise ConnectionFailure("market", "taiwan_market_required")
        self.client = profile.published_client_id or PUBLIC_CLIENT
        self.transport = transport or JsonTransport()
        self.refresh_transport = transport or JsonTransport(default_headers={
            "Accept": "application/json", "User-Agent": MYAUDI_API_HEADERS["User-Agent"],
        })
        self.session = TokenSession({
            "provider": "audi_auth0", "country": profile.country, "language": profile.language,
            "client_id": self.client, "token_endpoint": AUTH0_TOKEN_URL, "audience": AUDIENCE,
            "vehicle_base_url": profile.vehicle_base_url,
        }, TokenStore(directory / "auth0" / "tokens.json"), self._refresh)

    def authorization(self):
        state = secrets.token_urlsafe(32)
        verifier = secrets.token_urlsafe(48)
        challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
        url = AUTHORIZE + "?" + urlencode({
            "client_id": self.client, "audience": AUDIENCE, "redirect_uri": REDIRECT,
            "response_type": "code", "scope": SCOPE, "code_challenge": challenge,
            "code_challenge_method": "S256", "state": state, "ui_locales": "zh-TW",
        })
        return url, state, verifier

    def _token(self, transport, **form):
        return transport.request("POST", AUTH0_TOKEN_URL, form={"client_id": self.client, **form},
                                 headers={"Accept-Charset": "utf-8"})

    def exchange(self, code, verifier, *, replace=False):
        self.session.exchange(
            lambda: self._token(self.transport, grant_type="authorization_code", code=code,
                                code_verifier=verifier, redirect_uri=REDIRECT),
            replace=replace,
        )

    def _refresh(self, token):
        return self._token(self.refresh_transport, grant_type="refresh_token", refresh_token=token,
                           audience=AUDIENCE, scope=SCOPE)


def auth_status(directory):
    path = directory / "auth0" / "tokens.json"
    state = TokenStore(path).load() if path.exists() and not reset_pending(directory) else {}
    return {
        "has_tokens": bool(state.get("tokens", {}).get("access_token")),
        "blocked": bool(state.get("block")),
        "refresh_outcome_unknown": bool(state.get("refresh_in_progress")),
        "exchange_outcome_unknown": bool(state.get("exchange_in_progress")),
        **{key: state.get(key) if type(state.get(key)) in (int, float) else None
           for key in ("login_succeeded_at", "refresh_succeeded_at")},
    }
