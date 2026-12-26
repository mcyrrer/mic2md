"""Full-text search in the session files, with SQLite FTS5.

The database is a cache: it can always be deleted and is then rebuilt from the files. It holds the
text of every session, so it lives in a private folder outside the output folder
(``settings.search_dir``). If it can't be used there, the index is built in memory instead.

A search never waits for a long build. It takes in a few changed files itself; a thread does
the rest in small batches (:meth:`SearchIndex.start`), and until then answers come from what is
there, with how far it has got. Writers hold the file lock of ``_locked`` alone, readers share it,
and nothing is parsed while it is held.
"""

from __future__ import annotations

import contextlib
import fcntl
import hashlib
import json
import logging
import os
import re
import sqlite3
import stat
import threading
import time
import unicodedata
from bisect import bisect_right
from collections.abc import Callable, Iterable, Iterator, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import NamedTuple, TypeVar
from urllib.parse import quote

from mic2md import actions, index, settings
from mic2md.content import decode, original_text
from mic2md.transcriber import split_uncertain
from mic2md.writer import (
    TRANSCRIPTS_DIR,
    extract_notes,
    extract_summary,
    is_sensitive,
    raw_path,
    readable_body,
    split_front_matter,
)

T = TypeVar("T")
SCHEMA = 3  # raise it when the tables or what is put in them change
# The columns, with how much a word there counts. In this order in ``docs``.
FIELDS = {
    "title": 10.0,
    "participants": 5.0,
    "summary": 3.0,
    "actions": 3.0,  # and decisions
    "notes": 3.0,
    "body": 1.0,
    "original": 0.5,  # mostly says the same as the polished text
}
MAX_HITS = 5  # per session
MAX_HITS_PER_FIELD = 3
BEFORE, MATCH, AFTER = 60, 100, 100  # characters, at most
MIN_PREFIX, MIN_LAST_PREFIX = 3, 2  # letters a word needs to also match longer ones
MAX_FILE = 5_000_000  # bytes; the rest of a longer file isn't searchable
MAX_SEARCHES = 3  # at the same time, one of them mostly waiting for the others
_MAX_SPANS = 500  # matches looked at per field
_MAX_SPANS_PER_LINE = 30
_MAX_LOOKS = 200_000  # places looked at per search
_FEW_FILES, _FEW_BYTES = 20, 1_000_000  # changes that a search takes in itself
_BIG = 200_000  # bytes; such files are indexed last, and given up after _MAX_TRIES
_MAX_TRIES = 3
_BATCH, _BATCH_S = 50, 0.5  # files, or seconds of reading them, per commit
_LOCK_WAIT_S = 3.0
_SEARCH_WAIT_S = 0.3
_RETRY_DISK_S = 60.0
_RETRY_S = 30.0
_RETRY_FILE_S = 60.0
_PURGE_DELAY_S = 5.0  # several sessions are often deleted in a row
# From this version FTS5 can remove a deleted text's words from the file at once.
_FTS_SECURE_DELETE = sqlite3.sqlite_version_info >= (3, 42)
_CONTROL = {c: " " for c in [*range(32), 127] if c != 10}
_WORD = re.compile(r"[^\W_]+")
_NOT_WORD = re.compile(r"[\W_]")
_TIME = r"([0-9]{1,3}):([0-9]{2}):([0-9]{2})"
_STAMPED = re.compile(rf"\A\[{_TIME}\] ?")
_HEADING = re.compile(r"\A {0,3}#{1,6}\s")
_END_TIME = re.compile(rf"\({_TIME}\)\Z")
log = logging.getLogger("mic2md.search")


@dataclass(frozen=True)
class Hit:
    at: int | None  # the nearest time before it, in seconds
    field: str
    before: str
    match: str
    after: str


@dataclass(frozen=True)
class Found:
    path: str
    hits: list[Hit]  # empty for a sensitive session
    sensitive: bool = False


@dataclass(frozen=True)
class Progress:
    done: int
    total: int


@dataclass(frozen=True)
class Result:
    total: int
    items: list[Found]
    indexing: Progress | None = None  # set while sessions are missing or outdated in the index


class Busy(Exception):
    """Too many searches at once."""


# --- what is indexed ---


def _clean(text: str) -> str:
    """NFC, so "å" typed in either form is the same letter, and without control characters."""
    return unicodedata.normalize("NFC", text).translate(_CONTROL)


def _seconds(parts: Sequence[str]) -> int:
    hours, minutes, seconds = parts
    return int(hours) * 3600 + int(minutes) * 60 + int(seconds)


_MARKUP = [
    (re.compile(r"\A\s*(?:>\s?|#{1,6}\s+|[-*+]\s+|\d{1,9}[.)]\s+|\[[ xX]\]\s+)*"), ""),
    (re.compile(r"!?\[([^\[\]]{1,2000})\]\([^\s()]{0,2000}\)"), r"\1"),
    (re.compile(r"(?<!\\)(?:\*{1,3}(?=\S)|(?<=\S)\*{1,3}|`+|~~)"), ""),
    (re.compile(r"\\(?=[!-/:-@\[-`{-~])"), ""),
]
_TABLE_RULE = re.compile(r"\A(?=[^-]*-)[\s|:-]+\Z")
_MAY_HAVE_MARKUP = re.compile(r"[*`~\\\[|]|\A\s*(?:[-+>#]|\d)")  # most lines don't


