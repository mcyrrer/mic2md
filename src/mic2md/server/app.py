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

from mic2md import __version__, llm, meetings, trash
from mic2md.pipeline import LlmConfig
from mic2md.search import SearchIndex
from mic2md.server import (
    actions,
    auth,
    downloads,
    editing,
    errors,
    export,
    importing,
    inputs,
    jobs,
    recordings,
    search,
    sessions,
)
from mic2md.server.auth import AccessMiddleware, Auth, is_api
from mic2md.server.cloud import CloudGuard
from mic2md.server.lifecycle import Lifecycle, Server
from mic2md.server.limits import BodyLimitMiddleware
from mic2md.server.recordings import RecordingDeps
from mic2md.server.schemas import ErrorBody, ErrorDetail, Settings, Status
from mic2md.transcriber import GLOSSARY_FILE, read_glossary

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
    recording: RecordingDeps = field(default_factory=RecordingDeps)
    find_meetings: Callable[[], list[meetings.Meeting]] = meetings.current_meetings
    glossary: Path | None = None  # None: glossary.txt in the output folder

    def llm_config(self) -> LlmConfig:
        return LlmConfig(self.backend, self.model, self.llm_url)


_CHECKING = ErrorDetail(code="llm_checking", message="Still checking whether the LLM is available.")


class LlmStatus:
    """Whether the LLM can be used, checked in a thread and remembered for a while.

    ``get`` never waits longer than ``wait`` seconds, however long the check takes."""

    def __init__(self, check: Callable[[], None], ttl: float = 10.0, wait: float = 1.5) -> None:
        self._check, self._ttl, self._wait = check, ttl, wait
        self._lock = threading.Lock()
        self._result: tuple[bool, ErrorDetail] | None = None
        self._at = 0.0
        self._running: threading.Event | None = None

    def _run(self, done: threading.Event) -> None:
        try:
            self._check()
            result = (True, ErrorDetail(code="", message=""))
        except llm.LLMError as e:
            result = (False, errors.llm_problem(str(e)))
        except Exception as e:  # e.g. something other than Ollama answers on that port
            message = f"The LLM check failed ({type(e).__name__})."
            result = (False, ErrorDetail(code="llm_failed", message=message))
        with self._lock:
            self._result, self._at, self._running = result, time.monotonic(), None
        done.set()

    def forget(self) -> None:
        """Check again at the next ``get``."""
        with self._lock:
            self._at = float("-inf")

    def get(self) -> tuple[bool, ErrorDetail]:
        with self._lock:
            if self._result is not None and time.monotonic() - self._at < self._ttl:
                return self._result
            if self._running is None:
                self._running = threading.Event()
                threading.Thread(target=self._run, args=(self._running,), daemon=True).start()
            done = self._running
        done.wait(self._wait)
        with self._lock:
            return self._result or (False, _CHECKING)


class CloudAndLlm(LlmStatus):
    """Also whether the text leaves this computer, as the one place where the user reads it."""

    def __init__(self, deps: Deps) -> None:
        super().__init__(self._look)
        self._deps = deps
        self.guard = CloudGuard(deps.llm_config, check_llm=deps.check_llm, on_changed=self.forget)
        self._passed_on = False  # by an Ollama on this computer

    def _look(self) -> None:
        cfg = self._deps.llm_config()
        self._passed_on = self.guard.leaves(cfg, timeout=1.0) is True
        self._deps.check_llm(cfg.url, cfg.model, timeout=1.0, backend=cfg.backend)

    @property
    def cloud(self) -> bool:
        cfg = self._deps.llm_config()
        return llm.leaves_machine(cfg.backend, cfg.model, cfg.url) or self._passed_on


def _status_router(
    output_dir: Path, deps: Deps, llm_status: CloudAndLlm, recorder: recordings.RecordingManager
) -> APIRouter:
    router = APIRouter(prefix="/api")

    @router.get("/status")
    def status() -> Status:
        """The server's settings, and whether the LLM can be used."""
        ok, problem = llm_status.get()
        return Status(
            version=__version__,
            output_dir=str(output_dir),
            backend=deps.backend,
            model=deps.model,
            cloud=llm_status.cloud,
            llm_ok=ok,
            llm_code=problem.code,
            llm_message=problem.message,
            recording=recorder.active,
            unsaved=recorder.unsaved_sessions(),
        )

    @router.get("/settings")
    def settings() -> Settings:
        """What the web UI needs at the start. Nothing can be set yet."""
        return Settings(ui_language=None)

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


async def _in_thread(work: Callable[[], None]) -> None:
    """Wait for ``work`` in a thread of its own: the usual ones can all be busy."""
    loop = asyncio.get_running_loop()
    done = asyncio.Event()

    def run() -> None:
        try:
            work()
        except Exception as e:
            logging.getLogger("mic2md.server").error("Stopping failed (%s)", type(e).__name__)
        finally:
            loop.call_soon_threadsafe(done.set)

    threading.Thread(target=run, name="mic2md-stop", daemon=True).start()
    await done.wait()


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
    llm_status = CloudAndLlm(deps)

    def terms() -> list[str]:
        try:
            return read_glossary(deps.glossary or output_dir / GLOSSARY_FILE)
        except (OSError, UnicodeDecodeError):  # usually there is none
            return []

    job_manager = jobs.JobManager(
        output_dir,
        llm_status.guard,
        terms=terms,
        keep_original=deps.recording.config.keep_raw,
    )
    model_files = downloads.Downloads(deps.recording.config)
    recorder = recordings.RecordingManager(
        output_dir, llm_status.guard, job_manager, model_files, deps.recording, terms
    )
    store = sessions.SessionStore(output_dir, job_manager.latest, recorder.unsaved_lines)
    lifecycle = app.state.lifecycle

    async def save() -> None:
        await _in_thread(lambda: recorder.shutdown(lambda: lifecycle.impatient))
        await asyncio.sleep(0.1)  # let the streams pass on how it ended

    lifecycle.on_stop(save, essential=True)
    app.state.search = SearchIndex(output_dir)  # refresh() it after deleting a session
    lifecycle.on_start(app.state.search.start)
    lifecycle.on_start(model_files.clean)
    lifecycle.on_stop(lambda: _in_thread(app.state.search.stop))
    lifecycle.on_start(
        threading.Thread(
            target=trash.clean, args=(output_dir,), name="mic2md-trash", daemon=True
        ).start
    )
    editor = editing.Editor(
        store,
        job_manager,
        refuse_unfinished=recorder.refuse_unfinished,
        refresh_search=app.state.search.refresh,
        keep_original=deps.recording.config.keep_raw,
    )
    # Only for openapi.json: the middleware does the checking.
    documented = [Depends(HTTPBearer(auto_error=False, description="The key in the key file."))]
    for router in (
        _status_router(output_dir, deps, llm_status, recorder),
        sessions.create_router(store),
        inputs.create_router(
            recorder.devices, inputs.CalendarLookup(deps.find_meetings), lifecycle
        ),
        recordings.create_router(recorder, lifecycle),
        jobs.create_router(store, job_manager, recorder.refuse_unfinished),
        downloads.create_router(model_files),
        actions.create_router(store),
        editing.create_router(editor),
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
