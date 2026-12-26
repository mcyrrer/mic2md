"""index.md in the output folder: a table of every session, built from their front matter."""

from __future__ import annotations

import contextlib
import os
import re
import time
from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from pathlib import Path

from mic2md import REPO_URL
from mic2md.locks import file_lock
from mic2md.writer import (
    DEFAULT_TYPE,
    INVISIBLE,
    MAX_TAGS,
    RAW_NAME,
    TRANSCRIPTS_DIR,
    SessionType,
    atomic_write,
    cut_off_writes,
    has_text,
    is_raw_path,
    is_sensitive,
    move_to_new,
    name_taken,
    normalize_tags,
    originals,
    parse_tags,
    read_front_matter,
    session_filename,
    session_type,
    split_front_matter,
    user_tags,
)

INDEX_FILE = "index.md"
# Shown instead of the title of a sensitive session, everywhere outside its own files.
PRIVATE_TITLE = "Private session"
_SESSION_NAME = re.compile(r"\A(\d{4}-\d{2}-\d{2}T\d{2}-\d{2}-\d{2})(?:-[a-z0-9-]+)?\.md\Z")
_MONTH_DIR = re.compile(r"\A\d{4}-\d{2}\Z")


@dataclass
class Entry:
    started: datetime
    meeting: str
    path: Path  # relative to the output folder
    tags: list[str] = field(default_factory=list)
    session_type: SessionType = DEFAULT_TYPE
    needs_tags: bool = False  # see _needs_tags
    # The title and tags above are then the neutral ones; the real ones are only in the file.
    sensitive: bool = False


def _started(meta: dict[str, str], path: Path) -> datetime:
    try:
        return datetime.fromisoformat(meta["date"])
    except (KeyError, ValueError):
        return datetime.strptime(_SESSION_NAME.match(path.name).group(1), "%Y-%m-%dT%H-%M-%S")


def session_date(meta: dict[str, str], path: Path) -> date | None:
    """The day of the session, where it was recorded."""
    try:
        return _started(meta, path).date()
    except (AttributeError, ValueError):  # neither the front matter nor the name has one
        return None


def _needs_tags(meta: dict[str, str]) -> bool:
    """Whether `tag --all` should tag the session: the LLM hasn't been asked for tags yet.

    ``tags_model:`` says that it has, also when it only came up with tags the user already had.
    Files from before that key are judged by their tags: the user's own say nothing about the LLM,
    any other tag does. If the user's fill the list, the LLM can't add anything.
    """
    own = normalize_tags(user_tags(meta))
    shown = normalize_tags(parse_tags(meta.get("tags", "")))
    return not meta.get("tags_model") and len(own) < MAX_TAGS and set(shown) <= set(own)


def is_text(name: str) -> bool:
    """Whether a file name is valid UTF-8. Others can't be written in ``index.md``, JSON or SQLite,
    so they are skipped everywhere."""
    try:
        name.encode()
    except UnicodeEncodeError:
        return False
    return True


def _is_session(path: Path, transcripts: Path) -> bool:
    """A file in the session format that really is under ``transcripts/``, not a link out of it
    or to a kept original."""
    return bool(
        _SESSION_NAME.match(path.name)
        and is_text(str(path.relative_to(transcripts)))
        and path.is_file()
        and path.resolve().is_relative_to(transcripts.resolve())
        and not is_raw_path(path)
    )


def find_sessions(output_dir: Path, session_id: str) -> list[Path]:
    """Every file with this session id (its file name without ``.md``).

    Only names in the session format are looked for, so an id can't contain a path, and only
    files that really are under ``transcripts/`` are returned. More than one is possible in
    folders from older versions.
    """
    name = session_id + ".md"
    if not _SESSION_NAME.match(name):
        return []
    root = output_dir / TRANSCRIPTS_DIR
    return [p for p in root.rglob(name) if _is_session(p, root)]


def find_session(output_dir: Path, session_id: str) -> Path | None:
    """The file of the session with this id, or None. If two sessions share the id neither is
    returned, rather than the wrong one."""
    found = find_sessions(output_dir, session_id)
    return found[0] if len(found) == 1 else None


def collect(output_dir: Path) -> list[Entry]:
    """All session files under ``transcripts/``, newest first.

    Sensitive sessions get a neutral title and no tags already here, so nothing built from the
    entries (``index.md``, the web list, tag suggestions, the tagger's prompt) can show them.
    """
    entries = []
    root = output_dir / TRANSCRIPTS_DIR
    for path in root.rglob("*.md"):
        if not _is_session(path, root):
            continue
        meta = read_front_matter(path)
        try:
            started = _started(meta, path)
        except ValueError:
            continue
        sensitive = is_sensitive(meta)
        entries.append(
            Entry(
                started,
                PRIVATE_TITLE if sensitive else meta.get("meeting", ""),
                path.relative_to(output_dir),
                [] if sensitive else normalize_tags(parse_tags(meta.get("tags", ""))),
                session_type(meta),
                _needs_tags(meta),
                sensitive,
            )
        )
    entries.sort(key=lambda e: e.started.replace(tzinfo=None), reverse=True)
    return entries


