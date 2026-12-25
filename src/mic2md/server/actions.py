"""Decisions and actions: those of all sessions, and changing one action in its file."""

from __future__ import annotations

import hashlib
import os
import threading
from collections.abc import Iterator
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Literal

from fastapi import APIRouter

from mic2md import actions, index
from mic2md.locks import file_lock
from mic2md.server.errors import ApiError
from mic2md.server.schemas import (
    Action,
    ActionChange,
    ActionChanged,
    ActionCounts,
    ActionItem,
    ActionList,
    Decision,
    DecisionItem,
    DecisionList,
    ErrorBody,
    SessionItem,
)
from mic2md.server.sessions import SessionStore, action_of, read_actions, without_details
from mic2md.writer import atomic_write, is_sensitive, split_front_matter

_CHANGED = "The session was changed in the meantime. Read it again before you change it."


@dataclass(frozen=True)
class _Listed:
    version: tuple[int, ...]
    revision: str
    actions: list[Action]
    decisions: list[Decision]
    unconfirmed: frozenset[int]  # the numbers of open actions with an owner nobody confirmed
    sensitive: bool

    def hidden(self) -> _Listed:
        """Only what may be listed of a sensitive session: what it says belongs in the session,
        like its title, and a deadline can be words too."""
        found = [
            a.model_copy(
                update={"text": "", "owner": "", "due": a.due if actions.is_date(a.due) else ""}
            )
            for a in self.actions
        ]
        decided = [d.model_copy(update={"text": ""}) for d in self.decisions]
        return replace(self, actions=found, decisions=decided, sensitive=True)


class ActionStore:
    """The decisions and actions of every session, read again only when a file changed."""

    def __init__(self, store: SessionStore) -> None:
        self._store = store
        self._cache: dict[str, _Listed] = {}
        self._lock = threading.Lock()

    def _read(self, path: str) -> _Listed | None:
        try:
            info = os.stat(path)
            version = (info.st_mtime_ns, info.st_ctime_ns, info.st_ino, info.st_size)
            if (cached := self._cache.get(path)) and cached.version == version:
                return cached
            data = Path(path).read_bytes()
        except OSError:
            return None  # removed, or unreadable
        text = data.decode("utf-8", errors="replace")
        found, decided = read_actions(text)
        unconfirmed = frozenset(
            a.n for a in found if a.owner and not a.owner_confirmed and not a.done
        )
        revision = hashlib.sha256(data).hexdigest()
        read = _Listed(version, revision, found, decided, unconfirmed, sensitive=False)
        # By these bytes: the file may have been marked since the sessions were listed.
        return read.hidden() if is_sensitive(split_front_matter(text)[0]) else read

    def listed(self) -> Iterator[tuple[SessionItem, _Listed]]:
        """Every session that has any, newest first."""
        sessions = self._store.by_path()
        with self._lock:
            read = {p: r for p in sessions if (r := self._read(p))}
            self._cache = read
        for path, session in sessions.items():
            if (r := read.get(path)) and (r.actions or r.decisions):
                if r.sensitive and not session.sensitive:
                    session = without_details(session)
                yield session, r.hidden() if session.sensitive else r

    def change(self, session_id: str, n: int, change: ActionChange) -> ActionChanged:
        """Rewrite the line of action ``n``; everything else in the file stays byte for byte."""
        path = self._find(session_id)
        try:
            with file_lock(path, timeout=10.0):
                data = path.read_bytes()
                if hashlib.sha256(data).hexdigest() != change.revision:
                    raise ApiError(409, "conflict", _CHANGED)
                return self._change(path, data, n, change)
        except TimeoutError:
            raise ApiError(409, "conflict", "Something else is writing to the session.") from None
        except FileNotFoundError:
            raise ApiError(404, "not_found", "There is no such session.") from None
        except OSError:
            raise ApiError(500, "internal", "The session file could not be changed.") from None

    def _find(self, session_id: str) -> Path:
        found = index.find_sessions(self._store.output_dir, session_id)
        if not found:
            raise ApiError(404, "not_found", "There is no such session.")
        if len(found) > 1:
            raise ApiError(
                409, "duplicate_id", "Two files in the transcripts folder have this name."
            )
        return found[0].resolve()  # a link must not be replaced by a file

    def _change(self, path: Path, data: bytes, n: int, change: ActionChange) -> ActionChanged:
        try:
            text = data.decode("utf-8")
        except UnicodeDecodeError:
            message = "The session file isn't valid UTF-8, so it can't be changed."
            raise ApiError(409, "conflict", message) from None
        found, _ = actions.read(text)
        if not 1 <= n <= len(found):
            raise ApiError(404, "not_found", "There is no such action.")
        item, start, end = found[n - 1]
        try:
            new = actions.edit(item, **change.model_dump(exclude={"revision"}))
        except ValueError as e:
            raise ApiError(422, "invalid", str(e)) from None
        if new != item:
            line = text[start:end]
            ending = line[len(line.rstrip()) :]  # e.g. the \r of a Windows line break
            data = (text[:start] + new.line() + ending + text[end:]).encode("utf-8")
            # Obsidian doesn't know our lock: look once more just before writing.
            if hashlib.sha256(path.read_bytes()).hexdigest() != change.revision:
                raise ApiError(409, "conflict", _CHANGED)
            atomic_write(path, data)
        return ActionChanged(revision=hashlib.sha256(data).hexdigest(), action=action_of(n, new))


def create_router(store: SessionStore) -> APIRouter:
    router = APIRouter(prefix="/api")
    listing = ActionStore(store)

    @router.get("/actions")
    def list_actions(
        status: Literal["open", "done", "unconfirmed", "all"] = "all",
    ) -> ActionList:
        """Actions of every session, newest session first. ``unconfirmed``: open ones whose owner
        only the LLM has suggested. Those of sensitive sessions have no text or owner here."""
        found = list(listing.listed())
        every = [(s, r.revision, a) for s, r in found for a in r.actions]
        chosen = {
            "open": [e for e in every if not e[2].done],
            "done": [e for e in every if e[2].done],
            "unconfirmed": [
                (s, r.revision, a) for s, r in found for a in r.actions if a.n in r.unconfirmed
            ],
            "all": every,
        }
        counts = {name: len(entries) for name, entries in chosen.items() if name != "all"}
        return ActionList(
            counts=ActionCounts(**counts, decisions=sum(len(r.decisions) for _, r in found)),
            items=[ActionItem(session=s, revision=r, action=a) for s, r, a in chosen[status]],
        )

    @router.get("/decisions")
    def list_decisions() -> DecisionList:
        """Decisions of every session, newest session first; without text for sensitive ones."""
        return DecisionList(
            items=[
                DecisionItem(session=s, decision=d)
                for s, r in listing.listed()
                for d in r.decisions
            ]
        )

    @router.patch(
        "/sessions/{session_id}/actions/{n}",
        responses={404: {"model": ErrorBody}, 409: {"model": ErrorBody}},
    )
    def change_action(session_id: str, n: int, change: ActionChange) -> ActionChanged:
        """Tick off, edit or confirm one action. What isn't given stays as it is."""
        return listing.change(session_id, n, change)

    return router
