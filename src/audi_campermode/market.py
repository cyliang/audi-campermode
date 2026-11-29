"""Taiwan-first discovery from Audi's published market configuration."""
from __future__ import annotations

from dataclasses import asdict, dataclass
import json
import socket
import zlib
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlencode, urlsplit
from urllib.request import Request, HTTPRedirectHandler, build_opener

MARKETS_URL = "https://content.app.my.audi.com/service/mobileapp/configurations/markets"
MARKET_ROOT = "https://content.app.my.audi.com/service/mobileapp/configurations/market"
HEADERS = {"Accept": "application/json", "User-Agent": "myAudi-Android/4.23.1 (Android 11; SDK 30)",
           "X-App-Name": "myAudi", "X-App-Version": "4.23.1"}
MYAUDI_API_HEADERS = {
    "Accept": "application/json",
    "Accept-Charset": "utf-8",
    "X-App-Name": "myAudi",
    "X-App-Version": "4.31.0",
    "User-Agent": "Android/4.31.0 (Build 800341641.root project 'myaudi_android'.ext.buildTime) Android/13",
}
AUTH0_TOKEN_URL = "https://group.identity.vwgroup.io/oauth/token"


class ConnectionFailure(Exception):
    """Only stable, sanitized codes are safe for user-facing logs."""
    def __init__(self, stage: str, code: str, *, blocked: bool = False):
        self.stage, self.code, self.blocked = stage, code, blocked
        super().__init__(f"{stage}: {code}")

    def public(self) -> dict:
        return {"stage": self.stage, "code": self.code, "blocked": self.blocked}


def official_url(url: str) -> str:
    if not isinstance(url, str):
        raise ConnectionFailure("discovery", "invalid_endpoint")
    parts = urlsplit(url)
    host = parts.hostname or ""
    allowed = (url == AUTH0_TOKEN_URL
               or host in {"content.app.my.audi.com"}
               or host.endswith(".bff.cariad.digital"))
    if not allowed or parts.scheme != "https" or parts.username or parts.password or parts.port not in (None, 443):
        raise ConnectionFailure("discovery", "untrusted_endpoint")
    return url


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class JsonTransport:
    """One bounded request; no implicit retries or credential-bearing redirects."""
    def __init__(self, timeout: float = 15, *, default_headers: dict | None = None):
        self.timeout = min(max(timeout, 1), 30)
        self.opener = build_opener(_NoRedirect())
        self.default_headers = dict(HEADERS if default_headers is None else default_headers)

    def request(self, method: str, url: str, *, form: dict | None = None,
                headers: dict | None = None) -> tuple[int, dict]:
        official_url(url)
        request_headers = dict(self.default_headers)
        request_headers.update(headers or {})
        body = None
        if form is not None:
            body = urlencode(form, quote_via=quote).encode("utf-8")
            request_headers["Content-Type"] = "application/x-www-form-urlencoded"
        request = Request(url, data=body, headers=request_headers, method=method)
        try:
            try:
                response = self.opener.open(request, timeout=self.timeout)
            except HTTPError as response_error:
                response = response_error
            with response:
                status = response.code
                raw = response.read(2_000_001)
                if len(raw) > 2_000_000:
                    raise ConnectionFailure("transport", "response_too_large")
                encoding = response.headers.get("Content-Encoding", "identity").strip().lower()
                if encoding in {"gzip", "deflate"}:
                    try:
                        inflater = zlib.decompressobj(16 + zlib.MAX_WBITS if encoding == "gzip" else zlib.MAX_WBITS)
                        raw = inflater.decompress(raw, 2_000_001)
                        if len(raw) > 2_000_000 or inflater.unconsumed_tail:
                            raise ConnectionFailure("transport", "response_too_large")
                        if not inflater.eof or inflater.unused_data:
                            raise ConnectionFailure("transport", "invalid_compressed_response")
                    except zlib.error:
                        raise ConnectionFailure("transport", "invalid_compressed_response") from None
                elif encoding != "identity":
                    raise ConnectionFailure("transport", "unsupported_content_encoding")
                try:
                    data = json.loads(raw)
                except (ValueError, UnicodeError):
                    # Never print upstream HTML, raw response, request URL or tokens.
                    data = {}
                if not isinstance(data, dict):
                    data = {}
                return status, data
        except (URLError, TimeoutError, socket.timeout, OSError):
            raise ConnectionFailure("transport", "network_error") from None


@dataclass(frozen=True)
class MarketProfile:
    country: str
    language: str
    vehicle_base_url: str
    app_attestation: bool
    published_client_id: str | None = None

    def __post_init__(self):
        # Cached discovery is input too. Validate before it can route credentials.
        if self.country != "TW":
            raise ConnectionFailure("market", "only_tw_profile_supported")
        if not isinstance(self.language, str) or not self.language.replace("-", "").isalpha():
            raise ConnectionFailure("market", "invalid_language")
        official_url(self.vehicle_base_url)
        vehicle = urlsplit(self.vehicle_base_url)
        if not (vehicle.hostname or "").endswith(".bff.cariad.digital") or vehicle.path.rstrip("/") not in ("", "/vehicle/v1") or vehicle.query or vehicle.fragment:
            raise ConnectionFailure("market", "invalid_vehicle_endpoint")
        if type(self.app_attestation) is not bool:
            raise ConnectionFailure("market", "invalid_service_flags")

    def public(self) -> dict:
        return asdict(self)


def discover_market(transport=None, country: str = "TW") -> MarketProfile:
    if country != "TW":
        raise ConnectionFailure("market", "only_tw_profile_supported")
    transport = transport or JsonTransport()

    def get(url, stage):
        try:
            status, data = transport.request("GET", official_url(url))
        except ConnectionFailure as error:
            raise ConnectionFailure(stage, error.code) from None
        if status != 200:
            raise ConnectionFailure(stage, f"http_{status}")
        return data

    markets = get(MARKETS_URL, "markets")
    try:
        language = markets["countries"]["countrySpecifications"][country]["defaultLanguage"]
    except (KeyError, TypeError):
        raise ConnectionFailure("markets", "country_unavailable") from None
    if not isinstance(language, str) or not language.replace("-", "").isalpha():
        raise ConnectionFailure("markets", "invalid_language")
    config = get(f"{MARKET_ROOT}/{country}/{language}?v=4.23.1", "market_config")
    vehicle_base = config.get("connectedVehicleVehicleServiceBaseURLProduction")
    if vehicle_base is None:
        # Audi's TW config still publishes its regional CARIAD origin in this
        # metadata URL. #905 uses that regional BFF for selectivestatus. Read
        # the origin only; do not call the IDK endpoint or infer entitlement.
        metadata = config.get("idkLoginServiceConfigurationURLProduction")
        if not isinstance(metadata, str):
            raise ConnectionFailure("market_config", "required_service_missing")
        parts = urlsplit(official_url(metadata))
        if (parts.path != "/auth/v1/idk/oidc/openid-configuration" or parts.query or parts.fragment
                or not (parts.hostname or "").endswith(".bff.cariad.digital")):
            raise ConnectionFailure("market_config", "invalid_regional_service")
        vehicle_base = f"https://{parts.hostname}"
    vehicle_base = official_url(vehicle_base).rstrip("/")
    client = config.get("idkClientIDAndroidLive")
    if client is not None and (not isinstance(client, str) or not client.isascii()
                               or not 1 <= len(client) <= 256 or not client.isprintable()
                               or any(char.isspace() for char in client)):
        raise ConnectionFailure("market_config", "invalid_client_id")
    return MarketProfile(country, language, vehicle_base,
                         config.get("marketSupportsAppAttestation") is True, client)
