"""The recording: one per server, whichever tabs are open."""

from __future__ import annotations

import logging
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from datetime import datetime
from pathlib import Path
from typing import Annotated, get_args

from fastapi import APIRouter, Header
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import StreamingResponse

from mic2md import audio, engine, index, pipeline
from mic2md.engine import AlreadyRecording, RecordingConfig, RecordingEngine
from mic2md.models import DownloadCancelled
from mic2md.server.cloud import CloudGuard, Consent
from mic2md.server.downloads import FAILED as DOWNLOAD_FAILED
from mic2md.server.downloads import Downloads
from mic2md.server.errors import ApiError, public_text
from mic2md.server.feed import Feed, parse_id
from mic2md.server.importing import one_line, people
from mic2md.server.jobs import JobManager
from mic2md.server.lifecycle import Lifecycle
from mic2md.server.readiness import device_number
from mic2md.server.schemas import (
    Device,
    DeviceList,
    Download,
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
)
from mic2md.writer import SessionType, SessionWriter, merge_tags

LLM_STEPS = ("polish", "tags", "actions", "summary")
ORDER: tuple[RecordingState, ...] = get_args(RecordingState)
ACTIVE = {"loading", "recording", "finishing"}
# Fixed texts: the engine's own can hold paths.
PROBLEMS = {
    "model": "The speech recognition model could not be loaded.",
    "mic": "The microphone can't be used, or it stopped sending sound.",
    "transcription": "The speech recognition failed for a sentence.",
    "disk": "The text could not be written to the disk. Is it full?",
    "edited": "The file was changed during the recording, and some recorded lines were gone "
    "from it. They have been saved again, in the file or in the one beside it that ends "
    "with .raw.md.",
    "vad": "The speech detector could not be loaded, so loudness is used instead.",
    "internal": "Something went wrong in the recording.",
}
SAVE_AGAIN_S = 10.0  # after a full disk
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
    # Hand over the lines of a session that couldn't be written to the disk, when the server stops.
    rescue: Callable[[str, list[str]], None] = lambda session_id, lines: None


class _Run:
    """One recording: its state as the API shows it, and what makes it change."""

    def __init__(self, view: Recording) -> None:
        self.view = view
        self.engine: RecordingEngine | None = None
        self.stopped = False  # someone asked for that
        self.download_failed = False
        self.edited = False  # recorded lines were gone from the file, and are saved again
        self.mic_on = False
        self.ended = threading.Event()  # the file is complete, and the LLM steps are in the queue

    @property
    def cancelled(self) -> bool:
        """Stopped before the microphone was open, so there is nothing to save."""
        eng = self.engine
        return self.stopped and eng.writer is None and eng.error_code in (None, "model")


@dataclass
class _Unsaved:
    """A recording that has ended without all its text in the file, because of a full disk."""

    writer: SessionWriter
    ended: datetime
    steps: tuple[str, ...]

    @property
    def session_id(self) -> str:
        return self.writer.path.stem


