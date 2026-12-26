"""Who may talk to the server: Host and Origin checks, API key, browser sign-in, headers."""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import logging
import secrets
import threading
import time
from collections.abc import Callable
from typing import Annotated

from fastapi import APIRouter, Query, Request
from fastapi.responses import PlainTextResponse, RedirectResponse, Response
from starlette.datastructures import Headers, MutableHeaders
from starlette.requests import HTTPConnection
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from mic2md.server.errors import ApiError, error_response, status_response
from mic2md.server.lifecycle import REVOKED
from mic2md.server.schemas import ErrorBody, LoginCode, NewKey
from mic2md.settings import KeyFileError

COOKIE = "mic2md_session"
WRITE_HEADER = "x-mic2md"
CSP = "Content-Security-Policy"
OWN_CSP = "mic2md.csp"  # in the scope: a stricter policy for this one answer
BY_COOKIE = "mic2md.by_cookie"  # in the scope of an allowed request under /api
CODE_TTL_S = 60.0
PRINTED_CODE_TTL_S = 300.0  # for a link that a person copies
_READ_METHODS = {"GET", "HEAD", "OPTIONS"}
_HEADERS = {
    CSP: "default-src 'none'; script-src 'self'; style-src 'self'; "
    "font-src 'self'; img-src 'self' data:; connect-src 'self'; base-uri 'none'; "
    "form-action 'self'; frame-ancestors 'none'",
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
    "Cross-Origin-Resource-Policy": "same-origin",
}
log = logging.getLogger("mic2md.server")


def _same(a: str, b: str) -> bool:
    return hmac.compare_digest(a.encode("utf-8", "replace"), b.encode("utf-8", "replace"))


class Auth:
    """The API key, and what is derived from it."""

    def __init__(self, key: str) -> None:
        self._codes: dict[str, float] = {}  # one-time code → when it expires
        self._lock = threading.Lock()
        self.revoked = asyncio.Event()
        self._use(key)

    def _use(self, key: str) -> None:
        if len(key) < 32:
            raise ValueError("The API key is too short.")
        self.key = key
        self._start = secrets.token_hex(32)

    def rotate(self, key: str) -> None:
        """Go over to a new key. The old one, every cookie and every sign-in link stop working, and
        ``revoked`` ends the streams that were opened with them. Call it in the event loop, so that
        no request is halfway through its check."""
        with self._lock:
            self._use(key)
            self._codes.clear()
        before, self.revoked = self.revoked, asyncio.Event()
        before.set()

    def _mac(self, purpose: str, value: str) -> str:
        """Each purpose has its own prefix, so a MAC made for one is worthless for another."""
        message = f"mic2md {purpose}\0{value}".encode()
        return hmac.new(self.key.encode(), message, hashlib.sha256).hexdigest()

    @property
    def cookie(self) -> str:
        """The browser's cookie. Changes with the key and with every start of the server, so one
        that was picked up elsewhere stops working. Doesn't reveal the key."""
        return self._mac("browser session", self._start)

    def proof(self, port: int, nonce: str) -> str:
        """Shows a client that this server knows the key, before the client sends it.

        The port is included, so another program can't pass off this server's answer as its own.
        """
        return self._mac("server proof", f"{port}\0{nonce}")

    def proof_ok(self, proof: str, port: int, nonce: str) -> bool:
        return _same(proof, self.proof(port, nonce))

    def new_code(self, ttl: float = CODE_TTL_S) -> str:
        """A one-time code for ``/login?code=``."""
        code, now = secrets.token_urlsafe(32), time.monotonic()
        with self._lock:
            self._codes = {c: end for c, end in self._codes.items() if end > now}
            self._codes[code] = now + ttl
        return code

    def redeem(self, code: str) -> bool:
        """Whether ``code`` is valid. It isn't afterwards."""
        with self._lock:
            # No early exit: the time taken says nothing about which code was close.
            found = [c for c in self._codes if _same(c, code)]
            return any(self._codes.pop(c) > time.monotonic() for c in found)

    def bearer_ok(self, header: str) -> bool:
        scheme, _, token = header.partition(" ")
        return scheme.lower() == "bearer" and _same(token.strip(), self.key)

    def cookie_ok(self, value: str) -> bool:
        return _same(value, self.cookie)


def is_api(path: str) -> bool:
    return path == "/api" or path.startswith("/api/")


