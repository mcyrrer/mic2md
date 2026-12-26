"""Changing, deleting and restoring sessions."""

from __future__ import annotations

import contextlib
import errno
import hashlib
import logging
import os
from collections.abc import Callable, Iterator
from contextlib import ExitStack
from pathlib import Path
from typing import Annotated

from fastapi import APIRouter, Query

from mic2md import edit, engine, index, trash
from mic2md.locks import file_lock
from mic2md.server.errors import ApiError
from mic2md.server.importing import one_line, people
from mic2md.server.jobs import JobManager
from mic2md.server.schemas import (
    Deleted,
    ErrorBody,
    LateNote,
    Note,
    Session,
    SessionChange,
)
from mic2md.server.sessions import ACTIVE, SessionStore
from mic2md.writer import (
    INVISIBLE,
    MAX_TAGS,
    SUMMARY_HASH,
    TRANSCRIPTS_DIR,
    atomic_write,
    extract_notes,
    extract_summary,
    format_tags,
    is_sensitive,
    keep_raw,
    normalize_tags,
    own_transcript,
    parse_tags,
    split_front_matter,
    user_tags,
)

JOB_STOPS_S = 5.0
_CHANGED = "The session was changed in the meantime. Read it again before you change it."
log = logging.getLogger("mic2md.server")


def _busy(message: str) -> ApiError:
    return ApiError(409, "busy", message)


@contextlib.contextmanager
def _problems() -> Iterator[None]:
    """What goes wrong with the files, as answers."""
    try:
        yield
    except edit.EditError as e:
        if str(e).startswith("body:"):
            raise ApiError(422, "invalid", str(e)) from None
        raise ApiError(409, "not_editable", str(e)) from None
    except trash.Gone as e:
        raise ApiError(404, "not_found", str(e)) from None
    except (trash.Changed, trash.Taken) as e:
        raise ApiError(409, "conflict", str(e)) from None
    except trash.TrashError as e:
        raise ApiError(409, "not_editable", str(e)) from None
    except UnicodeDecodeError:
        message = "The session file isn't valid UTF-8, so it can't be changed."
        raise ApiError(409, "not_editable", message) from None
    except TimeoutError:  # one of our locks
        raise _busy("Something else is working on the session.") from None
    except FileNotFoundError:
        raise ApiError(404, "not_found", "There is no such session.") from None
    except OSError as e:
        if e.errno in (errno.ENOSPC, errno.EDQUOT):
            raise ApiError(409, "disk", "The disk is full. Nothing was changed.") from None
        log.error("A session could not be changed (%s)", type(e).__name__)
        raise ApiError(500, "internal", "The session file could not be changed.") from None


def _recorded_elsewhere(data: bytes) -> bool:
    """Whether the file may be that of a recording in a terminal, which goes on writing to it."""
    meta = split_front_matter(edit.normalize(data.decode("utf-8", errors="replace")))[0]
    if "whisper_model" not in meta or {"duration", "llm_model", "source"} & meta.keys():
        return False
    try:
        with engine.recording_lock():
            return False
    except engine.AlreadyRecording:
        return True


