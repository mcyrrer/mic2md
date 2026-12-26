"""Deleted sessions: kept for 30 days in a folder of their own in the output folder.

``<output_dir>/.mic2md-trash/<trash_id>/`` holds one session with its originals, under their own
names, and ``entry.json``, which says where they were. Nothing else in the program looks there.

Files are copied to the disk before anything is removed, and the session itself is removed first. So
wherever a move is interrupted, all of the text is in one of the two places, and what is left over
is removed when the server starts the next time. Whoever calls these holds the locks on the session;
the trash has one of its own, so that no two programs move things in and out at once.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import logging
import os
import re
import secrets
import stat
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path, PurePosixPath

from mic2md import index
from mic2md.locks import file_lock
from mic2md.writer import (
    RAW_NAME,
    TRANSCRIPTS_DIR,
    atomic_write,
    cut_off_writes,
    has_text,
    originals,
)

TRASH_DIR = ".mic2md-trash"
KEEP = timedelta(days=30)
_ENTRY = "entry.json"
_ID = re.compile(r"\A(\d{8}T\d{6}Z)-[0-9a-f]{16}\Z", re.A)
_TIME = "%Y%m%dT%H%M%SZ"
_MAX_ENTRY = 100_000
log = logging.getLogger("mic2md.trash")


class TrashError(Exception):
    """Can't be moved, and nothing was. The message has no names or paths."""


class Gone(TrashError):
    """There is nothing (whole) in the trash with that id."""


class Changed(TrashError):
    """Someone else changed the session just now."""


class Taken(TrashError):
    """Another session has the name by now."""


@dataclass(frozen=True)
class _Entry:
    folder: Path
    deleted: datetime
    place: PurePosixPath  # the folder that the session was in, under transcripts/
    files: dict[str, tuple[str, int]]  # name: (sha256, mode); the session first

    @property
    def session(self) -> str:
        return next(iter(self.files))


def _root(output_dir: Path) -> Path:
    return output_dir / TRASH_DIR


def _is_folder(path: Path) -> bool:
    """A real folder, not a link to one."""
    try:
        return stat.S_ISDIR(path.lstat().st_mode)
    except OSError:
        return False


def _is_file(path: Path) -> bool:
    try:
        return stat.S_ISREG(path.lstat().st_mode)
    except OSError:
        return False


