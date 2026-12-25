"""The recording engine: microphone → sentences → text on disk. No terminal code.

Used by the CLI, which calls :meth:`RecordingEngine.run` in its main thread, and by the web server,
which calls :meth:`RecordingEngine.start`. What happens goes to a callback as events.
"""

from __future__ import annotations

import contextlib
import os
import queue
import signal
import threading
import time
from collections import deque
from collections.abc import Callable, Iterator, Sequence
from contextlib import ExitStack
from dataclasses import dataclass, field, replace
from datetime import datetime
from pathlib import Path
from typing import ClassVar, Literal

import numpy as np

from mic2md import settings
from mic2md.audio import SAMPLE_RATE, MicStream, Segmenter
from mic2md.locks import release_flock, try_flock
from mic2md.transcriber import (
    DEFAULT_BEAM_SIZE,
    build_vocabulary,
    mark_uncertain,
    split_uncertain,
)
from mic2md.writer import (
    DEFAULT_TYPE,
    MAX_NOTE_CHARS,
    SessionType,
    SessionWriter,
    format_tags,
    merge_tags,
)

# Partials are re-run at most this often, and at least twice as far apart as the last one
# took, so they never hog the machine.
PARTIAL_INTERVAL_S = 0.3
MIN_PARTIAL_S = 0.8
LEVEL_INTERVAL_S = 0.1
# A microphone that is open sends a frame every 30 ms, also in silence. This long without any
# means that it is gone, though the system reported nothing.
MIC_SILENT_S = 10.0

State = Literal["idle", "loading", "recording", "finishing", "done", "failed"]


# Events


@dataclass(frozen=True)
class StateChanged:
    kind: ClassVar[str] = "state"
    state: State
    session_id: str | None = None
    elapsed: float = 0.0
    error: str | None = None


@dataclass(frozen=True)
class Partial:
    """The sentence being spoken, as heard so far; empty when there is none. Never saved."""

    kind: ClassVar[str] = "partial"
    text: str


@dataclass(frozen=True)
class Line:
    """A finished sentence, already on disk. ``uncertain``: its words Whisper was unsure of."""

    kind: ClassVar[str] = "line"
    id: int
    at: float | None
    text: str
    uncertain: tuple[str, ...] = ()


@dataclass(frozen=True)
class Note:
    kind: ClassVar[str] = "note"
    at: float
    text: str


@dataclass(frozen=True)
class Level:
    """The loudest frame (RMS) since the last one of these, and whether there was speech in it."""

    kind: ClassVar[str] = "level"
    level: float
    speaking: bool
    calibrated: bool = True


@dataclass(frozen=True)
class Busy:
    """Whether Whisper is working right now."""

    kind: ClassVar[str] = "busy"
    busy: bool


ProblemCode = Literal["model", "mic", "transcription", "disk", "vad", "internal"]


@dataclass(frozen=True)
class Problem:
    """Something went wrong. The recording goes on, unless a ``failed`` state follows."""

    kind: ClassVar[str] = "error"
    code: ProblemCode
    message: str


Event = StateChanged | Partial | Line | Note | Level | Busy | Problem


# One recording per computer


class AlreadyRecording(RuntimeError):
    """Another mic2md, or another engine in this process, is recording."""

    def __init__(self) -> None:
        super().__init__("mic2md is already recording on this computer.")


LOCK_FILE = "recording.lock"
_recording = threading.Lock()


@contextlib.contextmanager
def recording_lock() -> Iterator[None]:
    """The right to record, held against other threads and (where files can be locked) other
    processes. The system lets go of it if the process dies."""
    if not _recording.acquire(blocking=False):
        raise AlreadyRecording
    try:
        try:
            fd = try_flock(settings.config_dir() / LOCK_FILE)
        except BlockingIOError:
            raise AlreadyRecording from None
        except OSError:  # no config folder; then there is no lock, but there can be a recording
            fd = None
        try:
            yield
        finally:
            release_flock(fd)
    finally:
        _recording.release()


# The engine


