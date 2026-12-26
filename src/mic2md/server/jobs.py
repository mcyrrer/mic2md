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
from mic2md.content import decode
from mic2md.edit import replaces_edited
from mic2md.locks import file_lock
from mic2md.server.cloud import CloudGuard, Consent, Refused
from mic2md.server.errors import ApiError, llm_problem
from mic2md.server.schemas import (
    ErrorBody,
    ErrorDetail,
    Job,
    JobList,
    NewJob,
    Step,
    StepName,
)
from mic2md.server.sessions import ACTIVE, SessionStore
from mic2md.writer import split_front_matter

KEEP_FINISHED = 200
LOOK_AGAIN_S = 0.5  # for a file that another process works on
log = logging.getLogger("mic2md.server")


class _Entry:
    def __init__(self, job: Job, path: Path, consent: Consent, replace_edited: bool) -> None:
        self.job, self.path, self.consent = job, path, consent
        self.replace_edited = replace_edited
        self.cancel = threading.Event()
        self.ended = threading.Event()
        self.ready = False  # its steps are marked in the file, so it may run


def waiting(steps: Sequence[StepName]) -> list[Step]:
    return [Step(name=s, status="waiting", chars=0) for s in dict.fromkeys(steps)]


class JobManager:
    """A queue: one job runs at a time, since a local model fills the computer, and a session has
    at most one. Finished ones are kept for a while, in memory."""

    def __init__(
        self,
        output_dir: Path,
        guard: CloudGuard,
        *,
        terms: Callable[[], list[str]] = list,
        keep_original: Callable[[], bool] = lambda: True,
    ) -> None:
        self.output_dir, self.guard = output_dir, guard
        self._terms, self._keep_original = terms, keep_original
        self._lock = threading.Lock()
        self._entries: dict[str, _Entry] = {}  # oldest first
        self._news = threading.Event()  # another job
        self._working = False  # whether there is a thread for the queue
        self._stopping = False

    # Any thread

    def start(
        self,
        path: Path,
        steps: Sequence[StepName],
        consent: Consent,
        *,
        replace_edited: bool = False,
    ) -> Job:
        """Run the steps in the background, after the jobs that are waiting already. The file lists
        them as failed until they are done, so they aren't forgotten if the program is killed."""
        session_id = path.name.removesuffix(".md")
        job = Job(
            id=secrets.token_hex(8),
            session_id=session_id,
            status="waiting",
            steps=waiting(steps),
            error=None,
        )
        first = job.model_copy(deep=True)
        with self._lock:
            if self._stopping:
                raise ApiError(409, "conflict", "The server is stopping.")
            if any(e.job.session_id == session_id for e in self._active()):
                raise ApiError(409, "conflict", "The session is already being processed.")
            finished = [i for i, e in self._entries.items() if e.ended.is_set()]
            for old in finished[: max(0, len(finished) - KEEP_FINISHED + 1)]:
                del self._entries[old]
            entry = self._entries[job.id] = _Entry(job, path, consent, replace_edited)
        try:
            pipeline.mark_failed(path, steps)
        finally:
            with self._lock:
                entry.ready = True
                self._news.set()
                if not self._working:
                    self._working = True
                    threading.Thread(target=self._work, name="mic2md-jobs", daemon=True).start()
        return first

    def _active(self) -> list[_Entry]:
        return [e for e in self._entries.values() if not e.ended.is_set()]

    def get(self, job_id: str) -> Job:
        with self._lock:
            if entry := self._entries.get(job_id):
                return entry.job.model_copy(deep=True)
        raise ApiError(404, "not_found", "There is no such job.")

    def active(self) -> list[Job]:
        """The jobs that run or wait, in order."""
        with self._lock:
            return [e.job.model_copy(deep=True) for e in self._active()]

    def cancel(self, job_id: str) -> Job:
        """Ask a job to stop. One that waits is cancelled at once; one that runs is ``running``
        until it has stopped."""
        with self._lock:
            entry = self._entries.get(job_id)
            if entry:
                entry.cancel.set()
            unstarted = entry is not None and self._claim(entry)
        if unstarted:
            self._end_unstarted(entry)
        return self.get(job_id)

    def cancel_session(self, session_id: str, timeout: float) -> bool:
        """Cancel the session's job, if there is one; whether it ended within ``timeout``."""
        with self._lock:
            entries = [e for e in self._active() if e.job.session_id == session_id]
        for entry in entries:
            self.cancel(entry.job.id)
        end = time.monotonic() + timeout
        return all(e.ended.wait(max(0.0, end - time.monotonic())) for e in entries)

    def renamed(self, old_id: str, path: Path) -> None:
        """The session has another file name: the old one shows its title."""
        with self._lock:
            for entry in self._entries.values():
                if entry.job.session_id == old_id:
                    entry.job.session_id, entry.path = path.stem, path

    def latest(self, session_id: str) -> Job | None:
        """The session's job that runs or waits, or its last one if that didn't work out."""
        with self._lock:
            for entry in reversed(self._entries.values()):
                if entry.job.session_id == session_id:
                    done = entry.job.status == "done"
                    return None if done else entry.job.model_copy(deep=True)
        return None

    @property
    def running(self) -> bool:
        with self._lock:
            return bool(self._active())

    def stop(self) -> None:
        """Cancel everything, now and from now on. Returns soon; see :meth:`wait`."""
        with self._lock:
            self._stopping = True
            for entry in self._active():
                entry.cancel.set()
            unstarted = [e for e in self._active() if self._claim(e)]
        for entry in unstarted:
            self._end_unstarted(entry)

    def wait(self, timeout: float) -> bool:
        end = time.monotonic() + timeout
        with self._lock:
            entries = list(self._entries.values())
        return all(e.ended.wait(max(0.0, end - time.monotonic())) for e in entries)

    def _claim(self, entry: _Entry) -> bool:
        """Whether a job that is waiting is now ours to run or end. Under the lock."""
        if entry.job.status != "waiting":
            return False
        entry.job.status = "running"
        return True

    def _end_unstarted(self, entry: _Entry) -> None:
        try:
            pipeline.mark_failed(entry.path, [s.name for s in entry.job.steps])
        finally:
            self._end(entry, "cancelled", None)

    # The queue's thread

    def _work(self) -> None:
        while True:
            self._news.clear()
            with self._lock:
                waiting = [e for e in self._active() if e.job.status == "waiting"]
                if not waiting:
                    self._working = False
                    return
            # One whose file another process works on, for minutes maybe, lets the others pass.
            entry = next((e for e in waiting if e.ready and not _is_busy(e.path)), None)
            if entry is None:
                self._news.wait(LOOK_AGAIN_S)
                continue
            with self._lock:
                ours = self._claim(entry)  # not if it was cancelled just now
            if ours:
                self._run(entry)

    def _run(self, entry: _Entry) -> None:
        steps = [s.name for s in entry.job.steps]
        status, error, mark = "failed", _problem("internal", "Something went wrong."), True
        refused: list[ErrorDetail] = []
        try:
            result = self._process(entry, steps, refused)
            mark = False  # the pipeline has done that
            if result.cancelled:
                status, error = "cancelled", None
            elif result.failed:
                error = (refused or [llm_problem(next(iter(result.errors.values()), ""))])[0]
            else:
                status, error = "done", None
        except pipeline.NoTranscript:
            error, mark = _problem("no_transcript", "There is no text to work on."), False
            pipeline.mark_failed(entry.path, steps, failed=False)  # another try gives the same
        except pipeline.ConsentRequired:
            error = _problem(
                "cloud_consent_required",
                "The session is sensitive, and its text would be sent to a cloud service.",
            )
        except pipeline.EditedText as e:
            error = llm_problem(str(e))
        except Refused as e:
            error = e.problem
        except Exception as e:
            log.error("A job failed (%s)", type(e).__name__)
        try:
            if entry.cancel.is_set() and mark:  # cancelled before the first step
                status, error = "cancelled", None
            if mark:
                pipeline.mark_failed(entry.path, steps)
        finally:
            self._end(entry, status, error)

    def _process(
        self, entry: _Entry, steps: list[StepName], refused: list[ErrorDetail]
    ) -> pipeline.Result:
        cfg, allow_cloud = self.guard.verify(entry.consent)

        def before_send() -> None:
            """Every step, since minutes may have passed since the last one."""
            try:
                self.guard.verify(entry.consent, cfg)
            except Refused as e:
                refused.append(e.problem)
                raise

        def on_event(event: pipeline.Event) -> None:
            if event.kind != "message":
                status = {"started": "running", "token": "running"}.get(event.kind, event.kind)
                self._set_step(entry, event.step, status, event.chars)

        return pipeline.process_session(
            entry.path,
            self.output_dir,
            cfg,
            steps,
            terms=self._terms(),
            on_event=on_event,
            cancel=entry.cancel,
            allow_cloud=allow_cloud,
            keep_original=self._keep_original(),
            before_send=before_send,
            replace_edited=entry.replace_edited,
        )

    def _set_step(self, entry: _Entry, name: StepName, status: str, chars: int = 0) -> None:
        with self._lock:
            for i, old in enumerate(entry.job.steps):
                if old.name == name:
                    entry.job.steps[i] = Step(name=name, status=status, chars=chars or old.chars)

    def _end(self, entry: _Entry, status: str, error: ErrorDetail | None) -> None:
        """The steps that never ran, and then the job itself."""
        try:
            for i, step in enumerate(list(entry.job.steps)):
                if step.status in ACTIVE:
                    # Refused before the first step: that one failed, the others depend on it.
                    failed = i == 0 or step.status == "running"
                    rest = "failed" if failed else "skipped"
                    self._set_step(entry, step.name, "cancelled" if status == "cancelled" else rest)
            with self._lock:
                entry.job.status, entry.job.error = status, error
        finally:
            entry.ended.set()


