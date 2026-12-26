"""Session Markdown file: incremental raw transcript, then polished rewrite."""

from __future__ import annotations

import contextlib
import hashlib
import io
import os
import re
import stat
import tempfile
import unicodedata
from collections import Counter
from collections.abc import Callable, Iterable, Iterator
from contextlib import ExitStack
from datetime import datetime, timedelta
from enum import StrEnum
from pathlib import Path
from typing import Literal, NamedTuple

from mic2md.locks import file_lock

TRANSCRIPTS_DIR = "transcripts"
MAX_TAGS = 8
MAX_NOTE_CHARS = 2000


class SessionType(StrEnum):
    """What a recording is; the value is both the ``type:`` front matter and the folder name."""

    meeting = "meeting"
    thoughts = "thoughts"


DEFAULT_TYPE = SessionType.meeting


def session_type(meta: dict[str, str]) -> SessionType:
    """The session's type from its front matter; files without one (or unknown) are meetings."""
    try:
        return SessionType(meta.get("type", "").strip().lower())
    except ValueError:
        return DEFAULT_TYPE


class FileChanged(OSError):
    """Someone changed (or moved) the file just before it would have been written; it wasn't."""


def atomic_write(
    path: Path,
    content: str | bytes,
    *,
    sync: bool = False,
    mode: int | None = None,
    new: bool = False,
    before: bytes | None = None,
) -> None:
    """Replace ``path`` in one step, through a temp file beside it that a failure removes.

    A new file is only readable by the user (0600) unless ``mode`` says otherwise; an existing one
    keeps its mode. ``sync`` waits until the content is on the disk, for text that something else
    is about to replace. With ``new`` a file that already has the name is left alone:
    FileExistsError. With ``before``, what the file held when it was read, it is only replaced if it
    still does, for editors don't know our locks: FileChanged.
    """
    data = content.encode("utf-8") if isinstance(content, str) else content
    with contextlib.suppress(FileNotFoundError):
        mode = stat.S_IMODE(path.stat().st_mode)
    fd, name = tempfile.mkstemp(dir=path.parent, prefix=path.name + ".", suffix=".tmp")
    tmp = Path(name)
    try:
        with os.fdopen(fd, "wb") as fh:  # mkstemp made it 0600
            fh.write(data)
            fh.flush()
            if sync:
                os.fsync(fh.fileno())
        if mode is not None:
            with contextlib.suppress(OSError):  # then it stays 0600
                tmp.chmod(mode)
        if before is not None:
            try:
                same = path.read_bytes() == before
            except FileNotFoundError:
                same = False
            if not same:
                raise FileChanged("The file was changed.")
        if new:
            move_to_new(tmp, path)
        else:
            tmp.replace(path)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise
    if sync:
        # The rename itself; not every file system lets a folder be synced.
        with contextlib.suppress(OSError):
            folder = os.open(path.parent, os.O_RDONLY)
            try:
                os.fsync(folder)
            finally:
                os.close(folder)


def cut_off_writes(path: Path) -> list[Path]:
    """Temp files of :func:`atomic_write` for the session file ``path`` and its originals, from a
    program that was killed, or that is writing now if you don't hold the ``write`` lock."""
    ours = re.compile(re.escape(path.stem) + r"(?:\.raw(?:\.\d+)?)?\.md\.[a-z0-9_]{8}\.tmp", re.A)
    found = []
    with contextlib.suppress(FileNotFoundError), os.scandir(path.parent) as entries:
        for entry in entries:
            if ours.fullmatch(entry.name) and entry.is_file(follow_symlinks=False):
                found.append(path.with_name(entry.name))
    return sorted(found)


def move_to_new(tmp: Path, path: Path) -> None:
    """Rename, but never over another file, also not one that got the name just now."""
    try:
        os.link(tmp, path)
    except FileExistsError:
        raise
    except OSError:  # a file system without hard links: take the name with an empty file
        os.close(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600))
        try:
            tmp.replace(path)
        except BaseException:
            path.unlink(missing_ok=True)
            raise
    else:
        tmp.unlink()


# Control characters but for \n and \t: they can hide text, and move or reprogram a terminal.
_CONTROL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f-\x9f]")
# Invisible characters (Unicode's category Cf), such as a byte order mark or a zero-width space.
INVISIBLE = re.compile(
    "[\u00ad\u0600-\u0605\u061c\u06dd\u070f\u08e2\u180e\u200b-\u200f\u202a-\u202e\u2060-\u206f\ufeff"
    "\ufff9-\ufffb\U000110bd\U0001bca0-\U0001bca3\U0001d173-\U0001d17a\U000e0001-\U000e007f]"
)


def strip_control(text: str) -> str:
    return _CONTROL.sub("", text)


def clean_line(text: str) -> str:
    """Text from outside (a calendar, a form) on one line, without control characters."""
    return " ".join(strip_control(" ".join(text.split())).split())


_NOT_SENSITIVE = {"false", "no", "off", "0"}
# "sensitive" as a word at the start of a line or key, and what follows it. Quotes, list dashes
# and YAML's "?" and "{" may come before.
_SENSITIVE = re.compile(r"[\s\-\"'{?]*sensitive\b[\s\"']*(.*)\Z", re.I | re.S)


def _sensitive_value(line: str) -> str | None:
    """What a line (or key) that starts with the word sensitive says after it; else None."""
    if not line.isascii():
        line = INVISIBLE.sub("", line)
    m = _SENSITIVE.match(line)
    return m[1].strip().lstrip(":\uff1a=").strip().strip("\"'") if m else None


def is_sensitive(meta: dict[str, str]) -> bool:
    """Whether the session is marked sensitive: the only place that decides it.

    Doubt counts as yes. Only an explicit false/no/off/0 is a no; an empty or unknown value isn't,
    and ``split_front_matter`` sets the mark for front matter it can't read.
    """
    return any(
        value.lower() not in _NOT_SENSITIVE
        for k, v in meta.items()
        if (value := _sensitive_value(f"{k}: {v}")) is not None
    )


def _file_title(meta: dict[str, str]) -> str:
    """The title to build the file name from: none for a sensitive session."""
    return "" if is_sensitive(meta) else meta.get("meeting", "")


