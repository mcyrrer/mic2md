"""Full-text search in the session files, with SQLite FTS5.

The database is a cache: it can always be deleted and is then rebuilt from the files. It holds the
text of every session, so it lives in a private folder outside the output folder
(``settings.search_dir``). If it can't be used there, the index is built in memory instead.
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
from collections.abc import Callable, Iterator, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import TypeVar

from mic2md import index, settings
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
SCHEMA = 1  # raise it when the tables or what is put in them change
# The columns, with how much a word there counts. In this order in ``docs``.
FIELDS = {
    "title": 10.0,
    "participants": 5.0,
    "summary": 3.0,
    "notes": 3.0,
    "body": 1.0,
    "original": 0.5,  # mostly says the same as the polished text
}
MAX_HITS = 5  # per session
MAX_HITS_PER_FIELD = 3
BEFORE, MATCH, AFTER = 60, 100, 100  # characters, at most
_MAX_SPANS = 500  # matches looked at per field
_MAX_SPANS_PER_LINE = 30
_LOCK_WAIT_S = 3.0
_RETRY_DISK_S = 60.0
# From this version FTS5 can remove a deleted text's words from the file at once.
_FTS_SECURE_DELETE = sqlite3.sqlite_version_info >= (3, 42)
_OPEN, _CLOSE = "\x01", "\x02"  # around a match; never in the text itself, see _clean
_CONTROL = {c: " " for c in [*range(32), 127] if c != 10}
_WORD = re.compile(r"[^\W_]+")
_TIME = r"([0-9]{1,3}):([0-9]{2}):([0-9]{2})"
_STAMPED = re.compile(rf"\A\[{_TIME}\] ?")
_TIMED_HEADING = re.compile(rf"\A\s{{0,3}}#{{1,6}}\s.*?(\({_TIME}\)[\s#]*)\Z")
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
_TABLE_RULE = re.compile(r"\A[\s|:-]*-[\s|:-]*\Z")


def _plain_line(line: str) -> str:
    """A line of Markdown as text to show in a list. Only cosmetic, so not a real parser."""
    if _TABLE_RULE.match(line):
        return ""
    if line.lstrip().startswith("|"):
        line = " · ".join(c for cell in line.split("|") if (c := cell.strip()))
    for pattern, replacement in _MARKUP:
        line = pattern.sub(replacement, line)
    return line.strip()


Places = list[tuple[int, int]]  # (where in the text it starts, seconds)


def _markdown_text(text: str) -> tuple[str, Places]:
    """Plain text, and the times in its section headings, "## Budget (00:09:20)"."""
    lines, places, length = [], [], 0
    for line in text.split("\n"):
        if m := _TIMED_HEADING.match(line):
            places.append((length, _seconds(m.groups()[1:])))
            line = line[: m.start(1)]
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


@dataclass(frozen=True)
class _Doc:
    texts: tuple[str, ...] = ("",) * len(FIELDS)
    places: tuple[Places, ...] = ([],) * len(FIELDS)
    sensitive: bool = True


def _document(output_dir: Path, path: Path, text: str) -> _Doc:
    meta = split_front_matter(text)[0]
    said = original_text(output_dir, path, text)
    # A session that was never polished only has the original.
    body = readable_body(text) if meta.get("llm_model") or said is None else ""
    said = _clean(split_uncertain(said or "")[0])
    parts = [
        (_clean(meta.get("meeting", "")), []),
        (_clean(meta.get("participants", "")), []),
        (_markdown_text(_clean(extract_summary(text) or ""))[0], []),
        _stamped_text([_clean(note) for note in extract_notes(text)]),
        _markdown_text(_clean(body)),
        _stamped_text(said.split("\n")),
    ]
    texts, places = zip(*parts, strict=True)
    return _Doc(texts, places, is_sensitive(meta))


def _scan(output_dir: Path) -> dict[str, tuple[Path, str]]:
    """Every session file by its path below ``transcripts/``, with what changes when the file or
    its original does. The same files as ``index.collect``, but without opening them."""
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
                    folders.append(f"{folder}{name}/")
                    continue
                if not index._SESSION_NAME.match(name) or not entry.is_file():
                    continue
                path = Path(entry.path)
                if entry.is_symlink() and not index._is_session(path, root):
                    continue
                raw = entries.get(raw_path(path).name)
                found[folder + name] = path, f"{_version(entry)}|{_version(raw)}"
    return found


def _version(entry: os.DirEntry | None) -> str:
    # A program can set the time back; ctime and the inode still change.
    try:
        info = entry.stat() if entry else None
    except OSError:
        info = None
    return f"{info.st_mtime_ns},{info.st_ctime_ns},{info.st_size},{info.st_ino}" if info else ""


# --- the query ---


def _words(query: str) -> list[str]:
    """What to look for, as typed. Signs without a letter or digit, e.g. "-", say nothing."""
    words = (w for w in _clean(query).split() if _WORD.search(w))
    return list(dict.fromkeys(words))


def _match_expression(words: list[str]) -> str:
    """Every word quoted, so nothing in it is FTS5 syntax. All must be found; the last one is
    probably still being typed, so its beginning is enough. A single letter begins too much."""
    quoted = " ".join('"' + w.replace('"', '""') + '"' for w in words)
    return quoted + "*" if len(_WORD.findall(words[-1])[-1]) > 1 else quoted


# --- hits ---


@dataclass(frozen=True)
class _Candidate:
    hit: Hit
    words: frozenset[str]
    order: tuple[int, int]  # field, place in it


def _key(text: str) -> str:
    return " ".join(_WORD.findall(text.lower()))


def _which_word(match: str, keys: list[str]) -> str:
    """The searched word that ``match`` is an instance of."""
    key = _key(match)
    return key if key in keys or not key.startswith(keys[-1]) else keys[-1]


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
    field_no: int, field: str, marked: str, places: Places, keys: list[str]
) -> Iterator[_Candidate]:
    """At most one hit per line of ``marked`` (text with every match between _OPEN and _CLOSE)."""
    by_line: dict[int, list[tuple[int, int, str]]] = {}
    text = marked.replace(_OPEN, "").replace(_CLOSE, "")
    line_start, line_end = 0, -1
    for n, m in enumerate(re.finditer(f"{_OPEN}([^{_CLOSE}]*){_CLOSE}", marked)):
        if n == _MAX_SPANS:
            break
        start = m.start() - 2 * n  # without the marks of the matches before it
        if start > line_end:
            line_start = text.rfind("\n", 0, start) + 1
            line_end = text.find("\n", start)
            line_end = len(text) if line_end < 0 else line_end
        spans = by_line.setdefault(line_start, [])
        if len(spans) < _MAX_SPANS_PER_LINE:
            spans.append((start, start + len(m[1]), _which_word(m[1], keys)))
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
            end = next_end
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


def _hits(marked: Sequence[str], places: list[Places], keys: list[str]) -> list[Hit]:
    """The best few places in a session: those with most of the words, and together all of them."""
    found = [
        c
        for n, (field, text) in enumerate(zip(FIELDS, marked, strict=True))
        for c in _candidates(n, field, text, places[n], keys)
    ]
    # The original usually says the same as the polished text. Leave out its hits in a section
    # whose polished text has the same words.
    times = sorted(seconds for _, seconds in places[list(FIELDS).index("body")])
    polished: dict[int, set[str]] = {}

    def section(hit: Hit) -> int:
        return 0 if hit.at is None else bisect_right(times, hit.at)

    for c in found:
        if c.hit.field == "body":
            polished.setdefault(section(c.hit), set()).update(c.words)

    def is_repeat(c: _Candidate) -> bool:
        if c.hit.field != "original":
            return False
        if c.hit.at is None:  # no telling which section
            return c.words <= set().union(*polished.values())
        return c.words <= polished.get(section(c.hit), set())

    left = sorted((c for c in found if not is_repeat(c)), key=lambda c: (-len(c.words), *c.order))
    hits, seen, per_field = [], set(), dict.fromkeys(FIELDS, 0)
    while left and len(hits) < MAX_HITS:
        best = max(left, key=lambda c: len(c.words - seen))  # the first of equals
        left.remove(best)
        if per_field[best.hit.field] == MAX_HITS_PER_FIELD:
            continue
        per_field[best.hit.field] += 1
        seen |= best.words
        hits.append(best.hit)
    return hits


# --- the database ---


class _Unusable(Exception):
    """The database on disk can't be used now; the reason is in the message."""


