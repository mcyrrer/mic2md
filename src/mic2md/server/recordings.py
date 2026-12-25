"""The recording: one per server, whichever tabs are open."""

from __future__ import annotations

import logging
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Annotated

from fastapi import APIRouter, Header
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import StreamingResponse

from mic2md import audio, engine, index, models, pipeline
from mic2md.engine import AlreadyRecording, RecordingConfig, RecordingEngine
from mic2md.server.cloud import CloudGuard, Consent
from mic2md.server.errors import ApiError, public_text
from mic2md.server.feed import Feed, parse_id
from mic2md.server.jobs import JobManager, waiting
from mic2md.server.lifecycle import Lifecycle
from mic2md.server.schemas import (
    Device,
    DeviceList,
    ErrorBody,
    ErrorDetail,
    LevelEvent,
    NewNote,
    NewRecording,
    Note,
    PartialEvent,
    RecordedLine,
    Recording,
    RecordingState,
    StateEvent,
    Step,
)
from mic2md.writer import SessionType, merge_tags

LLM_STEPS = ("polish", "tags", "summary")
ORDER: tuple[RecordingState, ...] = (
    "idle", "loading", "recording", "finishing", "processing", "done", "failed",
)  # fmt: skip
ACTIVE = {"loading", "recording", "finishing", "processing"}
# Fixed texts: the engine's own can hold paths.
PROBLEMS = {
    "model": "The speech recognition model could not be loaded.",
    "mic": "The microphone can't be used, or it stopped sending sound.",
    "transcription": "The speech recognition failed for a sentence.",
    "disk": "The text could not be written to the disk. Is it full?",
    "vad": "The speech detector could not be loaded, so loudness is used instead.",
    "internal": "Something went wrong in the recording.",
}
log = logging.getLogger("mic2md.server")


@dataclass
class RecordingDeps:
    """What a recording needs from outside. Tests replace the microphone and Whisper."""

    # Settings that the form doesn't have: the model, speech detection, keep_raw.
    config: RecordingConfig = field(default_factory=RecordingConfig)
    transcriber_factory: Callable[[RecordingConfig], object] = engine.load_transcriber
    mic_factory: Callable[[int | str | None], object] = audio.MicStream
    list_devices: Callable[..., list[tuple[int, str, bool]]] = audio.list_input_devices
    # Tell the person at the terminal something.
    say: Callable[[str], None] = lambda message: None
    # Hand over lines that couldn't be written to the disk, when the server stops.
    rescue: Callable[[list[str]], None] = lambda lines: None


class _Run:
    """One recording: its state as the API shows it, and what makes it change."""

    def __init__(self, view: Recording) -> None:
        self.view = view
        self.engine: RecordingEngine | None = None
        self.ended = threading.Event()  # the LLM steps are over too


