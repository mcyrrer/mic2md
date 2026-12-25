"""Locks between mic2md processes: one LLM run per session file, one recording per computer."""

from __future__ import annotations

import contextlib
import hashlib
import os
import threading
import time
import weakref
from collections.abc import Callable, Iterator
from pathlib import Path

from mic2md import settings

try:
    import fcntl
except ImportError:  # not on Windows; then the locks only hold within this process
    fcntl = None


def try_flock(path: Path) -> int | None:
    """Lock ``path`` (created if missing) and return its descriptor for :func:`release_flock`.

    Raises BlockingIOError if someone else has it, also this process through another descriptor.
    The system lets go of it when the process ends, however that happens, so there are no stale
    locks. None if this computer or file system can't lock: a lock must never stop a recording.
    """
    if fcntl is None:
        return None
    try:
        fd = os.open(path, os.O_RDWR | os.O_CREAT, 0o600)
    except OSError:
        return None
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        os.close(fd)
        raise
    except OSError:
        os.close(fd)
        return None
    return fd


def release_flock(fd: int | None) -> None:
    if fd is not None:
        with contextlib.suppress(OSError):
            fcntl.flock(fd, fcntl.LOCK_UN)  # at once, also if a child process has a copy
        os.close(fd)


_guard = threading.Lock()
_in_process: weakref.WeakValueDictionary[str, threading.Lock] = weakref.WeakValueDictionary()


def _try_lock_file(path: Path) -> int | None:
    """As try_flock, for a lock file that is deleted afterwards."""
    while True:
        fd = try_flock(path)
        if fd is None:
            return None
        with contextlib.suppress(FileNotFoundError):
            if os.path.samestat(os.fstat(fd), path.stat()):
                return fd
        release_flock(fd)  # the last owner deleted the file between our open and our lock


@contextlib.contextmanager
def file_lock(
    path: Path,
    kind: str = "write",
    *,
    timeout: float | None = None,
    stopped: Callable[[], bool] = lambda: False,
) -> Iterator[None]:
    """Hold the lock for the session file ``path``, against other threads and processes.

    Two kinds, so an edit doesn't have to wait minutes for a model: ``write`` for reading a file,
    changing it and writing it back (milliseconds), ``run`` for a whole LLM run. A thread may
    take ``write`` while it holds ``run``. Neither kind can be taken twice by one thread.

    The lock is not on the session file itself: that is replaced at every write, and a lock stays
    with the old file. Nor is it beside it, where it would clutter (and sync with) the notes. It
    is a small file in the config folder, deleted on release. Editors know nothing of it, so
    writers still have to check that the content is what they read.

    Raises TimeoutError after ``timeout`` seconds, or when ``stopped()`` becomes true.
    """
    name = f"{hashlib.sha256(str(path.resolve()).encode()).hexdigest()[:32]}.{kind}"
    with _guard:
        lock = _in_process.get(name)
        if lock is None:
            lock = _in_process[name] = threading.Lock()
    deadline = None if timeout is None else time.monotonic() + timeout

    def wait() -> None:
        if stopped() or (deadline is not None and time.monotonic() >= deadline):
            raise TimeoutError(f"Something else is working on {path.name}.")

    while not lock.acquire(timeout=0.05):
        wait()
    try:
        fd = lock_path = None
        with contextlib.suppress(OSError):
            folder = settings.config_dir() / "locks"
            folder.mkdir(mode=0o700, exist_ok=True)
            lock_path = folder / name
        while lock_path is not None:
            try:
                fd = _try_lock_file(lock_path)
                break
            except BlockingIOError:
                wait()
                time.sleep(0.02)
        try:
            yield
        finally:
            if fd is not None:
                with contextlib.suppress(OSError):
                    lock_path.unlink()
                release_flock(fd)
    finally:
        lock.release()
