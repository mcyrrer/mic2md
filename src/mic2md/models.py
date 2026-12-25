"""Whisper model registry, cache and downloader."""

from __future__ import annotations

import contextlib
import os
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

import httpx
from rich.console import Console
from rich.progress import (
    BarColumn,
    DownloadColumn,
    Progress,
    TextColumn,
    TimeRemainingColumn,
    TransferSpeedColumn,
)

from mic2md.locks import file_lock

HF_BASE = "https://huggingface.co"
STALE_S = 60.0  # a download that goes on writes more often than this


class DownloadCancelled(Exception):
    """``stopped()`` became true. Nothing is left of the download."""


@dataclass(frozen=True)
class ModelSpec:
    language: str
    size: str
    repo: str
    remote_file: str
    local_file: str
    size_mb: int  # about

    @property
    def url(self) -> str:
        return f"{HF_BASE}/{self.repo}/resolve/main/{self.remote_file}"


def _openai(size: str, remote_file: str, size_mb: int) -> ModelSpec:
    return ModelSpec("en", size, "ggerganov/whisper.cpp", remote_file, remote_file, size_mb)


def _kb(size: str, size_mb: int) -> ModelSpec:
    # KBLab publishes every size under the same file name, so give each a unique local name.
    return ModelSpec(
        "sv",
        size,
        f"KBLab/kb-whisper-{size}",
        "ggml-model-q5_0.bin",
        f"ggml-kb-whisper-{size}-q5_0.bin",
        size_mb,
    )


REGISTRY: dict[str, dict[str, ModelSpec]] = {
    "en": {
        "base.en": _openai("base.en", "ggml-base.en-q5_1.bin", 60),
        "small.en": _openai("small.en", "ggml-small.en-q5_1.bin", 190),
        "medium.en": _openai("medium.en", "ggml-medium.en-q5_0.bin", 540),
        "large-v3-turbo": _openai("large-v3-turbo", "ggml-large-v3-turbo-q5_0.bin", 570),
    },
    "sv": {
        "small": _kb("small", 190),
        "medium": _kb("medium", 540),
        "large": _kb("large", 1080),
    },
}

DEFAULT_SIZE = {"en": "large-v3-turbo", "sv": "large"}


def cache_dir() -> Path:
    env = os.environ.get("MIC2MD_CACHE_DIR")
    if env:
        return Path(env).expanduser()
    xdg = os.environ.get("XDG_CACHE_HOME")
    base = Path(xdg).expanduser() if xdg else Path.home() / ".cache"
    return base / "mic2md" / "models"


def get_spec(language: str, size: str | None = None) -> ModelSpec:
    if language not in REGISTRY:
        raise ValueError(f"Unsupported language {language!r}. Choose from: {', '.join(REGISTRY)}")
    size = size or DEFAULT_SIZE[language]
    sizes = REGISTRY[language]
    if size not in sizes:
        raise ValueError(
            f"Unknown model size {size!r} for language {language!r}. "
            f"Choose from: {', '.join(sizes)}"
        )
    return sizes[size]


def local_path(spec: ModelSpec) -> Path:
    """Where the model is, or will be."""
    return cache_dir() / spec.local_file


def remove_stale_parts() -> None:
    """Delete what a download left behind when the program was killed. One that goes on, here or in
    another process, is left alone."""
    for spec in {spec for sizes in REGISTRY.values() for spec in sizes.values()}:
        target = local_path(spec)
        partial = _partial(target)
        with contextlib.suppress(OSError, TimeoutError):  # TimeoutError: it is being fetched
            # The age, for a file system that can't lock.
            if time.time() - partial.stat().st_mtime > STALE_S:
                with file_lock(target, "download", timeout=0):
                    partial.unlink(missing_ok=True)


def _partial(target: Path) -> Path:
    return target.with_name(target.name + ".part")


def ensure_model(
    spec: ModelSpec,
    console: Console | None = None,
    *,
    on_progress: Callable[[int, int | None], None] | None = None,
    stopped: Callable[[], bool] = lambda: False,
) -> Path:
    """Return the local path for ``spec``, downloading it first if it is not cached.

    Progress is shown in the terminal, or given to ``on_progress`` as (bytes, bytes in all or None).
    Raises :class:`DownloadCancelled` soon after ``stopped()`` becomes true."""
    target = local_path(spec)
    if target.exists():
        return target
    target.parent.mkdir(parents=True, exist_ok=True)
    try:
        # Two at once would write to the same .part file.
        with file_lock(target, "download", stopped=stopped):
            if target.exists():
                return target
            if on_progress is None:
                download(spec.url, target, console or Console(stderr=True))
            else:
                fetch(spec.url, target, on_progress, stopped)
    except TimeoutError:
        raise DownloadCancelled from None
    return target


def fetch(
    url: str,
    target: Path,
    on_progress: Callable[[int, int | None], None],
    stopped: Callable[[], bool] = lambda: False,
) -> None:
    """Download to ``target``, which exists only when all of it is there."""
    partial = _partial(target)
    try:
        with httpx.stream("GET", url, follow_redirects=True, timeout=30.0) as resp:
            resp.raise_for_status()
            total = int(resp.headers.get("content-length", 0)) or None
            done = 0
            on_progress(done, total)
            with partial.open("wb") as fh:
                for chunk in resp.iter_bytes():
                    if stopped():
                        raise DownloadCancelled
                    fh.write(chunk)
                    done += len(chunk)
                    on_progress(done, total)
        if stopped():
            raise DownloadCancelled
        partial.replace(target)
    except BaseException:
        partial.unlink(missing_ok=True)
        raise


def download(url: str, target: Path, console: Console) -> None:
    """:func:`fetch` with a progress bar in the terminal."""
    console.print(f"[bold]Downloading Whisper model[/] {target.name}\n[dim]{url}[/]")
    with Progress(
        TextColumn("[progress.description]{task.description}"),
        BarColumn(),
        DownloadColumn(),
        TransferSpeedColumn(),
        TimeRemainingColumn(),
        console=console,
    ) as progress:
        task = progress.add_task(target.name, total=None)
        fetch(url, target, lambda done, total: progress.update(task, completed=done, total=total))
