"""The speech recognition models: whether they are here, and fetching them."""

from __future__ import annotations

import logging
import threading
import time
from collections.abc import Callable
from pathlib import Path

from fastapi import APIRouter

from mic2md import models
from mic2md.engine import RecordingConfig
from mic2md.models import CachedModelWrong, DownloadCancelled, ModelDamaged, ModelSpec
from mic2md.server.errors import ApiError, public_text
from mic2md.server.schemas import Download, ErrorBody, ErrorDetail, Language, Model, ModelList

FAILED = ErrorDetail(
    code="download",
    message="The speech recognition model could not be downloaded. Is the computer online?",
)
DAMAGED = ErrorDetail(code="download_damaged", message=str(ModelDamaged()))
WRONG = ErrorDetail(code="model_wrong", message=str(CachedModelWrong()))
log = logging.getLogger("mic2md.server")


class DownloadFailed(OSError):
    """``detail`` is what the user is told."""

    def __init__(self, detail: ErrorDetail) -> None:
        super().__init__(detail.message)
        self.detail = detail


class _Task:
    def __init__(self) -> None:
        self.progress = Download(done=0, total=None)
        self.cancel = threading.Event()
        self.ended = threading.Event()
        self.path: Path | None = None
        self.error: ErrorDetail | None = None

    def on_progress(self, done: int, total: int | None) -> None:
        self.progress = Download(done=done, total=total)


class Downloads:
    """At most one download per model, whoever asks for it: the form or a recording."""

    def __init__(self, config: Callable[[str], RecordingConfig]) -> None:
        """``config`` gives the settings for a language as they are now."""
        self._config = config
        self._lock = threading.Lock()
        self._tasks: dict[ModelSpec, _Task] = {}  # the last one of each model
        self._stopping = False

    def spec(self, language: str) -> ModelSpec | None:
        """The model for a language; None if the user has given a file of their own."""
        return self.spec_for(self._config(language), language)

    @staticmethod
    def spec_for(config: RecordingConfig, language: str) -> ModelSpec | None:
        """The same, for a recording that has begun with these settings."""
        if config.model_path is not None:
            return None
        size = config.model_size
        # A size chosen for one language may not exist for the other.
        return models.get_spec(language, size if size in models.REGISTRY[language] else None)

    def items(self) -> list[Model]:
        specs = {language: self.spec(language) for language in models.REGISTRY}
        return [self._model(language, spec) for language, spec in specs.items() if spec]

    def _model(self, language: str, spec: ModelSpec) -> Model:
        with self._lock:
            task = self._tasks.get(spec)
        running = task is not None and not task.ended.is_set() and not task.cancel.is_set()
        error = task.error if task else None
        if error is None and models.is_wrong(spec):  # found by a server before this one
            error = WRONG
        return Model(
            language=language,
            name=spec.size,
            size_mb=spec.size_mb,
            downloaded=models.is_here(spec),
            download=task.progress if running else None,
            error=None if running else error,
        )

    def _begin(self, spec: ModelSpec) -> tuple[_Task, bool]:
        """The download in progress, or a new one; and whether it is new."""
        with self._lock:
            if self._stopping:
                raise ApiError(409, "conflict", "The server is stopping.")
            task = self._tasks.get(spec)
            if task is not None and not task.ended.is_set() and not task.cancel.is_set():
                return task, False
            task = self._tasks[spec] = _Task()
        threading.Thread(
            target=self._run, args=(spec, task), name="mic2md-download", daemon=True
        ).start()
        return task, True

    def _run(self, spec: ModelSpec, task: _Task) -> None:
        try:
            task.path = models.ensure_model(
                spec, on_progress=task.on_progress, stopped=task.cancel.is_set
            )
        except DownloadCancelled:
            task.cancel.set()
        except ModelDamaged:
            log.error("Model %s: the downloaded file has the wrong checksum", spec.size)
            task.error = DAMAGED
        except CachedModelWrong as e:
            why = public_text(str(e.__cause__))
            log.error("Model %s: wrong checksum, and no new download: %s", spec.size, why)
            task.error = WRONG
        except Exception as e:
            log.error("Model %s could not be downloaded: %s", spec.size, public_text(str(e)))
            task.error = FAILED
        finally:
            task.ended.set()

    def _known(self, language: str) -> ModelSpec:
        if spec := self.spec(language):
            return spec
        raise ApiError(409, "conflict", "The server uses a model file of its own.")

    def start(self, language: str) -> Model:
        spec = self._known(language)
        self._begin(spec)
        return self._model(language, spec)

    def cancel(self, language: str) -> Model:
        spec = self._known(language)
        with self._lock:
            if task := self._tasks.get(spec):
                task.cancel.set()
        return self._model(language, spec)

    def ensure(
        self,
        spec: ModelSpec,
        on_progress: Callable[[Download], None],
        stopped: Callable[[], bool],
    ) -> Path:
        """The model for a recording that is about to start; downloads it (or only checks it, if
        that wasn't done), or waits for the download in progress. When the recording is stopped,
        only a download of its own is."""
        if models.is_checked(spec):
            return models.local_path(spec)
        task, mine = self._begin(spec)
        told = None
        while not task.ended.wait(0.1):
            if stopped():
                if mine:
                    task.cancel.set()
                    task.ended.wait(2)
                raise DownloadCancelled
            if task.cancel.is_set():  # by the form; a stalled download notices later
                raise DownloadCancelled
            if task.progress != told:
                told = task.progress
                on_progress(told)
        if task.path is not None:
            return task.path
        raise DownloadCancelled if task.error is None else DownloadFailed(task.error)

    def clean(self) -> None:
        """Remove leftovers of a server that was killed."""
        if self._config("en").model_path is None:
            models.remove_stale_parts()

    def stop(self) -> None:
        with self._lock:
            self._stopping = True
            for task in self._tasks.values():
                task.cancel.set()

    def wait(self, timeout: float) -> None:
        end = time.monotonic() + timeout
        for task in list(self._tasks.values()):
            task.ended.wait(max(0.0, end - time.monotonic()))


def create_router(downloads: Downloads) -> APIRouter:
    router = APIRouter(prefix="/api/models")
    conflict = {409: {"model": ErrorBody}}

    @router.get("")
    def list_models() -> ModelList:
        """The speech recognition model for each language, and whether it is on this computer.
        Empty if the server was started with a model file."""
        return ModelList(items=downloads.items())

    @router.post("/{language}/download", status_code=202, responses=conflict)
    def download(language: Language) -> Model:
        """Fetch a model before it is needed. Follow it with `GET /api/models`."""
        return downloads.start(language)

    @router.post("/{language}/cancel", responses=conflict)
    def cancel(language: Language) -> Model:
        """Stop fetching a model."""
        return downloads.cancel(language)

    return router
