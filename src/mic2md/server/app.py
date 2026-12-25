"""The FastAPI application behind ``mic2md web``."""

from __future__ import annotations

import asyncio
import contextlib
import logging
import mimetypes
import resource
import socket
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

import uvicorn
from fastapi import APIRouter, Depends, FastAPI
from fastapi.responses import PlainTextResponse
from fastapi.security import HTTPBearer
from starlette.exceptions import HTTPException
from starlette.staticfiles import StaticFiles
from starlette.types import Receive, Scope, Send

from mic2md import __version__, llm
from mic2md.search import SearchIndex
from mic2md.server import actions, auth, errors, export, importing, search, sessions
from mic2md.server.auth import AccessMiddleware, Auth, is_api
from mic2md.server.lifecycle import Lifecycle, Server
from mic2md.server.limits import BodyLimitMiddleware
from mic2md.server.schemas import ErrorBody, Status

STATIC_DIR = Path(__file__).with_name("static")
# With nosniff, a script with the wrong type doesn't run; don't depend on the system's table.
mimetypes.add_type("text/javascript", ".js")
mimetypes.add_type("font/woff2", ".woff2")


@dataclass
class Deps:
    """What the routers need from outside; tests replace what they don't want to run."""

    auth: Auth
    backend: str = llm.OLLAMA
    model: str = llm.DEFAULT_MODEL
    llm_url: str = llm.DEFAULT_URL
    static_dir: Path = STATIC_DIR
    check_llm: Callable[..., None] = llm.check
    is_recording: Callable[[], bool] = field(default=lambda: False)


class LlmStatus:
    """Whether the LLM can be used, checked in a thread and remembered for a while.

    ``get`` never waits longer than ``wait`` seconds, however long the check takes."""

    def __init__(self, check: Callable[[], None], ttl: float = 10.0, wait: float = 1.5) -> None:
        self._check, self._ttl, self._wait = check, ttl, wait
        self._lock = threading.Lock()
        self._result: tuple[bool, str] | None = None
        self._at = 0.0
        self._running: threading.Event | None = None

    def _run(self, done: threading.Event) -> None:
        try:
            self._check()
            result = (True, "")
        except llm.LLMError as e:
            result = (False, str(e))
        except Exception as e:  # e.g. something other than Ollama answers on that port
            result = (False, f"The LLM check failed ({type(e).__name__}).")
        with self._lock:
            self._result, self._at, self._running = result, time.monotonic(), None
        done.set()

    def get(self) -> tuple[bool, str]:
        with self._lock:
            if self._result is not None and time.monotonic() - self._at < self._ttl:
                return self._result
            if self._running is None:
                self._running = threading.Event()
                threading.Thread(target=self._run, args=(self._running,), daemon=True).start()
            done = self._running
        done.wait(self._wait)
        with self._lock:
            return self._result or (False, "Still checking whether the LLM is available.")


def _status_router(output_dir: Path, deps: Deps) -> APIRouter:
    router = APIRouter(prefix="/api")
    llm_status = LlmStatus(
        lambda: deps.check_llm(deps.llm_url, deps.model, timeout=1.0, backend=deps.backend)
    )

    @router.get("/status")
    def status() -> Status:
        """The server's settings, and whether the LLM can be used."""
        ok, message = llm_status.get()
        return Status(
            version=__version__,
            output_dir=str(output_dir),
            backend=deps.backend,
            model=deps.model,
            cloud=llm.leaves_machine(deps.backend, deps.model, deps.llm_url),
            llm_ok=ok,
            llm_message=message,
            recording=deps.is_recording(),
        )

    return router


def _static(static_dir: Path) -> Callable:
    """Answers what no route does: the UI's files, or 404 under ``/api``."""
    files = StaticFiles(directory=static_dir, html=True, check_dir=False)

    async def serve(scope: Scope, receive: Receive, send: Send) -> None:
        if is_api(scope["path"]) or "\x00" in scope["path"]:
            raise HTTPException(404)
        if not (static_dir / "index.html").is_file():
            text = "The web UI is missing from this installation (no static/index.html). "
            text += "The API works; see docs/api.md."
            await PlainTextResponse(text, status_code=503)(scope, receive, send)
            return
        await files(scope, receive, send)

    return serve