def _cell(text: str) -> str:
    return text.replace("|", "\\|")


def _link_text(text: str) -> str:
    return text.replace("[", "\\[").replace("]", "\\]")


def _tag_section(entries: list[Entry]) -> list[str]:
    """``- `tag` — [date meeting](path), …`` for every tag, alphabetically; newest note first."""
    by_tag: dict[str, list[Entry]] = {}
    for e in entries:
        for t in e.tags:
            by_tag.setdefault(t, []).append(e)
    if not by_tag:
        return []
    lines = ["", "## Tags", ""]
    for t in sorted(by_tag):
        links = []
        for e in by_tag[t]:
            label = f"{e.started:%Y-%m-%d %H:%M}" + (f" {e.meeting}" if e.meeting else "")
            links.append(f"[{_link_text(label)}]({e.path.as_posix()})")
        lines.append(f"- `{t}` ({len(links)}): " + ", ".join(links))
    return lines


def render(entries: list[Entry]) -> str:
    lines = ["# Transcripts"]
    if not entries:
        lines += ["", "No transcripts yet."]
    month = None
    for e in entries:
        if (m := f"{e.started:%Y-%m}") != month:
            month = m
            lines += [
                "",
                f"## {month}",
                "",
                "| Date | Time | Type | Title | Tags |",
                "|---|---|---|---|---|",
            ]
        link = f"[{e.started:%Y-%m-%d}]({e.path.as_posix()})"
        tags = " ".join(f"`{t}`" for t in e.tags)
        lines.append(
            f"| {link} | {e.started:%H:%M} | {e.session_type} | {_cell(e.meeting)} "
            f"| {_cell(tags)} |"
        )
    lines += _tag_section(entries)
    lines += [
        "",
        "---",
        "",
        f"Generated by [mic2md]({REPO_URL}). Rebuilt from the notes' front matter after every "
        "recording (or with `mic2md reindex`), so edits to this file are overwritten.",
    ]
    return "\n".join(lines).strip() + "\n"


_SWEDISH_ORDER = str.maketrans("åäö", "{|}")  # the characters right after "z"


def count_tags(sessions: Iterable[list[str]]) -> list[tuple[str, int]]:
    """(tag, number of sessions), most used first, then alphabetical with å, ä, ö last."""
    counts = Counter(t for tags in sessions for t in dict.fromkeys(tags))
    return sorted(counts.items(), key=lambda c: (-c[1], c[0].translate(_SWEDISH_ORDER)))


def tag_counts(output_dir: Path) -> list[tuple[str, int]]:
    """:func:`count_tags` for every session in the output folder."""
    return count_tags(e.tags for e in collect(output_dir))


def known_tags(output_dir: Path, limit: int = 150) -> list[str]:
    """Tags already used in the output folder, most used first (fed to the tagger)."""
    return [t for t, _ in tag_counts(output_dir)[:limit]]


def update(output_dir: Path) -> Path:
    """Rebuild ``index.md`` from every session file and write it atomically."""
    path = output_dir / INDEX_FILE
    # Around both: or one who read the files first could write last, without the newest session.
    with file_lock(path, timeout=30.0):
        content = render(collect(output_dir)).encode()
        with contextlib.suppress(OSError):
            if path.read_bytes() == content:
                return path
        atomic_write(path, content)
    return path


def _same_content(a: Path, b: Path) -> bool:
    return a.read_bytes() == b.read_bytes()


def _move_session(path: Path, target: Path) -> bool:
    """Move a session file together with its originals; False if a target name is taken.

    The originals are copied first and removed last, so stopping at any point leaves both files
    of the pair in the same folder, and the next run finishes the move. An original already at the
    target is therefore either such a copy or belongs to something else; then nothing moves, since
    the session would end up beside a text that isn't its own.
    """
    pairs = [(raw, target.with_name(raw.name)) for raw in originals(path)]
    beside_target = set(originals(target))
    if target.exists() or beside_target - {new for _, new in pairs}:
        return False
    if any(new in beside_target and not _same_content(raw, new) for raw, new in pairs):
        return False
    target.parent.mkdir(parents=True, exist_ok=True)
    copied = []
    try:
        for raw, new in pairs:
            if new not in beside_target:
                atomic_write(new, raw.read_bytes(), sync=True, mode=raw.stat().st_mode & 0o777)
                copied.append(new)
        path.replace(target)
    except OSError:
        for new in copied:
            new.unlink(missing_ok=True)
        raise
    for raw, _ in pairs:
        raw.unlink()
    return True


