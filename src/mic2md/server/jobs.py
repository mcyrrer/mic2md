"""LLM steps on a session, in a thread of their own: start, follow, cancel."""

from __future__ import annotations

import logging
import secrets
import threading
import time
from collections.abc import Callable, Sequence
from pathlib import Path

from fastapi import APIRouter

from mic2md import pipeline
from mic2md.server.cloud import CloudGuard, Consent, Refused
from mic2md.server.errors import ApiError, public_text
from mic2md.server.schemas import ErrorBody, Job, NewJob, Step, StepName
from mic2md.server.sessions import SessionStore

KEEP_FINISHED = 200
PROGRESS_S = 0.2  # how often the number of characters is passed on
log = logging.getLogger("mic2md.server")


class _Entry:
    def __init__(self, job: Job, path: Path) -> None:
        self.job, self.path = job, path
        self.cancel = threading.Event()
        self.ended = threading.Event()


def waiting(steps: Sequence[StepName]) -> list[Step]:
    return [Step(name=s, status="waiting", chars=0) for s in dict.fromkeys(steps)]


class JobManager:
    """At most one job per session at a time. Finished ones are kept for a while, in memory."""

    def __init__(
        self,
        output_dir: Path,
        guard: CloudGuard,
        *,
        terms: Callable[[], list[str]] = list,
        keep_original: bool = True,
    ) -> None:
        self.output_dir, self.guard = output_dir, guard
        self._terms, self._keep_original = terms, keep_original
        self._lock = threading.Lock()
        self._entries: dict[str, _Entry] = {}  # oldest first
        self._stopping = False

    # Any thread

    def start(self, path: Path, steps: Sequence[StepName], consent: Consent) -> Job:
        """Run the steps in the background."""
        entry = self._add(path, steps)
        thread = threading.Thread(
            target=self._run, args=(entry, consent), name="mic2md-job", daemon=True
        )
        first = entry.job.model_copy(deep=True)
        thread.start()
        return first

    def run(
        self,
        path: Path,
        steps: Sequence[StepName],
        consent: Consent,
        on_step: Callable[[Step], None],
    ) -> Job:
        """Run the steps in this thread; ``on_step`` hears of every change."""
        entry = self._add(path, steps, also_when_stopping=True)
        self._run(entry, consent, on_step)
        return entry.job

    def get(self, job_id: str) -> Job:
        with self._lock:
            if entry := self._entries.get(job_id):
                return entry.job.model_copy(deep=True)
        raise ApiError(404, "not_found", "There is no such job.")

    def cancel(self, job_id: str) -> Job:
        """Ask a job to stop. It is ``running`` until it has."""
        with self._lock:
            if entry := self._entries.get(job_id):
                entry.cancel.set()
        return self.get(job_id)

    def latest(self, session_id: str) -> Job | None:
        """The session's job that runs, or its last one if that didn't work out."""
        with self._lock:
            for entry in reversed(self._entries.values()):
                if entry.job.session_id == session_id:
                    done = entry.job.status == "done"
                    return None if done else entry.job.model_copy(deep=True)
        return None

    @property
    def running(self) -> bool:
        with self._lock:
            return any(not e.ended.is_set() for e in self._entries.values())

    def stop(self) -> None:
        """Cancel everything, now and from now on. Returns at once; see :meth:`wait`."""
        with self._lock:
            self._stopping = True
            for entry in self._entries.values():
                entry.cancel.set()

    def wait(self, timeout: float) -> bool:
        end = time.monotonic() + timeout
        with self._lock:
            entries = list(self._entries.values())
        return all(e.ended.wait(max(0.0, end - time.monotonic())) for e in entries)

    # The job's thread

    def _add(
        self, path: Path, steps: Sequence[StepName], also_when_stopping: bool = False
    ) -> _Entry:
        session_id = path.name.removesuffix(".md")
        job = Job(
            id=secrets.token_hex(8),
            session_id=session_id,
            status="running",
            steps=waiting(steps),
            error=None,
        )
        entry = _Entry(job, path)
        with self._lock:
            if self._stopping:
                if not also_when_stopping:
                    raise ApiError(409, "conflict", "The server is stopping.")
                entry.cancel.set()
            running = [e for e in self._entries.values() if not e.ended.is_set()]
            if any(e.job.session_id == session_id for e in running):
                raise ApiError(409, "conflict", "The session is already being processed.")
            finished = [i for i, e in self._entries.items() if e.ended.is_set()]
            for old in finished[: max(0, len(finished) - KEEP_FINISHED + 1)]:
                del self._entries[old]
            self._entries[job.id] = entry
        return entry

    def _run(
        self, entry: _Entry, consent: Consent, on_step: Callable[[Step], None] = lambda step: None
    ) -> None:
        steps = [s.name for s in entry.job.steps]
        status, error, mark = "failed", "Something went wrong.", True
        try:
            if entry.cancel.is_set():
                status, error = "cancelled", None
            else:
                result = self._process(entry, steps, consent, on_step)
                mark = False  # the pipeline has done that
                if result.cancelled:
                    status, error = "cancelled", None
                elif result.failed:
                    error = public_text(next(iter(result.errors.values()), error))
                else:
                    status, error = "done", None
        except pipeline.NoTranscript:
            error, mark = "There is no text to work on in this session.", False
        except (Refused, pipeline.ConsentRequired) as e:
            error = public_text(str(e))
        except Exception as e:
            log.error("A job failed (%s)", type(e).__name__)
        if mark:
            pipeline.mark_failed(entry.path, steps)
        try:
            self._end(entry, status, error, on_step)
        finally:
            entry.ended.set()

    def _process(
        self,
        entry: _Entry,
        steps: list[StepName],
        consent: Consent,
        on_step: Callable[[Step], None],
    ) -> pipeline.Result:
        cfg, allow_cloud = self.guard.verify(consent)
        told, chars = 0.0, 0

        def on_event(event: pipeline.Event) -> None:
            nonlocal told, chars
            now = time.monotonic()
            chars = {"started": 0, "token": event.chars}.get(event.kind, chars)
            if event.kind == "message" or (event.kind == "token" and now - told < PROGRESS_S):
                return
            told = now
            status = {"started": "running", "token": "running"}.get(event.kind, event.kind)
            self._set_step(entry, event.step, status, chars, on_step)

        return pipeline.process_session(
            entry.path,
            self.output_dir,
            cfg,
            steps,
            terms=self._terms(),
            on_event=on_event,
            cancel=entry.cancel,
            allow_cloud=allow_cloud,
            keep_original=self._keep_original,
        )

    def _set_step(
        self,
        entry: _Entry,
        name: StepName,
        status: str,
        chars: int | None,
        on_step: Callable[[Step], None],
    ) -> None:
        with self._lock:
            for i, old in enumerate(entry.job.steps):
                if old.name == name:
                    step = Step(name=name, status=status, chars=chars or old.chars)
                    entry.job.steps[i] = step
                    break
        on_step(step)

    def _end(
        self, entry: _Entry, status: str, error: str | None, on_step: Callable[[Step], None]
    ) -> None:
        """The steps that never ran, and then the job itself."""
        rest = "cancelled" if status == "cancelled" else "skipped"
        for i, step in enumerate(list(entry.job.steps)):
            if step.status in ("waiting", "running"):
                # Refused before the first step: that one failed, the others depend on it.
                failed = rest == "skipped" and (i == 0 or step.status == "running")
                self._set_step(entry, step.name, "failed" if failed else rest, None, on_step)
        with self._lock:
            entry.job.status, entry.job.error = status, error