def create_app(output_dir: Path, *, port: int, deps: Deps) -> FastAPI:
    """The app for the sessions in ``output_dir``. ``port`` is the one it is reached on.

    A new part of the API is a module with ``create_router(...)``, included below. Access is
    checked by the middleware, so a router can't forget it. ``app.state.lifecycle`` is for what
    has to happen when the server starts or stops, and for every ``StreamingResponse``."""
    app = FastAPI(
        title="mic2md",
        version=__version__,
        openapi_url="/api/openapi.json",
        docs_url=None,  # these pages load scripts from a CDN
        redoc_url=None,
        redirect_slashes=False,
        # FastAPI can send traces to an address in OTEL_* variables. Nothing leaves this computer.
        telemetry=dict.fromkeys(
            ("tracing", "metrics", "logs", "operation_spans", "auto_configure"), False
        ),
        responses={s: {"model": ErrorBody} for s in (401, 403, 422, 500)},
    )
    app.state.lifecycle = Lifecycle()
    errors.install(app)
    store = sessions.SessionStore(output_dir)
    app.state.search = SearchIndex(output_dir)  # refresh() it after deleting a session
    app.state.lifecycle.on_start(app.state.search.start)
    app.state.lifecycle.on_stop(lambda: asyncio.to_thread(app.state.search.stop))
    # Only for openapi.json: the middleware does the checking.
    documented = [Depends(HTTPBearer(auto_error=False, description="The key in the key file."))]
    for router in (
        _status_router(output_dir, deps),
        sessions.create_router(store),
        actions.create_router(store),
        search.create_router(store, app.state.search),
        importing.create_router(store),
        export.create_router(store),
        auth.create_code_router(deps.auth),
    ):
        app.include_router(router, dependencies=documented)
    app.include_router(auth.create_router(deps.auth, port))
    app.router.default = _static(deps.static_dir)
    app.add_middleware(BodyLimitMiddleware)
    app.add_middleware(AccessMiddleware, auth=deps.auth, port=port)
    return app


def bind(port: int) -> socket.socket:
    """A listening socket on 127.0.0.1 (port 0 picks a free one). Raises OSError if taken."""
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        sock.bind(("127.0.0.1", port))
        sock.listen(128)
    except BaseException:
        sock.close()
        raise
    return sock


def raise_file_limit(wanted: int = 4096) -> None:
    """Allow more open connections; macOS starts programs with a limit of 256 files."""
    soft, hard = resource.getrlimit(resource.RLIMIT_NOFILE)
    if hard != resource.RLIM_INFINITY:
        wanted = min(wanted, hard)
    if soft != resource.RLIM_INFINITY and soft < wanted:
        with contextlib.suppress(OSError, ValueError):
            resource.setrlimit(resource.RLIMIT_NOFILE, (wanted, hard))


class _QuietAccept(logging.Filter):
    """asyncio logs a traceback many times a second while no more connections fit. Once a minute,
    in one line, is enough."""

    def __init__(self, every: float = 60.0) -> None:
        super().__init__()
        self._every = every
        self._next = 0.0

    def filter(self, record: logging.LogRecord) -> bool:
        message = record.getMessage()
        if "_start_serving" in message:  # it tries again although the server has stopped
            return False
        if "out of system resource" not in message:
            return True
        now = time.monotonic()
        if now < self._next:
            return False
        self._next = now + self._every
        record.msg = "Too many open connections. New ones wait until others close."
        record.args, record.exc_info = (), None
        return True


_quiet_accept = _QuietAccept()


def make_server(app: FastAPI) -> Server:
    """Start with ``.run(sockets=[bind(port)])``; Ctrl+C stops it."""
    logging.getLogger("asyncio").addFilter(_quiet_accept)  # adding it twice changes nothing
    return Server(
        uvicorn.Config(
            app,
            access_log=False,  # URLs hold one-time codes and search text
            log_config=None,
            log_level="warning",
            proxy_headers=False,
            server_header=False,
            ws="none",
            lifespan="off",  # Lifecycle instead; uvicorn runs this only after the streams ended
            timeout_graceful_shutdown=3,
        ),
        app.state.lifecycle,
    )
