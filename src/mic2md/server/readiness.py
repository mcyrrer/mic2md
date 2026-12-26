"""What is missing before a recording can become a summary, as codes that the UI has texts for."""

from __future__ import annotations

import threading
import time
from collections.abc import Callable
from pathlib import Path

from mic2md import llm, models
from mic2md.pipeline import LlmConfig
from mic2md.server.preferences import LiveSettings
from mic2md.server.schemas import ErrorDetail, StatusProblem

Devices = list[tuple[int, str, bool]]


class Microphones:
    """The input devices, looked up in a thread and remembered for a while: the sound system can be
    slow, and the status is asked for often."""

    def __init__(self, find: Callable[[], Devices], ttl: float = 30.0, wait: float = 0.5) -> None:
        self._find, self._ttl, self._wait = find, ttl, wait
        self._lock = threading.Lock()
        self._found: Devices | None = None  # None: it failed
        self._known = False
        self._at = 0.0
        self._running: threading.Event | None = None

    def _run(self, done: threading.Event) -> None:
        try:
            found = list(self._find())
        except Exception:  # no sound library, or no sound system
            found = None
        with self._lock:
            self._found, self._known = found, True
            self._at, self._running = time.monotonic(), None
        done.set()

    def problem(self, wanted: str | None) -> StatusProblem | None:
        with self._lock:
            if not self._known or time.monotonic() - self._at >= self._ttl:
                if self._running is None:
                    self._running = threading.Event()
                    threading.Thread(target=self._run, args=(self._running,), daemon=True).start()
                done = self._running
            else:
                done = None
        if done is not None:
            done.wait(self._wait)
        with self._lock:
            found, known = self._found, self._known
        if not known:
            return None  # not known yet is no problem
        if found is None:
            return _problem("microphone_unavailable", "The sound system can't be used.")
        if not found:
            return _problem(
                "microphone_missing",
                "No microphone was found. Connect one, or allow the terminal to use it.",
            )
        if wanted and device_number(wanted, found) is None:
            return _problem(
                "microphone_not_found",
                "The microphone in the settings is not connected.",
                name=wanted,
            )
        return None


def device_number(wanted: str, found: Devices) -> int | None:
    """The device that a setting or --device means; None if it isn't there."""
    if wanted.isdecimal() and len(wanted) < 10:
        return next((i for i, _, _ in found if i == int(wanted)), None)
    exact = [i for i, name, _ in found if name == wanted]
    # As sounddevice does: every word is in the name. After a comma comes the sound system's name.
    words = wanted.lower().split(",")[0].split()
    alike = [i for i, name, _ in found if all(w in name.lower() for w in words)]
    return next(iter(exact + alike), None)


def _problem(code: str, message: str, **data: str) -> StatusProblem:
    return StatusProblem(code=code, message=message, data=data)


def _whisper(live: LiveSettings, model_path: Path | None) -> StatusProblem | None:
    if model_path is not None:
        if model_path.is_file():
            return None
        return _problem(
            "whisper_file_missing", "The model file that the server was started with is gone."
        )
    language = str(live.value("language"))
    size = live.value(f"whisper_model_{language}")
    spec = models.get_spec(language, str(size) if size else None)
    if models.is_here(spec):
        return None
    if models.is_wrong(spec):
        return _problem(
            "whisper_model_wrong",
            f"The file with the speech recognition model {spec.size} has the wrong checksum and "
            "isn't used. The next recording downloads it again.",
            language=language,
            model=spec.size,
        )
    return _problem(
        "whisper_model_missing",
        f"The speech recognition model {spec.size} is not downloaded. "
        "The first recording downloads it.",
        language=language,
        model=spec.size,
    )


def problems(
    live: LiveSettings,
    cfg: LlmConfig,
    llm_problem: ErrorDetail | None,
    microphones: Microphones,
    model_path: Path | None = None,
) -> list[StatusProblem]:
    found: list[StatusProblem | None] = []
    if llm_problem is not None:
        data = {"backend": cfg.backend, "model": cfg.model}
        if cfg.backend == llm.OLLAMA:
            data["url"] = llm.shown_url(cfg.url)
        found.append(_problem(llm_problem.code, llm_problem.message, **data))
    found.append(_whisper(live, model_path))
    device = live.value("device")
    found.append(microphones.problem(str(device) if device else None))
    if live.read()[0].problems:
        found.append(_problem("settings_invalid", "A part of settings.json can't be used."))
    return [p for p in found if p is not None]