def _plain_line(line: str) -> str:
    """A line of Markdown as text to show in a list. Only cosmetic, so not a real parser."""
    if not _MAY_HAVE_MARKUP.search(line):
        return line.strip()
    if _TABLE_RULE.match(line):
        return ""
    if line.lstrip().startswith("|"):
        line = " · ".join(c for cell in line.split("|") if (c := cell.strip()))
    for pattern, replacement in _MARKUP:
        line = pattern.sub(replacement, line)
    return line.strip()


Places = list[tuple[int, int | None]]  # (where in the text it starts, seconds)


def _markdown_text(text: str) -> tuple[str, Places]:
    """Plain text, and the times in its section headings, "## Budget (00:09:20)"."""
    lines, places, length = [], [], 0
    for line in text.split("\n"):
        if _HEADING.match(line):
            line = line.rstrip(" \t#")
            if m := _END_TIME.search(line, max(0, len(line) - 11)):
                places.append((length, _seconds(m.groups())))
                line = line[: m.start()]
        if line := _plain_line(line):
            lines.append(line)
            length += len(line) + 1
    return "\n".join(lines), places


def _stamped_text(lines: list[str]) -> tuple[str, Places]:
    """The lines without their "[00:09:20]", and those times."""
    texts, places, length = [], [], 0
    for line in lines:
        line = line.strip()
        if m := _STAMPED.match(line):
            places.append((length, _seconds(m.groups())))
            line = line[m.end() :]
        if line:
            texts.append(line)
            length += len(line) + 1
    return "\n".join(texts), places


def _actions_text(text: str) -> tuple[str, Places]:
    """A line for every action, with its owner, and every decision."""
    lines, places, length = [], [], 0
    for found in actions.read(text):
        for item, _, _ in found:
            line = _plain_line(_clean(item.text)) + (f" ({_clean(item.owner)})" * bool(item.owner))
            places.append((length, item.at))
            lines.append(line)
            length += len(line) + 1
    return "\n".join(lines), places


@dataclass(frozen=True)
class _Doc:
    texts: tuple[str, ...] = ("",) * len(FIELDS)
    places: tuple[Places, ...] = ([],) * len(FIELDS)
    sensitive: bool = True


def _document(output_dir: Path, path: Path, text: str) -> _Doc:
    meta = split_front_matter(text)[0]
    said = original_text(output_dir, path, text, MAX_FILE)
    # A session that was never polished only has the original.
    body = readable_body(text) if meta.get("llm_model") or said is None else ""
    said = _clean(split_uncertain(said or "")[0])
    parts = [
        (_clean(meta.get("meeting", "")), []),
        (_clean(meta.get("participants", "")), []),
        (_markdown_text(_clean(extract_summary(text) or ""))[0], []),
        _actions_text(text),
        _stamped_text([_clean(note) for note in extract_notes(text)]),
        _markdown_text(_clean(body)),
        _stamped_text(said.split("\n")),
    ]
    texts, places = zip(*parts, strict=True)
    return _Doc(texts, places, is_sensitive(meta))


class _File(NamedTuple):
    path: Path
    version: str  # changes when the file or its original does
    size: int


def _scan(output_dir: Path) -> dict[str, _File]:
    """Every session file by its path below ``transcripts/``. The same files as ``index.collect``,
    but without opening them."""
    root = output_dir / TRANSCRIPTS_DIR
    found = {}
    folders = [""]
    while folders:
        folder = folders.pop()
        try:
            with os.scandir(root / folder) as listing:
                entries = {e.name: e for e in listing}
        except OSError:  # missing, unreadable, or removed while we look
            continue
        for name, entry in entries.items():
            with contextlib.suppress(OSError):
                if entry.is_dir(follow_symlinks=False):
                    if index.is_text(name):
                        folders.append(f"{folder}{name}/")
                    continue
                if not index._SESSION_NAME.match(name) or not entry.is_file():
                    continue
                path = Path(entry.path)
                if entry.is_symlink() and not index._is_session(path, root):
                    continue
                own, raw = _version(entry), _version(entries.get(raw_path(path).name))
                found[folder + name] = _File(path, f"{own[0]}|{raw[0]}", own[1] + raw[1])
    return found


def _version(entry: os.DirEntry | None) -> tuple[str, int]:
    """(version, size). A program can set the time back; ctime and the inode still change."""
    try:
        info = entry.stat() if entry else None
    except OSError:
        info = None
    if info is None:
        return "", 0
    version = f"{info.st_mtime_ns},{info.st_ctime_ns},{info.st_size},{info.st_ino}"
    return version, info.st_size


