"""Reading sessions: the list, one session, and the tags in use."""

from __future__ import annotations

import hashlib
import logging
import os
import re
import threading
from collections import Counter
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Annotated, Literal, get_args

from fastapi import APIRouter, Query

from mic2md import actions, index
from mic2md.content import decode, original_text
from mic2md.edit import BODY_EDITED, SUMMARY_EDITED, flagged
from mic2md.server import markdown
from mic2md.server.errors import ApiError
from mic2md.server.schemas import (
    Action,
    Decision,
    ErrorBody,
    Job,
    Line,
    Note,
    Session,
    SessionItem,
    SessionList,
    StepName,
    TagCount,
    TagList,
)
from mic2md.transcriber import split_uncertain
from mic2md.writer import (
    TRANSCRIPTS_DIR,
    SessionType,
    extract_notes,
    extract_summary,
    is_sensitive,
    normalize_tag,
    normalize_tags,
    parse_tags,
    readable_body,
    session_type,
    split_front_matter,
    user_tags,
)

# At most 999 hours: Python refuses to convert numbers with thousands of digits.
_TIME = r"([0-9]{1,3}):([0-9]{2}):([0-9]{2})"
_STAMPED = re.compile(rf"\A\[{_TIME}\] ?(.*)\Z", re.S)
_MISSING = re.compile(r"^(?:\[[0-9:]+\] )?\(not transcribed, [0-9]+ s\)$", re.M)
_DURATION = re.compile(rf"\A{_TIME}\Z")
log = logging.getLogger("mic2md.server")


def _seconds(hours: str, minutes: str, seconds: str) -> int:
    return int(hours) * 3600 + int(minutes) * 60 + int(seconds)


def _stamped(text: str) -> tuple[int | None, str]:
    """``[HH:MM:SS] text`` → (seconds, text)."""
    if m := _STAMPED.match(text):
        return _seconds(*m.groups()[:3]), m[4]
    return None, text


def _line(text: str) -> Line:
    at, words = _stamped(text.strip())
    plain, uncertain = split_uncertain(words)
    return Line(at=at, text=plain, uncertain=uncertain)


def _note(text: str) -> Note:
    at, words = _stamped(text)
    return Note(at=at, text=words)


def action_of(n: int, item: actions.Item) -> Action:
    return Action(
        n=n,
        text=item.text,
        done=item.done,
        owner=item.owner,
        owner_confirmed=item.confirmed,
        due=item.deadline,
        at=item.at,
    )


def read_actions(text: str) -> tuple[list[Action], list[Decision]]:
    """The decisions and actions in a session file, numbered from 1."""
    found, decided = actions.read(text)
    return (
        [action_of(n, f.item) for n, f in enumerate(found, 1)],
        [Decision(n=n, text=f.item.text, at=f.item.at) for n, f in enumerate(decided, 1)],
    )


def _split(value: str) -> list[str]:
    return [part for p in value.split(",") if (part := p.strip())]


def _describe(path: Path, text: str) -> tuple[datetime, SessionItem] | None:
    """(sort key, the session with its real title and tags); None if it has no valid date."""
    meta, _ = split_front_matter(text)
    try:
        started = index._started(meta, path)
    except ValueError:
        return None
    try:
        local = started if started.tzinfo else started.astimezone()
    except (OverflowError, OSError, ValueError):  # a year the platform can't convert
        local = started
    duration = _DURATION.match(meta.get("duration", ""))
    item = SessionItem(
        id=path.name.removesuffix(".md"),
        title=meta.get("meeting", ""),
        type=session_type(meta),
        started=local.isoformat(),
        duration=_seconds(*duration.groups()) if duration else None,
        language=meta.get("language", ""),
        participants=_split(meta.get("participants", "")),
        tags=normalize_tags(parse_tags(meta.get("tags", ""))),
        sensitive=is_sensitive(meta),
        polished=bool(meta.get("llm_model")),
        has_summary=bool(extract_summary(text)),
        failed_steps=[s for s in _split(meta.get("failed", "")) if s in get_args(StepName)],
        open_actions=sum(not f.item.done for f in actions.read(text)[0]),
    )
    return started.replace(tzinfo=None), item


@dataclass(frozen=True)
class _Cached:
    version: tuple[int, ...]  # see SessionStore._read; empty: look again next time
    found: tuple[datetime, SessionItem] | None


ACTIVE = ("waiting", "running")  # the job

# What the list doesn't tell about a sensitive session.
_NEUTRAL = {"title": "", "tags": [], "participants": []}


