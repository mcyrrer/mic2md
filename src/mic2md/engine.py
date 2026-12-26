"""The recording engine: microphone → sentences → text on disk. No terminal code.

Used by the CLI, which calls :meth:`RecordingEngine.run` in its main thread, and by the web server,
which calls :meth:`RecordingEngine.start`. What happens goes to a callback as events.
"""

from __future__ import annotations

import contextlib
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
    atomic_write,
    clean_line,
    format_tags,
    gap_line,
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
_MIC_WAIT_S = 0.1
# A microphone that is gone is opened again after these waits; each try takes up to a second.
MIC_RETRY_S = (0.0, 0.5, 1.0, 1.5, 2.0, 2.0)
# How long the sound system may take to open or close one.
MIC_HANGS_S = 5.0
# Whisper is given up after this many sentences in a row that it failed on (twice each).
MAX_FAILED_IN_ROW = 3
# Sound that failed is kept, in memory only, for another try at the end.
MAX_KEPT_S = 600.0
# Whisper hears at most 30 s at a time.
_CHUNK_S = 25.0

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


ProblemCode = Literal["model", "mic", "transcription", "disk", "edited", "vad", "internal"]


@dataclass(frozen=True)
class Problem:
    """Something went wrong. The recording goes on, unless a ``failed`` state follows.

    ``edited``: recorded lines were gone from the file, and were saved again when it ended."""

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
    # What is left when speech detection has broken, cut into pieces.
    chunks: deque[tuple[np.ndarray, float]] = field(default_factory=deque)