_FENCE = re.compile(r"---[ \t]*\r?\n?")
_LIST_ITEM = re.compile(r"\s*-(?:\s+(.*))?\Z")
# Files polished by older versions kept the raw transcript in a <details> section.
_RAW_SECTION_OPEN = re.compile(r"<details>\s*<summary>Raw transcript</summary>")
_RAW_SECTION_CLOSE = re.compile("</details>")
SUMMARY_OPEN = "<!-- mic2md:summary -->"
SUMMARY_CLOSE = "<!-- /mic2md:summary -->"
# Also matches the markers written before the rename from voice2text.
_SUMMARY_OPEN = re.compile(r"<!-- (?:mic2md|voice2text):summary -->")
_SUMMARY_CLOSE = re.compile(r"<!-- /(?:mic2md|voice2text):summary -->")
_SUMMARY_TAIL = re.compile(r"\s*(?:---\s*)?")
ACTIONS_OPEN = "<!-- mic2md:actions -->"
ACTIONS_CLOSE = "<!-- /mic2md:actions -->"
_ACTIONS_MARK = re.compile(r"<!--[ \t]*(/?)mic2md:actions[ \t]*-->")
_ANY_MARK = re.compile(r"<!--[ \t]*/?(?:mic2md|voice2text):(?!suggested)\w+[ \t]*-->")
_LEDGER_LINE = re.compile(r"<!--[ \t]*mic2md:suggested\b.*\n?")
# What comes after an actions block that has lost its end: the line below it, or the title.
_AFTER_ACTIONS = re.compile(r"^(?:---[ \t]*$|# )", re.M)
_TASK_LINE = re.compile(r"[ \t]*(?:[-*+]|\d{1,9}[.)])[ \t]+\[.?\](?:[ \t]|\Z)")
_CHECKBOX = re.compile(r"^([ \t]*(?:[-*+]|\d{1,9}[.)])[ \t]+)(?:\[.?\][ \t]+)+", re.M)
_ACTIONS_HEADINGS = {"en": "Actions", "sv": "Åtgärder"}
# A line that belongs to the actions block, for a block that has lost one of its markers.
_ACTIONS_LINE = re.compile(
    r"\s*\Z|(?: {2,}|\t)\S|\s*(?:[-*+]|\d{1,9}[.)])\s|<!-- mic2md:suggested\b"
    r"|#{1,6}\s+(?:actions?|decisions?|åtgärder|beslut)\s*\Z",
    re.I,
)
# Only as write_final and SessionWriter write it: "# Transcript plan" may be the LLM's own title.
_TRANSCRIPT_HEADING = re.compile(r"\A\s*# Transcript (?:\d{4}-\d\d-\d\d(?: \d\d:\d\d)?)?[ \t]*\n")
NOTES_OPEN = "<!-- mic2md:notes -->"
NOTES_CLOSE = "<!-- /mic2md:notes -->"
_NOTES_OPEN = re.compile(re.escape(NOTES_OPEN))
_NOTES_CLOSE = re.compile(re.escape(NOTES_CLOSE))
_SPACE = re.compile(r"\s*")
NOTES_HEADINGS = {"en": "Notes", "sv": "Anteckningar"}
# A typed note in the raw transcript, before the session was finalized (e.g. after a crash).
NOTE_MARK = "NOTE:"
_RAW_NOTE = re.compile(r"^\[(\d\d:\d\d:\d\d)\] NOTE: (.*)$\n?", re.M)
# One note in a finished notes block: "- **HH:MM:SS** text" (time optional).
_NOTE_ITEM = re.compile(r"^- (?:\*\*(\d\d:\d\d:\d\d)\*\* )?(.*)$", re.M)
_NOTES_HEADING = re.compile(rf"## (?:{'|'.join(NOTES_HEADINGS.values())})")
_OUR_MARK = re.compile(r"<!--(?=[ \t]*/?(?:mic2md|voice2text):)")


# Where sound was lost: "[00:01:05] (not transcribed, 4 s)".
_GAP = r"\[\d\d:\d\d:\d\d\] \((?:not transcribed|no sound from the microphone), \d+ s\)"
_GAP_LINE = re.compile(rf"^{_GAP}$", re.M)
_SILENT_LINE = re.compile(r"\[\d\d:\d\d:\d\d\] \(no sound from the microphone, \d+ s\)")
_FORMATTING = str.maketrans("", "", "*_~`\\")


def gap_line(
    what: Literal["not transcribed", "no sound from the microphone"], seconds: float
) -> str:
    """The text of a line for sound that is missing. It stays in every version of the text."""
    return f"({what}, {max(1, round(seconds))} s)"


def drop_gaps(text: str) -> str:
    """Only what was said, for the models that shouldn't read about missing sound."""
    return _GAP_LINE.sub("", text).strip()


def keep_gaps(source: str, polished: str) -> str:
    """``polished`` with the gaps of ``source`` that the model left out, at the end."""
    there = re.findall(_GAP, polished.translate(_FORMATTING))
    missing = Counter(_GAP_LINE.findall(source)) - Counter(there)
    lost = [line for line in dict.fromkeys(_GAP_LINE.findall(source)) if line in missing]
    return "\n\n".join([polished.rstrip(), *lost]) if lost else polished


def _close_raw_sections(text: str) -> str:
    return re.sub(r"<details>(?=\s*<summary>Raw transcript</summary>)", "<details >", text)


def safe_markdown(text: str) -> str:
    """A model's text, unable to pass for a part of the file that mic2md writes itself.

    Its answer could otherwise hold (or end) the block with typed notes, the summary or the original
    of older files, and the real one would be lost at the next run."""
    text = _close_raw_sections(strip_control(text).replace("<!--", "<! --"))
    return re.sub(rf"^(\[\d\d:\d\d:\d\d\]) {NOTE_MARK}", r"\1 Note:", text, flags=re.M)


_SLUG_CHARS = re.compile(r"[^A-Za-z0-9]+")
_TITLE_MAX_LEN = 20


def slugify_title(title: str) -> str:
    """Lowercase-hyphenated, max 20 chars; empty if ``title`` has no word characters."""
    slug = _SLUG_CHARS.sub("-", title.strip()).strip("-").lower()
    return slug[:_TITLE_MAX_LEN].rstrip("-")