_NOT_DAMAGED = {
    sqlite3.SQLITE_BUSY,
    sqlite3.SQLITE_LOCKED,
    sqlite3.SQLITE_READONLY,
    sqlite3.SQLITE_CANTOPEN,
    sqlite3.SQLITE_PERM,
    sqlite3.SQLITE_FULL,
    sqlite3.SQLITE_NOMEM,
}


def database_path(output_dir: Path) -> Path:
    """The database for this output folder; the name doesn't tell which folder that is."""
    name = hashlib.sha256(os.fsencode(output_dir.resolve())).hexdigest()[:32]
    return settings.search_dir() / f"{name}.sqlite3"


@contextlib.contextmanager
def _locked(db: Path) -> Iterator[None]:
    """One thread of one process at a time uses, rebuilds or deletes the database.

    It is the lock that makes deleting safe: SQLite's own go with the file."""
    fd = os.open(
        db.with_suffix(".lock"), os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600
    )
    try:
        give_up = time.monotonic() + _LOCK_WAIT_S
        while True:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if time.monotonic() > give_up:
                    raise _Unusable("another program is using it") from None
                time.sleep(0.02)
        yield
    finally:
        os.close(fd)


def _delete(db: Path) -> None:
    for path in (db, db.with_name(db.name + "-journal")):
        path.unlink(missing_ok=True)