class RecordingManager:
    """Owns the engine, and runs the LLM steps afterwards in a thread.

    ``feed.lock`` guards the state: whoever changes ``_run.view`` publishes the event in the same
    hold. It is taken in the recording thread, so nothing slow may be done under it."""

    def __init__(
        self,
        output_dir: Path,
        guard: CloudGuard,
        jobs: JobManager,
        deps: RecordingDeps,
        terms: Callable[[], list[str]] = list,
    ) -> None:
        self.output_dir, self.guard, self.jobs, self.deps = output_dir, guard, jobs, deps
        self._terms = terms
        self.feed = Feed()
        self._run = _Run(Recording())
        self._stopping = False
        # Around looking for devices and starting: the one must not disturb the other.
        self._sound = threading.Lock()

    # Reading

    def snapshot(self) -> Recording:
        with self.feed.lock:
            view, eng = self._run.view, self._run.engine
            if eng is not None and view.state == "recording":
                view.elapsed = int(eng.elapsed)
            copies = {k: list(getattr(view, k)) for k in ("lines", "notes", "steps")}
            return view.model_copy(update=copies)

    @property
    def active(self) -> bool:
        return self._run.view.state in ACTIVE

    def is_current(self, session_id: str) -> bool:
        """Whether the session is being recorded or processed now, so its file must be left
        alone."""
        with self.feed.lock:
            return self.active and self._run.view.session_id == session_id

    def devices(self) -> DeviceList:
        with self._sound:
            try:
                found = self.deps.list_devices(refresh=not self.active)
            except Exception as e:  # no PortAudio, or it can't start
                log.error("The microphones could not be listed (%s)", type(e).__name__)
                raise ApiError(500, "internal", "The microphones could not be listed.") from None
        return DeviceList(
            items=[Device(id=_device_id(i, n), name=n, default=d) for i, n, d in found]
        )

    # Starting

    def start(self, body: NewRecording) -> Recording:
        self._refuse_if_busy()  # before the check of the LLM, which can take seconds
        consent = self.guard.agree(
            shown=body.cloud_shown,
            allow_cloud=body.allow_cloud,
            sensitive=body.sensitive and body.use_llm,
        )
        with self._sound:
            device = self._find_device(body.device)
            view, config = self._prepare(body, device)
            run = _Run(view)
            run.engine = RecordingEngine(
                config,
                self.output_dir,
                on_event=lambda event: self._on_event(run, event),
                transcriber_factory=self.deps.transcriber_factory,
                mic_factory=self.deps.mic_factory,
            )
            with self.feed.lock:
                self._refuse_if_busy()
                # The engine's thread waits for the lock with its first event.
                try:
                    run.engine.start()
                except AlreadyRecording:
                    raise _already_recording() from None
                self._run = run
                self.feed.restart()
                first = self.snapshot()
        threading.Thread(
            target=self._follow, args=(run, consent), name="mic2md-after-recording", daemon=True
        ).start()
        return first

    def _refuse_if_busy(self) -> None:
        if self._stopping:
            raise ApiError(409, "conflict", "The server is stopping.")
        if self.active:
            raise _already_recording()

    def _find_device(self, wanted: str | None) -> int | None:
        """The device's number now. With None, the system's default, as it is now."""
        try:
            # Not started again for a chosen one: that could give the devices other numbers.
            found = self.deps.list_devices(refresh=wanted is None and not self.active)
        except Exception:
            found = []  # the engine says what is wrong when it opens the microphone
        if wanted is None:
            return None
        for number, name, _ in found:
            if _device_id(number, name) == wanted:
                return number
        raise ApiError(422, "invalid", "device: There is no such microphone any more.")

    def _prepare(self, body: NewRecording, device: int | None) -> tuple[Recording, RecordingConfig]:
        title = " ".join(body.title.split())
        names = [n for name in body.participants if (n := " ".join(name.split()))]
        tags = merge_tags(body.tags, [])
        meeting = body.type is SessionType.meeting
        size = self.deps.config.model_size
        config = replace(
            self.deps.config,
            # A size chosen for one language may not exist for the other.
            model_size=size if size in models.REGISTRY[body.language] else None,
            language=body.language,
            device=device,
            session_type=body.type,
            meeting=title if title or meeting else None,
            participants=", ".join(names) if names or meeting else None,
            tags=tags,
            sensitive=body.sensitive,
            terms=self._terms(),
        )
        view = Recording(
            state="loading",
            title=title,
            type=body.type,
            language=body.language,
            participants=names,
            tags=tags,
            sensitive=body.sensitive,
            steps=waiting(LLM_STEPS) if body.use_llm else [],
        )
        return view, config

    # While recording

    def add_note(self, text: str, at: float | None) -> Note:
        """``at``: when the request came, see :meth:`elapsed`."""
        eng = self._run.engine
        if eng is None or at is None:
            raise _not_recording()
        try:
            note = eng.add_note(text, at)
        except RuntimeError:
            raise _not_recording() from None
        if note is None:
            raise ApiError(422, "invalid", "text: The note is empty.")
        return Note(at=int(note.at), text=note.text)

    def elapsed(self) -> float | None:
        """Seconds into the recording; None if there is none."""
        run = self._run
        if run.engine is None or run.view.state not in ("recording", "finishing"):
            return None
        return run.engine.elapsed

    def stop(self) -> Recording:
        """End the recording. What was said so far is still transcribed."""
        with self.feed.lock:
            if self._run.view.state not in ("loading", "recording"):
                raise _not_recording()
            self._run.engine.stop()
            self._advance(self._run, "finishing")
            return self.snapshot()

    def _on_event(self, run: _Run, event: engine.Event) -> None:
        """From the recording thread, and for notes from the one that adds them."""
        view, feed = run.view, self.feed
        with feed.lock:
            if run is not self._run:
                return
            match event:
                case engine.StateChanged(state=state):
                    # How it ended is for _follow, once the LLM steps are over.
                    if state not in ("done", "failed"):
                        view.session_id = event.session_id or view.session_id
                        self._advance(run, state)
                case engine.Line():
                    line = RecordedLine(
                        id=event.id,
                        at=None if event.at is None else int(event.at),
                        text=event.text,
                        uncertain=list(event.uncertain),
                    )
                    view.lines.append(line)
                    view.partial = ""
                    feed.publish("line", line)
                case engine.Partial():
                    view.partial = event.text
                    feed.publish_latest("partial", PartialEvent(text=event.text))
                case engine.Note():
                    note = Note(at=int(event.at), text=event.text)
                    view.notes.append(note)
                    feed.publish("note", note)
                case engine.Level():
                    if view.error and view.error.code == "mic":  # it is back
                        view.error = None
                        self._advance(run, view.state)
                    level = LevelEvent(level=event.level, speaking=event.speaking)
                    feed.publish_latest("level", level)
                case engine.Problem():
                    # The reason in full where it helps and can't hold what was said.
                    reason = event.message if event.code in ("model", "mic") else ""
                    log.warning("Recording: %s %s", PROBLEMS[event.code], public_text(reason))
                    view.error = _problem(event.code)
                    feed.publish("problem", view.error)

    def _advance(self, run: _Run, state: RecordingState, error: ErrorDetail | None = None) -> None:
        """Go to a later state. Never back: the engine can report that it records just after it was
        told to stop. Then only the session's id is news."""
        view = run.view
        with self.feed.lock:
            before = view.state
            if ORDER.index(state) >= ORDER.index(before):
                view.state = state
            if state in ("done", "failed"):
                view.error = error
            view.elapsed = int(run.engine.elapsed)
            if view.state != "recording":
                self.feed.drop("level")
            self.feed.publish(
                "state",
                StateEvent(
                    state=view.state,
                    session_id=view.session_id,
                    elapsed=view.elapsed,
                    error=view.error,
                ),
            )

    # Afterwards, in a thread of its own

    def _follow(self, run: _Run, consent: Consent) -> None:
        eng, error = run.engine, _problem("internal")
        try:
            eng.wait()
            self._finish(run, consent)
            error = _problem(eng.error_code or "internal") if eng.error else None
        except Exception as e:
            log.error("Finishing the recording failed (%s)", type(e).__name__)
        finally:
            self._advance(run, "failed" if error else "done", error)
            run.ended.set()

    def _finish(self, run: _Run, consent: Consent) -> None:
        """List the session, and run the LLM steps on it."""
        path = run.engine.session_path
        with self.feed.lock:
            run.view.session_id = path.stem if path else None
        steps = [s.name for s in run.view.steps]
        if path is not None:
            try:
                index.update(self.output_dir)
            except OSError as e:
                log.error("index.md could not be updated (%s)", type(e).__name__)
            if steps and run.engine.error:
                pipeline.mark_failed(path, steps)  # so that they can be run from its page
            elif steps and run.engine.writer.lines:
                self._advance(run, "processing")
                self.jobs.run(path, steps, consent, lambda step: self._on_step(run, step))
                return
        for name in steps:
            self._on_step(run, Step(name=name, status="skipped", chars=0))

    def _on_step(self, run: _Run, step: Step) -> None:
        with self.feed.lock:
            steps = run.view.steps
            i = next(i for i, old in enumerate(steps) if old.name == step.name)
            progress = steps[i].status == step.status == "running"
            steps[i] = step
            (self.feed.publish_latest if progress else self.feed.publish)("step", step)

    # When the server stops

    def shutdown(self, impatient: Callable[[], bool] = lambda: False) -> None:
        """Stop, transcribe what was said last, save it, and leave the LLM steps for later. Blocks
        until that is done, however often Ctrl+C is pressed."""
        with self.feed.lock:
            self._stopping = True
            run, state = self._run, self._run.view.state
        self.jobs.stop()
        if state in ACTIVE:
            loading = False
            if state == "processing":
                self.deps.say("The recording is saved. Stopping the LLM…")
            else:
                self.deps.say("Saving the recording…")
                run.engine.stop()
                loading = not self._wait_for_engine(run.engine, impatient)
            if not loading:
                run.ended.wait(10)
            if writer := run.engine.writer:
                if writer.unsaved:
                    self.deps.rescue(list(writer.unsaved))
                elif run.view.session_id:
                    self.deps.say(f"Saved as {run.view.session_id}.")
        elif self.jobs.running:
            self.deps.say("Stopping the LLM…")
        # Or a `claude` or `copilot` would go on without us.
        if not self.jobs.wait(10):
            log.warning("An LLM step didn't stop in time.")

    def _wait_for_engine(self, eng: RecordingEngine, impatient: Callable[[], bool]) -> bool:
        """False if it is still loading: then nothing was recorded, and it could be downloading a
        model."""
        began, asked = time.monotonic(), False
        while not eng.wait(0.1):
            if eng.state in ("idle", "loading") and time.monotonic() - began > 2:
                return False
            if impatient() and not asked:
                asked = True
                self.deps.say("Still writing down the last words. Please wait…")
        return True


