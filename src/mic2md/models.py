"""Whisper model registry, cache and downloader."""

from __future__ import annotations

import contextlib
import hashlib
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


class ModelDamaged(Exception):
    """What was downloaded isn't the file that this version of mic2md expects. It is deleted."""

    def __init__(self) -> None:
        super().__init__(
            "The downloaded speech recognition model is not the expected file (its checksum is "
            "wrong), so it was deleted. Try again. If it happens every time, something on the "
            "network changes the download."
        )


class CachedModelWrong(Exception):
    """The model on this computer has the wrong checksum, and no right one could be downloaded. The
    file is left where it is, unused. ``__cause__`` is why the download failed."""

    def __init__(self) -> None:
        super().__init__(
            "The speech recognition model on this computer is not the expected file (its checksum "
            "is wrong), so it isn't used. It has to be downloaded again, and that failed. Is the "
            "computer online? --model-path uses a model file without checking it."
        )


@dataclass(frozen=True)
class ModelSpec:
    language: str
    size: str
    repo: str
    remote_file: str
    local_file: str
    size_mb: int  # about
    revision: str  # the commit, so that a change in the repository doesn't stop downloads
    sha256: str  # of the file in that commit

    @property
    def url(self) -> str:
        return f"{HF_BASE}/{self.repo}/resolve/{self.revision}/{self.remote_file}"


# The checksums are Hugging Face's own (`lfs.oid`), read on 2026-12-26 from
# https://huggingface.co/api/models/<repo>/tree/<revision>. See docs/security.md.
def _openai(size: str, remote_file: str, size_mb: int, sha256: str) -> ModelSpec:
    return ModelSpec(
        "en",
        size,
        "ggerganov/whisper.cpp",
        remote_file,
        remote_file,
        size_mb,
        "5359861c739e955e79d9a303bcbc70fb988958b1",
        sha256,
    )


def _kb(size: str, size_mb: int, revision: str, sha256: str) -> ModelSpec:
    # KBLab publishes every size under the same file name, so give each a unique local name.
    return ModelSpec(
        "sv",
        size,
        f"KBLab/kb-whisper-{size}",
        "ggml-model-q5_0.bin",
        f"ggml-kb-whisper-{size}-q5_0.bin",
        size_mb,
        revision,
        sha256,
    )