def _is_busy(path: Path) -> bool:
    """Whether another process runs LLM steps on the file."""
    try:
        with file_lock(path, "run", timeout=0):
            return False
    except TimeoutError:
        return True


def _problem(code: str, message: str) -> ErrorDetail:
    return ErrorDetail(code=code, message=message)


def _refuse_edited(data: bytes, body: NewJob) -> None:
    """ApiError if a step would replace what the user changed, and that wasn't agreed to."""
    meta = split_front_matter(decode(data))[0]
    if not body.replace_edited and replaces_edited(meta, body.steps):
        raise ApiError(409, "edited", "The steps would replace text that you have changed.")


def create_router(
    store: SessionStore, jobs: JobManager, refuse_unfinished: Callable[[str], None]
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
        store.read(session_id)
        refuse_unfinished(session_id)  # may write to the file
        path, data = store.read(session_id)
        _refuse_edited(data, body)
        consent = jobs.guard.agree(
            shown=body.cloud_shown,
            seen=body.llm_shown,
            allow_cloud=body.allow_cloud,
            sensitive=store.is_sensitive(data),
        )
        with store.changing:  # no edit between this look and the start
            path, data = store.read(session_id)
            _refuse_edited(data, body)
            return jobs.start(path, body.steps, consent, replace_edited=body.replace_edited)

    @router.get("/jobs")
    def list_jobs() -> JobList:
        """The jobs that run or wait, in that order."""
        return JobList(items=jobs.active())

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
