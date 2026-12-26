"""Changes to parts of a session file. Everything else in it stays byte for byte.

Each function takes the whole text of the file as it is on disk, and returns it with the change.
They look at the text the way the parser in ``writer`` does, and read the result again: if it
doesn't say what was asked for, or if something else in it changed too, :class:`EditError` is raised
and nothing should be written.
"""

from __future__ import annotations

import re
import sys
from bisect import bisect_left
from collections.abc import Callable, Iterable

from mic2md.writer import (
    _FENCE,
    _LIST_ITEM,
    _NOT_SENSITIVE,
    _NOTE_ITEM,
    _TRANSCRIPT_HEADING,
    BODY_HASH,
    INVISIBLE,
    MAX_NOTE_CHARS,
    NOTE_MARK,
    SUMMARY_HASH,
    _find_block,
    _find_notes,
    _find_raw_section,
    _find_summary,
    _one_line,
    _sensitive_value,
    _summary_block,
    extract_actions,
    extract_notes,
    extract_summary,
    find_actions,
    format_notes,
    is_sensitive,
    readable_body,
    safe_markdown,
    split_front_matter,
    strip_control,
    text_hash,
    without_tasks,
)
from mic2md.writer import _NOTES_CLOSE as NOTES_CLOSE_MARK
from mic2md.writer import _NOTES_OPEN as NOTES_OPEN_MARK
from mic2md.writer import _RAW_NOTE as RAW_NOTE_LINE
from mic2md.writer import _SUMMARY_CLOSE as SUMMARY_CLOSE_MARK
from mic2md.writer import _SUMMARY_OPEN as SUMMARY_OPEN_MARK

# Set when the user changed what a new run of the step would replace.
SUMMARY_EDITED = "summary_edited"
BODY_EDITED = "body_edited"

Place = tuple[int, int]
Span = tuple[int, int, str]  # start, end, what to put there


class EditError(ValueError):
    """The file can't be changed that way; the message says why, without anything from the file."""


_UNREADABLE = "The front matter of the file can't be read. Correct it in your editor first."
_STRUCTURE = "The change doesn't fit the structure of the file. Make it in your editor instead."


def normalize(text: str) -> str:
    """With ``\\n`` as the only line ending, as the API reads files."""
    return text.replace("\r\n", "\n").replace("\r", "\n")


def _pairs(text: str) -> list[int]:
    """Where the ``\\r\\n`` of ``text`` are in ``normalize(text)``."""
    return [m.start() - n for n, m in enumerate(re.finditer("\r\n", text))]


def _splice(text: str, spans: Iterable[Span]) -> str:
    """``text`` with ``spans`` replaced. Their places are those in ``normalize(text)``; the new
    text gets the line endings that the file has."""
    pairs = _pairs(text)
    windows = len(pairs) * 2 > text.count("\n")
    parts, at, at_plain = [], 0, 0
    for start, end, new in sorted(spans, key=lambda s: s[:2]):
        start, end = max(start, at_plain), max(end, at_plain)  # one inside another
        at_plain = end
        start, end = start + bisect_left(pairs, start), end + bisect_left(pairs, end)
        parts += [text[at:start], new.replace("\n", "\r\n") if windows else new]
        at = end
    return "".join([*parts, text[at:]])


def is_edited(meta: dict[str, str], step: str, text: str) -> bool | None:
    """Whether the user has changed ``text``, which the LLM ``step`` would replace: through the API,
    or in an editor. None if that can't be known, in files from before the hashes."""
    # Without llm_model the edited text is what polish starts from, and it is kept as the original.
    if not text.strip() or (step == "polish" and not meta.get("llm_model")):
        return False
    mark, key = {
        "polish": (BODY_EDITED, BODY_HASH),
        "summary": (SUMMARY_EDITED, SUMMARY_HASH),
    }[step]
    if meta.get(mark, "").strip("\"' ").lower() not in {"", *_NOT_SENSITIVE}:
        return True
    if step == "summary":
        text = without_tasks(text)
    was = meta.get(key, "").strip("\"' ")
    return was != text_hash(text) if was else None