def _read(output_dir: Path, path: Path) -> _Doc | None:
    """What to index of a file; None if it was just removed. Raises OSError if it can't be read."""
    try:
        with path.open("rb") as fh:
            text = decode(fh.read(MAX_FILE))
        return _document(output_dir, path, text)
    except FileNotFoundError:
        return None
    except OSError:
        raise
    except Exception as e:  # one odd file must not stop the search in the others
        log.error("Could not index %s (%s)", path.name, type(e).__name__)
        return _Doc()  # until the file changes


# --- the query ---


@dataclass(frozen=True)
class _Term:
    """One searched word. With signs in it, "q4-budget", it is several in a row."""

    quoted: str  # as FTS5 wants it
    first: str
    pattern: re.Pattern[str]  # from where ``first`` was found
    key: str


def _terms(query: str) -> list[_Term]:
    """What to look for. Every word is quoted, so nothing in it is FTS5 syntax. The beginning of a
    longer word is enough, since Swedish puts endings on words and the last one is probably still
    being typed. Signs without a letter or digit, e.g. "-", say nothing.
    """
    typed = [w for w in _clean(query).split() if _WORD.search(w)]
    terms: dict[str, _Term] = {}
    for n, word in enumerate(typed, 1):
        parts = _WORD.findall(_lower(word))
        prefix = len(parts[-1]) >= (MIN_LAST_PREFIX if n == len(typed) else MIN_PREFIX)
        key = " ".join(parts)
        if key in terms and not prefix:
            continue
        quoted = '"' + word.replace('"', '""') + '"' + "*" * prefix
        end = r"[^\W_]*" if prefix else r"(?![^\W_])"
        pattern = re.compile(r"[\W_]{1,200}".join(parts) + end)
        terms[key] = _Term(quoted, parts[0], pattern, key)
    return list(terms.values())


def _lower(text: str) -> str:
    """Lower case with every character in its place ("İ" is the only one that becomes two)."""
    return text.replace("İ", "I").lower()


# --- hits ---


@dataclass(frozen=True)
class _Candidate:
    hit: Hit
    words: frozenset[str]
    order: tuple[int, int]  # field, place in it


Span = tuple[int, int, str]  # start, end, the searched word


class _Looks:
    """How much more a search may look at. A text made for it could otherwise keep it busy."""

    def __init__(self) -> None:
        self.left = _MAX_LOOKS


def _spans(text: str, terms: list[_Term], looks: _Looks) -> list[Span]:
    """Where the words are in the text, in order. FTS5's own ``highlight()`` takes quadratic time
    on a text with many matches."""
    lower = _lower(text)
    enough = max(20, _MAX_SPANS // len(terms))  # of each, so a common word doesn't hide the others
    spans = []
    for term in terms:
        position, count = 0, 0
        while count < enough and looks.left > 0:
            looks.left -= 1
            if (position := lower.find(term.first, position)) < 0:
                break
            starts_word = not position or not lower[position - 1].isalnum()
            if starts_word and (m := term.pattern.match(lower, position)):
                spans.append((position, m.end(), term.key))
                count += 1
                position = m.end()
            elif gap := _NOT_WORD.search(lower, position):
                position = gap.start()  # this word isn't it
            else:
                break
    spans.sort()
    return spans[:_MAX_SPANS] if len(terms) == 1 else spans


def _clip_before(text: str) -> str:
    if len(text) <= BEFORE:
        return text
    text = text[-BEFORE:]
    return "…" + (text.partition(" ")[2] or text)


def _clip_after(text: str) -> str:
    if len(text) <= AFTER:
        return text
    text = text[:AFTER]
    return (text.rpartition(" ")[0] or text) + "…"


def _candidates(
    field_no: int, field: str, text: str, places: Places, found: list[Span]
) -> Iterator[_Candidate]:
    """At most one hit per line."""
    by_line: dict[int, list[Span]] = {}
    line_start, line_end = 0, -1
    for span in found:
        start = span[0]
        if start > line_end:
            line_start = text.rfind("\n", 0, start) + 1
            line_end = text.find("\n", start)
            line_end = len(text) if line_end < 0 else line_end
        spans = by_line.setdefault(line_start, [])
        if len(spans) < _MAX_SPANS_PER_LINE:
            spans.append(span)
    starts = [p[0] for p in places]
    for line_start, spans in by_line.items():
        # Start where most of the searched words fit in what is shown.
        def shown(first: int, spans=spans) -> int:
            return len({w for s, e, w in spans[first:] if e <= spans[first][0] + AFTER})

        first = max(range(len(spans)), key=lambda i: (shown(i), -i))
        start, end, _ = spans[first]
        for next_start, next_end, _ in spans[first + 1 :]:
            between = text[end:next_start]
            if len(between) > 3 or _WORD.search(between) or next_end - start > MATCH:
                break
            end = max(end, next_end)
        end = min(end, start + MATCH)
        line_end = text.find("\n", end)
        after = text[end : line_end if line_end >= 0 else len(text)]
        place = bisect_right(starts, line_start) - 1
        yield _Candidate(
            Hit(
                places[place][1] if place >= 0 else None,
                field,
                _clip_before(text[line_start:start]),
                text[start:end],
                _clip_after(after),
            ),
            frozenset(w for _, _, w in spans),
            (field_no, line_start),
        )


def _hits(
    texts: Sequence[str], places: list[Places], terms: list[_Term], looks: _Looks
) -> list[Hit]:
    """The best few places in a session: those with most of the words, and together all of them."""
    found = [
        c
        for n, (field, text) in enumerate(zip(FIELDS, texts, strict=True))
        for c in _candidates(n, field, text, places[n], _spans(text, terms, looks))
    ]
    # The original usually says the same as the polished text. Leave out its hits in a section
    # whose polished text has the same words.
    everywhere: set[str] = set()
    times = sorted(seconds for _, seconds in places[list(FIELDS).index("body")])
    polished: dict[int, set[str]] = {}

    def section(hit: Hit) -> int:
        return 0 if hit.at is None else bisect_right(times, hit.at)

    for c in found:
        if c.hit.field == "body":
            polished.setdefault(section(c.hit), set()).update(c.words)
            everywhere |= c.words

    def is_repeat(c: _Candidate) -> bool:
        if c.hit.field != "original":
            return False
        if c.hit.at is None:  # no telling which section
            return c.words <= everywhere
        return c.words <= polished.get(section(c.hit), set())

    left = sorted((c for c in found if not is_repeat(c)), key=lambda c: (-len(c.words), *c.order))
    hits, seen, per_field = [], set(), dict.fromkeys(FIELDS, 0)
    while left and len(hits) < MAX_HITS:
        best = max(left, key=lambda c: len(c.words - seen))  # the first of equals
        field = best.hit.field
        per_field[field] += 1
        full = per_field[field] == MAX_HITS_PER_FIELD
        left = [c for c in left if c is not best and not (full and c.hit.field == field)]
        seen |= best.words
        hits.append(best.hit)
    return hits


# --- the database ---


class _Unusable(Exception):
    """The database on disk can't be used now; the reason is in the message."""


class _Locked(_Unusable):
    """Another program holds the file lock. That passes."""


class _Missing(Exception):
    """There is no database yet."""


_NOT_DAMAGED = {
    sqlite3.SQLITE_BUSY,
    sqlite3.SQLITE_LOCKED,
    sqlite3.SQLITE_READONLY,
    sqlite3.SQLITE_CANTOPEN,
    sqlite3.SQLITE_PERM,
    sqlite3.SQLITE_FULL,
    sqlite3.SQLITE_NOMEM,
}


def _code(e: BaseException) -> int:
    return getattr(e, "sqlite_errorcode", 0) & 0xFF


def _is_passing(e: BaseException) -> bool:
    return isinstance(e, _Locked) or _code(e) in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED)


