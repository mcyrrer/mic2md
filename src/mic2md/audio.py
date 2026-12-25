"""Microphone capture and voice activity segmentation."""

from __future__ import annotations

import contextlib
import queue
from collections import deque
from collections.abc import Callable

import numpy as np

SAMPLE_RATE = 16_000
FRAME_MS = 30
FRAME_SAMPLES = SAMPLE_RATE * FRAME_MS // 1000


def rms(frame: np.ndarray) -> float:
    return float(np.sqrt(np.mean(np.square(frame, dtype=np.float64)))) if frame.size else 0.0


class Segmenter:
    """Splits a stream of audio frames into utterances separated by silence.

    With a ``detector`` (e.g. :class:`mic2md.vad.SileroDetector`) it decides which frames are
    speech. Without one, frames louder than a threshold count as speech; the threshold is
    calibrated from the first ``calibration_ms`` of audio (assumed to be background noise) and
    then tracks the noise floor slowly.
    """

    def __init__(
        self,
        sample_rate: int = SAMPLE_RATE,
        frame_ms: int = FRAME_MS,
        silence_ms: int = 700,
        max_utterance_s: float = 25.0,
        min_speech_ms: int = 250,
        preroll_ms: int = 300,
        calibration_ms: int = 500,
        threshold_mult: float = 3.0,
        min_threshold: float = 0.004,
        threshold: float | None = None,
        detector: Callable[[np.ndarray], bool] | None = None,
    ) -> None:
        self.sample_rate = sample_rate
        self.frame_ms = frame_ms
        self.silence_frames = max(1, silence_ms // frame_ms)
        self.max_samples = int(max_utterance_s * sample_rate)
        self.min_speech_frames = max(1, min_speech_ms // frame_ms)
        self.threshold_mult = threshold_mult
        self.min_threshold = min_threshold
        self.fixed_threshold = threshold
        self.detector = detector

        self._calib_frames = max(1, calibration_ms // frame_ms)
        self._calib: list[float] = []
        self._noise: float | None = None
        self._preroll: deque[np.ndarray] = deque(maxlen=max(1, preroll_ms // frame_ms))
        self._buf: list[np.ndarray] = []
        self._buf_samples = 0
        self._speech_frames = 0
        self._silent_run = 0
        self.level = 0.0
        self.speaking = False
        self._fed = 0  # samples seen so far
        self._start = 0  # first sample of the utterance being buffered
        # Start of the utterance last returned by feed()/flush(), in seconds from the first frame.
        self.last_start_s: float | None = None

    @property
    def threshold(self) -> float:
        if self.fixed_threshold is not None:
            return self.fixed_threshold
        if self._noise is None:
            return float("inf")
        return max(self.min_threshold, self._noise * self.threshold_mult)

    @property
    def calibrated(self) -> bool:
        return (
            self.detector is not None or self.fixed_threshold is not None or self._noise is not None
        )

    @property
    def in_speech(self) -> bool:
        return bool(self._buf)

    def current(self) -> np.ndarray | None:
        """The in-progress utterance, or None when not in speech."""
        return np.concatenate(self._buf) if self._buf else None

    def feed(self, frame: np.ndarray) -> np.ndarray | None:
        """Consume one frame; return a finished utterance when one ends."""
        level = rms(frame)
        # First: if the detector fails, the frame has not been counted.
        loud = self.detector(frame) if self.detector else False
        self.level = level
        pos = self._fed
        self._fed += frame.size

        if not self.calibrated:
            self._calib.append(level)
            self._preroll.append(frame)
            if len(self._calib) >= self._calib_frames:
                self._noise = float(np.median(self._calib))
            return None

        if not self.detector:
            loud = level >= self.threshold
        self.speaking = loud

        if not self._buf:
            if loud:
                self._start = pos - sum(f.size for f in self._preroll)
                self._buf = [*self._preroll, frame]
                self._buf_samples = sum(f.size for f in self._buf)
                self._speech_frames = 1
                self._silent_run = 0
                self._preroll.clear()
            else:
                self._preroll.append(frame)
                if self.fixed_threshold is None and self._noise is not None:
                    # Only reached without a detector: with one, _noise stays None.
                    self._noise = 0.98 * self._noise + 0.02 * level
            return None

        self._buf.append(frame)
        self._buf_samples += frame.size
        if loud:
            self._speech_frames += 1
            self._silent_run = 0
        else:
            self._silent_run += 1

        if self._silent_run >= self.silence_frames or self._buf_samples >= self.max_samples:
            return self._finish()
        return None

    def flush(self) -> np.ndarray | None:
        """Return whatever is buffered (used when recording stops)."""
        return self._finish() if self._buf else None

    def take(self) -> tuple[list[np.ndarray], float]:
        """The frames that are buffered, however little speech there is in them, and when they (or
        else the next frame) start; for when speech detection no longer works."""
        frames, self._buf = self._buf, []
        return frames, (self._start if frames else self._fed) / self.sample_rate

    def jump_to(self, seconds: float) -> None:
        """The next frame starts here: there was a time without sound. Call after flush()."""
        self._preroll.clear()
        self._fed = max(self._fed, int(seconds * self.sample_rate))

    @property
    def position_s(self) -> float:
        """Where the next frame starts, in seconds from the first one."""
        return self._fed / self.sample_rate

    def _finish(self) -> np.ndarray | None:
        audio = np.concatenate(self._buf)
        self.last_start_s = self._start / self.sample_rate
        enough_speech = self._speech_frames >= self.min_speech_frames
        self._buf = []
        self._buf_samples = 0
        self._speech_frames = 0
        self._silent_run = 0
        return audio if enough_speech else None


class MicStream:
    """Context manager that pushes fixed-size float32 mono frames into a queue."""

    def __init__(self, device: int | str | None = None, sample_rate: int = SAMPLE_RATE) -> None:
        self.device = device
        self.sample_rate = sample_rate
        self.frames: queue.Queue[np.ndarray] = queue.Queue()
        self.overflows = 0
        self._stream = None
        self.name = ""  # of the device that was opened
        # Set when the recording is stopped: from then on nothing that is heard is kept, however
        # long it takes to close the device.
        self.muted = False

    def _callback(self, indata, frames, time_info, status) -> None:  # noqa: ARG002
        if status and status.input_overflow:
            self.overflows += 1
        if self.muted:
            return
        self.frames.put(indata[:, 0].copy())

    def __enter__(self) -> MicStream:
        import sounddevice as sd

        self._stream = sd.InputStream(
            samplerate=self.sample_rate,
            channels=1,
            dtype="float32",
            blocksize=self.sample_rate * FRAME_MS // 1000,
            device=self.device,
            callback=self._callback,
        )
        self._stream.start()
        with contextlib.suppress(Exception):
            self.name = sd.query_devices(self._stream.device)["name"]
        return self

    def again(self) -> MicStream:
        """A new stream for the same microphone, after this one has stopped and been closed.

        The same device only, also when the computer has numbered them anew since; if none was
        chosen, whatever is the default now. Raises an exception if it isn't there."""
        import sounddevice as sd

        # PortAudio only looks for devices when it starts.
        with contextlib.suppress(Exception):
            sd._terminate()
        sd._initialize()
        device = self.device
        if isinstance(device, int) and self.name:
            same = [i for i, name, _ in list_input_devices() if name == self.name]
            if not same:
                raise RuntimeError(f"{self.name} is not connected.")
            device = device if device in same else same[0]
        return MicStream(device, self.sample_rate)

    def __exit__(self, *exc) -> None:
        stream, self._stream = self._stream, None
        if stream is not None:
            try:
                stream.stop()
            finally:
                stream.close()

    @property
    def active(self) -> bool:
        """Whether the sound system still delivers: false after it gave up on the device."""
        try:
            return self._stream is not None and self._stream.active
        except Exception:  # PortAudio raises plain Exceptions
            return False


def list_input_devices(refresh: bool = False) -> list[tuple[int, str, bool]]:
    """Return (index, name, is_default) for every device with input channels.

    PortAudio looks for devices only when it starts. ``refresh`` starts it again, so that a program
    that runs for long finds a new headset, and the new default. It breaks open streams, so never do
    that while something records in this process."""
    import sounddevice as sd

    if refresh:
        sd._terminate()
        sd._initialize()
    default_in = sd.default.device[0]
    return [
        (i, d["name"], i == default_in)
        for i, d in enumerate(sd.query_devices())
        if d["max_input_channels"] > 0
    ]