@dataclass(frozen=True)
class _Missed:
    """A sentence Whisper failed on; ``line`` stands in for it in the file."""

    line: str
    audio: np.ndarray
    start: float | None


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
        # Sentences that are only marked in the file as not transcribed.
        self.missing = 0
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
        self._mic = None
        self._mic_lock = threading.Lock()
        self._closing: list[tuple[object, threading.Thread]] = []  # each microphone is closed once
        self._empty_reads = 0  # in a row
        self._taken = 0  # frames taken from this microphone
        self._last_taken: int | None = None  # the number of the last one before stop()
        self._missed: deque[_Missed] = deque()
        self._failed_in_row = 0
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
        if self._mic is not None and self._last_taken is None:
            self._mic.muted = True
            # What is in the queue by now was said before. Not qsize(): that waits for a lock,
            # which the thread a signal interrupts may hold.
            self._last_taken = self._taken + len(self._mic.frames.queue)
        self._stopping = True

    def wait(self, timeout: float | None = None) -> bool:
        """Wait until the recording has ended and everything is saved. False after ``timeout``.
        True at once if it was never started."""
        return not self._begun or self._ended.wait(timeout)

    def add_note(self, text: str, at: float | None = None) -> Note | None:
        """Save a typed note, with the time of this call or ``at`` (seconds into the recording).

        Returns it as saved: on one line, at most MAX_NOTE_CHARS; None if it is empty. Raises
        RuntimeError when nothing is being recorded, also when the recording ends just before.
        Not for a signal handler: it waits for a lock.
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
            for name in ("meeting", "participants"):
                if (value := getattr(self.config, name)) is not None:
                    setattr(self.config, name, clean_line(value))
            self._transcriber.vocabulary = build_vocabulary(
                self.config.meeting or "", self.config.participants or "", list(self.config.terms)
            )
            stack.callback(self._save)
            try:
                if not self._begin_recording():
                    return
                try:
                    self._set_state("recording")
                    self._loop(on_tick)
                except (KeyboardInterrupt, _Stop):
                    pass
                except Exception as e:
                    self._fail("internal", f"{type(e).__name__}: {e}")
            finally:
                self.stop()  # the clock, if it wasn't stopped yet
                if self._open:
                    self._set_state("finishing")
                self._close_mic(self._mic)
            self._finish()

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

    def _begin_recording(self) -> bool:
        """Open the microphone and make the session file; False if either fails."""
        try:
            self._open_mic(self._mic_factory(self.config.device))
        except Exception as e:  # PortAudio raises plain Exceptions
            self._fail("mic", str(e) or type(e).__name__)
            return False
        self._t0 = time.monotonic()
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
            return False
        threading.Thread(target=self._close_when_stopped, daemon=True).start()
        with self._writing:
            self._open = True
        return True

    # The microphone

    # Closing a broken device can hang for good, and so can opening one after it. Neither may hold
    # up the thread that has the text: they run in threads of their own, and are given up on.

    def _open_mic(self, mic) -> None:
        try:
            mic.__enter__()
        except BaseException:
            self._close_mic(mic)  # opening can fail halfway
            raise
        self._use_mic(mic)

    def _use_mic(self, mic) -> None:
        self._mic, self._taken, self._empty_reads = mic, 0, 0
        if self._stopping:  # stop() didn't see this one
            mic.muted, self._last_taken = True, 0

    def _open_again(self, old, tick: Callable[[], None]):
        """The same microphone, opened anew. None if that hangs, or if the recording is stopped."""
        done: queue.Queue = queue.Queue()
        lock, unwanted = threading.Lock(), False

        def work() -> None:
            mic = error = None
            try:
                again = getattr(old, "again", None)
                mic = again() if again else self._mic_factory(self.config.device)
                mic.__enter__()
            except Exception as e:
                error = e
            with lock:
                if not unwanted:
                    done.put((mic, error))
                    return
            if mic is not None:
                self._start_closing(mic)

        thread = threading.Thread(target=work, daemon=True)
        thread.start()
        self._wait_for(thread, tick, until_stop=True)
        with lock:
            unwanted = done.empty()
        if unwanted:
            return None
        mic, error = done.get()
        if error is not None:
            if mic is not None:
                self._close_mic(mic, tick)
            raise error
        self._use_mic(mic)
        return mic

    def _start_closing(self, mic) -> threading.Thread:
        def close() -> None:
            # A device that was unplugged may refuse; what it recorded is still in the queue.
            with contextlib.suppress(Exception):
                mic.__exit__(None, None, None)

        with self._mic_lock:
            for other, thread in self._closing:
                if other is mic:
                    return thread
            thread = threading.Thread(target=close, daemon=True)
            self._closing.append((mic, thread))
            thread.start()
            return thread

    def _close_mic(self, mic, tick: Callable[[], None] = lambda: None) -> None:
        if mic is not None:
            self._wait_for(self._start_closing(mic), tick)

    def _wait_for(
        self, thread: threading.Thread, tick: Callable[[], None], until_stop: bool = False
    ) -> None:
        """Wait until the thread is done, but at most MIC_HANGS_S."""
        until = time.monotonic() + MIC_HANGS_S
        while thread.is_alive() and time.monotonic() < until:
            if until_stop and self._stopping:
                return
            thread.join(0.05)
            tick()

    def _close_when_stopped(self) -> None:
        """Closes the microphone soon after stop(), though the other thread may be transcribing."""
        while not self._stopping:
            time.sleep(0.05)
        self._start_closing(self._mic)

    def _loop(self, on_tick: Callable[[], None] | None) -> None:
        def tick() -> None:
            if on_tick is not None:
                with contextlib.suppress(Exception):
                    on_tick()

        while not self._stopping:
            tick()
            try:
                self._audio.frames.append(self._mic.frames.get(timeout=_MIC_WAIT_S))
            except queue.Empty:
                self._empty_reads += 1
                if self._mic_is_gone():
                    self._reopen_mic(tick)
                continue
            self._taken += 1
            self._empty_reads = 0
            self._take_all()
            self._feed()
            self._send_level()
            if not self._stopping:
                self._maybe_partial()

    def _mic_is_gone(self) -> bool:
        # Counted in reads that waited in vain, not by the clock: that also runs while the program
        # is suspended (Ctrl+Z, swapped out), and then the microphone is fine.
        silent = self._empty_reads * _MIC_WAIT_S > self.mic_silent_s
        return silent or not getattr(self._mic, "active", True)

    def _reopen_mic(self, tick: Callable[[], None]) -> None:
        """Try to go on with the same microphone: the plug, or the computer having slept."""
        self._take_all()
        self._feed()
        if (tail := self._seg.flush()) is not None:
            self._commit(tail, self._seg.last_start_s)
        gone_at = self._seg.position_s
        old = self._mic
        self._emit(Problem("mic", "The microphone stopped sending sound. Trying to open it again."))
        self._close_mic(old, tick)
        reason = ""
        for wait in MIC_RETRY_S:
            until = time.monotonic() + wait
            while not self._stopping and time.monotonic() < until:
                tick()
                time.sleep(0.05)
            if self._stopping:
                break
            try:
                if (mic := self._open_again(old, tick)) is None:
                    reason = "The sound system doesn't answer."
                    break  # more tries would only wait for the same thing
                first = self._first_frame(mic)
            except Exception as e:
                reason = str(e)
                continue
            if first is not None:
                self._seg.jump_to(self.elapsed - first.size / SAMPLE_RATE)
                self._audio.frames.append(first)
                self._mark_silence(gone_at, self._seg.position_s)
                return
        self._mark_silence(gone_at, self.elapsed)
        if not self._stopping:
            message = "The microphone stopped sending sound. Is it still connected?"
            self._fail("mic", f"{message} {reason}".strip())
            raise _Stop

    def _first_frame(self, mic) -> np.ndarray | None:
        """None, and closed again, if the microphone is open but sends nothing."""
        try:
            first = mic.frames.get(timeout=1.0)
        except queue.Empty:
            self._close_mic(mic)
            return None
        self._taken = 1
        return first

    def _mark_silence(self, start: float, end: float) -> None:
        self._write_line(gap_line("no sound from the microphone", end - start), start)

    def _take_all(self) -> None:
        """Take the frames that are waiting; after stop() only those from before it."""
        with contextlib.suppress(queue.Empty):
            while self._last_taken is None or self._taken < self._last_taken:
                self._audio.frames.append(self._mic.frames.get_nowait())
                self._taken += 1

    def _feed(self) -> None:
        """Run the frames through the segmenter, and save every sentence that ends in them. After
        stop() the rest waits until everyone knows that the recording is over."""
        seg, frames = self._seg, self._audio.frames
        while frames and not (self._stopping and self.state == "recording"):
            done = seg.feed(frames[0])
            frames.popleft()  # not before: speech detection may fail
            self._peak = max(self._peak, seg.level)
            self._peak_speaking |= seg.speaking
            if done is not None:
                self._commit(done, seg.last_start_s)
            elif not seg.in_speech:
                self._set_partial("")

    def _commit(self, audio: np.ndarray, start: float | None) -> None:
        """Transcribe a finished utterance and save it; ``start`` is seconds into the session.

        Until it is in the writer it stays in ``pending``, so that it is tried again after an
        interruption. If Whisper fails on it twice, a line in the file says so, and the recording
        goes on. Raises _Stop if that has happened too often in a row."""
        self._audio.pending = (audio, start)
        try:
            text = self._transcribe(audio, self._context)
        except Exception:
            try:
                text = self._transcribe(audio, self._context)
            except Exception as e:
                self._miss(audio, start, str(e) or type(e).__name__)
                return
        self._failed_in_row = 0
        if text:
            self._save_text(audio, start, text)
            self._context = text
        self._audio.pending = None
        self._set_partial("")

    def _transcribe(self, audio: np.ndarray, context: str) -> str:
        self._emit(Busy(True))
        try:
            return self._transcriber.transcribe(audio, prompt=context)
        finally:
            self._emit(Busy(False))

    def _save_text(
        self, audio: np.ndarray, start: float | None, text: str, instead_of: str = ""
    ) -> None:
        marked = mark_uncertain(text, getattr(self._transcriber, "last_uncertain", set()))
        failed = None
        with self._writing:
            try:
                if instead_of:
                    self.writer.replace(instead_of, marked, at=start)
                else:
                    self.writer.append(marked, at=start)
            except OSError as e:
                failed = e
        self._audio.pending = None
        self._line_id += 1
        self._emit(Line(self._line_id, start, text, tuple(split_uncertain(marked)[1])))
        self._not_on_disk(failed)

    def _write_line(self, text: str, start: float | None) -> str:
        """Write a line that isn't speech; returns it as it is in the file."""
        failed = None
        with self._writing:
            try:
                self.writer.append(text, at=start)
            except OSError as e:
                failed = e
            line = self.writer.lines[-1]
        self._not_on_disk(failed)
        return line

    def _miss(self, audio: np.ndarray, start: float | None, reason: str) -> None:
        line = self._write_line(gap_line("not transcribed", audio.size / SAMPLE_RATE), start)
        self._audio.pending = None
        self.missing += 1
        kept = sum(m.audio.size for m in self._missed) + audio.size
        if kept <= MAX_KEPT_S * SAMPLE_RATE:
            self._missed.append(_Missed(line, audio, start))
        self._set_partial("")
        self._failed_in_row += 1
        if self._failed_in_row >= MAX_FAILED_IN_ROW:
            self._fail("transcription", reason)
            raise _Stop
        self._emit(Problem("transcription", reason))

    def _retry_missed(self) -> None:
        """Another try for the sentences Whisper failed on, unless it still fails on all."""
        failed = 0
        while self._missed and failed < MAX_FAILED_IN_ROW:
            missed = self._missed[0]
            try:
                text = self._transcribe(missed.audio, "")
            except Exception:
                failed += 1
                self._missed.popleft()
                continue
            self._missed.popleft()
            failed = 0
            self.missing -= 1
            if text:
                self._save_text(missed.audio, missed.start, text, instead_of=missed.line)
            else:  # nothing was said there
                with self._writing, contextlib.suppress(OSError):
                    self.writer.replace(missed.line, "")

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

    def _finish(self) -> None:
        """Transcribe whatever was still in flight when the recording stopped.

        Every round goes on where the last one was interrupted, so the last words are saved
        however often Ctrl+C is pressed (it raises here if someone else handles the signal)."""
        broken = False
        while True:
            try:
                self._take_all()
                if self._audio.pending is not None:
                    self._commit(*self._audio.pending)
                if broken:
                    self._cut_rest()
                else:
                    self._feed()
                    if (tail := self._seg.flush()) is not None:
                        self._commit(tail, self._seg.last_start_s)
                while self._audio.chunks:
                    self._commit(*self._audio.chunks.popleft())
                self._retry_missed()
                return
            except (KeyboardInterrupt, _Stop):
                pass  # what is left after _Stop is still tried
            except Exception as e:
                self._fail("internal", f"{type(e).__name__}: {e}")
                if broken:
                    return
                broken = True

    def _cut_rest(self) -> None:
        """Speech detection has failed: take all sound that is left, in pieces."""
        frames, start = self._seg.take()
        frames += self._audio.frames
        self._audio.frames.clear()
        if not frames:
            return
        audio, size = np.concatenate(frames), int(_CHUNK_S * SAMPLE_RATE)
        for i in range(0, audio.size, size):
            self._audio.chunks.append((audio[i : i + size], start + i / SAMPLE_RATE))

    def _save(self) -> None:
        """Complete the session file, or remove it if nothing was said or typed."""
        failed, recovered = None, ""
        with self._writing:
            self._open = False
            if self.writer is None:
                return
            try:
                if not self.writer.discard_if_empty():
                    self._saved = True
                    self.writer.finalize(datetime.now())
                    recovered = self.writer.recovered
            except OSError as e:
                failed = str(e)
        if failed is not None:
            # The lines are in the file already, but for the ones in writer.unsaved.
            self._fail("disk", failed)
        elif recovered:
            self._emit(Problem("edited", recovered))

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
    atomic_write(target.expanduser(), f"{session.resolve()}\n")
