"""Reading sessions: the list, one session, and the tags in use."""

from __future__ import annotations

import hashlib
import os
import re
import threading
from collections import Counter
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Annotated, get_args

from fastapi import APIRouter, Query

from mic2md import index
from mic2md.server import markdown
from mic2md.server.errors import ApiError
from mic2md.server.schemas import (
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
    own_transcript,
    parse_tags,
    raw_path,
    readable_body,
    session_type,
    split_front_matter,
    user_tags,
)

_STAMPED = re.compile(r"\A\[(\d+):(\d\d):(\d\d)\] ?(.*)\Z", re.S)
_DURATION = re.compile(r"\A(\d+):(\d\d):(\d\d)\Z")


def _decode(data: bytes) -> str:
    """Like ``Path.read_text``, but bytes that aren't UTF-8 are shown as � instead of failing."""
    return data.decode("utf-8", errors="replace").replace("\r\n", "\n").replace("\r", "\n")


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
        tags=parse_tags(meta.get("tags", "")),
        sensitive=is_sensitive(meta),
        polished=bool(meta.get("llm_model")),
        has_summary=bool(extract_summary(text)),
        failed_steps=[s for s in _split(meta.get("failed", "")) if s in get_args(StepName)],
        open_actions=0,  # item 14
    )
    return started.replace(tzinfo=None), item


@dataclass(frozen=True)
class _Cached:
    version: tuple[int, int]  # mtime_ns, size
    found: tuple[datetime, SessionItem] | None


class SessionStore:
    """The session files, read when needed. Changes made by other programs show at once: a file's
    description is only reused while its time and size are the same."""

    def __init__(self, output_dir: Path) -> None:
        self.output_dir = output_dir
        self._cache: dict[str, _Cached] = {}
        self._lock = threading.Lock()

    def _files(self) -> Iterator[os.DirEntry]:
        root = self.output_dir / TRANSCRIPTS_DIR
        folders = [str(root)]
        while folders:
            try:
                with os.scandir(folders.pop()) as entries:
                    for entry in entries:
                        if entry.is_dir(follow_symlinks=False):
                            folders.append(entry.path)
                        elif (
                            index._SESSION_NAME.match(entry.name)
                            and entry.is_file()
                            # Same rule as index.find_session: nothing from outside the folder.
                            and (
                                not entry.is_symlink()
                                or Path(entry.path).resolve().is_relative_to(root.resolve())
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
        version = (info.st_mtime_ns, info.st_size)
        cached = self._cache.get(entry.path)
        if cached is not None and cached.version == version:
            return cached
        path = Path(entry.path)
        try:
            text = _decode(path.read_bytes())
        except FileNotFoundError:
            return None
        except OSError:
            # Listed by its name alone, and looked at again next time.
            return _Cached((-1, -1), _describe(path, ""))
        found = _describe(path, text)
        if found is not None and found[1].sensitive:
            # The real ones aren't even kept in memory.
            neutral = found[1].model_copy(update={"title": "", "tags": []})
            found = found[0], neutral
        return _Cached(version, found)

    def items(self) -> list[SessionItem]:
        """Every session, newest first; sensitive ones without title and tags."""
        with self._lock:
            files: dict[str, tuple[tuple, os.DirEntry]] = {}
            for entry in self._files():
                # The same id twice (an old copy in transcripts/YYYY-MM/): as index.find_session.
                rank = (-entry.path.count(os.sep), entry.path)
                if entry.name not in files or rank < files[entry.name][0]:
                    files[entry.name] = (rank, entry)
            read = {e.path: c for _, e in files.values() if (c := self._read(e)) is not None}
            self._cache = read
        found = [c.found for c in read.values() if c.found is not None]
        found.sort(key=lambda f: (f[0], f[1].id), reverse=True)
        return [item for _, item in found]

    def tag_counts(self) -> list[tuple[str, int]]:
        """As ``index.tag_counts``, but from the cache."""
        counts = Counter(t for item in self.items() for t in dict.fromkeys(item.tags))
        return sorted(counts.items(), key=lambda c: (-c[1], c[0]))

    def get(self, session_id: str) -> Session:
        """The whole session; :class:`ApiError` if there is none or it can't be read."""
        path = index.find_session(self.output_dir, session_id)
        if path is None:
            raise ApiError(404, "not_found", "There is no such session.")
        try:
            data = path.read_bytes()
        except FileNotFoundError:
            raise ApiError(404, "not_found", "There is no such session.") from None
        except OSError:
            raise ApiError(500, "internal", "The session file could not be read.") from None
        text = _decode(data)
        described = _describe(path, text)
        if described is None:
            raise ApiError(404, "not_found", "There is no such session.")
        meta, _ = split_front_matter(text)
        summary = extract_summary(text) or None
        body = readable_body(text)
        original = self._original(path, text)
        return Session(
            **described[1].model_dump(),
            user_tags=user_tags(meta),
            revision=hashlib.sha256(data).hexdigest(),
            summary=summary,
            summary_html=markdown.render(summary) if summary else None,
            body_html=markdown.render(body),
            body_markdown=body,
            original=None
            if original is None
            else [_line(line) for line in original.splitlines() if line.strip()],
            notes=[_note(n) for n in extract_notes(text)],
            actions=[],
            decisions=[],
            llm_model=meta.get("llm_model") or None,
            summary_model=meta.get("summary_model") or None,
            whisper_model=meta.get("whisper_model") or None,
            job=None,
        )

    def _original(self, path: Path, text: str) -> str | None:
        """What was said: the kept ``.raw.md``, or the file's own text if that is the original."""
        raw = raw_path(path)
        root = (self.output_dir / TRANSCRIPTS_DIR).resolve()
        try:
            if raw.resolve().is_relative_to(root) and (kept := _decode(raw.read_bytes()).strip()):
                return kept
        except OSError:
            pass
        own, is_original = own_transcript(text)
        return own if is_original else None


def create_router(store: SessionStore) -> APIRouter:
    router = APIRouter(prefix="/api")

    @router.get("/sessions")
    def list_sessions(
        type: SessionType | None = None,
        tag: Annotated[str, Query(max_length=200)] = "",
        limit: Annotated[int, Query(ge=1, le=500)] = 50,
        offset: Annotated[int, Query(ge=0)] = 0,
    ) -> SessionList:
        """Sessions, newest first. Sensitive ones have an empty title and no tags here."""
        wanted = normalize_tag(tag)
        items = [
            item
            for item in store.items()
            if (type is None or item.type is type)
            and (not tag or (wanted and wanted in map(normalize_tag, item.tags)))
        ]
        return SessionList(total=len(items), items=items[offset : offset + limit])

    @router.get("/sessions/{session_id}")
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