def replaces_edited(text: str, steps: Iterable[str]) -> list[str]:
    """Those of the LLM ``steps`` that would replace something the user has changed in the file."""
    text = normalize(text)
    meta = split_front_matter(text)[0]
    read = {"polish": readable_body, "summary": lambda t: extract_summary(t) or ""}
    return [step for step in steps if step in read and is_edited(meta, step, read[step](text))]


def _in_body(text: str, change: Callable[[str, dict[str, str]], str]) -> str:
    """``change`` with a file that has the same body but empty front matter, so that a long one is
    only read once; and then with the real front matter again."""
    plain = normalize(text)
    meta, body = split_front_matter(plain)
    if body == plain:
        return change(text, meta)
    head = len(plain) - len(body)
    head += bisect_left(_pairs(text), head)
    fence = "---\r\n" if "\r\n" in text[:head] else "---\n"
    return text[:head] + change(fence * 2 + text[head:], meta).removeprefix(fence * 2)


# --- front matter ---


def _key(line: str) -> str:
    key, sep, _ = line.partition(":")
    return INVISIBLE.sub("", key).strip() if sep else ""


def _is_mark(line: str) -> bool:
    """A line whose key is ``sensitive``, in one of the ways the parser accepts."""
    key = INVISIBLE.sub("", line.partition(":")[0]).strip().strip(" \t-\"'{?").lower()
    return _sensitive_value(line) is not None and key == "sensitive"


def set_keys(text: str, changes: dict[str, str | None]) -> str:
    """Give front matter keys other values; None removes the key. New keys go at the end."""
    plain = normalize(text)
    meta, body = split_front_matter(plain)
    new = {k: None if v is None else _one_line(v).strip() for k, v in changes.items()}
    if body == plain:
        if meta:
            raise EditError(_UNREADABLE)
        lines = "".join(f"{k}: {v}".rstrip() + "\n" for k, v in new.items() if v is not None)
        at = len(plain) - len(plain.removeprefix("\ufeff"))
        spans: list[Span] = [(at, at, f"---\n{lines}---\n\n")] if lines else []
    else:
        spans = _key_spans(plain[: len(plain) - len(body)], new)
    result = _splice(text, spans)
    now, body_now = split_front_matter(normalize(result))
    wanted = {**meta, **{k: v for k, v in new.items() if v is not None}}
    for k in [k for k, v in new.items() if v is None]:
        wanted.pop(k, None)
    if now != wanted or (body_now != body and body_now != "\n" + body.removeprefix("\ufeff")):
        raise EditError(_STRUCTURE)
    return result


def _key_spans(head: str, changes: dict[str, str | None]) -> list[Span]:
    lines = head.splitlines(keepends=True)
    fences = [i for i, line in enumerate(lines) if _FENCE.fullmatch(INVISIBLE.sub("", line))]
    first, last = fences[0] + 1, fences[-1]
    starts = [0]
    for line in lines:
        starts.append(starts[-1] + len(line))

    def end_of(i: int) -> int:
        """The line after the value that begins on line ``i``: a YAML list can follow it."""
        value = lines[i].partition(":")[2].strip()
        end = i + 1
        for j in range(i + 1, last):
            line = lines[j]
            if (not value and _LIST_ITEM.match(line.rstrip("\n"))) or (
                line[:1] in " \t" and line.strip() and ":" not in line
            ):
                end = j + 1
            elif line.strip():
                break
        return end

    spans: list[Span] = []
    for key, value in changes.items():
        new = "" if value is None else f"{key}: {value}".rstrip() + "\n"
        is_it: Callable[[str], bool] = (
            _is_mark if key == "sensitive" else lambda line, key=key: _key(line) == key
        )
        found = [i for i in range(first, last) if is_it(lines[i])]
        # The last one counts, but any "sensitive" that says yes does.
        drop = found if value is None else found[:-1] if key == "sensitive" else []
        spans += [(starts[i], starts[end_of(i)], "") for i in drop]
        if value is not None:
            i = found[-1] if found else last
            spans.append((starts[i], starts[end_of(i)] if found else starts[i], new))
    return spans


def set_sensitive(text: str, sensitive: bool) -> str:
    if is_sensitive(split_front_matter(normalize(text))[0]) == sensitive:
        return text
    result = set_keys(text, {"sensitive": "true" if sensitive else "false"})
    if is_sensitive(split_front_matter(normalize(result))[0]) != sensitive:
        raise EditError(_STRUCTURE)
    return result


