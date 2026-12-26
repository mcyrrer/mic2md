"""The user's config and search cache folders, and the key that protects the local API."""

from __future__ import annotations

import contextlib
import os
import re
import secrets
import stat
import tempfile
from collections.abc import Callable, Iterator
from pathlib import Path

KEY_FILE = "api-key"
_KEY = re.compile(r"\A[0-9a-f]{64}\Z")


class KeyFileError(RuntimeError):
    """The key file exists but can't be trusted or used; the message says what to do."""


def config_path() -> Path:
    """``$MIC2MD_CONFIG_DIR``, else ``$XDG_CONFIG_HOME/mic2md``, else ``~/.config/mic2md``. Not
    created here."""
    if override := os.environ.get("MIC2MD_CONFIG_DIR"):
        return Path(override).expanduser()
    base = os.environ.get("XDG_CONFIG_HOME")
    return (Path(base).expanduser() if base else Path.home() / ".config") / "mic2md"


def config_dir() -> Path:
    """:func:`config_path`, created if missing, readable only by the user."""
    path = config_path()
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    return path


def search_dir() -> Path:
    """Where the search index is kept: ``$MIC2MD_CACHE_DIR/search``, else
    ``$XDG_CACHE_HOME/mic2md/search``, else ``~/.cache/mic2md/search``. Not created here."""
    if override := os.environ.get("MIC2MD_CACHE_DIR"):
        return Path(override).expanduser() / "search"
    base = os.environ.get("XDG_CACHE_HOME")
    return (Path(base).expanduser() if base else Path.home() / ".cache") / "mic2md" / "search"


def key_path() -> Path:
    return config_dir() / KEY_FILE


def api_key(warn: Callable[[str], None] = lambda message: None) -> str:
    """The API key, created on first use.

    Raises :class:`KeyFileError` when the file can't be used. ``warn`` is called when the file
    was open to other users; its mode is then already fixed.
    """
    path = key_path()
    if not os.path.lexists(path):
        _create_key(path)
    return _read_key(path, warn)


def rotate_key() -> str:
    """Replace the key with a new one, in one step, and return it. Raises OSError, or
    :class:`KeyFileError`, with the old key still in place. A server that is running has to be told
    itself (``Auth.rotate``)."""
    path = key_path()
    if path.is_dir():
        raise KeyFileError(f"{path} is a folder. Delete it.")
    key = secrets.token_hex(32)
    with _key_file(path, key) as tmp:
        os.replace(tmp, path)
    return key


def _create_key(path: Path) -> None:
    """Write a new key, unless another process gets there first: ``link`` never replaces an
    existing file."""
    with (
        _key_file(path, secrets.token_hex(32)) as tmp,
        contextlib.suppress(FileExistsError),
    ):
        os.link(tmp, path)


@contextlib.contextmanager
def _key_file(path: Path, key: str) -> Iterator[str]:
    """A temp file with the key, complete and private (mkstemp uses mode 0600) before it gets its
    name."""
    fd, tmp = tempfile.mkstemp(prefix=KEY_FILE + ".", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="ascii") as fh:
            fh.write(key + "\n")
            fh.flush()
            os.fsync(fh.fileno())
        yield tmp
    finally:
        with contextlib.suppress(FileNotFoundError):
            os.unlink(tmp)


def _read_key(path: Path, warn: Callable[[str], None]) -> str:
    try:
        # NOFOLLOW: not someone else's file. NONBLOCK: don't hang if it is a pipe.
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except OSError as e:
        raise KeyFileError(f"Can't read the API key in {path}: {e.strerror}") from e
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid():
            raise KeyFileError(f"{path} is not a regular file that you own. Delete it.")
        if stat.S_IMODE(info.st_mode) & 0o077:
            os.fchmod(fd, 0o600)
            warn(
                f"{path} could be read by other users; that is fixed now. "
                "Delete the file and restart to get a new key."
            )
        key = os.read(fd, 1024).decode("ascii", errors="replace").strip()
    finally:
        os.close(fd)
    if not _KEY.match(key):
        raise KeyFileError(f"{path} doesn't hold a valid key. Delete it to get a new one.")
    return key