def create_router(
    store: SessionStore, jobs: JobManager, is_recording: Callable[[str], bool]
) -> APIRouter:
    router = APIRouter(prefix="/api")
    missing = {404: {"model": ErrorBody}}

    @router.post(
        "/sessions/{session_id}/process",
        status_code=202,
        responses={**missing, 409: {"model": ErrorBody}},
    )
    def process(session_id: str, body: NewJob) -> Job:
        """Run LLM steps on a session, in the order given. Follow it with `GET /api/jobs/{id}`."""
        path, data = store.read(session_id)
        if is_recording(session_id):
            raise ApiError(409, "conflict", "The session is still being recorded.")
        consent = jobs.guard.agree(
            shown=body.cloud_shown,
            allow_cloud=body.allow_cloud,
            sensitive=store.is_sensitive(data),
        )
        return jobs.start(path, body.steps, consent)

    @router.get("/jobs/{job_id}", responses=missing)
    def get_job(job_id: str) -> Job:
        """How a job is doing. Jobs are forgotten when the server stops; the steps that didn't
        finish are in the session's `failed_steps`."""
        return jobs.get(job_id)

    @router.post("/jobs/{job_id}/cancel", responses=missing)
    def cancel_job(job_id: str) -> Job:
        """Stop a job. Steps that are done stay done."""
        return jobs.cancel(job_id)

    return router
