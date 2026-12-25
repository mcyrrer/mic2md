"""How much a request may send, checked while it arrives and before anything reads it."""

from __future__ import annotations

from starlette.datastructures import Headers
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from mic2md.server.errors import error_response, status_response
from mic2md.server.lifecycle import REVOKED

MAX_BODY = 1024 * 1024
MAX_IMPORT = 2 * 1024 * 1024
_LIMITS = {"/api/import": MAX_IMPORT}
_NO_BODY = {"GET", "HEAD", "OPTIONS"}  # no route reads one


class BodyLimitMiddleware:
    """Refuses a too large body with 413. Goes inside the access check, so only someone with the
    key gets anything kept in memory."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or scope["method"] in _NO_BODY:
            await self.app(scope, receive, send)
            return
        limit = _LIMITS.get(scope["path"], MAX_BODY)
        refusal = error_response(
            413,
            "too_large",
            f"Send at most {limit // (1024 * 1024)} MB.",
            {"Connection": "close"},  # rather than reading the rest
        )
        length = Headers(scope=scope).get("content-length", "")
        # Longer numbers are too large too, and Python refuses to convert the longest.
        if length.isdecimal() and (len(length) > 15 or int(length) > limit):
            await refusal(scope, receive, send)
            return
        # The header may be missing (chunked) or wrong, so count what really comes.
        body = bytearray()
        more = True
        while more:
            message = await receive()
            if message["type"] == "http.disconnect":
                return
            body += message.get("body", b"")
            if len(body) > limit:
                await refusal(scope, receive, send)
                return
            more = message.get("more_body", False)
        # The body may have come long after the access check.
        if (revoked := REVOKED.get()) is not None and revoked.is_set():
            await status_response(401, {"WWW-Authenticate": "Bearer"})(scope, receive, send)
            return
        given = False

        async def replay() -> Message:
            nonlocal given
            if given:
                return await receive()
            given = True
            return {"type": "http.request", "body": bytes(body), "more_body": False}

        await self.app(scope, replay, send)