class Editor:
    def __init__(
        self,
        store: SessionStore,
        jobs: JobManager,
        *,
        refuse_unfinished: Callable[[str], None],
        refresh_search: Callable[[], None],
        keep_original: Callable[[], bool] = lambda: True,
    ) -> None:
        self._store, self._jobs = store, jobs
        self._refuse_unfinished, self._refresh_search = refuse_unfinished, refresh_search
        self._keep_original = keep_original

    # What stands in the way

    def _unfinished(self, session_id: str) -> ApiError | None:
        """Why the file isn't complete: it is being recorded, or the disk was full."""
        try:
            self._refuse_unfinished(session_id)  # may write to the file
        except ApiError as e:
            return _busy(e.message) if e.code == "conflict" else e
        if _recorded_elsewhere(self._store.read(session_id)[1]):
            return _busy("The session is still being recorded.")
        return None

    def _refuse_job(self, session_id: str) -> None:
        job = self._jobs.latest(session_id)
        if job and job.status in ACTIVE:
            raise _busy("The session is being processed. Wait, or cancel that first.")

    @contextlib.contextmanager
    def _locked(self, path: Path, *, against_runs: bool) -> Iterator[None]:
        """No other writer, and with ``against_runs`` no LLM steps in another program either."""
        with ExitStack() as stack:
            if against_runs:
                stack.enter_context(file_lock(path, "run", timeout=1.0))
            stack.enter_context(file_lock(path, timeout=10.0))
            yield

    @staticmethod
    def _read(path: Path, revision: str) -> bytes:
        data = path.read_bytes()
        if hashlib.sha256(data).hexdigest() != revision:
            raise ApiError(409, "conflict", _CHANGED)
        return data

    def _write(self, path: Path, before: bytes, text: str) -> bool:
        """Write the file if it changed. An editor doesn't know our locks: look once more just
        before."""
        data = text.encode("utf-8")
        if data == before:
            return False
        if path.read_bytes() != before:
            raise ApiError(409, "conflict", _CHANGED)
        atomic_write(path, data)
        return True

    def _updated(self, *, search: bool) -> None:
        """After a change of what other places show. The files count: a failure here undoes
        nothing."""
        try:
            index.update(self._store.output_dir)
        except OSError as e:
            log.warning("Could not update index.md (%s)", type(e).__name__)
        if search:
            try:
                self._refresh_search()
            except Exception as e:
                log.warning("Could not update the search index (%s)", type(e).__name__)

    # Changing

    def change(self, session_id: str, change: SessionChange) -> Session:
        given = {k for k, v in change if v is not None} - {"revision"}
        marks = change.sensitive is True
        with _problems(), self._store.changing:
            path = self._store.find(session_id).resolve()  # a link must not become a file
            unfinished = self._unfinished(session_id)
            if marks and not unfinished:
                index.finish_renames(path.parent, path.name)
            # A mark is added at any time: what is said just now may be the reason.
            if unfinished and not (marks and given == {"sensitive"}):
                raise unfinished
            text_too = bool(given & {"body", "summary"})
            if text_too:
                self._refuse_job(session_id)
            with self._locked(path, against_runs=text_too):
                data = self._read(path, change.revision)
                before = data.decode("utf-8")
                meta = split_front_matter(edit.normalize(before))[0]
                text = self._apply(before, meta, change)
                if text_too and self._keep_original() and not meta.get("llm_model"):
                    original, _ = own_transcript(edit.normalize(before))
                    if original != own_transcript(edit.normalize(text))[0]:
                        keep_raw(path, original)
                changed = self._write(path, data, text)
        hide = marks and index.shows_title(path.name)
        if marks:
            # First the mark, which stops the text before the next step, then what is under way.
            stopped = True
            if hide or not is_sensitive(meta):
                stopped = self._jobs.cancel_session(session_id, JOB_STOPS_S)
            # Always: sent again, it also puts right what failed the last time.
            self._updated(search=True)
            if hide and stopped and not unfinished:
                session_id = self._hide_title(session_id)
        elif changed and given - {"body", "summary"}:
            self._updated(search="sensitive" in given)
        return self._store.get(session_id)

    def _apply(self, text: str, meta: dict[str, str], change: SessionChange) -> str:
        text = edit.set_keys(text, _front_matter(meta, change))
        if change.sensitive is not None:
            text = edit.set_sensitive(text, change.sensitive)
        if change.body is not None:
            new = edit.set_body(text, change.body)
            if new != text and meta.get("llm_model"):  # else it is what polish starts from
                new = edit.set_keys(new, {edit.BODY_EDITED: "true"})
            text = new
        if change.summary is not None:
            new = edit.set_summary(text, change.summary)
            if new != text:
                there = extract_summary(edit.normalize(new))
                marks = {edit.SUMMARY_EDITED: "true"}
                gone = dict.fromkeys((edit.SUMMARY_EDITED, SUMMARY_HASH, "summary_model"))
                new = edit.set_keys(new, marks if there else gone)
            text = new
        return text

    def _hide_title(self, session_id: str) -> str:
        """Take the title out of the file name; the session's new id, or the old if that failed."""
        old = session_id
        try:
            with self._store.changing:
                path = self._store.find(session_id)
                self._refuse_job(session_id)
                index.finish_renames(path.parent, path.name)
                with self._locked(path, against_runs=True):
                    if not is_sensitive(split_front_matter(edit.normalize(_text(path)))[0]):
                        return session_id
                    new = index.hide_title(self._store.output_dir, path)
                    session_id = new.stem
                    self._jobs.renamed(old, new)
        except (ApiError, OSError) as e:
            log.warning("The title is still in a file name (%s)", type(e).__name__)
        else:
            self._updated(search=True)
        return session_id

    def add_note(self, session_id: str, note: LateNote) -> Note:
        words = edit.clean_note(note.text, timed=note.at is not None)
        if not words:
            raise ApiError(422, "invalid", "text: There is nothing to see in it.")
        with _problems(), self._store.changing:
            path = self._store.find(session_id).resolve()
            if unfinished := self._unfinished(session_id):
                raise unfinished
            with self._locked(path, against_runs=False):
                data = path.read_bytes()
                text = edit.add_note(data.decode("utf-8"), words, note.at)
                self._write(path, data, text)
        # Beside notes from a recording that was cut off, one always has a time.
        timed = note.at is None and words not in extract_notes(edit.normalize(text))
        return Note(at=0 if timed else note.at, text=words)

    def tidy(self) -> None:
        """At the server's start: finish and clean up what was interrupted, and empty the trash."""
        output_dir = self._store.output_dir
        root = output_dir / TRANSCRIPTS_DIR
        if root.is_dir():
            try:
                with self._store.changing:
                    for folder, _, _ in os.walk(root):
                        index.finish_renames(Path(folder))
                        index.remove_leftovers(Path(folder))
            except Exception as e:
                log.warning("Interrupted changes could not be finished (%s)", type(e).__name__)
            self._updated(search=False)
        try:
            trash.clean(output_dir)
        except Exception as e:
            log.warning("The trash could not be cleaned (%s)", type(e).__name__)

    # The trash

    def delete(self, session_id: str, revision: str) -> str:
        with _problems(), self._store.changing:
            path = self._store.find(session_id)
            if unfinished := self._unfinished(session_id):
                raise unfinished
            self._refuse_job(session_id)
            index.finish_renames(path.parent, path.name)  # while there is something to compare with
            with self._locked(path, against_runs=True):
                data = self._read(path, revision)
                trash_id = trash.delete(self._store.output_dir, path, data)
        self._updated(search=True)
        return trash_id

    def restore(self, trash_id: str) -> Session:
        output_dir = self._store.output_dir
        with _problems(), self._store.changing:
            session_id = trash.restore(output_dir, trash_id).stem
        self._updated(search=True)
        return self._store.get(session_id)