REGISTRY: dict[str, dict[str, ModelSpec]] = {
    "en": {
        "base.en": _openai(
            "base.en",
            "ggml-base.en-q5_1.bin",
            60,
            "4baf70dd0d7c4247ba2b81fafd9c01005ac77c2f9ef064e00dcf195d0e2fdd2f",
        ),
        "small.en": _openai(
            "small.en",
            "ggml-small.en-q5_1.bin",
            190,
            "bfdff4894dcb76bbf647d56263ea2a96645423f1669176f4844a1bf8e478ad30",
        ),
        "medium.en": _openai(
            "medium.en",
            "ggml-medium.en-q5_0.bin",
            540,
            "76733e26ad8fe1c7a5bf7531a9d41917b2adc0f20f2e4f5531688a8c6cd88eb0",
        ),
        "large-v3-turbo": _openai(
            "large-v3-turbo",
            "ggml-large-v3-turbo-q5_0.bin",
            570,
            "394221709cd5ad1f40c46e6031ca61bce88931e6e088c188294c6d5a55ffa7e2",
        ),
    },
    "sv": {
        "small": _kb(
            "small",
            175,
            "3564d61a42fc210ceaa55a22a96dd64478959c78",
            "6768836a51abc902e420c613153e6d418c90ea2774e913274d02ab23170225b7",
        ),
        "medium": _kb(
            "medium",
            540,
            "0abe10b9d7f75d0902656e5c06c5c4d549604dc5",
            "7f8762e0ade9e0073674c0d5acae942a0b1ea98add9baa008ee89c94eaba43d0",
        ),
        "large": _kb(
            "large",
            1080,
            "d5d5984b4d8f7c4847a8ea203f1976285fb28300",
            "6d2863812d7410322bb7d8647a5c7260761300fa946714c9ed66d22bb30bcb19",
        ),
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


def _mark(target: Path) -> Path:
    return target.with_name(target.name + ".sha256")


def _mark_text(spec: ModelSpec, info: os.stat_result, right: bool) -> str:
    """Says which file was checked: an exchanged one has another size, time or inode."""
    result = "" if right else "wrong "
    return f"{result}{spec.sha256} {info.st_size} {info.st_mtime_ns} {info.st_ino}\n"


def _has_mark(spec: ModelSpec, right: bool) -> bool:
    target = local_path(spec)
    try:
        return _mark(target).read_text() == _mark_text(spec, target.stat(), right)
    except (OSError, ValueError):
        return False


def is_checked(spec: ModelSpec) -> bool:
    """Whether the model is here and its checksum was right, without reading all of it again."""
    return _has_mark(spec, right=True)


def is_wrong(spec: ModelSpec) -> bool:
    """Whether the file that is here has been checked and had the wrong checksum."""
    return _has_mark(spec, right=False)


def is_here(spec: ModelSpec) -> bool:
    """Whether the model is here, as far as is known: it may not have been checked yet."""
    return local_path(spec).is_file() and not is_wrong(spec)


def _set_mark(spec: ModelSpec, target: Path, info: os.stat_result, right: bool = True) -> None:
    """``info`` is from before the file was read: if it was exchanged since, the mark says nothing
    about the new one."""
    with contextlib.suppress(OSError):  # then it is checked again next time
        _mark(target).write_text(_mark_text(spec, info, right))


def _is_right(spec: ModelSpec, target: Path, stopped: Callable[[], bool]) -> bool:
    digest = hashlib.sha256()
    with target.open("rb") as fh:
        while chunk := fh.read(1 << 20):
            if stopped():
                raise DownloadCancelled
            digest.update(chunk)
    return digest.hexdigest() == spec.sha256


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

    Its checksum is compared before it is used for the first time, also if an older version of
    mic2md downloaded it. One that is wrong is downloaded again, and only replaced by a right one.

    Progress is shown in the terminal, or given to ``on_progress`` as (bytes, bytes in all or None).
    Raises :class:`DownloadCancelled` soon after ``stopped()`` becomes true,
    :class:`ModelDamaged` if what was downloaded is wrong, and :class:`CachedModelWrong` if the one
    that is here is wrong and the download failed."""
    target = local_path(spec)
    if is_checked(spec):
        return target
    target.parent.mkdir(parents=True, exist_ok=True)
    try:
        # Two at once would write to the same .part file.
        with file_lock(target, "download", stopped=stopped):
            if is_checked(spec):
                return target
            console = console or Console(stderr=True)
            here = target.exists()
            info = target.stat() if here else None
            wrong = here and is_wrong(spec)
            if here and not wrong:
                if on_progress is None:
                    console.print(f"[dim]Checking {target.name}, only this first time …[/]")
                wrong = not _is_right(spec, target, stopped)
            if wrong:
                _set_mark(spec, target, info, right=False)
            if wrong or not here:
                try:
                    if on_progress is None:
                        info = download(spec.url, target, spec.sha256, console)
                    else:
                        info = fetch(spec.url, target, spec.sha256, on_progress, stopped)
                except (httpx.HTTPError, OSError) as e:
                    if wrong:
                        raise CachedModelWrong from e
                    raise
            _set_mark(spec, target, info)
    except TimeoutError:
        raise DownloadCancelled from None
    return target


def fetch(
    url: str,
    target: Path,
    sha256: str,
    on_progress: Callable[[int, int | None], None],
    stopped: Callable[[], bool] = lambda: False,
) -> os.stat_result:
    """Download to ``target``, which exists only when all of it is there and has the checksum.
    Returns what the file system says about it.

    Raises :class:`ModelDamaged` if it hasn't."""
    partial = _partial(target)
    digest = hashlib.sha256()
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
                    digest.update(chunk)
                    done += len(chunk)
                    on_progress(done, total)
        if stopped():
            raise DownloadCancelled
        if digest.hexdigest() != sha256:
            raise ModelDamaged
        info = partial.stat()  # a rename changes none of what the mark has
        partial.replace(target)
        return info
    except BaseException:
        partial.unlink(missing_ok=True)
        raise


def download(url: str, target: Path, sha256: str, console: Console) -> os.stat_result:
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
        return fetch(
            url,
            target,
            sha256,
            lambda done, total: progress.update(task, completed=done, total=total),
        )