def _hash(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _read_entry(folder: Path) -> _Entry | None:
    """What this program wrote about an entry; None if it isn't one, or was tampered with."""
    m = _ID.match(folder.name)
    if not m or not _is_folder(folder) or not _is_file(folder / _ENTRY):
        return None
    try:
        with (folder / _ENTRY).open("rb") as fh:
            found = json.loads(fh.read(_MAX_ENTRY))
        place = PurePosixPath(found["place"])
        files = {f["name"]: (str(f["sha256"]), int(f["mode"])) for f in found["files"]}
        names = list(files)
        stem = names[0].removesuffix(".md")
        if (
            found["version"] != 1
            or place.is_absolute()
            or ".." in place.parts
            or "\x00" in str(place)
            or not index._SESSION_NAME.match(names[0])
            or not all(_is_original_of(stem, name) for name in names[1:])
        ):
            return None
        deleted = datetime.strptime(m[1], _TIME).replace(tzinfo=UTC)
        return _Entry(folder, deleted, place, files)
    except (OSError, ValueError, LookupError, TypeError, AttributeError):
        return None


def _is_original_of(stem: str, name: str) -> bool:
    m = RAW_NAME.search(name)
    return bool(m) and name[: m.start()].lower() == stem.lower() and "/" not in name


def _remove_cut_off(folder: Path, name: str) -> None:
    """Remove temp files of ``atomic_write`` from a program that was killed."""
    for left in folder.glob("*.tmp"):
        if re.fullmatch(re.escape(name) + r"\.\w+\.tmp", left.name) and _is_file(left):
            left.unlink(missing_ok=True)


def _remove_if_empty(folder: Path) -> None:
    try:
        folder.rmdir()
    except OSError:
        if not any(folder.iterdir()):
            raise
        # Files that others put there, such as .DS_Store, stay.


def _remove_entry(folder: Path, names: list[str]) -> None:
    """Remove what this program put in an entry. Anything else stays, and then its folder too."""
    names = [*names, _ENTRY]  # that one last: without it nobody knows what the others are
    for name in names:
        _remove_cut_off(folder, name)
        if _is_file(folder / name):
            (folder / name).unlink(missing_ok=True)
    _remove_if_empty(folder)


def _lock(output_dir: Path, timeout: float = 10.0) -> contextlib.AbstractContextManager[None]:
    return file_lock(_root(output_dir), "trash", timeout=timeout)


def delete(output_dir: Path, path: Path, data: bytes) -> str:
    """Move a session with the content ``data`` and its originals to the trash; returns the id.

    Raises TrashError or OSError; the session is then where it was."""
    with _lock(output_dir):
        return _delete(output_dir, path, data)


def _delete(output_dir: Path, path: Path, data: bytes) -> str:
    transcripts = output_dir / TRANSCRIPTS_DIR
    found = [path, *originals(path)]
    if not all(_is_file(p) for p in found) or not path.resolve().is_relative_to(
        transcripts.resolve()
    ):
        raise TrashError("The session or its original is a link. Delete it by hand.")
    contents = [data, *(p.read_bytes() for p in found[1:])]
    root = _root(output_dir)
    root.mkdir(mode=0o700, exist_ok=True)
    if not _is_folder(root):
        raise TrashError("The trash folder is a link.")
    with contextlib.suppress(OSError):  # not everywhere; what is in it is private by itself
        root.chmod(0o700)
    folder = root / f"{datetime.now(UTC).strftime(_TIME)}-{secrets.token_hex(8)}"
    folder.mkdir(mode=0o700)
    names = [p.name for p in found]
    try:
        about = {
            "version": 1,
            "place": path.parent.resolve().relative_to(transcripts.resolve()).as_posix(),
            "files": [
                {"name": p.name, "sha256": _hash(c), "mode": stat.S_IMODE(p.stat().st_mode)}
                for p, c in zip(found, contents, strict=True)
            ],
        }
        atomic_write(folder / _ENTRY, json.dumps(about), sync=True)
        for name, content in zip(names, contents, strict=True):
            atomic_write(folder / name, content, sync=True)
        # An editor doesn't know our locks.
        if any(p.read_bytes() != c for p, c in zip(found, contents, strict=True)):
            raise Changed("The session was changed just now.")
        if has_text(data):  # an empty one may have its text in such a file only
            for left in cut_off_writes(path):
                left.unlink(missing_ok=True)
        path.unlink()
    except BaseException:
        if _is_file(path):  # else it is the only copy
            with contextlib.suppress(OSError):
                _remove_entry(folder, names)
        raise
    for original in found[1:]:
        try:
            original.unlink()
        except OSError as e:  # clean() tries again
            log.warning("An original could not be removed (%s)", type(e).__name__)
    return folder.name


def _find(output_dir: Path, trash_id: str) -> _Entry:
    if not _ID.match(trash_id) or not _is_folder(_root(output_dir)):
        raise Gone("There is nothing in the trash with that id.")
    entry = _read_entry(_root(output_dir) / trash_id)
    if entry is None or not all(_is_file(entry.folder / name) for name in entry.files):
        raise Gone("There is nothing in the trash with that id.")
    return entry


def restore(output_dir: Path, trash_id: str) -> Path:
    """Put a session and its originals back where they were, and return its file.

    Raises TrashError or OSError; it is then still in the trash."""
    with _lock(output_dir):
        return _restore(output_dir, trash_id)


def _restore(output_dir: Path, trash_id: str) -> Path:
    entry = _find(output_dir, trash_id)
    transcripts = output_dir / TRANSCRIPTS_DIR
    target = transcripts / entry.place
    if not target.resolve().is_relative_to(transcripts.resolve()):
        raise TrashError("The folder of the session is a link to another place.")
    if any(True for _ in transcripts.rglob(entry.session)):
        raise Taken("Another session has the name by now.")
    target.mkdir(parents=True, exist_ok=True)
    there = {p.name for p in originals(target / entry.session)}
    if any(
        name not in entry.files
        or not _is_file(target / name)
        or (target / name).read_bytes() != (entry.folder / name).read_bytes()
        for name in there
    ):
        raise Taken("There is another original with the name by now.")
    made: list[Path] = []
    try:
        for name, (_, mode) in reversed(entry.files.items()):  # the session last
            if name not in there:
                content = (entry.folder / name).read_bytes()
                mode = mode & 0o666 | 0o600
                made.append(target / name)
                try:
                    atomic_write(target / name, content, sync=True, mode=mode, new=True)
                except FileExistsError:
                    made.pop()  # not ours
                    raise Taken("Another session has the name by now.") from None
    except BaseException:
        for path in made:
            with contextlib.suppress(OSError):
                path.unlink(missing_ok=True)
        raise
    try:
        _remove_entry(entry.folder, list(entry.files))
    except OSError as e:  # it is back; the copy goes with the rest after 30 days
        log.warning("The trash could not be cleaned (%s)", type(e).__name__)
    return target / entry.session


def clean(output_dir: Path, now: datetime | None = None) -> None:
    """Finish deletions that were interrupted, and remove for good what was deleted more than 30
    days ago. Only what :func:`delete` made is removed, whatever else is in the folder."""
    root = _root(output_dir)
    if _is_folder(root):
        with contextlib.suppress(TimeoutError), _lock(output_dir, timeout=60.0):
            _clean(output_dir, root, now or datetime.now(UTC))


def _clean(output_dir: Path, root: Path, now: datetime) -> None:
    for folder in sorted(root.iterdir()):
        m = _ID.match(folder.name)
        if not m or not _is_folder(folder):
            continue
        try:
            deleted = datetime.strptime(m[1], _TIME).replace(tzinfo=UTC)
            entry = _read_entry(folder)
            if entry is not None:
                _remove_leftovers(output_dir, entry)
            if now - deleted > KEEP:
                if entry is not None:
                    _remove_entry(folder, list(entry.files))
                else:  # cut off before entry.json was there; not removed if it has files
                    _remove_cut_off(folder, _ENTRY)
                    _remove_if_empty(folder)
        except (OSError, ValueError) as e:
            log.warning("The trash could not be cleaned (%s)", type(e).__name__)


def _remove_leftovers(output_dir: Path, entry: _Entry) -> None:
    """Originals that are still beside the place of a session that was deleted."""
    transcripts = output_dir / TRANSCRIPTS_DIR
    place = transcripts / entry.place
    if os.path.lexists(place / entry.session) or not place.resolve().is_relative_to(
        transcripts.resolve()
    ):
        return
    for name in list(entry.files)[1:]:
        digest, left, copy = entry.files[name][0], place / name, entry.folder / name
        if (
            _is_file(left)
            and _is_file(copy)
            and _hash(left.read_bytes()) == digest == _hash(copy.read_bytes())
        ):
            left.unlink()
