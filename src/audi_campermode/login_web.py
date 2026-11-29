"""Audi PKCE routes for the internal dashboard."""
from html import escape
from http.cookies import CookieError, SimpleCookie
import secrets
import threading
import time
from urllib.parse import parse_qs, urlsplit

from .auth0 import LOGOUT, REDIRECT, AudiAuth0, auth_status
from .market import ConnectionFailure, discover_market
from .vehicle import exclusive_runtime
from .account_reset import require_account_ready


class LoginFlow:
    def __init__(self, directory):
        self.directory = directory
        self.lock = threading.Lock()
        self.pending = None

    def page(self, request, message="", status=200):
        state = auth_status(self.directory)
        if state["blocked"] or state["refresh_outcome_unknown"] or state["exchange_outcome_unknown"]:
            detail = "Audi 會話需要重新授權。"
        elif state["has_tokens"]:
            detail = "已有 Audi 會話。車輛命令會在需要時自動更新憑證。"
        else:
            detail = "尚未連結 Audi 帳號。"
        button = "重新登入 Audi" if state["has_tokens"] else "開啟 Audi 官方登入"
        page = (
            '<!doctype html><html lang="zh-Hant"><meta charset="utf-8">'
            '<meta name="viewport" content="width=device-width, initial-scale=1">'
            '<title>Audi 帳號</title><main><p><a href="/">返回面板</a></p>'
            '<h1>Audi 帳號</h1><p>' + detail + '</p>'
            '<p role="status">' + escape(message) + '</p>'
            '<p><a href="/audi/start">' + button + '</a> · '
            '<a href="' + escape(LOGOUT) + '" target="_blank" rel="noopener">登出 Audi 瀏覽器會話</a></p>'
            '<p>若在本機的 localhost 入口開始登入，回呼會自動接收。'
            '從其他裝置登入時，複製瀏覽器所停留的 localhost 完整網址，再貼回這裡。</p>'
            '<form method="post" action="/audi/callback"><label>回呼網址 '
            '<input type="text" inputmode="url" name="callback" autocomplete="off" required></label> '
            '<button>完成 Audi 登入</button></form></main></html>'
        )
        return request.respond(status, page, "text/html")

    def begin(self, request, origin):
        with self.lock:
            require_account_ready(self.directory)
            auth = AudiAuth0(discover_market(), self.directory)
            target, state, verifier = auth.authorization()
            browser_key = secrets.token_urlsafe(32)
            self.pending = (auth, state, verifier, time.monotonic() + 600, browser_key)
            cookie = f"audi_login={browser_key}; HttpOnly; SameSite=Lax; Path=/"
            if origin.startswith("https://"):
                cookie += "; Secure"
            return request.respond(303, "", "text/html", cookie=cookie, location=target)

    def finish(self, request, query, *, loopback):
        with self.lock:
            require_account_ready(self.directory)
            if self.pending is None:
                return self.page(request, "沒有等待中的 Audi 登入。請重新開啟官方登入。", 409)
            auth, state, verifier, expires, browser_key = self.pending
            values = parse_qs(query, keep_blank_values=True, max_num_fields=12)
            supplied = values.get("state", ())
            if (time.monotonic() >= expires or len(supplied) != 1
                    or not secrets.compare_digest(supplied[0].encode(), state.encode())):
                return self.page(request, "回呼已逾時或與本次登入不符。", 400)
            if loopback:
                cookie = SimpleCookie()
                try:
                    cookie.load(request.headers.get("Cookie", ""))
                    valid = secrets.compare_digest(cookie["audi_login"].value.encode(), browser_key.encode())
                except (CookieError, KeyError, ValueError):
                    valid = False
                if not valid:
                    return self.page(request, "請使用開啟登入的原瀏覽器，或貼回完整的回呼網址。", 403)
            codes = values.get("code", ())
            self.pending = None
            if values.get("error") or len(codes) != 1 or not codes[0] or len(codes[0]) > 4096:
                return self.page(request, "Audi 未回傳可用的授權碼。", 400)
            with exclusive_runtime(self.directory):
                # Keep the old credentials until a real callback arrives. The
                # single-use code is consumed by the durable token session.
                auth.exchange(codes[0], verifier, replace=True)
            return request.respond(303, "", "text/html", location="/audi")

    def paste(self, request):
        length = int(request.headers.get("Content-Length", "0"))
        if not 1 <= length <= 8192:
            raise ValueError
        fields = parse_qs(request.rfile.read(length).decode("ascii"), max_num_fields=1)
        (value,) = fields.get("callback", ())
        value = value.strip()
        if value.startswith(REDIRECT.removeprefix("http://") + "?"):
            value = "http://" + value
        callback = urlsplit(value)
        if callback._replace(query="") != urlsplit(REDIRECT):
            return self.page(request, "回呼網址不符。請貼上註冊的 localhost 網址。", 400)
        return self.finish(request, callback.query, loopback=False)