# --- the text and the summary ---


class _Pieces:
    """What is left of a text when parts of it are taken away, and where that was."""

    def __init__(self, text: str, start: int, end: int) -> None:
        self._source = text
        self._parts = [(start, end)]

    @property
    def text(self) -> str:
        return "".join(self._source[a:b] for a, b in self._parts)

    def cut(self, *places: tuple[int, int]) -> None:
        """Take away parts; the places are those in :attr:`text`, in order. In one pass, since a
        file can have a hundred thousand of them."""
        left: list[Place] = []
        cuts = iter([*places, (sys.maxsize, sys.maxsize)])
        start, end = next(cuts)
        at = 0  # where the part begins in the text
        for a, b in self._parts:
            begin, size = 0, b - a
            while begin < size:
                if end <= at + begin:
                    start, end = next(cuts)
                    continue
                until = min(max(start - at, begin), size)
                if begin < until:
                    left.append((a + begin, a + until))
                begin = min(max(end - at, until), size)
            at += size
        self._parts = left

    def cut_actions(self) -> None:
        self.cut(*((start, end) for start, _, _, end in find_actions(self.text)))

    def replace(self, new: str, otherwise: int) -> list[Span]:
        """Put ``new`` where the first text is, and remove the rest; with no text, it goes to the
        place ``otherwise``. White space around the parts stays."""
        spans: list[Span] = []
        for a, b in self._parts:
            part = self._source[a:b]
            if part.strip():
                start = a + len(part) - len(part.lstrip())
                spans.append((start, a + len(part.rstrip()), "" if spans else new))
        return spans or [(otherwise, otherwise, f"\n{new}\n")]


def _body_pieces(plain: str) -> _Pieces:
    """The text that ``writer.readable_body`` gives, found in the same order."""
    head = len(plain) - len(split_front_matter(plain)[1])
    pieces = _Pieces(plain, head, len(plain))
    if found := _find_summary(pieces.text):
        pieces.cut((found[0], found[2]))
    pieces.cut_actions()
    text = pieces.text
    if found := _find_notes(text):
        # One line break stays, so that the text on both sides isn't joined.
        start = min(found[0] + 1, found[2]) if text[found[0]].isspace() else found[0]
        pieces.cut((start, found[2]))
    pieces.cut(*(m.span() for m in RAW_NOTE_LINE.finditer(pieces.text)))
    text, sections, at = pieces.text, [], 0
    while found := _find_raw_section(text, at):
        sections.append((found[0], found[2]))
        at = found[2]
    pieces.cut(*sections)
    if m := _TRANSCRIPT_HEADING.match(pieces.text):
        pieces.cut((0, m.end()))
    return pieces


def _others(plain: str) -> tuple:
    """All but the text and the summary, for a look at whether it is still the same."""
    meta, body = split_front_matter(plain)
    raw = _find_raw_section(body)
    return meta, extract_actions(plain), extract_notes(plain), raw and raw[1]


def clean_body(body: str) -> str:
    """The user's text, unable to pass for a part of the file that the program writes itself."""
    text = safe_markdown(normalize(body)).strip()
    while m := _TRANSCRIPT_HEADING.match(text + "\n"):  # it is only shown before the original
        text = text[m.end() :].strip()
    # After the summary a rule is taken for the one that ends it, and at the top of a file for the
    # start of front matter.
    text = re.sub(r"\A-{3,}(?=\s|\Z)", "***", text)
    return "\\" + text if text.startswith("---") else text


def set_body(text: str, body: str) -> str:
    """Replace the text that is read; summary, actions, notes and an old file's original stay."""
    return _in_body(text, lambda t, _: _set_body(t, body))


def _set_body(text: str, body: str) -> str:
    plain, new = normalize(text), clean_body(body)
    if new == readable_body(plain):
        return text
    if not INVISIBLE.sub("", new).strip():
        raise EditError("body: There is no text.")
    notes = _find_notes(plain)
    result = _splice(text, _body_pieces(plain).replace(new, notes[0] if notes else len(plain)))
    now = normalize(result)
    if (
        readable_body(now) != new
        or _others(now) != _others(plain)
        or extract_summary(now) != extract_summary(plain)
    ):
        raise EditError(_STRUCTURE)
    return result