class RecordingManager:
    """Owns the engine, and hands over the session to the job queue when its file is complete.

    ``feed.lock`` guards the state: whoever changes ``_run.view`` publishes the event in the same
    hold. It is taken in the recording thread, so nothing slow may be done under it."""

    def __init__(
        self,
        output_dir: Path,
        guard: CloudGuard,
        jobs: JobManager,
        downloads: Downloads,
        deps: RecordingDeps,
        terms: Callable[[], list[str]] = list,
        config: Callable[[str], RecordingConfig] | None = None,
    ) -> None:
        """``config`` gives the settings for a language as they are now; else those in ``deps``."""
        self.output_dir, self.guard, self.jobs, self.deps = output_dir, guard, jobs, deps
        self.downloads = downloads
        self._terms = terms
        self._config = config or (lambda language: deps.config)
        self.feed = Feed()
        self._run = _Run(Recording())
        self._stopping = False
        # Around looking for devices and starting: the one must not disturb the other.
        self._sound = threading.Lock()
        self._devices: list[tuple[int, str, bool]] | None = None  # as listed last
        self._unsaved: list[_Unsaved] = []
        self._saving = threading.Lock()  # for _unsaved
        self._retrying = False  # whether there is a thread that saves them; under _saving
        self._closing = threading.Event()

    # Reading

    def snapshot(self) -> Recording:
        with self.feed.lock:
            view, eng = self._run.view, self._run.engine
            if eng is not None and view.state == "recording":
                view.elapsed = int(eng.elapsed)
            copies = {k: list(getattr(view, k)) for k in ("lines", "notes")}
            return view.model_copy(update=copies)

    @property
    def active(self) -> bool:
        return self._run.view.state in ACTIVE

    def refuse_unfinished(self, session_id: str) -> None:
        """ApiError if the session's file doesn't hold everything (yet), so that nothing should be
        made of it."""
        with self.feed.lock:
            if self.active and self._run.view.session_id == session_id:
                raise ApiError(409, "conflict", "The session is still being recorded.")
        self.save_unsaved()
        if any(u.session_id == session_id for u in list(self._unsaved)):
            raise ApiError(409, "disk", PROBLEMS["disk"])

    def find_devices(self) -> list[tuple[int, str, bool]]:
        """The microphones as they are now, or while recording as they were. Raises anything."""
        with self._sound:
            # Not while recording: the engine may be looking for its microphone.
            if self._devices is None or not self.active:
                self._devices = self.deps.list_devices(refresh=not self.active)
            return self._devices

    def devices(self) -> DeviceList:
        try:
            found = self.find_devices()
        except Exception as e:  # no PortAudio, or it can't start
            log.error("The microphones could not be listed (%s)", type(e).__name__)
            raise ApiError(500, "internal", "The microphones could not be listed.") from None
        default = next((i for i, _, d in found if d), None)
        if saved := self._config("en").device:  # a recording without a choice uses this one
            default = device_number(str(saved), found)
        return DeviceList(
            items=[Device(id=_device_id(i, n), name=n, default=i == default) for i, n, _ in found]
        )

    # Starting

    def start(self, body: NewRecording) -> Recording:
        self._refuse_if_busy()  # before the check of the LLM, which can take seconds
        consent = self.guard.agree(
            shown=body.cloud_shown,
            seen=body.llm_shown,
            allow_cloud=body.allow_cloud,
            sensitive=body.sensitive and body.use_llm,
        )
        self.save_unsaved()  # there may be room on the disk again
        with self._sound:
            settings = self._config(body.language)  # what this recording keeps to
            device = self._find_device(body.device, settings.device)
            view, config = self._prepare(body, device, settings)
            run = _Run(view)
            run.engine = RecordingEngine(
                config,
                self.output_dir,
                on_event=lambda event: self._on_event(run, event),
                transcriber_factory=lambda config: self._load(run, config),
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

    def _find_device(self, wanted: str | None, saved: int | str | None) -> int | None:
        """The device's number now. With None, the one in the settings or else the system's default,
        as it is now."""
        try:
            # Not started again for a chosen one: that could give the devices other numbers.
            found = self.deps.list_devices(refresh=wanted is None and not self.active)
        except Exception:
            found = []  # the engine says what is wrong when it opens the microphone
        if wanted is None:
            if saved in (None, "") or not found:
                return None
            if (number := device_number(str(saved), found)) is None:
                raise ApiError(
                    409, "microphone_not_found", "The microphone in the settings is not connected."
                )
            return number
        for number, name, _ in found:
            if _device_id(number, name) == wanted:
                return number
        raise ApiError(422, "invalid", "device: There is no such microphone any more.")

    def _prepare(
        self, body: NewRecording, device: int | None, settings: RecordingConfig
    ) -> tuple[Recording, RecordingConfig]:
        title, names = one_line(body.title), people(body.participants)
        tags = merge_tags(body.tags, [])
        meeting = body.type is SessionType.meeting
        config = replace(
            settings,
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
            use_llm=body.use_llm,
        )
        return view, config

    def _load(self, run: _Run, config: RecordingConfig) -> object:
        """The model, in the recording thread; downloaded first if it isn't here."""
        if spec := self.downloads.spec_for(config, config.language):

            def on_progress(progress: Download) -> None:
                with self.feed.lock:
                    run.view.download = progress
                    self.feed.publish_latest("download", progress)

            try:
                config.model_path = self.downloads.ensure(spec, on_progress, lambda: run.stopped)
            except OSError:
                run.download_failed = True
                raise
            except DownloadCancelled:  # also from the form in another tab: that cancels the start
                run.stopped = True
                raise
            finally:
                with self.feed.lock:
                    run.view.download = None
                    self.feed.drop("download")
            config.model_size, config.model_name = spec.size, spec.size
        return self.deps.transcriber_factory(config)

    # While recording

    def add_note(self, note: NewNote, run: _Run, at: float | None) -> Note:
        """``run`` and ``at``: what was recorded when the request came, see :meth:`moment`."""
        eng = run.engine
        if eng is None or at is None or note.session_id not in (None, run.view.session_id):
            raise _not_recording()
        try:
            saved = eng.add_note(note.text, at)
        except RuntimeError:
            raise _not_recording() from None
        if saved is None:
            raise ApiError(422, "invalid", "text: The note is empty.")
        return Note(at=int(saved.at), text=saved.text)

    def moment(self) -> tuple[_Run, float | None]:
        """The recording and how many seconds it has lasted; None if there is none."""
        run = self._run
        if run.engine is None or run.view.state not in ("recording", "finishing"):
            return run, None
        return run, run.engine.elapsed

    def stop(self) -> Recording:
        """End the recording. What was said so far is still transcribed."""
        with self.feed.lock:
            if self._run.view.state not in ("loading", "recording"):
                raise _not_recording()
            self._stop(self._run)
            return self.snapshot()

    def _stop(self, run: _Run) -> None:
        run.stopped = True
        run.engine.stop()
        self._advance(run, "finishing")

    def _on_event(self, run: _Run, event: engine.Event) -> None:
        """From the recording thread, and for notes from the one that adds them."""
        match event:  # outside the lock: a terminal can block
            case engine.StateChanged(state="recording"):
                run.mic_on = True
                self.deps.say("The microphone is on. Recording…")
            case engine.StateChanged() if run.mic_on:
                run.mic_on = False
                self.deps.say("The microphone is off.")
            case engine.Problem(code="edited"):
                run.edited = True
                log.warning("Recording: %s", PROBLEMS["edited"])
            case engine.Problem(code=code) if not (code == "model" and run.stopped):
                # The reason in full where it helps and can't hold what was said.
                reason = event.message if code in ("model", "mic") else ""
                log.warning("Recording: %s %s", PROBLEMS[code], public_text(reason))
        self._apply(run, event)

    def _apply(self, run: _Run, event: engine.Event) -> None:
        view, feed = run.view, self.feed
        with feed.lock:
            if run is not self._run:
                return
            match event:
                case engine.StateChanged(state=state):
                    # How it ended is for _follow, once the session is listed.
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
                    code = view.error.code if view.error else ""
                    on_disk = not run.engine.writer.unsaved
                    if code == "transcription" or (code == "disk" and on_disk):
                        view.error = None  # it works again
                        self._advance(run, view.state)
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
                    if event.code == "model" and run.stopped:
                        return  # the download was cancelled
                    view.error = _problem(event.code)
                    feed.publish("problem", view.error)
                    if run.engine.missing != view.missing:
                        self._advance(run, view.state)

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
            view.elapsed, view.missing = int(run.engine.elapsed), run.engine.missing
            if view.state != "recording":
                self.feed.drop("level")
            self.feed.publish(
                "state",
                StateEvent(
                    state=view.state,
                    session_id=view.session_id,
                    elapsed=view.elapsed,
                    missing=view.missing,
                    error=view.error,
                ),
            )

    # Afterwards, in a thread of its own

    def _follow(self, run: _Run, consent: Consent) -> None:
        error = _problem("internal")
        try:
            run.engine.wait()
            error = self._finish(run, consent)
            self.save_unsaved()  # those of earlier recordings
        except Exception as e:
            log.error("Finishing the recording failed (%s)", type(e).__name__)
        finally:
            notice = _problem("edited") if run.edited else None
            self._advance(run, "failed" if error else "done", error or notice)
            run.ended.set()

    def _finish(self, run: _Run, consent: Consent) -> ErrorDetail | None:
        """List the session, and put its LLM steps in the queue. Returns what went wrong."""
        eng, writer = run.engine, run.engine.writer
        # Of notes alone nothing can be made.
        steps = LLM_STEPS if run.view.use_llm and writer is not None and writer.has_speech else ()
        if run.cancelled:
            return None
        error = _problem(eng.error_code or "internal") if eng.error else None
        if run.download_failed:
            error = DOWNLOAD_FAILED
        if writer is not None and writer.unsaved:
            error = _problem("disk")
            with self._saving:
                self._unsaved.append(_Unsaved(writer, datetime.now(), steps))
                if not self._retrying:
                    self._retrying = True
                    threading.Thread(
                        target=self._keep_saving, name="mic2md-save", daemon=True
                    ).start()
        path = eng.session_path
        with self.feed.lock:
            run.view.session_id = path.stem if path else None
        if path is None:
            return error
        self._update_index()
        if steps and error:
            pipeline.mark_failed(path, steps)  # so that they can be run from its page
        elif steps:
            try:
                self.jobs.start(path, steps, consent)
            except ApiError:  # the server is stopping
                pipeline.mark_failed(path, steps)
        return error

    def _update_index(self) -> None:
        try:
            index.update(self.output_dir)
        except OSError as e:
            log.error("index.md could not be updated (%s)", type(e).__name__)

    def save_unsaved(self) -> None:
        """Try again to complete the files of recordings that ended with a full disk."""
        saved = []
        with self._saving:
            for left in list(self._unsaved):
                try:
                    left.writer.finalize(left.ended)
                except OSError:
                    continue
                pipeline.mark_failed(left.writer.path, left.steps)
                self._unsaved.remove(left)
                saved.append(left.session_id)
        for session_id in saved:
            self.deps.say(f"There is room on the disk again: {session_id} is complete.")
        if saved:
            self._update_index()

    def _keep_saving(self) -> None:
        """Until everything is in the files, or the server stops, which tries once more."""
        while not self._closing.wait(SAVE_AGAIN_S):
            self.save_unsaved()
            with self._saving:
                if not self._unsaved:
                    self._retrying = False
                    return

    def unsaved_sessions(self) -> list[str]:
        return [left.session_id for left in list(self._unsaved)]

    def unsaved_lines(self, session_id: str) -> list[str]:
        """What isn't in the session's file, as it should be there. The recording may go on."""
        eng = self._run.engine
        writers = [left.writer for left in list(self._unsaved)]
        if eng is not None and eng.writer is not None:
            writers.append(eng.writer)
        return next((list(w.unsaved) for w in writers if w.path.stem == session_id), [])

    # When the server stops

    def shutdown(self, impatient: Callable[[], bool] = lambda: False) -> None:
        """Stop, transcribe what was said last, save it, and leave the LLM steps for later. Blocks
        until that is done, however often Ctrl+C is pressed."""
        self._closing.set()
        with self.feed.lock:
            self._stopping = True
            run, recording = self._run, self.active
            if recording:
                self._stop(run)
        if recording:
            begun = run.engine.writer is not None
            self.deps.say("Saving the recording…" if begun else "Stopping. Nothing was recorded.")
        self.downloads.stop()
        self.jobs.stop()
        if recording and self._wait_for_engine(run.engine, impatient):
            run.ended.wait(10)
        self.save_unsaved()
        for left in self._unsaved:
            self.deps.rescue(left.session_id, list(left.writer.unsaved))
        saved = run.view.session_id if recording else None
        if saved and all(u.session_id != saved for u in self._unsaved):
            self.deps.say(f"Saved as {saved}.")
        if self.jobs.running:
            self.deps.say("Stopping the LLM…")
        # Or a `claude` or `copilot` would go on without us.
        if not self.jobs.wait(10):
            log.warning("An LLM step didn't stop in time.")
        self.downloads.wait(2)

    def _wait_for_engine(self, eng: RecordingEngine, impatient: Callable[[], bool]) -> bool:
        """False if it is still loading: then nothing was recorded, and it could be downloading a
        model."""
        began, asked = time.monotonic(), False
        while not eng.wait(0.1):
            if eng.state in ("idle", "loading") and time.monotonic() - began > 2:
                return False
            if impatient() and not asked and eng.writer is not None:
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
        """Server-sent events: `snapshot`, `state`, `download`, `partial`, `line`, `note`,
        `level` and `problem`."""
        source = manager.feed.stream(manager.snapshot, parse_id(last_event_id))
        return StreamingResponse(lifecycle.stream(source), media_type="text/event-stream")

    @router.post("/current/notes", status_code=201, responses=conflict)
    async def add_note(body: NewNote) -> Note:
        """Save a note with the time of this call."""
        return await run_in_threadpool(manager.add_note, body, *manager.moment())

    @router.post("/current/stop", status_code=202, responses=conflict)
    def stop() -> Recording:
        """Stop recording. The last words are still transcribed; then the LLM steps are a job of the
        session. While the model is loading, this cancels."""
        return manager.stop()

    return router