def session_filename(started: datetime, title: str = "") -> str:
    """ISO 8601 timestamp (``-`` instead of ``:``) plus an optional ``-<slug>`` suffix."""
    slug = slugify_title(title)
    suffix = f"-{slug}" if slug else ""
    return started.strftime("%Y-%m-%dT%H-%M-%S") + suffix + ".md"


def session_path(
    output_dir: Path,
    started: datetime,
    title: str = "",
    session_type: SessionType = DEFAULT_TYPE,
) -> Path:
    """``<output_dir>/transcripts/<type>/YYYY-MM/<ISO timestamp>[-<title slug>].md``."""
    month = f"{started:%Y-%m}"
    return (
        output_dir / TRANSCRIPTS_DIR / session_type.value / month / session_filename(started, title)
    )


def format_duration(td: timedelta) -> str:
    total = int(td.total_seconds())
    return f"{total // 3600:02d}:{total % 3600 // 60:02d}:{total % 60:02d}"


def _one_line(value: object) -> str:
    # "<!--" would start one of the document's own markers (summary, notes).
    return strip_control(" ".join(str(value).splitlines())).replace("<!--", "<! --")


def render_front_matter(meta: dict[str, str]) -> str:
    """Flat ``key: value`` lines. Line breaks in a value (a pasted or imported title) become
    spaces, so it can't add keys of its own or end the block, and it can't open a comment."""
    lines = (f"{_one_line(k)}: {_one_line(v)}".rstrip() + "\n" for k, v in meta.items())
    return "---\n" + "".join(lines) + "---\n"


def format_tags(tags: list[str]) -> str:
    """One-line YAML flow list (``[a, b]``): stays flat, and Obsidian reads it as tags."""
    return "[" + ", ".join(tags) + "]" if tags else ""


def parse_tags(value: str) -> list[str]:
    """Inverse of :func:`format_tags`; also accepts a bare comma-separated list."""
    return [t.strip().strip("\"'") for t in value.strip().strip("[]").split(",") if t.strip()]


def normalize_tag(tag: str) -> str:
    """``"#Q4 Budget"`` → ``"q4-budget"``; keeps letters (incl. å/ä/ö), digits and hyphens."""
    # NFC: macOS often gives "å" as "a" and a combining ring, which would be dropped below.
    tag = unicodedata.normalize("NFC", tag)
    tag = re.sub(r"[\s_/]+", "-", tag.strip().lstrip("#").lower())
    tag = re.sub(r"[^\w-]", "", tag).replace("_", "-")
    return re.sub(r"-{2,}", "-", tag).strip("-")


def normalize_tags(tags: list[str]) -> list[str]:
    """Every tag normalized, without duplicates or empty ones."""
    return list(dict.fromkeys(t for tag in tags if (t := normalize_tag(tag))))


def merge_tags(user: list[str], llm: list[str]) -> list[str]:
    """The tags to show: the user's first, then the LLM's; normalized, unique, at most 8."""
    return normalize_tags([*user, *llm])[:MAX_TAGS]


def failed_steps(meta: dict[str, str]) -> list[str]:
    """The LLM steps that were started but didn't finish (``failed: polish, summary``)."""
    return [s.strip() for s in meta.get("failed", "").split(",") if s.strip()]


def user_tags(meta: dict[str, str]) -> list[str]:
    """The tags the user chose (``user_tags:``), which LLM passes never replace."""
    return parse_tags(meta.get("user_tags", ""))


def _read_head(lines: Iterable[str]) -> tuple[list[str], int | None, bool]:
    """The lines up to the end of the front matter, the number of its opening ``---`` (None if the
    text starts with something else), and whether there is a closing one.

    Editors add a byte order mark, blank lines before it or spaces after the dashes."""
    head: list[str] = []
    opened: int | None = None
    for line in lines:
        head.append(line)
        visible = line if line.isascii() else INVISIBLE.sub("", line)
        if _FENCE.fullmatch(visible):
            if opened is not None:
                return head, opened, True
            opened = len(head) - 1
        elif opened is None and visible.strip():
            break
    return head, opened, False


def split_front_matter(text: str) -> tuple[dict[str, str], str]:
    """(front matter, everything after it), for any Markdown file.

    Text that starts like front matter but can't be read as such is all body, marked sensitive:
    it may have had that mark.
    """
    head, opened, closed = _read_head(io.StringIO(text, newline="\n"))
    if opened is None:
        # Something like " ---", "----" or "--- x".
        dashes = head and INVISIBLE.sub("", head[-1]).lstrip().startswith("---")
        return ({"sensitive": "true"} if dashes else {}), text
    if closed:
        meta = _parse_block("".join(head[opened + 1 : -1]))
        if meta is not None:
            return meta, text[sum(map(len, head)) :]
    return {"sensitive": "true"}, text


def _parse_block(block: str) -> dict[str, str] | None:
    """The ``key: value`` lines of a front matter block, or None if it isn't one.

    YAML block lists (Obsidian writes ``tags:`` that way) become the flat form used here.
    """
    lines = [line for line in block.splitlines() if line.strip()]
    # "<!--": the closing --- is missing, and the one found is from the document itself.
    # "{": YAML's other notation, which this parser doesn't read.
    if any(line.startswith(("<!--", "{")) for line in lines):
        return None
    meta: dict[str, str] = {}
    lists: dict[str, list[str]] = {}
    last = ""
    for line in lines:
        key, sep, value = line.partition(":")
        key, value = key.strip(), value.strip()
        if not key.isascii():
            key = INVISIBLE.sub("", key).strip()
        if (mark := _sensitive_value(line)) is not None:
            # With duplicates, one that says yes wins.
            if not is_sensitive(meta):
                meta["sensitive"] = mark
            if key.strip(" \t-\"'{?").lower() == "sensitive":
                last = ""
                continue
            # Another key or list item that starts with the word: a yes, and kept as well.
        if last and not meta[last] and (item := _LIST_ITEM.match(line)):
            lists.setdefault(last, []).append((item[1] or "").strip())
        elif sep:
            meta[key] = value
            lists.pop(key, None)
            last = key
    for key, items in lists.items():
        items = [i for i in items if i]
        if key == "participants":  # a plain comma-separated line
            meta[key] = ", ".join(i.strip("\"'") for i in items)
        else:
            meta[key] = format_tags(items)
    return meta if meta or not lines else None


