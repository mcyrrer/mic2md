"""``GET /api/search``: the full-text index, with the list's filters."""

from __future__ import annotations

import unicodedata
from datetime import date
from typing import Annotated, Literal

from fastapi import APIRouter, Query

from mic2md.search import Busy, SearchIndex
from mic2md.server.errors import ApiError
from mic2md.server.schemas import ErrorBody, Indexing, SearchHit, SearchItem, SearchResult
from mic2md.server.sessions import SessionStore, without_details
from mic2md.writer import SessionType, normalize_tag

MAX_QUERY = 200


def _fold(text: str) -> str:
    return unicodedata.normalize("NFC", text).casefold().strip()


def create_router(store: SessionStore, index: SearchIndex) -> APIRouter:
    router = APIRouter(prefix="/api")

    @router.get("/search", responses={503: {"model": ErrorBody}})
    def search(
        q: Annotated[str, Query(max_length=MAX_QUERY)] = "",
        type: SessionType | Literal[""] = "",
        tag: Annotated[str, Query(max_length=200)] = "",
        person: Annotated[str, Query(max_length=200)] = "",
        from_: Annotated[date | Literal[""], Query(alias="from")] = "",
        to: date | Literal[""] = "",
        limit: Annotated[int, Query(ge=1, le=100)] = 20,
        offset: Annotated[int, Query(ge=0, le=1_000_000)] = 0,
    ) -> SearchResult:
        """Sessions with every word of ``q``, most relevant first, and the best places in each.

        A sensitive session is found by its text, but not by tag or person, and has no ``hits``:
        its text is only shown in the session itself. While `indexing` is set, the index is being
        built and sessions are missing."""
        try:
            with index.slot():
                return answer(q, type, tag, person, from_, to, limit, offset)
        except Busy:
            raise ApiError(503, "busy", "The search is busy. Try again in a moment.") from None

    def answer(q, type, tag, person, from_, to, limit, offset) -> SearchResult:
        wanted, who = normalize_tag(tag), _fold(person)
        sessions = {
            path: item
            for path, item in store.by_path().items()
            if (not type or item.type is type)
            and (not tag or wanted in item.tags)
            and (not who or any(who in _fold(p) for p in item.participants))
            and (not from_ or item.started[:10] >= from_.isoformat())
            and (not to or item.started[:10] <= to.isoformat())
        }
        found = index.search(q, list(sessions), limit, offset)
        items = []
        for f in found.items:
            # The file may have been marked since it was listed.
            item = without_details(sessions[f.path]) if f.sensitive else sessions[f.path]
            hits = [] if item.sensitive else [SearchHit(**vars(h)) for h in f.hits]
            items.append(SearchItem(session=item, hits=hits))
        left = found.indexing and Indexing(**vars(found.indexing))
        return SearchResult(total=found.total, items=items, indexing=left)

    return router