def shows_title(name: str) -> bool:
    """Whether the name of a session file has a part of the title in it."""
    m = _SESSION_NAME.match(name)
    return bool(m) and name != m[1] + ".md"


def hide_title(output_dir: Path, path: Path) -> Path:
    """Give a session and its originals a name without the title, and return the session's file.

    Like a move: the originals are copied first and removed last, so that stopping at any point
    leaves the session with its originals. Raises OSError with nothing changed."""
    target = _SESSION_NAME.match(path.name)[1] + ".md"
    while name_taken(output_dir, path.parent.name, target) or any(
        find_sessions(output_dir, target.removesuffix(".md"))
    ):
        try:
            started = datetime.strptime(target, "%Y-%m-%dT%H-%M-%S.md") + timedelta(seconds=1)
        except (ValueError, OverflowError):  # 31 February
            raise OSError("There is no free name.") from None
        target = session_filename(started)
    new = path.with_name(target)
    old = originals(path)
    if path.is_symlink() or any(raw.is_symlink() for raw in old):
        raise OSError("A link can't be renamed.")
    copied: list[Path] = []
    try:
        for raw in old:
            copy = new.with_name(new.stem + RAW_NAME.search(raw.name)[0])
            mode = raw.stat().st_mode & 0o777
            atomic_write(copy, raw.read_bytes(), sync=True, mode=mode, new=True)
            copied.append(copy)
        # Before the rename: if it is interrupted, the title is still in the session's name, and
        # marking it again finishes this.
        if has_text(path.read_bytes()):  # else its text may only be in such a file
            for left in cut_off_writes(path):
                left.unlink(missing_ok=True)
        move_to_new(path, new)
    except BaseException:
        if path.exists():
            if new.exists() and new.samefile(path):  # it got the name, but didn't lose the old one
                copied.append(new)
            for copy in copied:
                with contextlib.suppress(OSError):
                    copy.unlink()
        raise
    for raw in old:
        with contextlib.suppress(OSError):
            raw.unlink()
    return new


# Front matter that isn't the user's.
_OUR_KEYS = re.compile(r"(?:failed|duration|\w+_model|\w+_edited|\w+_hash):")
LEFTOVER_AGE_S = 24 * 3600.0


def _lines(text: str) -> Counter[str]:
    body = split_front_matter(text)[1]
    head = text[: len(text) - len(body)].splitlines()
    lines = [line for line in head if not _OUR_KEYS.match(line)] + body.splitlines()
    return Counter(line for raw in lines if (line := INVISIBLE.sub("", raw).strip()))


def _adds_nothing(left: Path, session: Path) -> bool:
    """Whether all that a cut-off write holds is in the session or its originals as well."""
    texts = [p.read_bytes() for p in (left, session, *originals(session))]
    try:
        new, *there = (text.decode("utf-8") for text in texts)
    except UnicodeDecodeError:
        return False
    more = _lines(new) - sum((_lines(text) for text in there), Counter())
    last = new.rstrip().rpartition("\n")[2].strip()  # may be half a line
    if last and more == Counter([last]):
        return any(
            line != last and line.startswith(last) for text in there for line in _lines(text)
        )
    return not more


def remove_leftovers(folder: Path) -> None:
    """Remove temp files that a killed program left a day ago or more for a session in ``folder``
    (also under the name it had before :func:`hide_title`), if all in them is in the session too."""
    names: dict[str, None] = {}
    with contextlib.suppress(OSError), os.scandir(folder) as entries:
        for entry in entries:
            if entry.name.endswith(".tmp"):
                stem = entry.name.split(".", 1)[0]
                if _SESSION_NAME.match(stem + ".md"):
                    names[stem] = None
    for stem in sorted(names):
        path = folder / f"{stem}.md"
        session = path
        if not path.exists():
            session = folder / (_SESSION_NAME.match(path.name)[1] + ".md")
            if not session.is_file() or not is_sensitive(read_front_matter(session)):
                continue
        with contextlib.suppress(OSError), file_lock(session, timeout=5.0):
            for left in cut_off_writes(path):
                if time.time() - left.stat().st_mtime > LEFTOVER_AGE_S and _adds_nothing(
                    left, session
                ):
                    left.unlink()