def clear(output_dir: Path) -> bool:
    """Delete the database for this output folder; False if there was none. The next search
    builds a new one. Raises OSError if it can't be deleted, also when it stays in use."""
    db = database_path(output_dir)
    if not os.path.lexists(db):
        return False
    try:
        with _locked(db):
            _delete(db)
    except _Unusable as e:
        raise OSError(str(e)) from None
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


def _open(db: Path) -> sqlite3.Connection:
    # Created here, so it is private from the start. SQLite gives its journal the same mode.
    fd = os.open(db, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
    try:
        if stat.S_IMODE(os.fstat(fd).st_mode) & 0o077:
            os.fchmod(fd, 0o600)
    finally:
        os.close(fd)
    return sqlite3.connect(db, timeout=1.0, isolation_level=None)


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


def _prepare(db: sqlite3.Connection) -> None:
    """Create the tables, or raise sqlite3.DatabaseError if there are others."""
    db.execute("PRAGMA secure_delete=ON")  # deleted text is overwritten in the file
    db.execute("PRAGMA temp_store=MEMORY")
    version = db.execute("PRAGMA user_version").fetchone()[0]
    if version == SCHEMA:
        return
    if version or db.execute("SELECT count(*) FROM sqlite_master").fetchone()[0]:
        raise sqlite3.DatabaseError("made by another version")
    with _transaction(db):
        db.execute(
            "CREATE TABLE files (id INTEGER PRIMARY KEY, path TEXT UNIQUE NOT NULL, "
            "version TEXT NOT NULL, sensitive INTEGER NOT NULL, places TEXT NOT NULL)"
        )
        # remove_diacritics 0: "ö" is a letter of its own, not an "o" with dots.
        db.execute(
            f"CREATE VIRTUAL TABLE docs USING fts5({', '.join(FIELDS)}, "
            "tokenize='unicode61 remove_diacritics 0')"
        )
        if _FTS_SECURE_DELETE:
            db.execute("INSERT INTO docs(docs, rank) VALUES ('secure-delete', 1)")
        db.execute(f"PRAGMA user_version={SCHEMA}")


def _read(output_dir: Path, path: Path, version: str) -> tuple[_Doc, str] | None:
    try:
        text = decode(path.read_bytes())
    except FileNotFoundError:
        return None
    except OSError:
        return _Doc(), ""  # try again next time
    try:
        return _document(output_dir, path, text), version
    except Exception as e:  # one odd file must not stop the search in the others
        log.error("Could not index %s (%s)", path.name, type(e).__name__)
        return _Doc(), version


def _refresh(db: sqlite3.Connection, output_dir: Path) -> None:
    """Make the index agree with the files, reading only those that changed."""
    files = _scan(output_dir)
    indexed = {p: (n, v) for n, p, v in db.execute("SELECT id, path, version FROM files")}
    changed = [
        p for p, (_, version) in files.items() if p not in indexed or indexed[p][1] != version
    ]
    outdated = [n for p, (n, v) in indexed.items() if p not in files or files[p][1] != v]
    if not changed and not outdated:
        return
    with _transaction(db):
        for n in outdated:
            db.execute("DELETE FROM docs WHERE rowid = ?", (n,))
            db.execute("DELETE FROM files WHERE id = ?", (n,))
        for name in changed:
            path, version = files[name]
            if (read := _read(output_dir, path, version)) is None:
                continue  # just removed
            doc, version = read
            n = db.execute(
                "INSERT INTO files (path, version, sensitive, places) VALUES (?, ?, ?, ?)",
                (name, version, doc.sensitive, json.dumps(doc.places)),
            ).lastrowid
            db.execute(
                f"INSERT INTO docs (rowid, {', '.join(FIELDS)}) VALUES (?{', ?' * len(FIELDS)})",
                (n, *doc.texts),
            )
        if outdated and not _FTS_SECURE_DELETE:
            db.execute("INSERT INTO docs(docs) VALUES ('rebuild')")


class SearchIndex:
    """Search in the sessions of one output folder. Safe to use from several threads."""

    def __init__(self, output_dir: Path) -> None:
        self.output_dir = output_dir
        self._lock = threading.Lock()
        self._memory: sqlite3.Connection | None = None
        self._disk_from = 0.0  # don't try the disk before this time

    def _on_disk(self, work: Callable[[sqlite3.Connection], T]) -> T:
        db = database_path(self.output_dir)
        _private_folder(self.output_dir)
        with _locked(db):
            for last_try in (False, True):
                try:
                    with contextlib.closing(_open(db)) as connection:
                        _prepare(connection)
                        return work(connection)
                except sqlite3.Error as e:
                    code = getattr(e, "sqlite_errorcode", 0) & 0xFF
                    if last_try or code in _NOT_DAMAGED:
                        raise
                    log.warning("The search index was damaged or from another version; rebuilding")
                    _delete(db)
        raise AssertionError("unreachable")

    def _run(self, work: Callable[[sqlite3.Connection], T]) -> T:
        with self._lock:
            if time.monotonic() >= self._disk_from:
                try:
                    result = self._on_disk(work)
                    if self._memory is not None:
                        self._memory.close()
                        self._memory = None
                    return result
                except (OSError, sqlite3.Error, _Unusable) as e:
                    self._disk_from = time.monotonic() + _RETRY_DISK_S
                    why = str(e) if isinstance(e, _Unusable) else type(e).__name__
                    log.warning("Can't use the search index on disk (%s); using memory", why)
            if self._memory is None:
                memory = sqlite3.connect(":memory:", isolation_level=None, check_same_thread=False)
                _prepare(memory)
                self._memory = memory
            return work(self._memory)

    def refresh(self) -> None:
        """Take in what changed in the files, e.g. to forget a session that was just deleted."""
        self._run(lambda db: _refresh(db, self.output_dir))

    def search(
        self, query: str, among: Sequence[str], limit: int = 20, offset: int = 0
    ) -> tuple[int, list[Found]]:
        """(number of sessions, those from ``offset``) that have every word of ``query``.

        ``among`` are the files that may be found, newest first. The most relevant come first;
        of about equally relevant ones the first in ``among``.
        """
        words = _words(query)
        if not words:
            return 0, []
        match, keys = _match_expression(words), [_key(w) for w in words]
        order = {path: n for n, path in enumerate(among)}
        root = os.path.join(self.output_dir, TRANSCRIPTS_DIR)

        def work(db: sqlite3.Connection) -> tuple[int, list[Found]]:
            _refresh(db, self.output_dir)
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
            page = found[offset : offset + limit]
            return len(found), [Found(path, self._hits(db, n, match, keys)) for *_, n, path in page]

        return self._run(work)

    def _hits(self, db: sqlite3.Connection, n: int, match: str, keys: list[str]) -> list[Hit]:
        sensitive, places = db.execute(
            "SELECT sensitive, places FROM files WHERE id = ?", (n,)
        ).fetchone()
        if sensitive:
            return []
        columns = ", ".join(f"highlight(docs, {i}, ?, ?)" for i in range(len(FIELDS)))
        marked = db.execute(
            f"SELECT {columns} FROM docs WHERE docs MATCH ? AND rowid = ?",
            (*(_OPEN, _CLOSE) * len(FIELDS), match, n),
        ).fetchone()
        return _hits(marked, json.loads(places), keys)