def _set_line(head: str, key: str, value: str) -> str:
    """Front matter, with its dashes, with another value for ``key``. The rest of it stays as
    someone wrote it, also what this program can't read."""
    lines = head.splitlines(keepends=True)
    end = max(i for i, line in enumerate(lines) if _FENCE.fullmatch(INVISIBLE.sub("", line)))
    new = f"{key}: {value}" + ("\r\n" if "\r\n" in head else "\n")
    old = [i for i, line in enumerate(lines[:end]) if re.match(rf"{key}[ \t]*:", line)]
    if old:
        lines[old[-1]] = new
    else:
        lines.insert(end, new)
    return "".join(lines)


def read_front_matter(path: Path) -> dict[str, str]:
    """The front matter of a file, however long, without reading the rest of it."""
    with path.open(encoding="utf-8", errors="replace") as fh:
        return split_front_matter("".join(_read_head(fh)[0]))[0]


def _note_items(notes: list[str]) -> list[str]:
    items = []
    for note in notes:
        m = re.match(r"\[(\d\d:\d\d:\d\d)\] (.*)", note, re.S)
        items.append(f"- **{m[1]}** {m[2]}" if m else f"- {note}")
    return items


def format_notes(notes: list[str], language: str) -> str:
    """The notes block for the end of a document; ``notes`` are ``[HH:MM:SS] text`` lines."""
    items = _note_items(notes)
    heading = NOTES_HEADINGS.get(language, NOTES_HEADINGS["en"])
    return f"{NOTES_OPEN}\n## {heading}\n\n" + "\n".join(items) + f"\n{NOTES_CLOSE}\n"


def _find_block(
    text: str, opening: re.Pattern, closing: re.Pattern, start: int = 0
) -> tuple[int, int, int, int] | None:
    """Where the first block starts, its contents start and end, and where it ends.

    Two searches rather than one ``open(.*?)close``, which takes quadratic time on a file with
    many openings and no closing.
    """
    if not (first := opening.search(text, start)):
        return None
    if not (last := closing.search(text, first.end())):
        return None
    return first.start(), first.end(), last.start(), last.end()


def _find_summary(text: str) -> tuple[int, str, int] | None:
    """(start, contents, end) of the summary block, with the ``---`` that follows it."""
    if not (block := _find_block(text, _SUMMARY_OPEN, _SUMMARY_CLOSE)):
        return None
    start, inner, inner_end, end = block
    return start, text[inner:inner_end].strip(), _SUMMARY_TAIL.match(text, end).end()


def _drop_summary(text: str) -> str:
    return text[: found[0]] + text[found[2] :] if (found := _find_summary(text)) else text


def _find_notes(text: str) -> tuple[int, str, int] | None:
    """(start, contents, end) of the notes block, with the white space around it."""
    if not (block := _find_block(text, _NOTES_OPEN, _NOTES_CLOSE)):
        return None
    start, inner, inner_end, end = block
    contents = text[inner:inner_end].removeprefix("\n").removesuffix("\n")
    return len(text[:start].rstrip()), contents, _SPACE.match(text, end).end()


def find_actions(text: str) -> list[tuple[int, int, int, int]]:
    """Every actions block: where it starts, its contents start and end, and where it ends, with the
    ``---`` that follows. Normally there is one.

    Without its end marker the block goes to our comment at the end of it, else to the ``---`` or
    the title after it. Without those, or its start marker, it is the lines around the marker that
    look like its contents."""
    found: list[tuple[int, int, int, int]] = []
    opened: re.Match | None = None

    def add(start: int, inner: int, inner_end: int, end: int) -> None:
        found.append((start, inner, inner_end, _SUMMARY_TAIL.match(text, end).end()))

    def close_early(limit: int) -> None:
        end = opened.end()
        if other := _ANY_MARK.search(text, end, limit):
            limit = other.start()
        last = _LEDGER_LINE.search(text, end, limit)
        if last:
            end = last.end()
        elif after := _AFTER_ACTIONS.search(text, end, limit):
            end = limit = after.start()
        while end < limit:
            line_end = text.find("\n", end, limit) + 1 or limit
            if end > opened.end() and not _ACTIONS_LINE.match(text[end:line_end]):
                break
            end = line_end
        # Lines below our comment are the block's only if the line or title after it is still there:
        # else they may be a list that the text starts with.
        if last and not _AFTER_ACTIONS.match(text, end):
            end = last.end()
        add(opened.start(), opened.end(), end, end)

    for m in _ACTIONS_MARK.finditer(text):
        if not m[1]:
            if opened:
                close_early(m.start())
            opened = m
        elif opened:
            add(opened.start(), opened.end(), m.start(), m.end())
            opened = None
        else:
            start, limit = m.start(), found[-1][3] if found else 0
            while start > limit:
                line = max(text.rfind("\n", limit, start - 1) + 1, limit)
                if not _ACTIONS_LINE.match(text[line:start]):
                    break
                start = line
            add(start, start, m.start(), m.end())
    if opened:
        close_early(len(text))
    return found


def _drop_actions(body: str) -> str:
    parts, at = [], 0
    for start, _, _, end in find_actions(body):
        parts.append(body[at:start])
        at = end
    return "".join([*parts, body[at:]])


def extract_actions(text: str) -> str | None:
    """The contents of the actions block, as they are; None without one."""
    body = split_front_matter(text)[1]
    found = [body[start:end].strip("\n") for _, start, end, _ in find_actions(body)]
    return "\n\n".join(found) if found else None


def _actions_block(contents: str) -> str:
    return f"{ACTIONS_OPEN}\n{contents}\n{ACTIONS_CLOSE}\n\n---\n\n"


def insert_actions(
    path: Path,
    meta: dict[str, str],
    text: str,
    contents: str,
    before: bytes | None = None,
) -> None:
    """Put the actions block where it was, else after the summary; keep the rest verbatim.
    Without ``contents`` the block is removed."""
    body = split_front_matter(text)[1].lstrip()
    found, summary = find_actions(body), _find_summary(body)
    if found and not (summary and summary[0] < found[0][0] < summary[2]):
        start = found[0][0]
    else:  # none, or one that was moved into the summary, where it would be replaced
        body = _drop_actions(body)
        summary = _find_summary(body)
        start = summary[2] if summary else 0
    block = _actions_block(contents) if contents else ""
    content = body[:start] + block + _drop_actions(body[start:]).lstrip("\n")
    atomic_write(path, render_front_matter(meta) + "\n" + content, before=before)