@dataclass
class RecordingConfig:
    language: str = "en"
    # A size from models.REGISTRY (None: the default for the language), or a file with its name.
    model_size: str | None = None
    model_path: Path | None = None
    model_name: str = ""
    beam_size: int = DEFAULT_BEAM_SIZE
    device: int | str | None = None
    vad: Literal["silero", "energy"] = "silero"
    threshold: float | None = None  # a fixed RMS threshold; implies energy
    silence_ms: int = 700
    session_type: SessionType = DEFAULT_TYPE
    # None leaves the key out of the front matter, "" writes it without a value.
    meeting: str | None = None
    participants: str | None = None
    tags: Sequence[str] = ()  # your own
    sensitive: bool = False
    terms: Sequence[str] = ()  # the glossary
    # Kept for whoever runs the pipeline after the recording.
    keep_raw: bool = True
    # A file that gets the path of the session as soon as that exists.
    session_file: Path | None = None

    def front_matter(self) -> dict[str, str]:
        meta = {"meeting": self.meeting, "participants": self.participants}
        meta = {k: v for k, v in meta.items() if v is not None}
        if self.sensitive:
            meta["sensitive"] = "true"
        if tags := merge_tags(list(self.tags), []):
            meta["tags"] = meta["user_tags"] = format_tags(tags)
        return meta


def load_transcriber(config: RecordingConfig):
    """The Whisper model for a recording, downloaded first if needed."""
    from mic2md import models
    from mic2md.transcriber import Transcriber

    if config.model_path is None:
        spec = models.get_spec(config.language, config.model_size)
        config.model_path = models.ensure_model(spec)
        config.model_name = spec.size
    return Transcriber(config.model_path, config.language, beam_size=config.beam_size)


class _Stop(Exception):
    """Ends the recording because of a problem that has been reported in ``error``."""


@dataclass
class _Audio:
    """What was heard but isn't text yet, in order."""

    # (audio, start) of a finished utterance that is being transcribed.
    pending: tuple[np.ndarray, float | None] | None = None
    frames: deque[np.ndarray] = field(default_factory=deque)


