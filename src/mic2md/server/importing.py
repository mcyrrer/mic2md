"""``POST /api/import``: save a text from elsewhere as a session, like ``mic2md notes``."""

from __future__ import annotations

import logging
import re
import threading
import unicodedata
from datetime import datetime
from pathlib import Path

from fastapi import APIRouter

from mic2md import index
from mic2md.llm import LANGUAGE_NAMES
from mic2md.server.errors import ApiError
from mic2md.server.schemas import ErrorBody, ImportRequest, Session
from mic2md.server.sessions import SessionStore
from mic2md.writer import (
    MAX_TAGS,
    format_tags,
    import_document,
    is_sensitive,
    merge_tags,
    normalize_tags,
    parse_tags,
    session_type,
    split_front_matter,
    user_tags,
)
from mic2md.yaml_values import read_values

DEFAULT_LANGUAGE = "en"
_MAX_SOURCE = 100
# Finding a free name and writing the file are two steps.
_lock = threading.Lock()
log = logging.getLogger("mic2md.server")


# Marks that change the reading direction, so a name can look like another: "gpj.exe" → "exe.jpg".
_DIRECTION = {
    *map(chr, (*range(0x202A, 0x202F), *range(0x2066, 0x206A))),
    "\u200e",
    "\u200f",
    "\u061c",
}


def one_line(text: str) -> str:
    """Without line breaks, control characters and direction marks."""
    return "".join(
        c for c in " ".join(text.split()) if unicodedata.category(c) != "Cc" and c not in _DIRECTION
    )


def _is_blank(text: str) -> bool:
    """Whether nothing in it shows, e.g. only zero-width spaces."""
    return all(unicodedata.category(c) in ("Cf", "Zs") for c in text)


def _file_name(source_name: str) -> str:
    """Only the name, also if a program sends a whole path."""
    return one_line(re.split(r"[/\\]", source_name)[-1])[:_MAX_SOURCE].strip()


def _when(text: str) -> datetime | None:
    """ISO 8601 as local time with a time zone; None if it isn't that, or no year for a recording
    (file names need four digits)."""
    try:
        when = datetime.fromisoformat(text.strip()).astimezone()
    except (ValueError, OverflowError, OSError):
        return None
    return when if 1900 <= when.year < 9999 else None


def import_text(output_dir: Path, request: ImportRequest) -> Path:
    """Save the text and return its file.

    Front matter at the top of the text is kept, and gives what the request leaves empty. The mark
    ``sensitive`` can be added by the request but never removed.
    """
    text = request.text.removeprefix("\ufeff").replace("\r\n", "\n").replace("\r", "\n")
    meta, body = split_front_matter(text)
    meta = read_values(meta)
    if not body.strip("\ufeff \t\n"):
        raise ApiError(422, "invalid", "text: There is no text.")
    if request.started.strip():
        if (when := _when(request.started)) is None:
            raise ApiError(422, "invalid", "started: Use ISO 8601, e.g. 2026-09-23T20:15.")
    elif not meta.get("date"):
        when = datetime.now().astimezone()
    elif (when := _when(meta["date"])) is None:  # saying "now" instead would be a lie
        raise ApiError(
            422,
            "invalid_date",
            "The date in the text's front matter can't be read. Give the date in `started`, or "
            "write it as ISO 8601, e.g. 2026-09-23T20:15.",
        )
    title = one_line(request.title)
    if title and _is_blank(title):
        raise ApiError(422, "invalid", "title: There is nothing to see in it.")
    language = request.language.strip().lower() or meta.get("language", "")
    if language not in LANGUAGE_NAMES:
        if request.language:
            raise ApiError(422, "invalid", f"language: Use {' or '.join(LANGUAGE_NAMES)}.")
        language = DEFAULT_LANGUAGE
    own = normalize_tags(request.tags)
    if len(own) > MAX_TAGS:
        raise ApiError(422, "invalid", f"tags: At most {MAX_TAGS}.")
    people = [
        p for name in request.participants for part in name.split(",") if (p := one_line(part))
    ]
    source = _file_name(request.source_name)
    front = {
        **meta,
        "date": when.isoformat(timespec="seconds"),
        "language": language,
        "type": (request.type or session_type(meta)).value,
        "meeting": title or meta.get("meeting", ""),
        "participants": ", ".join(people) or meta.get("participants", ""),
        "source": f"imported ({source})" if source else "imported",
    }
    if request.sensitive and not is_sensitive(meta):
        front["sensitive"] = "true"
    if own:
        own = merge_tags(own, user_tags(meta))
        front["user_tags"] = format_tags(own)
        front["tags"] = format_tags(merge_tags(own, parse_tags(meta.get("tags", ""))))
    with _lock:
        path = import_document(output_dir, when, front, body)
        try:
            index.update(output_dir)
        except OSError as e:  # the session is saved; index.md can be rebuilt
            log.warning("Could not update index.md (%s)", type(e).__name__)
    return path


def create_router(store: SessionStore) -> APIRouter:
    router = APIRouter(prefix="/api")

    @router.post(
        "/import", status_code=201, responses={409: {"model": ErrorBody}, 413: {"model": ErrorBody}}
    )
    def import_session(request: ImportRequest) -> Session:
        """Save a text from elsewhere as a session, as it is: no LLM. What you leave empty is taken
        from front matter at the top of the text, else today, `en`, `meeting`."""
        path = import_text(store.output_dir, request)
        return store.get(path.name.removesuffix(".md"))

    return router