def _find_raw_section(text: str, start: int = 0) -> tuple[int, str, int] | None:
    if not (block := _find_block(text, _RAW_SECTION_OPEN, _RAW_SECTION_CLOSE, start)):
        return None
    start, inner, inner_end, end = block
    return start, text[inner:inner_end].strip(), end


def _drop_raw_notes(text: str) -> str:
    """Without the typed ``NOTE:`` lines; the blank lines before one go with it."""
    parts, end = [], 0
    for m in _RAW_NOTE.finditer(text):
        parts += [text[end : m.start()].rstrip("\n"), "\n"]
        end = m.end()
    return "".join([*parts, text[end:]])


def extract_notes(text: str) -> list[str]:
    """Typed notes as ``[HH:MM:SS] text`` lines, from a notes block or raw ``NOTE:`` lines. What
    someone typed in the block in an editor is a note per line, without a time."""
    text = _drop_actions(split_front_matter(text)[1])
    if not (found := _find_notes(text)):
        return [f"[{t}] {note}" for t, note in _RAW_NOTE.findall(text)]
    notes = []
    for line in found[1].split("\n"):
        if m := _NOTE_ITEM.fullmatch(line):
            if m[2].strip():
                notes.append(f"[{m[1]}] {m[2]}" if m[1] else m[2])
        elif re.search(r"[^\s\-*_#>]", line) and not _NOTES_HEADING.fullmatch(line.strip()):
            notes.append(re.sub(r"\A#{1,6}[ \t]+", "", line.strip()))
    return notes


def carried_notes(text: str) -> list[str] | str:
    """The notes for :func:`write_final` to keep: what is between the marks as it is, but for marks
    of ours in it, or those of :func:`extract_notes` in a file without a notes block."""
    body = _drop_actions(_drop_summary(split_front_matter(text)[1]))
    if not (block := _find_block(body, _NOTES_OPEN, _NOTES_CLOSE)):
        return extract_notes(text)
    start, inner, inner_end, end = block
    contents = _close_raw_sections(_OUR_MARK.sub("<! --", body[inner:inner_end]))
    # Those typed as "NOTE:" lines in the finished text, which isn't kept.
    there = extract_notes(text)
    lines = [f"[{t}] {n}" for t, n in _RAW_NOTE.findall(body[:start] + "\n" + body[end:])]
    if items := _note_items([n for n in lines if n not in there]):
        contents = contents.rstrip("\n") + "\n" + "\n".join(items) + "\n"
    return contents


def _strip_blocks(text: str) -> tuple[dict[str, str], str]:
    """(front matter, body without the summary and actions blocks and typed notes)."""
    meta, body = split_front_matter(text)
    body = _drop_actions(_drop_summary(body))
    if notes := _find_notes(body):
        body = body[: notes[0]] + "\n" + body[notes[2] :]
    return meta, _drop_raw_notes(body)


def same_transcript(a: str, b: str) -> bool:
    """Whether two versions of a file have the same text, whatever else is new in them."""
    return _strip_blocks(a)[1].split() == _strip_blocks(b)[1].split()


def parse_document(text: str) -> tuple[dict[str, str], str]:
    """Split a session file into (front matter, transcript).

    The transcript is the raw text when the file still has it, otherwise the polished body.
    The summary and actions blocks added by ``summarize`` and typed notes are never part of it.
    """
    meta, body = _strip_blocks(text)
    if raw := _find_raw_section(body):
        return meta, raw[1]
    return meta, _TRANSCRIPT_HEADING.sub("", body).strip()


def readable_body(text: str) -> str:
    """The text to read: like the transcript of :func:`parse_document`, but the polished text
    also for old files that keep the raw transcript in a section of its own."""
    _, body = _strip_blocks(text)
    parts, end = [], 0
    while raw := _find_raw_section(body, end):
        parts.append(body[end : raw[0]])
        end = raw[2]
    return _TRANSCRIPT_HEADING.sub("", "".join([*parts, body[end:]])).strip()


# A hash of what the LLM wrote, in the front matter: another text now is the user's.
BODY_HASH = "body_hash"
SUMMARY_HASH = "summary_hash"


def text_hash(text: str) -> str:
    """The same for texts that differ only in line endings, spaces at the end of lines and the
    number of empty lines, which editors change by themselves. It begins with a letter, or YAML
    could take it for a number and write it in another way."""
    lines = (line.rstrip() for line in text.strip().splitlines())
    plain = re.sub(r"\n{3,}", "\n\n", "\n".join(lines))
    return "h" + hashlib.sha256(plain.encode("utf-8", errors="replace")).hexdigest()[:16]


def _render(meta: dict[str, str], content: str, key: str, read: Callable[[str], str]) -> str:
    """The file, with a hash of what ``read`` finds in it."""
    meta = {**meta, key: text_hash(read(render_front_matter({}) + "\n" + content))}
    return render_front_matter(meta) + "\n" + content


RAW_SUFFIX = ".raw.md"


def raw_path(path: Path) -> Path:
    """Where the original transcript of the session file ``path`` is kept."""
    return path.with_name(path.stem + RAW_SUFFIX)


# The kept original, and older ones that were set aside (<name>.raw.1.md).
RAW_NAME = re.compile(r"\.raw(?:\.\d+)?\.md\Z", re.I)


def is_raw_path(path: Path) -> bool:
    """Whether the file is a kept original, also through a link with another name."""
    return any(RAW_NAME.search(p.name) for p in (path, path.resolve()))


def has_text(data: bytes) -> bool:
    """Whether a session file has more than front matter and the heading it began with."""
    text = data.decode("utf-8", errors="replace").replace("\r\n", "\n")
    body = split_front_matter(text)[1] + "\n"
    return bool(INVISIBLE.sub("", _TRANSCRIPT_HEADING.sub("", body)).strip())