class RecordingEngine:
    """One recording. Make a new engine for the next one.

    Threads: the sound system's own thread only puts frames on a queue. The thread of
    :meth:`run` does the rest, and is the only one that loads, uses and closes the model.
    :meth:`stop`, :meth:`add_note` and the properties can be used from any thread. ``on_event`` is
    called in the thread of ``run``, except for a note: that comes in the thread that added it. A
    callback that raises is ignored; one that is slow holds up the recording (but loses nothing).

    When it has ended, the session file is complete, with the raw transcript. The LLM steps
    (``pipeline.process_session``) and ``index.update`` are up to the caller.
    """

    def __init__(
        self,
        config: RecordingConfig,
        output_dir: Path,
        *,
        on_event: Callable[[Event], None] | None = None,
        transcriber_factory: Callable[[RecordingConfig], object] = load_transcriber,
        mic_factory: Callable[[int | str | None], object] = MicStream,
    ) -> None:
        self.config = replace(config)
        self.output_dir = output_dir
        self.on_event = on_event
        self._transcriber_factory = transcriber_factory
        self._mic_factory = mic_factory
        self.state: State = "idle"
        self.error: str | None = None
        self.error_code: ProblemCode | None = None
        # From the moment recording starts. Its path stays valid if there was nothing to save.
        self.writer: SessionWriter | None = None
        self.mic_silent_s = MIC_SILENT_S

        # A plain flag: the signal handler sets it, and could deadlock on an Event's lock.
        self._stopping = False
        self._ended = threading.Event()
        self._thread: threading.Thread | None = None
        self._begun = False
        # Held while the file is written, so a note can't end up behind the finished file.
        self._writing = threading.Lock()
        self._open = False  # whether notes can be added
        self._saved = False
        self._t0 = 0.0  # monotonic time of the first sound
        self._t1: float | None = None  # when it was stopped

        self._transcriber = None
        self._seg: Segmenter | None = None
        self._audio = _Audio()
        self._context = ""  # the previous sentence
        self._line_id = 0
        self._partial = ""
        self._last_partial = 0.0
        self._partial_gap = PARTIAL_INTERVAL_S
        self._peak = 0.0
        self._peak_speaking = False
        self._last_level = 0.0

    # For any thread

    @property
    def session_path(self) -> Path | None:
        """The session file; None before it exists, and afterwards if there was nothing to save."""
        if self.writer is None or (self.state in ("done", "failed") and not self._saved):
            return None
        return self.writer.path

    @property
    def elapsed(self) -> float:
        """Seconds recorded so far."""
        if not self._t0:
            return 0.0
        return max(0.0, (self._t1 or time.monotonic()) - self._t0)

    def start(self) -> None:
        """Record in a thread of its own. Raises AlreadyRecording. The program must call
        :meth:`stop` and :meth:`wait` before it exits, or the last sentence is lost."""
        stack = self._begin()
        self._thread = threading.Thread(
            target=self._run, args=(stack,), name="mic2md-recording", daemon=True
        )
        try:
            self._thread.start()
        except BaseException as e:
            stack.close()
            self.error = str(e) or type(e).__name__
            self._set_state("failed")
            self._ended.set()
            raise

    def stop(self) -> None:
        """End the recording: what has been said so far is transcribed and saved. Returns at once;
        see :meth:`wait`. Can be called at any time, also in a signal handler, and more than once.
        """
        if self._t0 and self._t1 is None:
            self._t1 = time.monotonic()
        self._stopping = True

    def wait(self, timeout: float | None = None) -> bool:
        """Wait until the recording has ended and everything is saved. False after ``timeout``.
        True at once if it was never started."""
        return not self._begun or self._ended.wait(timeout)

    def add_note(self, text: str, at: float | None = None) -> Note | None:
        """Save a typed note, with the time of this call or ``at`` (seconds into the recording).

        Returns it as saved: on one line, at most MAX_NOTE_CHARS; None if it is empty. Raises
        RuntimeError when nothing is being recorded, also when the recording ends just before.
        """
        at = self.elapsed if at is None else at
        text = " ".join(text.split())[:MAX_NOTE_CHARS].rstrip()
        failed = None
        with self._writing:
            if not self._open:
                raise RuntimeError("Nothing is being recorded.")
            if not text:
                return None
            try:
                self.writer.append_note(text, at)
            except OSError as e:
                failed = e
        note = Note(at, text)
        self._emit(note)
        self._not_on_disk(failed)
        return note

    # The recording thread

    def run(
        self,
        on_tick: Callable[[], None] | None = None,
        on_loaded: Callable[[], None] | None = None,
    ) -> None:
        """Record in this thread until :meth:`stop` or Ctrl+C. Raises AlreadyRecording.

        ``on_loaded`` is called once, when the model is ready and before the microphone opens. It
        may still change ``config``, and an exception from it ends the run. ``on_tick`` is called
        about every 0.1 s while recording, but not while a sentence is transcribed.

        In the main thread, Ctrl+C is the same as ``stop()``: nothing is interrupted, and pressing
        it again changes nothing. Before the recording has started, it raises KeyboardInterrupt as
        usual. Any failure ends in the state ``failed``, with ``error``.
        """
        lock = self._begin()
        with self._ctrl_c_stops():
            self._run(lock, on_tick, on_loaded)

    @contextlib.contextmanager
    def _ctrl_c_stops(self) -> Iterator[None]:
        # Someone else's handler stays, and so does SIG_IGN (a background job of a script).
        if (
            threading.current_thread() is not threading.main_thread()
            or signal.getsignal(signal.SIGINT) is not signal.default_int_handler
        ):
            yield
            return

        def handler(signum, frame) -> None:
            if self.state in ("idle", "loading"):
                raise KeyboardInterrupt
            self.stop()

        signal.signal(signal.SIGINT, handler)
        try:
            yield
        finally:
            signal.signal(signal.SIGINT, signal.default_int_handler)

    def _begin(self) -> ExitStack:
        with self._writing:
            if self._begun:
                raise RuntimeError("An engine records only once.")
            stack = ExitStack()
            stack.enter_context(recording_lock())
            self._begun = True
        return stack

    def _run(
        self,
        lock: ExitStack,
        on_tick: Callable[[], None] | None = None,
        on_loaded: Callable[[], None] | None = None,
    ) -> None:
        try:
            try:
                self._record(on_tick, on_loaded)
            finally:
                lock.close()
        except BaseException as e:
            # Only what isn't for us to handle gets here, such as Ctrl+C while loading.
            self.error = self.error or f"Interrupted ({type(e).__name__})."
            raise
        finally:
            # Last, so that whoever sees it can start the next recording.
            self._set_state("failed" if self.error else "done")
            self._ended.set()

    def _record(
        self, on_tick: Callable[[], None] | None, on_loaded: Callable[[], None] | None
    ) -> None:
        self._set_state("loading")
        with ExitStack() as stack:
            stack.callback(self._close_transcriber)
            if self._stopping or not self._load():
                return
            if on_loaded is not None:
                on_loaded()
            if self._stopping:
                return
            self._transcriber.vocabulary = build_vocabulary(
                self.config.meeting or "", self.config.participants or "", list(self.config.terms)
            )
            stack.callback(self._save)
            with ExitStack() as mic_stack:
                if (mic := self._open_mic(mic_stack)) is None:
                    return
                try:
                    self._set_state("recording")
                    self._loop(mic, on_tick)
                except (KeyboardInterrupt, _Stop):
                    pass
                except Exception as e:
                    self._fail("internal", f"{type(e).__name__}: {e}")
                self.stop()  # the clock, if it wasn't stopped yet
            self._finish(mic)

    def _load(self) -> bool:
        try:
            self._seg = self._segmenter()
            self._transcriber = self._transcriber_factory(self.config)
        except Exception as e:
            self._fail("model", f"{e}" or type(e).__name__)
            return False
        return True

    def _segmenter(self) -> Segmenter:
        """With Silero, or with the energy threshold if that was asked for or Silero won't load."""
        detector = None
        if self.config.vad != "energy" and self.config.threshold is None:
            try:
                from mic2md.vad import SileroDetector

                detector = SileroDetector()
            except Exception as e:  # missing wheel, broken model: energy still works
                self._emit(Problem("vad", str(e)))
        return Segmenter(
            silence_ms=self.config.silence_ms, threshold=self.config.threshold, detector=detector
        )

    def _open_mic(self, stack: ExitStack):
        """Open the microphone and make the session file; None if either fails."""
        try:
            mic = self._mic_factory(self.config.device)
            stack.callback(self._close_mic, mic)  # first: opening can fail halfway
            mic.__enter__()
        except Exception as e:  # PortAudio raises plain Exceptions
            self._fail("mic", str(e) or type(e).__name__)
            return None
        self._t0 = self._last_frame = time.monotonic()
        try:
            self.writer = SessionWriter(
                self.output_dir,
                datetime.now(),
                self.config.language,
                self.config.model_name,
                extra_meta=self.config.front_matter(),
                session_type=self.config.session_type,
            )
            if self.config.session_file:
                write_session_file(self.config.session_file, self.writer.path)
        except Exception as e:
            self._fail("disk", str(e) or type(e).__name__)
            return None
        with self._writing:
            self._open = True
        return mic

    def _close_mic(self, mic) -> None:
        # A device that was unplugged may refuse; what it recorded is still in the queue.
        with contextlib.suppress(Exception):
            mic.__exit__(None, None, None)

    def _loop(self, mic, on_tick: Callable[[], None] | None) -> None:
        while not self._stopping:
            if on_tick is not None:
                with contextlib.suppress(Exception):
                    on_tick()
            try:
                self._audio.frames.append(mic.frames.get(timeout=0.1))
            except queue.Empty:
                self._check_mic(mic)
                continue
            self._last_frame = time.monotonic()
            self._take_all(mic)
            self._feed()
            self._send_level()
            if not self._stopping:
                self._maybe_partial()

    def _check_mic(self, mic) -> None:
        silent = time.monotonic() - self._last_frame
        if not getattr(mic, "active", True) or silent > self.mic_silent_s:
            self._fail("mic", "The microphone stopped sending sound. Is it still connected?")
            raise _Stop

    def _take_all(self, mic) -> None:
        with contextlib.suppress(queue.Empty):
            while True:
                self._audio.frames.append(mic.frames.get_nowait())

    def _feed(self) -> None:
        """Run the frames through the segmenter, and save every sentence that ends in them."""
        seg, frames = self._seg, self._audio.frames
        while frames:
            done = seg.feed(frames.popleft())
            self._peak = max(self._peak, seg.level)
            self._peak_speaking |= seg.speaking
            if done is not None:
                self._commit(done, seg.last_start_s)
            elif not seg.in_speech:
                self._set_partial("")

    def _commit(self, audio: np.ndarray, start: float | None) -> None:
        """Transcribe a finished utterance and save it; ``start`` is seconds into the session.

        Until its text is in the writer it stays in ``pending``, so that it is tried again after
        an interruption or a failure."""
        self._audio.pending = (audio, start)
        self._emit(Busy(True))
        try:
            text = self._transcriber.transcribe(audio, prompt=self._context)
        except Exception as e:
            self._fail("transcription", str(e) or type(e).__name__)
            raise _Stop from e
        finally:
            self._emit(Busy(False))
        if text:
            marked = mark_uncertain(text, getattr(self._transcriber, "last_uncertain", set()))
            failed = None
            with self._writing:
                try:
                    self.writer.append(marked, at=start)
                except OSError as e:
                    failed = e
            self._audio.pending = None
            self._context = text
            self._line_id += 1
            self._emit(Line(self._line_id, start, text, tuple(split_uncertain(marked)[1])))
            self._not_on_disk(failed)
        self._audio.pending = None
        self._set_partial("")

    def _not_on_disk(self, error: OSError | None) -> None:
        """A full disk doesn't end the recording: the writer keeps the text, and tries again with
        the next line and at the end."""
        if error is not None:
            self._emit(Problem("disk", str(error)))

    def _maybe_partial(self) -> None:
        now = time.monotonic()
        if not self._seg.in_speech or now - self._last_partial < self._partial_gap:
            return
        current = self._seg.current()
        if current is None or current.size < MIN_PARTIAL_S * SAMPLE_RATE:
            return
        self._emit(Busy(True))
        try:
            text = self._transcriber.transcribe(current, prompt=self._context, partial=True)
        except Exception:
            text = ""  # only a preview; the finished sentence shows if there is a real problem
        finally:
            self._emit(Busy(False))
        self._set_partial(text)
        self._last_partial = time.monotonic()
        self._partial_gap = max(PARTIAL_INTERVAL_S, 2 * (self._last_partial - now))

    def _finish(self, mic) -> None:
        """Transcribe whatever was still in flight when the recording stopped.

        Every round goes on where the last one was interrupted, so the last words are saved
        however often Ctrl+C is pressed (it raises here if someone else handles the signal)."""
        broken = False
        while True:
            try:
                if self.state != "finishing":
                    self._set_state("finishing")
                self._take_all(mic)
                if self._audio.pending is not None:
                    self._commit(*self._audio.pending)
                self._feed()
                if (tail := self._seg.flush()) is not None:
                    self._commit(tail, self._seg.last_start_s)
                return
            except KeyboardInterrupt:
                pass
            except _Stop:
                # Whisper failed. Leave that sentence, but still try the ones after it.
                self._audio.pending = None
            except Exception as e:
                self._fail("internal", f"{type(e).__name__}: {e}")
                if broken:
                    return
                broken = True
                self._audio.frames.clear()  # can't be split into sentences; save the last one

    def _save(self) -> None:
        """Complete the session file, or remove it if nothing was said or typed."""
        failed = None
        with self._writing:
            self._open = False
            if self.writer is None:
                return
            try:
                if not self.writer.discard_if_empty():
                    self._saved = True
                    self.writer.finalize(None, None, datetime.now())
            except OSError as e:
                failed = str(e)
        if failed is not None:
            # The lines are in the file already, but for the ones in writer.unsaved.
            self._fail("disk", failed)

    def _close_transcriber(self) -> None:
        if self._transcriber is not None:
            with contextlib.suppress(Exception):
                self._transcriber.close()
            self._transcriber = None

    # Events

    def _emit(self, event: Event) -> None:
        if self.on_event is not None:
            # Whoever watches must not be able to stop the recording.
            with contextlib.suppress(Exception):
                self.on_event(event)

    def _set_state(self, state: State) -> None:
        self.state = state
        path = self.session_path
        self._emit(StateChanged(state, path.stem if path else None, self.elapsed, self.error))

    def _fail(self, code: ProblemCode, message: str) -> None:
        """Report a problem that ends the recording; the first one is the reason that is kept."""
        if self.error is None:
            self.error, self.error_code = message, code
        self._emit(Problem(code, message))

    def _set_partial(self, text: str) -> None:
        if text != self._partial:
            self._partial = text
            self._emit(Partial(text))

    def _send_level(self) -> None:
        now = time.monotonic()
        if now - self._last_level >= LEVEL_INTERVAL_S:
            self._emit(Level(self._peak, self._peak_speaking, self._seg.calibrated))
            self._last_level, self._peak, self._peak_speaking = now, 0.0, False


def write_session_file(target: Path, session: Path) -> None:
    """Write the session's absolute path to ``target``; a rename, so readers never see a
    partial path."""
    target = target.expanduser()
    tmp = target.with_name(f"{target.name}.{os.getpid()}.tmp")
    tmp.write_text(str(session.resolve()) + "\n", encoding="utf-8")
    tmp.replace(target)