def without_details(item: SessionItem) -> SessionItem:
    """The list item of a session that turned out to be sensitive just after it was listed."""
    return item.model_copy(update={**_NEUTRAL, "sensitive": True})


def _name_shows_title(path: Path) -> bool:
    """Whether a file name still has a part of the title, also that of a leftover original."""
    return index.shows_title(path.name) or bool(index.rename_leftovers(path.parent, path.name))


class SessionStore:
    """The session files, read when needed. Changes made by other programs show at once: a file's
    description is only reused while its times, size and inode are the same."""

    def __init__(
        self,
        output_dir: Path,
        find_job: Callable[[str], Job | None] = lambda session_id: None,
        unsaved_lines: Callable[[str], list[str]] = lambda session_id: [],
    ) -> None:
        self.output_dir, self.find_job, self.unsaved_lines = output_dir, find_job, unsaved_lines
        self._cache: dict[str, _Cached] = {}
        self._lock = threading.Lock()
        # Held from looking whether a job is in the way of an edit (or the other way round) until
        # the file is written (or the job is in the queue).
        self.changing = threading.Lock()

    def _files(self) -> Iterator[os.DirEntry]:
        """Every session file. The same rule as ``index._is_session``, but fast for plain files."""
        root = self.output_dir / TRANSCRIPTS_DIR
        folders = [str(root)]
        while folders:
            try:
                with os.scandir(folders.pop()) as entries:
                    for entry in entries:
                        if not index.is_text(entry.name):
                            continue
                        if entry.is_dir(follow_symlinks=False):
                            folders.append(entry.path)
                        elif (
                            index._SESSION_NAME.match(entry.name)
                            and entry.is_file()
                            and (
                                not entry.is_symlink() or index._is_session(Path(entry.path), root)
                            )
                        ):
                            yield entry
            except OSError:  # missing, unreadable, or removed while we look
                continue

    def _read(self, entry: os.DirEntry) -> _Cached | None:
        try:
            info = entry.stat()
        except OSError:
            return None  # just removed
        # A program can set the time back; ctime and the inode still change.
        version = (info.st_mtime_ns, info.st_ctime_ns, info.st_ino, info.st_size)
        cached = self._cache.get(entry.path)
        if cached is not None and cached.version == version:
            return cached
        path = Path(entry.path)
        try:
            found = _describe(path, decode(path.read_bytes()))
        except FileNotFoundError:
            return None
        except OSError:
            return _Cached((), _describe(path, ""))  # listed by its name alone
        except Exception as e:
            # One odd file must not hide the others. The name of a sensitive one has no title.
            log.error("Could not understand %s (%s)", path.name, type(e).__name__)
            return _Cached(version, _describe(path, ""))
        if found is not None and found[1].sensitive:
            # The real ones aren't even kept in memory.
            neutral = found[1].model_copy(update=_NEUTRAL)
            found = found[0], neutral
        return _Cached(version, found)

    def by_path(self) -> dict[str, SessionItem]:
        """Every session by its file, newest first; sensitive ones without title, tags and
        participants."""
        with self._lock:
            read = {e.path: c for e in self._files() if (c := self._read(e)) is not None}
            self._cache = read
        found = [(*c.found, path) for path, c in read.items() if c.found is not None]
        found.sort(key=lambda f: (f[0], f[1].id), reverse=True)
        found = [(when, self._without_pending(item), path) for when, item, path in found]
        ids = Counter(item.id for _, item, _ in found)
        return {
            path: item.model_copy(update={"duplicate": True}) if ids[item.id] > 1 else item
            for _, item, path in found
        }

    def _without_pending(self, item: SessionItem) -> SessionItem:
        """The file lists the steps of a job as failed from the start, so that they can be run
        again if the program is killed. Until the job has ended they haven't failed."""
        job = self.find_job(item.id) if item.failed_steps else None
        if job is None or job.status not in ACTIVE:
            return item
        names = {step.name for step in job.steps}
        left = [step for step in item.failed_steps if step not in names]
        return item.model_copy(update={"failed_steps": left})

    def items(self) -> list[SessionItem]:
        """The sessions of :meth:`by_path`."""
        return list(self.by_path().values())

    def tag_counts(self) -> list[tuple[str, int]]:
        """As ``index.tag_counts``, but from the cache."""
        return index.count_tags(item.tags for item in self.items())

    def find(self, session_id: str) -> Path:
        """The session's file; :class:`ApiError` if there is none, or two."""
        found = index.find_sessions(self.output_dir, session_id)
        if not found:
            raise ApiError(404, "not_found", "There is no such session.")
        if len(found) > 1:
            raise ApiError(
                409,
                "duplicate_id",
                "Two files in the transcripts folder have this name. Compare them, then delete one "
                "or rename it, e.g. to one second later. Rename its .raw.md file the same way.",
            )
        return found[0]

    def read(self, session_id: str) -> tuple[Path, bytes]:
        """The file and what is in it; :class:`ApiError` as for :meth:`find`, or if it can't be
        read."""
        path = self.find(session_id)
        try:
            return path, path.read_bytes()
        except FileNotFoundError:
            raise ApiError(404, "not_found", "There is no such session.") from None
        except OSError:
            raise ApiError(500, "internal", "The session file could not be read.") from None

    def is_sensitive(self, data: bytes) -> bool:
        return is_sensitive(split_front_matter(decode(data))[0])

    def get(self, session_id: str) -> Session:
        """The whole session; :class:`ApiError` as for :meth:`read`."""
        for _ in range(3):  # a job that begins or ends meanwhile changes both
            job = self.find_job(session_id)
            path, data = self.read(session_id)
            now = self.find_job(session_id)
            if (now and (now.id, now.status)) == (job and (job.id, job.status)):
                break
        text = decode(data)
        described = _describe(path, text)
        if described is None:
            raise ApiError(404, "not_found", "There is no such session.")
        item = self._without_pending(described[1])
        meta, _ = split_front_matter(text)
        language = meta.get("language", "")
        summary = extract_summary(text) or None
        body = readable_body(text)
        original = original_text(self.output_dir, path, text)
        found_actions, decisions = read_actions(text)
        if job is not None and job.status not in ACTIVE:
            # Why something is missing; if nothing is, someone has run the steps since.
            job = job if item.failed_steps else None
        return Session(
            **item.model_dump(),
            user_tags=normalize_tags(user_tags(meta)),
            revision=hashlib.sha256(data).hexdigest(),
            summary=summary,
            summary_html=markdown.render(summary, language) if summary else None,
            body_html=markdown.render(body, language),
            body_markdown=body,
            original=None
            if original is None
            else [_line(line) for line in original.splitlines() if line.strip()],
            notes=[_note(n) for n in extract_notes(text)],
            actions=found_actions,
            decisions=decisions,
            llm_model=meta.get("llm_model") or None,
            summary_model=meta.get("summary_model") or None,
            whisper_model=meta.get("whisper_model") or None,
            summary_edited=bool(summary) and flagged(meta, SUMMARY_EDITED),
            body_edited=item.polished and flagged(meta, BODY_EDITED),
            name_shows_title=item.sensitive and _name_shows_title(path),
            missing=len(_MISSING.findall(original or "")),
            unsaved=[_line(line) for line in self.unsaved_lines(session_id)],
            job=job,
        )