def originals(path: Path) -> list[Path]:
    """Every kept original of the session file ``path``, those set aside included."""
    try:
        beside = sorted(path.parent.iterdir())
    except FileNotFoundError:
        return []
    return [
        p
        for p in beside
        if (m := RAW_NAME.search(p.name)) and p.name[: m.start()].lower() == path.stem.lower()
    ]


def read_raw(path: Path) -> str | None:
    """The kept original of the session file ``path``, or None if there is none."""
    try:
        return raw_path(path).read_text(encoding="utf-8").strip() or None
    except FileNotFoundError:
        return None


def keep_raw(path: Path, raw: str) -> None:
    """Save the original transcript beside the session file, unless one is already kept.

    Call it before the polished text is written, so a crash in between leaves both the raw
    session file and its copy.
    """
    if read_raw(path) is not None or not raw.strip():
        return
    atomic_write(raw_path(path), raw.strip() + "\n", sync=True)


def set_aside_raw(path: Path) -> Path:
    """Rename the kept original to a free ``<name>.raw.<n>.md``, so another can take its place."""
    n = 1
    while (target := path.with_name(f"{path.stem}.raw.{n}.md")).exists():
        n += 1
    raw_path(path).rename(target)
    return target


def keep_replaced(path: Path, text: str) -> Path:
    """Save a text that you changed, and that is about to be replaced, as the next free
    ``<name>.raw.<n>.md``: beside the originals, so that it goes where the session goes."""
    n = 1
    while True:
        target = path.with_name(f"{path.stem}.raw.{n}.md")
        try:
            atomic_write(target, text.strip() + "\n", sync=True, new=True)
            return target
        except FileExistsError:
            n += 1


class PolishSource(NamedTuple):
    text: str
    is_original: bool  # may be kept as the original
    replaces_original: bool  # a kept original with another text must be set aside first


def polish_source(path: Path, text: str) -> PolishSource:
    """The transcript to polish for the session file ``path`` with the content ``text``.

    - Never polished (no ``llm_model``): the session's own text. It is newer than a kept original
      that says something else, e.g. when it was edited after a run that stopped halfway.
    - Polished: the kept ``.raw.md``, else the raw section of files from older versions. A polished
      body is all that is left of some old files; it can be polished again but must not be kept
      as the original.
    """
    meta, body = split_front_matter(text)
    own = parse_document(text)[1]
    kept = read_raw(path)
    if meta.get("llm_model"):
        if kept is not None:
            return PolishSource(kept, True, False)
        return PolishSource(own, _find_raw_section(body) is not None, False)
    if kept is not None and (not own or own.split() == kept.split()):
        return PolishSource(kept, True, False)
    return PolishSource(own, True, kept is not None)


def name_taken(output_dir: Path, month: str, name: str) -> bool:
    """Whether a session of any type, or the original left by a deleted one, uses the name.

    The name is the session's id, so it must be unique across the type folders.
    """
    transcripts = output_dir / TRANSCRIPTS_DIR
    folders = [output_dir, transcripts / month, *transcripts.glob(f"*/{month}")]
    return any((d / name).exists() or originals(d / name) for d in folders)


def free_session_path(
    output_dir: Path, started: datetime, title: str = "", session_type: SessionType = DEFAULT_TYPE
) -> Path:
    """``session_path``, moved on to the next free second if the name is taken."""
    path = session_path(output_dir, started, title, session_type)
    while name_taken(output_dir, path.parent.name, path.name):
        started += timedelta(seconds=1)
        path = session_path(output_dir, started, title, session_type)
    return path


def own_transcript(text: str) -> tuple[str, bool]:
    """(transcript in the session file itself, whether it is the original).

    The original is the raw section of files from older versions, or the body of a session that
    was never polished. A polished body (``llm_model`` in the front matter) is all that is left of
    some old files; it can be polished again but must not be kept as the original.
    """
    meta, transcript = parse_document(text)
    return transcript, not meta.get("llm_model") or _find_raw_section(text) is not None


def _open_private(name: str, flags: int) -> int:
    return os.open(name, flags, 0o600)