def database_path(output_dir: Path) -> Path:
    """The database for this output folder; the name doesn't tell which folder that is."""
    name = hashlib.sha256(os.fsencode(output_dir.resolve())).hexdigest()[:32]
    return settings.search_dir() / f"{name}.sqlite3"


@contextlib.contextmanager
def _locked(db: Path, wait: float | None = None, *, shared: bool = False) -> Iterator[None]:
    """Hold the file lock beside the database: alone to write, replace or delete it, or together
    with others to read. SQLite's own locks go with the file, so they don't cover deleting it."""
    fd = os.open(
        db.with_suffix(".lock"), os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600
    )
    try:
        give_up = time.monotonic() + (_LOCK_WAIT_S if wait is None else wait)
        while True:
            try:
                fcntl.flock(fd, (fcntl.LOCK_SH if shared else fcntl.LOCK_EX) | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if time.monotonic() > give_up:
                    raise _Locked("another program is using it") from None
                time.sleep(0.01)
        yield
    finally:
        os.close(fd)


def _copy_path(db: Path) -> Path:
    """Where :meth:`_Disk.purge` builds the database's replacement."""
    return db.with_name(db.name + ".new")


def _files_of(db: Path) -> list[Path]:
    return [p.with_name(p.name + end) for p in (db, _copy_path(db)) for end in ("", "-journal")]


def _delete(db: Path) -> None:
    for path in _files_of(db):
        path.unlink(missing_ok=True)


def clear(output_dir: Path) -> bool:
    """Delete the database for this output folder; False if there was none. The next search
    builds a new one. Raises OSError if it can't be deleted, also when it stays in use."""
    db = database_path(output_dir)
    if not any(os.path.lexists(p) for p in _files_of(db)):
        return False
    try:
        with _locked(db):
            _delete(db)
    except _Locked:
        raise OSError(
            "Another program is using it. Stop `mic2md web`, then run this again."
        ) from None
    return True


def _private_folder(output_dir: Path) -> None:
    folder = settings.search_dir()
    if folder.resolve().is_relative_to(output_dir.resolve()):
        raise _Unusable("the cache folder is inside the output folder")
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    info = folder.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.geteuid():
        raise _Unusable("the cache folder is not a folder that you own")
    if stat.S_IMODE(info.st_mode) & 0o077:
        folder.chmod(0o700)


def _connect(db: Path, mode: str) -> sqlite3.Connection:
    """``mode``: ro, rw or rwc, where only the last one creates the file."""
    if mode != "ro":
        # Created here, so it is private from the start. SQLite gives its journal the same mode.
        create = os.O_CREAT if mode == "rwc" else 0
        fd = os.open(db, os.O_RDWR | create | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
        try:
            if stat.S_IMODE(os.fstat(fd).st_mode) & 0o077:
                os.fchmod(fd, 0o600)
        finally:
            os.close(fd)
        mode = "rw"
    uri = f"file:{quote(os.fsencode(db))}?mode={mode}"
    connection = sqlite3.connect(uri, uri=True, timeout=1.0, isolation_level=None)
    connection.execute("PRAGMA temp_store=MEMORY")
    return connection


@contextlib.contextmanager
def _transaction(db: sqlite3.Connection) -> Iterator[None]:
    db.execute("BEGIN IMMEDIATE")
    try:
        yield
        db.execute("COMMIT")
    except BaseException:
        with contextlib.suppress(sqlite3.Error):
            db.execute("ROLLBACK")
        raise


def _check_schema(db: sqlite3.Connection) -> bool:
    """Whether the tables are there. Raises sqlite3.DatabaseError if there are others."""
    version = db.execute("PRAGMA user_version").fetchone()[0]
    if version == SCHEMA:
        return True
    if version or db.execute("SELECT count(*) FROM sqlite_master").fetchone()[0]:
        raise sqlite3.DatabaseError("made by another version")
    return False


def _prepare(db: sqlite3.Connection) -> None:
    """Make ready for writing."""
    db.execute("PRAGMA secure_delete=ON")  # deleted text is overwritten in the file
    if _check_schema(db):
        return
    with _transaction(db):
        db.execute(
            "CREATE TABLE files (id INTEGER PRIMARY KEY, path TEXT UNIQUE NOT NULL, "
            "version TEXT NOT NULL, sensitive INTEGER NOT NULL, places TEXT NOT NULL)"
        )
        # Big files that are being read, see SearchIndex._batches.
        db.execute("CREATE TABLE trying (path TEXT PRIMARY KEY, version TEXT, tries INTEGER)")
        db.execute("CREATE TABLE todo (job TEXT PRIMARY KEY)")
        # remove_diacritics 0: "ö" is a letter of its own, not an "o" with dots.
        db.execute(
            f"CREATE VIRTUAL TABLE docs USING fts5({', '.join(FIELDS)}, "
            "tokenize='unicode61 remove_diacritics 0')"
        )
        if _FTS_SECURE_DELETE:
            db.execute("INSERT INTO docs(docs, rank) VALUES ('secure-delete', 1)")
        db.execute(f"PRAGMA user_version={SCHEMA}")


Row = tuple[int, str, bool]  # id, version, sensitive


def _indexed(db: sqlite3.Connection) -> dict[str, Row]:
    rows = db.execute("SELECT path, id, version, sensitive FROM files")
    return {path: (n, version, bool(sensitive)) for path, n, version, sensitive in rows}


Read = tuple[str, str, _Doc]  # path below transcripts/, version, contents


def _store(db: sqlite3.Connection, docs: Iterable[Read], gone: Iterable[str] = ()) -> None:
    """Put these files in the index, and take out those that are gone."""
    purge = False

    def remove(name: str) -> tuple[str, bool] | None:
        row = db.execute(
            "SELECT id, version, sensitive FROM files WHERE path = ?", (name,)
        ).fetchone()
        if row is None:
            return None
        db.execute("DELETE FROM docs WHERE rowid = ?", row[:1])
        db.execute("DELETE FROM files WHERE id = ?", row[:1])
        return row[1], bool(row[2])

    for name in gone:
        purge |= remove(name) is not None
    for name, version, doc in docs:
        before = remove(name)
        purge |= before is not None and (doc.sensitive > before[1] or not _FTS_SECURE_DELETE)
        db.execute("DELETE FROM trying WHERE path = ?", (name,))
        n = db.execute(
            "INSERT INTO files (path, version, sensitive, places) VALUES (?, ?, ?, ?)",
            (name, version, doc.sensitive, json.dumps(doc.places)),
        ).lastrowid
        db.execute(
            f"INSERT INTO docs (rowid, {', '.join(FIELDS)}) VALUES (?{', ?' * len(FIELDS)})",
            (n, *doc.texts),
        )
    if purge:
        db.execute("INSERT OR IGNORE INTO todo VALUES ('purge')")


class _Disk:
    """The database in the cache folder. Each use opens it, since another process may delete it."""

    def __init__(self, output_dir: Path) -> None:
        self.output_dir = output_dir
        self.path = database_path(output_dir)

    def read(self, work: Callable[[sqlite3.Connection], T]) -> T:
        """Raises :class:`_Missing` when there is nothing to read."""
        for last_try in (False, True):
            if not self.path.is_file():
                raise _Missing
            _private_folder(self.output_dir)
            try:
                with contextlib.ExitStack() as stack:
                    try:
                        stack.enter_context(_locked(self.path, _SEARCH_WAIT_S, shared=True))
                        mode = "rw"  # may have to finish what a stopped process began
                    except _Locked:
                        mode = "ro"  # someone keeps it for long; what is saved can still be read
                    connection = stack.enter_context(contextlib.closing(_connect(self.path, mode)))
                    if not _check_schema(connection):
                        raise _Missing
                    return work(connection)
            except FileNotFoundError:
                raise _Missing from None
            except sqlite3.Error as e:
                if mode == "ro":
                    raise _Locked("another program is using it") from None
                if last_try or _code(e) in _NOT_DAMAGED:
                    raise
                self._drop_damaged()
        raise AssertionError("unreachable")

    def write(self, work: Callable[[sqlite3.Connection], T], wait: float | None = None) -> T:
        _private_folder(self.output_dir)
        for last_try in (False, True):
            try:
                with (
                    _locked(self.path, wait),
                    contextlib.closing(_connect(self.path, "rwc")) as connection,
                ):
                    _prepare(connection)
                    with _transaction(connection):
                        return work(connection)
            except sqlite3.Error as e:
                if last_try or _code(e) in _NOT_DAMAGED:
                    raise
                self._drop_damaged()
        raise AssertionError("unreachable")

    def _drop_damaged(self) -> None:
        log.warning("The search index was damaged or from another version; building a new one")
        with _locked(self.path):
            _delete(self.path)

    def purge(self, stop: threading.Event) -> None:
        """If sessions were deleted: build the database again without what is left of them.

        ``secure_delete`` and FTS5's ``secure-delete`` leave a few single words of deleted texts,
        also after ``optimize``. The new file is filled from the old one in small steps beside it,
        and searches go on.
        """

        def is_due(db: sqlite3.Connection) -> bool:
            return db.execute("SELECT count(*) FROM todo").fetchone()[0] > 0

        with contextlib.suppress(_Missing):
            if not self.read(is_due):
                return
            copy = _copy_path(self.path)
            with _locked(self.path):
                for leftover in _files_of(self.path)[2:]:
                    leftover.unlink(missing_ok=True)
                with contextlib.closing(_connect(copy, "rwc")) as new:
                    _prepare(new)
            last = 0
            while not stop.is_set():
                rows = self.read(lambda db, last=last: _rows_after(db, last))
                if not rows:
                    break
                last = rows[-1][0]
                try:
                    with contextlib.closing(_connect(copy, "rw")) as new:
                        _prepare(new)
                        with _transaction(new):
                            _insert_rows(new, rows)
                except (FileNotFoundError, sqlite3.Error) as e:
                    raise _Locked("another program is replacing it, too") from e
            else:
                return
            with _locked(self.path):
                if not copy.is_file():
                    return
                with contextlib.closing(_connect(self.path, "rw")) as old:
                    now = _indexed(old)
                with contextlib.closing(_connect(copy, "rw")) as new:
                    _prepare(new)
                    # What was deleted meanwhile is taken out by the next update, and then this
                    # runs again. What was added is indexed again.
                    if set(_indexed(new)) - set(now):
                        new.execute("INSERT OR IGNORE INTO todo VALUES ('purge')")
                self.path.with_name(self.path.name + "-journal").unlink(missing_ok=True)
                copy.replace(self.path)


def _rows_after(db: sqlite3.Connection, last: int) -> list[tuple]:
    return db.execute(
        f"SELECT id, path, version, sensitive, places, {', '.join(FIELDS)} "
        "FROM files JOIN docs ON docs.rowid = files.id WHERE id > ? ORDER BY id LIMIT ?",
        (last, _BATCH),
    ).fetchall()


def _insert_rows(db: sqlite3.Connection, rows: list[tuple]) -> None:
    db.executemany("INSERT INTO files VALUES (?, ?, ?, ?, ?)", [r[:5] for r in rows])
    db.executemany(
        f"INSERT INTO docs (rowid, {', '.join(FIELDS)}) VALUES (?{', ?' * len(FIELDS)})",
        [(r[0], *r[5:]) for r in rows],
    )


class _Memory:
    """Instead of the disk, for as long as the server runs."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._db = sqlite3.connect(":memory:", isolation_level=None, check_same_thread=False)
        _prepare(self._db)

    def read(self, work: Callable[[sqlite3.Connection], T]) -> T:
        with self._lock:
            return work(self._db)

    def write(self, work: Callable[[sqlite3.Connection], T], wait: float | None = None) -> T:
        with self._lock, _transaction(self._db):
            return work(self._db)

    def purge(self, stop: threading.Event) -> None:
        pass


class SearchIndex:
    """Search in the sessions of one output folder. Safe to use from several threads."""

    def __init__(self, output_dir: Path) -> None:
        self.output_dir = output_dir
        self._disk = _Disk(output_dir)
        self._memory: _Memory | None = None
        self._disk_from = 0.0  # don't try the disk before this time
        self._lock = threading.Lock()  # for the fields here; never held while working
        # Files that couldn't be read: until when they count as gone. Not saved, since the reason,
        # e.g. macOS's folder permissions, can end without a change in the file.
        self._unreadable: dict[str, tuple[str, float]] = {}
        self._slots = threading.BoundedSemaphore(MAX_SEARCHES)
        self._thread: threading.Thread | None = None
        self._wake, self._stop = threading.Event(), threading.Event()

    # --- in the background ---

    def start(self) -> None:
        """Bring the index up to date in a thread of its own, now and when something needs it."""
        with self._lock:
            if self._stop.is_set() or self._thread is not None:
                return
            # daemon: a second Ctrl+C doesn't wait for it. SQLite undoes a half batch.
            self._thread = threading.Thread(target=self._work, name="search index", daemon=True)
            self._thread.start()

    def stop(self, wait: float = 2.0) -> None:
        """End the thread; it stops after the file it is reading. The next start goes on there."""
        with self._lock:
            self._stop.set()
            thread = self._thread
        self._wake.set()
        if thread is not None:
            thread.join(wait)

    def _wake_up(self) -> None:
        self._wake.set()
        self.start()

    def _work(self) -> None:
        while not self._stop.is_set():
            self._wake.clear()
            again: float | None = None
            try:
                self._update(self._stop)
                if not self._wake.wait(_PURGE_DELAY_S):
                    self._update(self._stop)
                    self._backend().purge(self._stop)
            except Exception as e:  # tried again; a search says what is missing
                log.warning("The search index could not be updated (%s)", type(e).__name__)
                again = _RETRY_S
            self._wake.wait(again)

    # --- which database ---

    def _backend(self) -> _Disk | _Memory:
        with self._lock:
            if self._memory is not None and time.monotonic() < self._disk_from:
                return self._memory
            return self._disk

    def _use_memory(self, e: Exception) -> _Memory:
        with self._lock:
            self._disk_from = time.monotonic() + _RETRY_DISK_S
            why = str(e) if isinstance(e, _Unusable) else type(e).__name__
            log.warning("Can't use the search index on disk (%s); using memory", why)
            if self._memory is None:
                self._memory = _Memory()
            return self._memory

    def _run(self, work: Callable[[_Disk | _Memory], T]) -> T:
        """``work`` with the database on disk, or in memory when that can't be used."""
        backend = self._backend()
        if isinstance(backend, _Memory):
            return work(backend)
        try:
            result = work(backend)
        except (OSError, sqlite3.Error, _Unusable) as e:
            if _is_passing(e):  # no reason to build it all again
                raise
            return work(self._use_memory(e))
        with self._lock:
            self._memory = None
        return result

    # --- following the files ---

    def _changes(self, backend: _Disk | _Memory) -> tuple[dict[str, _File], list[str], list[str]]:
        """(every file, those to read, those in the index that are gone)."""
        now, unreadable = time.monotonic(), self._unreadable
        files = {
            name: file
            for name, file in _scan(self.output_dir).items()
            if not ((bad := unreadable.get(name)) and bad[0] == file.version and now < bad[1])
        }
        try:
            indexed = backend.read(_indexed)
        except _Missing:
            indexed = {}
        changed = [p for p, f in files.items() if p not in indexed or indexed[p][1] != f.version]
        return files, changed, [p for p in indexed if p not in files]

    def _read_file(self, name: str, file: _File) -> Read | None:
        try:
            doc = _read(self.output_dir, file.path)
        except OSError as e:
            log.warning("Could not read %s (%s)", file.path.name, type(e).__name__)
            self._unreadable[name] = file.version, time.monotonic() + _RETRY_FILE_S
            return None
        return None if doc is None else (name, file.version, doc)

    def _take_in(self, backend: _Disk | _Memory) -> Progress | None:
        """Index what changed if that is little work, else have the thread do it. Returns what is
        left to do."""
        files, changed, gone = self._changes(backend)
        if not changed and not gone:
            return None
        few = len(changed) <= _FEW_FILES and sum(files[p].size for p in changed) <= _FEW_BYTES
        docs = [d for p in changed if (d := self._read_file(p, files[p]))] if few else []
        gone += [p for p in changed if p in self._unreadable]
        if few or gone:
            try:
                backend.write(lambda db: _store(db, docs, gone), _SEARCH_WAIT_S)
                if gone:
                    self._wake_up()  # to purge
                if few:
                    return None
            except (_Locked, sqlite3.Error) as e:
                if not _is_passing(e):
                    raise
                self._wake_up()
        if changed:
            self._wake_up()
        return Progress(len(files) - len(changed), len(files)) if changed else None

    def update(self, stop: threading.Event | None = None) -> None:
        """Do everything that is left to do, here and now."""
        stop = stop or threading.Event()
        self._update(stop)
        if not stop.is_set():
            self._backend().purge(stop)

    def _update(self, stop: threading.Event) -> None:
        self._run(lambda backend: self._index_all(backend, stop))

    def _index_all(self, backend: _Disk | _Memory, stop: threading.Event) -> None:
        for _ in range(5):  # files may change meanwhile, some all the time
            files, changed, gone = self._changes(backend)
            if not changed and not gone:
                return
            if gone:
                backend.write(lambda db, gone=gone: _store(db, (), gone))
            changed.sort(key=lambda p: p.rpartition("/")[2], reverse=True)  # newest first
            changed.sort(key=lambda p: files[p].size > _BIG)
            for batch in self._batches(backend, files, changed, stop):
                self._save(backend, batch)
            if stop.is_set():
                return

    def _batches(
        self,
        backend: _Disk | _Memory,
        files: dict[str, _File],
        names: list[str],
        stop: threading.Event,
    ) -> Iterator[list[Read]]:
        batch, started = [], time.monotonic()
        for name in names:
            if stop.is_set():
                break
            file = files[name]
            if file.size > _BIG:
                if batch:
                    yield batch
                    batch, started = [], time.monotonic()
                # A file that ends the program is not tried for ever.
                if backend.write(lambda db, n=name, f=file: _tries(db, n, f.version)) > _MAX_TRIES:
                    log.error("Gave up indexing %s", file.path.name)
                    yield [(name, file.version, _Doc())]
                    continue
            if (read := self._read_file(name, file)) is not None:
                batch.append(read)
            if len(batch) >= _BATCH or time.monotonic() - started > _BATCH_S:
                yield batch
                batch, started = [], time.monotonic()
        if batch:
            yield batch

    @staticmethod
    def _save(backend: _Disk | _Memory, batch: list[Read]) -> None:
        try:
            backend.write(lambda db: _store(db, batch))
        except (OSError, _Unusable, sqlite3.OperationalError):
            raise
        except Exception:  # something in one of them; keep the others
            for name, version, doc in batch:
                try:
                    backend.write(lambda db, d=(name, version, doc): _store(db, [d]))
                except (OSError, _Unusable, sqlite3.OperationalError):
                    raise
                except Exception as e:
                    log.error("Could not index %s (%s)", name, type(e).__name__)
                    backend.write(lambda db, d=(name, version, _Doc()): _store(db, [d]))

    def refresh(self) -> None:
        """Take in what changed in the files, e.g. to forget a session that was just deleted. What
        can't be done at once, the thread does."""
        try:
            self._run(self._take_in)
        except (_Locked, sqlite3.Error):
            self._wake_up()

    # --- searching ---

    @contextlib.contextmanager
    def slot(self) -> Iterator[None]:
        """Hold one while searching. Raises :class:`Busy` when too many already do."""
        if not self._slots.acquire(blocking=False):
            raise Busy
        try:
            yield
        finally:
            self._slots.release()

    def search(self, query: str, among: Sequence[str], limit: int = 20, offset: int = 0) -> Result:
        """Sessions that have every word of ``query``; ``items`` are those from ``offset``.

        ``among`` are the files that may be found, newest first. The most relevant come first;
        of about equally relevant ones the first in ``among``. Raises :class:`Busy` when another
        program keeps the index for itself.
        """
        if not (terms := _terms(query)):
            return Result(0, [])
        match = " ".join(t.quoted for t in terms)
        order = {path: n for n, path in enumerate(among)}
        root = os.path.join(self.output_dir, TRANSCRIPTS_DIR)

        def find(db: sqlite3.Connection) -> tuple[int, list[Found]]:
            rows = db.execute(
                f"SELECT id, path, bm25(docs, {', '.join(map(str, FIELDS.values()))}) "
                "FROM docs JOIN files ON files.id = docs.rowid WHERE docs MATCH ?",
                (match,),
            )
            found = [
                (float(f"{rank:.2g}"), order[full], n, full)
                for n, path, rank in rows
                if (full := os.path.join(root, path)) in order
            ]
            found.sort()
            looks = _Looks()
            page = found[offset : offset + limit]
            return len(found), [self._found(db, n, p, terms, looks) for *_, n, p in page]

        def work(backend: _Disk | _Memory) -> Result:
            for _ in range(2):  # the second time if it turned out to be damaged
                left = self._take_in(backend)
                with contextlib.suppress(_Missing):
                    return Result(*backend.read(find), left)
            return Result(0, [], left)

        try:
            return self._run(work)
        except (_Locked, sqlite3.Error) as e:
            if not _is_passing(e):
                raise
            raise Busy from None

    @staticmethod
    def _found(
        db: sqlite3.Connection, n: int, path: str, terms: list[_Term], looks: _Looks
    ) -> Found:
        sensitive, places = db.execute(
            "SELECT sensitive, places FROM files WHERE id = ?", (n,)
        ).fetchone()
        if sensitive:
            return Found(path, [], True)
        texts = db.execute(f"SELECT {', '.join(FIELDS)} FROM docs WHERE rowid = ?", (n,)).fetchone()
        return Found(path, _hits(texts, json.loads(places), terms, looks))


def _tries(db: sqlite3.Connection, name: str, version: str) -> int:
    """Note that a big file is about to be read; which time it is."""
    row = db.execute("SELECT version, tries FROM trying WHERE path = ?", (name,)).fetchone()
    tries = row[1] + 1 if row and row[0] == version else 1
    db.execute("INSERT OR REPLACE INTO trying VALUES (?, ?, ?)", (name, version, tries))
    return tries