class AccessMiddleware:
    """Checks every request before anything else sees it, and adds the security headers."""

    def __init__(self, app: ASGIApp, auth: Auth, port: int) -> None:
        self.app = app
        self.auth = auth
        self.hosts = {f"127.0.0.1:{port}", f"localhost:{port}"}
        if port == 80:  # browsers leave out the default port
            self.hosts |= {"127.0.0.1", "localhost"}

    def _refusal(self, scope: Scope) -> Response | None:
        headers = Headers(scope=scope)
        hosts = headers.getlist("host")
        if len(hosts) != 1 or hosts[0].lower() not in self.hosts:
            return error_response(403, "forbidden", "Wrong Host header.")
        # Only pages from this very address. A page on another port or "null" is foreign.
        if any(o.lower() != f"http://{hosts[0].lower()}" for o in headers.getlist("origin")):
            return error_response(403, "forbidden", "Requests from other sites are not allowed.")
        if not is_api(scope["path"]):
            return None
        # Browsers send no Origin with e.g. <img>, and pages on other ports count as same-site.
        if headers.get("sec-fetch-site", "").lower() in ("cross-site", "same-site"):
            return error_response(403, "forbidden", "Requests from other sites are not allowed.")
        if (bearer := headers.get("authorization")) is not None:
            allowed, by_cookie = self.auth.bearer_ok(bearer), False
        else:
            cookie = HTTPConnection(scope).cookies.get(COOKIE, "")
            allowed, by_cookie = self.auth.cookie_ok(cookie), True
        REVOKED.set(self.auth.revoked)  # of the key that was just checked
        if not allowed:
            return status_response(401, {"WWW-Authenticate": "Bearer"})
        if by_cookie and scope["method"] not in _READ_METHODS and headers.get(WRITE_HEADER) != "1":
            return error_response(403, "forbidden", "The X-Mic2md header is missing.")
        scope[BY_COOKIE] = by_cookie
        return None

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "lifespan":
            await self.app(scope, receive, send)
            return
        if scope["type"] != "http":  # there are no WebSockets here
            await send({"type": "websocket.close", "code": 1008})
            return
        started = False
        no_store = is_api(scope["path"]) or scope["path"] == "/login"

        async def send_with_headers(message: Message) -> None:
            nonlocal started
            if message["type"] == "http.response.start":
                started = True
                headers = MutableHeaders(scope=message)
                for name, value in _HEADERS.items():
                    headers[name] = value
                headers[CSP] = scope.get(OWN_CSP, _HEADERS[CSP])
                # Static files are checked with the server, so an upgrade shows at once.
                headers["Cache-Control"] = "no-store" if no_store else "no-cache"
            await send(message)

        if (refusal := self._refusal(scope)) is not None:
            await refusal(scope, receive, send_with_headers)
            return
        try:
            await self.app(scope, receive, send_with_headers)
        except Exception:
            # The route, not the URL: a query may hold search text or a code.
            log.exception("Request failed: %s", getattr(scope.get("route"), "path", "?"))
            if started:
                raise
            await status_response(500)(scope, receive, send_with_headers)


def _set_cookie(response: Response, auth: Auth) -> None:
    response.set_cookie(COOKIE, auth.cookie, httponly=True, samesite="strict", path="/")


def create_router(auth: Auth, port: int) -> APIRouter:
    router = APIRouter()

    @router.get("/identify", include_in_schema=False)
    def identify(nonce: Annotated[str, Query(pattern=r"\A[0-9a-f]{64}\z")]) -> dict[str, str]:
        """For `mic2md web` when the port is taken: is it us? Needs no key, and gives nothing
        away: the answer is only good for this nonce, port and purpose."""
        return {"proof": auth.proof(port, nonce)}

    @router.get("/login", include_in_schema=False)
    def login(code: str = "") -> Response:
        if not auth.redeem(code):
            return PlainTextResponse(
                "This sign-in link has already been used or is too old. "
                "Run `mic2md web` again to get a new one.",
                status_code=403,
            )
        response = RedirectResponse("/", status_code=303)
        _set_cookie(response, auth)
        return response

    return router


def create_key_router(auth: Auth, new_key: Callable[[], str] | None) -> APIRouter:
    """``new_key`` saves a new key and returns it; None if the key doesn't come from the file."""
    router = APIRouter(prefix="/api")
    one_at_a_time = asyncio.Lock()

    @router.post("/key/rotate", responses={409: {"model": ErrorBody}})
    async def rotate_key(request: Request, response: Response) -> NewKey:
        """Replace the API key. The old key and all signed-in browsers stop working at once, but
        the browser that asks gets a new cookie. `key` is null for a browser: a cookie ends with
        the server, so it must not be enough to get a key that doesn't."""
        if new_key is None:
            raise ApiError(409, "locked", "The key was given when the server was started.")
        used = REVOKED.get() or auth.revoked  # of the key that this request came with
        async with one_at_a_time:
            if used.is_set():  # another request was first, and this one's key is void
                raise ApiError(401, "unauthorized", "The key has already been replaced.")
            try:
                key = await asyncio.to_thread(new_key)
            except KeyFileError as e:
                raise ApiError(409, "not_saved", "The key file can't be replaced.") from e
            except OSError as e:
                reason = e.strerror or "disk error"
                raise ApiError(
                    409, "not_saved", f"The new key could not be saved ({reason})."
                ) from e
            auth.rotate(key)
        if request.scope[BY_COOKIE]:
            _set_cookie(response, auth)
            return NewKey(key=None)
        return NewKey(key=key)

    return router


def create_code_router(auth: Auth) -> APIRouter:
    router = APIRouter(prefix="/api")

    @router.post("/login-code", status_code=201)
    def login_code(
        request: Request, ttl: Annotated[int, Query(ge=1, le=int(PRINTED_CODE_TTL_S))] = 60
    ) -> LoginCode:
        """A one-time code for `/login?code=`, to sign in a browser. Only with the key itself: a
        browser session can't create others."""
        if request.scope[BY_COOKIE]:
            raise ApiError(403, "forbidden", "This needs the API key.")
        return LoginCode(code=auth.new_code(ttl))

    return router