class SessionWriter:
    """Writes the raw transcript to disk as it is produced so nothing is lost on a crash."""

    def __init__(
        self,
        output_dir: Path,
        started: datetime,
        language: str,
        whisper_model: str,
        extra_meta: dict[str, str] | None = None,
        session_type: SessionType = DEFAULT_TYPE,
    ) -> None:
        self.started = started.astimezone()
        title = _file_title(extra_meta or {})
        self.path = free_session_path(output_dir, self.started, title, session_type)
        self.meta = {
            "date": self.started.isoformat(timespec="seconds"),
            "language": language,
            "whisper_model": whisper_model,
            "type": session_type.value,
            **(extra_meta or {}),
        }
        self.lines: list[str] = []
        # Typed notes, "[HH:MM:SS] text"; kept apart so raw_text is speech only.
        self.notes: list[str] = []
        # What finalize() had to do because recorded lines were gone from the file, for the user.
        self.recovered = ""
        # Lines and notes that couldn't be written yet, as they should be in the file.
        self.unsaved: list[str] = []
        self.path.parent.mkdir(parents=True, exist_ok=True)
        heading = f"# Transcript {self.started:%Y-%m-%d %H:%M}\n\n"
        # What the file holds, as long as nobody else changes it.
        self._written = render_front_matter(self.meta) + "\n" + heading
        # Mode "x": never write over a session that took the name just now.
        with open(self.path, "x", encoding="utf-8", opener=_open_private) as fh:
            fh.write(self._written)

    @property
    def raw_text(self) -> str:
        return "\n\n".join(self.lines)

    @property
    def has_speech(self) -> bool:
        """Whether there is any text of what was said, not only notes or lines about gaps."""
        return bool(drop_gaps(self.raw_text))

    def append(self, text: str, at: float | None = None) -> str:
        """Add a finished line; ``at`` (seconds into the session) becomes a [HH:MM:SS] prefix.
        Returns the line as it is in the file."""
        self.lines.append(self._line(text, at))
        self._save(self.lines[-1])
        return self.lines[-1]

    def _line(self, text: str, at: float | None) -> str:
        # Said aloud, "NOTE:" would look like a typed note, which the LLM passes leave out.
        text = re.sub(rf"\A{NOTE_MARK}", NOTE_MARK.capitalize(), text)
        stamp = "" if at is None else f"[{format_duration(timedelta(seconds=at))}] "
        return stamp + text

    def replace(self, line: str, text: str, at: float | None = None) -> None:
        """Put ``text`` in the place of a line of :meth:`append`; without text, remove the line.

        If the line is no longer in the file, the text goes at the end."""
        new = self._line(text, at) if text else ""
        i = self.lines.index(line)
        self.lines[i : i + 1] = [new] if new else []
        if line in self.unsaved:
            i = self.unsaved.index(line)
            self.unsaved[i : i + 1] = [new] if new else []
            return
        try:
            with self._lock():
                now = self._read()
                if now is None:  # moved or deleted
                    now = self._written
                if line in now:
                    changed = self._swap(now, line, new)
                    atomic_write(self.path, changed.encode("utf-8", errors="surrogateescape"))
                    self._written = self._swap(self._written, line, new)
                    return
        except OSError:
            if new:
                self.unsaved.append(new)
            raise
        if new:
            self._save(new)

    @staticmethod
    def _swap(text: str, line: str, new: str) -> str:
        """``text`` with ``new`` for ``line``; what someone typed on the same line stays."""
        if not new:
            alone = rf"^{re.escape(line)}[ \t]*(?:\r?\n|\Z)(?:\r?\n)?"
            text, found = re.subn(alone, "", text, count=1, flags=re.M)
            if found:
                return text
        return text.replace(line, new, 1)

    def _read(self) -> str | None:
        """The file as it is, also when it isn't valid UTF-8 any more; None if it is gone."""
        try:
            return self.path.read_bytes().decode("utf-8", errors="surrogateescape")
        except FileNotFoundError:
            return None

    def append_note(self, text: str, at: float | None = None) -> None:
        """Add a typed note; it goes to the file right away, marked so it isn't speech.

        On one line, cut at MAX_NOTE_CHARS, and unable to open a comment like the notes block's."""
        text = " ".join(text.split())[:MAX_NOTE_CHARS].rstrip().replace("<!--", "<! --")
        stamp = format_duration(timedelta(seconds=at or 0))
        self.notes.append(f"[{stamp}] {text}")
        self._save(f"[{stamp}] {NOTE_MARK} {text}")

    @contextlib.contextmanager
    def _lock(self) -> Iterator[None]:
        """Another command may be replacing the file, and would lose what is written meanwhile. A
        lock that isn't released in time must not lose it either."""
        with ExitStack() as stack:
            with contextlib.suppress(TimeoutError):
                stack.enter_context(file_lock(self.path, timeout=2.0))
            yield

    def _save(self, text: str) -> None:
        """Append to the file. After a failure (OSError) the next call saves this text as well."""
        self.unsaved.append(text)
        with self._lock():
            self._append_unsaved()

    def _append_unsaved(self) -> None:
        text = "".join(f"{line}\n\n" for line in self.unsaved)
        try:
            fh = open(self.path, "r+b", buffering=0)  # noqa: SIM115
        except FileNotFoundError:  # moved or deleted: what was in it is still known here
            atomic_write(self.path, self._written + text)
        else:
            with fh:
                end = fh.seek(0, os.SEEK_END)
                data = memoryview(text.encode("utf-8"))
                if end and self._last_byte(fh) != b"\n":  # an editor left the last line open
                    data = memoryview(b"\n\n" + data)
                try:
                    while data:
                        data = data[fh.write(data) :]
                except BaseException:
                    # Half a line on a full disk; all of it is written again next time.
                    with contextlib.suppress(OSError):
                        fh.truncate(end)
                    raise
        self._written += text
        self.unsaved.clear()

    @staticmethod
    def _last_byte(fh) -> bytes:
        fh.seek(-1, os.SEEK_END)
        return fh.read(1)

    def finalize(self, ended: datetime) -> None:
        """Complete the file: the duration, and the typed notes in a section of their own.

        A file that someone changed during the recording (a remark, or a mark that it is sensitive)
        stays as they left it, but for the duration and lines that aren't in it yet."""
        self.meta["duration"] = format_duration(ended.astimezone() - self.started)
        with self._lock():
            now = self._changed_text()
            if now is None:
                write_final(self.path, self.meta, self.raw_text, None, notes=self.notes)
            else:
                self._complete(now)
        self.unsaved.clear()

    def _changed_text(self) -> str | None:
        """The file's text if someone else changed it; None if not, or if it is gone or empty."""
        now = self._read()
        return None if now is None or not now.strip() or now == self._written else now

    def _complete(self, now: str) -> None:
        waiting = list(self.unsaved)
        lost = [line for line in self.lines if line not in now and line not in waiting]
        add = [*self._lost_notes(now, waiting), *waiting]
        # If the writing fails, whoever shows ``unsaved`` must show these as well.
        self.unsaved = [*lost, *add]
        if lost and not parse_document(now)[1]:
            add = [*self.lines, *(text for text in add if text not in self.lines)]
            self.recovered = (
                "The file was replaced by an older version while recording. "
                "The lines that were missing are back in it."
            )
        elif lost:
            keep_raw(self.path, self.raw_text)
            self.recovered = (
                "The file was changed while recording, and some recorded lines are not in it now. "
                f"All of them are in {raw_path(self.path).name}."
            )
        meta, body = split_front_matter(now)
        if body != now:
            head = now[: len(now) - len(body)]
            head = _set_line(head, "duration", self.meta["duration"])
            if is_sensitive(self.meta) and "sensitive" not in meta:
                head = _set_line(head, "sensitive", "true")
            now = head + body
        elif is_sensitive(self.meta) and not is_sensitive(meta):  # it has no front matter now
            now = render_front_matter(self.meta) + "\n" + body.lstrip("\r\n")
        if add:
            now = "\n\n".join([now.rstrip("\r\n"), *add]) + "\n\n"
        atomic_write(self.path, now.encode("utf-8", errors="surrogateescape"))

    def _lost_notes(self, now: str, waiting: list[str]) -> list[str]:
        """The typed notes that are missing in ``now``, as lines for the file. One with the same
        time but another text was edited, and is not missing."""
        there = extract_notes(now)
        times = Counter(note[:10] for note in there)
        lines = []
        for note in self.notes:
            line = f"{note[:10]} {NOTE_MARK}{note[10:]}"
            if line in waiting:
                continue
            if times[note[:10]] > 0:
                times[note[:10]] -= 1
            elif note not in there:
                lines.append(line)
        return lines

    def discard_if_empty(self) -> bool:
        """Remove the file if nothing was said or typed. A sentence that couldn't be transcribed was
        said; that the microphone was silent for a while is not worth a file."""
        said = [line for line in self.lines if not _SILENT_LINE.fullmatch(line)]
        if not said and not self.notes and self._changed_text() is None:
            self.path.unlink(missing_ok=True)
            return True
        return False