def set_summary(text: str, summary: str) -> str:
    """Replace, add or (with no text) remove the summary; a list of actions in it stays."""
    return _in_body(text, lambda t, _: _set_summary(t, summary))


def _set_summary(text: str, summary: str) -> str:
    plain = normalize(text)
    new = safe_markdown(normalize(summary)).strip()
    if not INVISIBLE.sub("", new).strip():
        new = ""
    if new == (extract_summary(plain) or ""):
        return text
    head = len(plain) - len(split_front_matter(plain)[1])
    if block := _find_block(plain, SUMMARY_OPEN_MARK, SUMMARY_CLOSE_MARK, head):
        start, inner, inner_end, _ = block
        pieces = _Pieces(plain, inner, inner_end)
        pieces.cut_actions()
        if new:
            spans = pieces.replace(new, inner)
        else:
            end = head + _find_summary(plain[head:])[2]
            found = find_actions(plain[inner:inner_end])
            actions = [plain[inner + a : inner + b] for a, _, _, b in found]
            spans = [(start, end, "".join(f"{a.strip()}\n\n" for a in actions))]
    else:
        body = plain[head:]
        at = head + len(body) - len(body.lstrip())
        spans = [(at, at, ("" if at > head else "\n") + _summary_block(new))]
    result = _splice(text, spans)
    now = normalize(result)
    if (
        (extract_summary(now) or "") != new
        or _others(now) != _others(plain)
        or readable_body(now) != readable_body(plain)
    ):
        raise EditError(_STRUCTURE)
    return result


# --- notes ---

MAX_NOTE_AT = 99 * 3600 + 59 * 60 + 59  # the file has two digits for the hours


def clean_note(text: str, *, timed: bool = True) -> str:
    """One line, as ``SessionWriter.append_note`` writes it. A time that a note without one begins
    with mustn't be read as its own."""
    line = " ".join(strip_control(" ".join(text.split())).split())
    line = line[:MAX_NOTE_CHARS].rstrip().replace("<!--", "<! --")
    if not timed:
        line = re.sub(r"\A(?=(?:\*\*|\[)\d\d:\d\d:\d\d(?:\*\*|\]))", r"\\", line)
    return line if INVISIBLE.sub("", line).strip() else ""


def _stamp(at: int) -> str:
    return f"{at // 3600:02d}:{at % 3600 // 60:02d}:{at % 60:02d}"


def add_note(text: str, note: str, at: int | None) -> str:
    """Add a typed note at its time among the others; without a time it goes last. One that is
    there already, with the same time, isn't added again: the page may not have got the answer."""
    return _in_body(text, lambda t, meta: _add_note(t, note, at, meta.get("language", "en")))


def _add_note(text: str, note: str, at: int | None, language: str) -> str:
    plain = normalize(text)
    before = extract_notes(plain)
    entry = note if at is None else f"[{_stamp(at)}] {note}"
    if at is not None and entry in before:
        return text
    body = split_front_matter(plain)[1]
    head = len(plain) - len(body)
    block = _find_block(plain, NOTES_OPEN_MARK, NOTES_CLOSE_MARK, head)
    if block:
        _, inner, place, _ = block
        if at is not None:
            for m in _NOTE_ITEM.finditer(plain, inner, place):
                if m[1] and m[1] > _stamp(at):
                    place = m.start()
                    break
        item = f"- {note}\n" if at is None else f"- **{_stamp(at)}** {note}\n"
        spans = [(place, place, item if plain[place - 1] == "\n" else "\n" + item)]
    else:
        gap = "\n" * (2 - min(2, len(plain) - len(plain.rstrip("\n")))) if body.strip() else ""
        if before:  # typed while recording, in a file that was never completed
            entry = f"[{_stamp(at or 0)}] {note}"
            new = f"[{_stamp(at or 0)}] {NOTE_MARK} {note}\n"
        else:
            new = format_notes([entry], language)
        spans = [(len(plain), len(plain), gap + new)]
    result = _splice(text, spans)
    now = normalize(result)
    if (
        sorted(extract_notes(now)) != sorted([*before, entry])
        or readable_body(now) != readable_body(plain)
        or extract_summary(now) != extract_summary(plain)
        or extract_actions(now) != extract_actions(plain)
    ):
        raise EditError(_STRUCTURE)
    return result