def _device_id(number: int, name: str) -> str:
    """With the name, since the numbers change when a device is plugged in."""
    return f"{number}:{name}"


def _problem(code: str) -> ErrorDetail:
    return ErrorDetail(code=code, message=PROBLEMS[code])


def _already_recording() -> ApiError:
    return ApiError(409, "already_recording", "A recording is already in progress.")


def _not_recording() -> ApiError:
    return ApiError(409, "not_recording", "Nothing is being recorded.")


def create_router(manager: RecordingManager, lifecycle: Lifecycle) -> APIRouter:
    router = APIRouter(prefix="/api/recordings")
    conflict = {409: {"model": ErrorBody}}

    @router.post("", status_code=201, responses=conflict)
    def start(body: NewRecording) -> Recording:
        """Start recording. It goes on until it is stopped, also without a browser."""
        return manager.start(body)

    @router.get("/current")
    def current() -> Recording:
        """The recording in progress, or how the last one ended."""
        return manager.snapshot()

    @router.get(
        "/current/events",
        response_class=StreamingResponse,
        responses={200: {"content": {"text/event-stream": {}}}},
    )
    async def events(last_event_id: Annotated[str | None, Header()] = None) -> StreamingResponse:
        """Server-sent events: `snapshot`, `state`, `partial`, `line`, `note`, `level`, `step` and
        `problem`."""
        source = manager.feed.stream(manager.snapshot, parse_id(last_event_id))
        return StreamingResponse(lifecycle.stream(source), media_type="text/event-stream")

    @router.post("/current/notes", status_code=201, responses=conflict)
    async def add_note(body: NewNote) -> Note:
        """Save a note with the time of this call."""
        return await run_in_threadpool(manager.add_note, body.text, manager.elapsed())

    @router.post("/current/stop", status_code=202, responses=conflict)
    def stop() -> Recording:
        """Stop recording. The last words are transcribed, and then the LLM steps run."""
        return manager.stop()

    return router