def extract_summary(text: str) -> str | None:
    """The summary block's contents, if the document has one; without an actions block in it."""
    found = _find_summary(split_front_matter(text)[1])
    return _drop_actions(found[1]).strip() if found else None


def _rescue_actions(summary: str, actions: str, language: str) -> tuple[str, str]:
    """(summary, contents of the actions block) after moving to the second what is a list of
    actions in the first: whole blocks, and task lines with the lines under them. We never put
    any there, so the user did, and the summary is replaced by the next one."""
    blocks = [summary[start:end].strip("\n") for _, start, end, _ in find_actions(summary)]
    kept: list[str] = []
    tasks: list[str] = []
    in_task = False
    for line in _drop_actions(summary).split("\n"):
        in_task = bool(_TASK_LINE.match(line)) or (
            in_task and line.startswith(("  ", "\t")) and bool(line.strip())
        )
        (tasks if in_task else kept).append(line)
    if not blocks and not tasks:
        return summary, actions
    contents = "\n\n".join(part for part in (actions.strip("\n"), *blocks) if part)
    if tasks:
        lines = contents.split("\n") if contents else []
        have = {line.rstrip() for line in lines}
        tasks = [t for t in tasks if t.rstrip() not in have]
        first = next((i for i, t in enumerate(lines) if t[:1].strip() and _TASK_LINE.match(t)), -1)
        if first < 0:
            heading = _ACTIONS_HEADINGS.get(language, _ACTIONS_HEADINGS["en"])
            tasks = [f"## {heading}", "", *tasks, *([""] if lines else [])]
        lines[max(first, 0) : max(first, 0)] = tasks
        contents = "\n".join(lines)
    return re.sub(r"\n{3,}", "\n\n", "\n".join(kept)).strip(), contents


def without_tasks(summary: str) -> str:
    """The summary but for what the user moved into it from the list of actions, which goes back."""
    return _rescue_actions(summary, "", "en")[0]


def _summary_block(summary: str) -> str:
    return f"{SUMMARY_OPEN}\n{safe_markdown(summary).strip()}\n{SUMMARY_CLOSE}\n\n---\n\n"


def import_document(output_dir: Path, started: datetime, meta: dict[str, str], body: str) -> Path:
    """Copy an external text into ``transcripts/<type>/YYYY-MM/`` as a session file.

    If a session (or the original left by a deleted one) already uses that second, the next
    free second is taken so the file name keeps the session pattern (and shows up in the index).
    """
    content = render_front_matter(meta) + "\n" + body.strip() + "\n"
    path = free_session_path(output_dir, started, _file_title(meta), session_type(meta))
    new_folder = not path.parent.exists()
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        atomic_write(path, content, sync=True, new=True)
    except FileExistsError:  # a recording or another import took the name just now
        return import_document(output_dir, started, meta, body)
    except BaseException:
        if new_folder:
            with contextlib.suppress(OSError):  # e.g. not empty after all
                path.parent.rmdir()
        raise
    return path


def insert_summary(
    path: Path,
    meta: dict[str, str],
    text: str,
    summary: str,
    before: bytes | None = None,
) -> None:
    """Put ``summary`` at the top of the body (replacing an old one); keep the rest verbatim.

    Actions that the user moved into the old one go to the actions block. A checkbox of the
    model's own becomes a plain list item, so that each one in a summary is the user's."""
    _, body = split_front_matter(text)
    body = body.lstrip()
    old = _find_summary(body)
    body = _drop_summary(body).lstrip()
    if old:
        found = find_actions(body)
        there = "\n\n".join(body[start:end].strip("\n") for _, start, end, _ in found)
        _, contents = _rescue_actions(old[1], there, meta.get("language", "en"))
        if contents != there:
            at = found[0][0] if found else 0
            body = body[:at] + _actions_block(contents) + _drop_actions(body[at:]).lstrip("\n")
    summary = _CHECKBOX.sub(r"\1", summary)
    content = _summary_block(summary) + body
    content = _render(
        meta, content, SUMMARY_HASH, lambda t: without_tasks(extract_summary(t) or "")
    )
    atomic_write(path, content, before=before)


def update_front_matter(path: Path, meta: dict[str, str], before: bytes | None = None) -> None:
    """Replace only the front matter; the body stays byte-for-byte the same."""
    _, body = split_front_matter(path.read_text(encoding="utf-8"))
    atomic_write(path, render_front_matter(meta) + "\n" + body.lstrip("\n"), before=before)


def write_final(
    path: Path,
    meta: dict[str, str],
    raw: str,
    polished: str | None,
    summary: str | None = None,
    notes: list[str] | str | None = None,
    actions: str | None = None,
    before: bytes | None = None,
) -> None:
    """``notes`` as a text is the contents of the block, see :func:`carried_notes`.
    ``summary`` and ``actions``, the contents of the actions block, are only carried over."""
    content = ""
    if summary:
        summary, actions = _rescue_actions(summary, actions or "", meta.get("language", "en"))
    if summary:
        content += _summary_block(summary)
    if actions:
        content += _actions_block(actions)
    if polished:
        content += safe_markdown(polished).strip() + "\n"
    else:
        started = meta.get("date", "")[:16].replace("T", " ")
        content += f"# Transcript {started}\n\n" + raw + "\n"
    if isinstance(notes, str):
        content += f"\n{NOTES_OPEN}{notes}{NOTES_CLOSE}\n"
    elif notes:
        content += "\n" + format_notes(notes, meta.get("language", "en"))
    if polished:
        content = _render(meta, content, BODY_HASH, readable_body)
    else:
        content = render_front_matter(meta) + "\n" + content
    atomic_write(path, content, before=before)