def create_router(store: SessionStore) -> APIRouter:
    router = APIRouter(prefix="/api")

    @router.get("/sessions")
    def list_sessions(
        type: SessionType | Literal[""] = "",
        tag: Annotated[str, Query(max_length=200)] = "",
        limit: Annotated[int, Query(ge=1, le=500)] = 50,
        offset: Annotated[int, Query(ge=0)] = 0,
    ) -> SessionList:
        """Sessions, newest first. Sensitive ones have no title, tags or participants here."""
        wanted = normalize_tag(tag)
        items = [
            item
            for item in store.items()
            if (not type or item.type is type) and (not tag or wanted in item.tags)
        ]
        return SessionList(total=len(items), items=items[offset : offset + limit])

    @router.get(
        "/sessions/{session_id}",
        responses={404: {"model": ErrorBody}, 409: {"model": ErrorBody}},
    )
    def get_session(session_id: str) -> Session:
        """One session, with its real title and tags also when it is sensitive."""
        return store.get(session_id)

    @router.get("/tags")
    def list_tags(
        q: Annotated[str, Query(max_length=200)] = "",
        limit: Annotated[int, Query(ge=1, le=100)] = 8,
    ) -> TagList:
        """Tags in use that contain ``q``: those that start with it first, then most used."""
        typed = normalize_tag(q)
        matches = [(tag, count) for tag, count in store.tag_counts() if typed in tag]
        matches.sort(key=lambda m: not m[0].startswith(typed))  # stable: keeps most used first
        return TagList(items=[TagCount(tag=t, count=c) for t, c in matches[:limit]])

    return router
