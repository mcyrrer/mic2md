"""Editing the glossary and the instructions for summaries."""

from __future__ import annotations

import hashlib
import unicodedata
from pathlib import Path

from fastapi import APIRouter

from mic2md import llm, templates
from mic2md.locks import file_lock
from mic2md.server.errors import ApiError
from mic2md.server.schemas import ErrorBody, Glossary, NewGlossary, NewTemplate, Template
from mic2md.transcriber import GLOSSARY_FILE, glossary_terms
from mic2md.writer import TRANSCRIPTS_DIR, SessionType, atomic_write

# Every term is in every prompt, which has to leave room for the transcript.
MAX_TERM = 100
MAX_TERMS_CHARS = 12_000
MAX_GLOSSARY_BYTES = 1024 * 1024
_CONFLICT = {409: {"model": ErrorBody}}


def _not_saved(e: OSError | TimeoutError) -> ApiError:
    reason = "it is being changed" if isinstance(e, TimeoutError) else e.strerror or "disk error"
    return ApiError(409, "not_saved", f"The text could not be saved ({reason}).")


class GlossaryFile:
    """``glossary.txt`` in the output folder, or the file that the server was started with, which
    is only read."""

    def __init__(self, output_dir: Path, given: Path | None = None) -> None:
        self._output_dir, self._given = output_dir, given

    @property
    def editable(self) -> bool:
        return self._given is None

    def _path(self) -> Path:
        if self._given is not None:
            return self._given
        folder = self._output_dir.resolve()
        path = (folder / GLOSSARY_FILE).resolve()
        # A link could lead to any file, and one to a session would replace it.
        inside = path.is_relative_to(folder) and not path.is_relative_to(folder / TRANSCRIPTS_DIR)
        if not inside or path == folder / "index.md":
            raise ApiError(
                409, "unusable_file", "glossary.txt is a link to a place it may not lead to."
            )
        return path

    def _read(self, path: Path) -> str:
        try:
            if not path.exists():
                return ""
            if not path.is_file():
                raise ApiError(409, "unusable_file", "The glossary is not a file.")
            with path.open("rb") as fh:
                data = fh.read(MAX_GLOSSARY_BYTES + 1)
        except OSError as e:
            reason = e.strerror or "disk error"
            raise ApiError(
                409, "unusable_file", f"The glossary can't be read ({reason})."
            ) from None
        if len(data) > MAX_GLOSSARY_BYTES:
            raise ApiError(409, "unusable_file", "The glossary is too large to show here.")
        try:
            return data.decode("utf-8")
        except UnicodeDecodeError:
            raise ApiError(409, "unusable_file", "The glossary is not UTF-8 text.") from None

    def get(self) -> Glossary:
        text = self._read(self._path())
        return Glossary(text=text, revision=_revision(text), editable=self.editable)

    def put(self, text: str, revision: str | None) -> Glossary:
        if not self.editable:
            raise ApiError(
                409,
                "locked",
                "The server was started with another glossary file. Edit that one instead.",
            )
        path = self._path()
        _check_terms(text)
        try:
            with file_lock(path, timeout=10.0):
                before = self._read(path)
                if revision is not None and revision != _revision(before):
                    raise ApiError(
                        409, "conflict", "The glossary was changed in the meantime. Read it again."
                    )
                if text != before:
                    atomic_write(path, text, sync=True)
        except (OSError, TimeoutError) as e:
            raise _not_saved(e) from None
        return self.get()


def _revision(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:32]


def _check_terms(text: str) -> None:
    if any(unicodedata.category(c) in ("Cc", "Cs") and c not in "\t\r\n" for c in text):
        raise ApiError(422, "invalid", "text: control characters are not allowed.")
    terms = glossary_terms(text)
    if any(len(term) > MAX_TERM for term in terms):
        raise ApiError(422, "invalid", f"text: a term is longer than {MAX_TERM} characters.")
    if sum(map(len, terms)) > MAX_TERMS_CHARS:
        raise ApiError(
            422, "invalid", f"text: the terms have more than {MAX_TERMS_CHARS} characters together."
        )


def _template(kind: SessionType) -> Template:
    try:
        own, problem = templates.own(kind), None
    except templates.TemplateError as e:
        own, problem = None, str(e)
    text = own or llm.summary_template(kind.value)
    return Template(text=text, builtin=own is None, problem=problem)


def create_router(glossary: GlossaryFile) -> APIRouter:
    router = APIRouter(prefix="/api")

    @router.get("/glossary", responses=_CONFLICT)
    def get_glossary() -> Glossary:
        """The glossary file with its comments; empty if there is none."""
        return glossary.get()

    @router.put("/glossary", responses=_CONFLICT)
    def put_glossary(new: NewGlossary) -> Glossary:
        """Replace the glossary. With the `revision` you read, only if nobody else changed it."""
        return glossary.put(new.text, new.revision)

    @router.get("/templates/{type}")
    def get_template(type: SessionType) -> Template:
        """Which sections a summary gets. The rest of the prompt can't be changed."""
        return _template(type)

    @router.put("/templates/{type}", responses=_CONFLICT)
    def put_template(type: SessionType, new: NewTemplate) -> Template:
        """Use your own instructions from now on, here and in the terminal."""
        try:
            templates.save(type, new.text)
        except templates.TemplateError as e:
            raise ApiError(422, "invalid", f"text: {e}") from None
        except (OSError, TimeoutError) as e:
            raise _not_saved(e) from None
        return _template(type)

    @router.delete("/templates/{type}", responses=_CONFLICT)
    def reset_template(type: SessionType) -> Template:
        """Go back to the built-in instructions, which are the answer."""
        try:
            templates.reset(type)
        except (OSError, TimeoutError) as e:
            raise _not_saved(e) from None
        return _template(type)

    return router