def _text(path: Path) -> str:
    return path.read_bytes().decode("utf-8", errors="replace")


def _front_matter(meta: dict[str, str], change: SessionChange) -> dict[str, str | None]:
    """The keys that get another value."""
    new: dict[str, str | None] = {}
    if change.title is not None:
        title = one_line(change.title)
        if title and not INVISIBLE.sub("", title).strip():
            raise ApiError(422, "invalid", "title: There is nothing to see in it.")
        if title != meta.get("meeting", ""):
            new["meeting"] = title
    if change.participants is not None:
        names = list(dict.fromkeys(people(change.participants)))
        if names != [n for p in meta.get("participants", "").split(",") if (n := p.strip())]:
            new["participants"] = ", ".join(names)
    if change.tags is not None:
        tags = normalize_tags(change.tags)
        if len(tags) > MAX_TAGS:
            raise ApiError(422, "invalid", f"tags: At most {MAX_TAGS}.")
        shown = normalize_tags(parse_tags(meta.get("tags", "")))
        if tags != shown:
            own = normalize_tags(user_tags(meta))
            new["tags"] = format_tags(tags)
            # Those you added are yours. One from the LLM that you left there is still the LLM's.
            new_own = [t for t in tags if t in own or t not in shown]
            if new_own != own:
                new["user_tags"] = format_tags(new_own) if new_own else None
    return new


def create_router(editor: Editor) -> APIRouter:
    router = APIRouter(prefix="/api")
    errors = {404: {"model": ErrorBody}, 409: {"model": ErrorBody}}

    @router.patch("/sessions/{session_id}", responses=errors)
    def change_session(session_id: str, change: SessionChange) -> Session:
        """Change what is given and nothing else. Look at `id` in the answer: a session that is
        marked sensitive gets a file name without its title."""
        return editor.change(session_id, change)

    @router.delete("/sessions/{session_id}", responses=errors)
    def delete_session(session_id: str, revision: Annotated[str, Query(max_length=100)]) -> Deleted:
        """Move a session and its original to the trash, where it stays for 30 days."""
        return Deleted(trash_id=editor.delete(session_id, revision))

    @router.post("/trash/{trash_id}/restore", responses=errors)
    def restore_session(trash_id: str) -> Session:
        """Undo a deletion."""
        return editor.restore(trash_id)

    @router.post("/sessions/{session_id}/notes", status_code=201, responses=errors)
    def add_note(session_id: str, note: LateNote) -> Note:
        """Add a typed note to a session that isn't being recorded any more."""
        return editor.add_note(session_id, note)

    return router