def rename_leftovers(folder: Path, name: str = "") -> list[tuple[Path, Path]]:
    """What an interrupted :func:`hide_title` left in ``folder``: (a file that can go, the titled
    session whose lock covers the rename). With the ``name`` of a session file: only what has its
    time.

    A file is only listed when another one with the same bytes stays: an original without a
    session, or a sensitive session that has the name without the title as well."""
    wanted = _SESSION_NAME.match(name)
    sessions: dict[str, set[str]] = {}  # time: the stems of the session files
    raws: dict[str, list[tuple[str, str]]] = {}  # time: (stem, suffix)
    with contextlib.suppress(OSError), os.scandir(folder) as entries:
        for entry in entries:
            if wanted and not entry.name.startswith(wanted[1]):
                continue
            raw = RAW_NAME.search(entry.name)
            stem = entry.name[: raw.start()] if raw else entry.name.removesuffix(".md")
            m = _SESSION_NAME.match(stem + ".md")
            if m and is_text(entry.name) and entry.is_file(follow_symlinks=False):
                if raw:
                    raws.setdefault(m[1], []).append((stem, raw[0]))
                else:
                    sessions.setdefault(m[1], set()).add(stem)

    def same(a: str, b: str) -> bool:
        return _same_content(folder / a, folder / b)

    found = []
    for moment, stems in sessions.items():
        there = raws.get(moment, [])
        for stem in sorted(stems - {moment}):
            kept = {suffix for s, suffix in there if s == moment}
            if (
                moment in stems
                and same(f"{stem}.md", f"{moment}.md")
                and is_sensitive(read_front_matter(folder / f"{moment}.md"))
                and all(
                    suffix in kept and same(stem + suffix, moment + suffix)
                    for s, suffix in there
                    if s == stem
                )
            ):
                lock = folder / f"{stem}.md"
                found += [(folder / (stem + suffix), lock) for s, suffix in there if s == stem]
                found.append((lock, lock))
        for stem, suffix in there:
            if stem in stems:
                continue
            for other in stems:
                titled = other if stem == moment else stem
                if (
                    moment in (stem, other)
                    and (other, suffix) in there
                    and same(stem + suffix, other + suffix)
                ):
                    found.append((folder / (stem + suffix), folder / f"{titled}.md"))
                    break
    return found


def finish_renames(folder: Path, name: str = "") -> None:
    """Remove the :func:`rename_leftovers`. What can't be removed stays for the next time."""
    with contextlib.suppress(OSError):
        for lock in dict.fromkeys(lock for _, lock in rename_leftovers(folder, name)):
            with file_lock(lock, timeout=5.0):  # as during a rename: look again
                for path, covered in rename_leftovers(folder, lock.name):
                    if covered == lock:
                        path.unlink(missing_ok=True)


def _remove_moved_originals(folder: Path, transcripts: Path) -> None:
    """Remove originals whose session was moved by a run that stopped before removing them."""
    for raw in sorted(folder.glob("*.md")):
        session = raw.with_name(raw.name.split(".", 1)[0] + ".md")
        m = _SESSION_NAME.match(session.name)
        if not m or not is_raw_path(raw) or session.exists():
            continue
        moved = _migrated(transcripts, m.group(1), session.name)
        copy = moved.with_name(raw.name)
        if moved.exists() and copy.exists() and _same_content(raw, copy):
            raw.unlink()


def _migrated(transcripts: Path, stamp: str, name: str) -> Path:
    return transcripts / DEFAULT_TYPE.value / stamp[:7] / name


def migrate_flat(output_dir: Path) -> list[Path]:
    """Move sessions saved by older versions into ``transcripts/meeting/YYYY-MM/``.

    Older layouts: files directly in the output folder, and ``transcripts/YYYY-MM/`` (from
    before session types; all of those were meetings). Files are moved, never rewritten, and
    a file whose target name is taken stays where it is. A session's originals
    (``<id>.raw.md``) move with it, and aren't listed in the result.
    """
    transcripts = output_dir / TRANSCRIPTS_DIR
    legacy_months = sorted(
        d for d in transcripts.glob("*") if d.is_dir() and _MONTH_DIR.match(d.name)
    )
    candidates = sorted(output_dir.glob("*.md")) + [
        p for d in legacy_months for p in sorted(d.glob("*.md"))
    ]
    moved = []
    for path in candidates:
        m = _SESSION_NAME.match(path.name)
        if not m:
            continue
        target = _migrated(transcripts, m.group(1), path.name)
        if _move_session(path, target):
            moved.append(target)
    for d in (output_dir, *legacy_months):
        _remove_moved_originals(d, transcripts)
    for d in legacy_months:
        if not any(d.iterdir()):
            d.rmdir()
    return moved
