"""Texts that are longer than a model can read at once: how long they are, and cutting and joining
them. No model is called here; see ``llm.Calls``."""

from __future__ import annotations

import math
import re
from collections import Counter
from collections.abc import Iterable, Iterator, Sequence

from mic2md.writer import drop_gaps

_TOKENS = re.compile(r"[^\W\d_]+|\d|[^\w\s]|_|\n+")


def estimate_tokens(text: str) -> int:
    """How many tokens a model makes of ``text``, rather too many than too few.

    One per three letters, digit, sign or line break, and more for letters outside ASCII. Against
    the tokenizers of Qwen 3 and 3.5 this gives 0 to 15 % too many for Swedish speech with
    timestamps, 20 % for long Swedish compounds and 45 % for English.
    """
    count = 0
    for m in _TOKENS.finditer(text):
        word = m[0]
        extra = 0 if word.isascii() else len(word.encode("utf-8", "replace")) - len(word)
        count += ((len(word) + 2) // 3 if word[0].isalpha() else 1) + extra
    return count


# Where a line that is too long by itself is cut: after a sentence, else between words.
_CUTS = (re.compile(r"(?<=[.!?…])\s+"), re.compile(r"\s+"))


def _shorten(line: str, size: int, cuts: tuple[re.Pattern, ...] = _CUTS) -> Iterator[str]:
    """The pieces of a line, each at most ``size`` tokens; joined they are the line."""
    if estimate_tokens(line) <= size:
        yield line
        return
    if not cuts:
        step = max(1, size // 4)  # a character is at most four tokens
        yield from (line[i : i + step] for i in range(0, len(line), step))
        return
    start = 0
    for end in [*(m.end() for m in cuts[0].finditer(line)), len(line)]:
        if end > start:
            yield from _shorten(line[start:end], size, cuts[1:])
            start = end


def _is_heading(line: str) -> bool:
    return line.lstrip().startswith("#")


def split(text: str, size: int) -> list[str]:
    """``text`` in parts of at most ``size`` tokens and about the same length, cut between lines.

    Nothing is lost: joined, the parts are the text. A heading stays with the text after it."""
    pieces = [
        (piece, estimate_tokens(piece))
        for line in text.splitlines(keepends=True)
        for piece in _shorten(line, size)
    ]
    total = sum(tokens for _, tokens in pieces)
    target = total / max(1, math.ceil(total / size))
    parts: list[list[str]] = [[]]
    used = 0
    for piece, tokens in pieces:
        if parts[-1] and (used + tokens > size or (used >= target and piece.strip())):
            parts.append([])
            used = 0
            before = parts[-2]
            at = len(before)
            while at > 1 and (not before[at - 1].strip() or _is_heading(before[at - 1])):
                at -= 1
            moved = sum(map(estimate_tokens, before[at:]))
            # Not a whole part of headings: that would be moved again and again.
            fits = moved < target / 4 and moved + tokens <= size
            if fits and any(map(_is_heading, before[at:])):
                parts[-1], used = before[at:], moved
                del before[at:]
        parts[-1].append(piece)
        used += tokens
    return [joined for part in parts if (joined := "".join(part)).strip()]


def tail(text: str, size: int) -> str:
    """The last whole lines of ``text``, at most ``size`` tokens, without lines about gaps."""
    lines: list[str] = []
    for line in reversed(drop_gaps(text).splitlines()):
        size -= estimate_tokens(line) + 1
        if size < 0:
            break
        lines.append(line)
    return "\n".join(reversed(lines)).strip()


_HEADING_TIME = re.compile(r"\s*\(\d{2}:\d{2}:\d{2}\)\s*\Z")


def _heading_text(line: str) -> str:
    return _HEADING_TIME.sub("", line.lstrip("#").strip()).casefold()


def last_heading(document: str) -> str:
    """The last ``## `` heading, without its time."""
    found = [line for line in document.splitlines() if line.startswith("## ")]
    return _HEADING_TIME.sub("", found[-1][3:].strip()) if found else ""


# A paragraph shorter than this can be said twice ("Yes, exactly.").
_MIN_REPEATED = 40
_BLANK = re.compile(r"\n\s*\n")
_WORD = re.compile(r"[^\W\d_]+")


def _begins_with(source: str, words: list[str]) -> bool:
    """Whether about these words were said at the start of the raw text ``source``."""
    count = len(words)
    start = _WORD.findall(source[: 40 * count + 400].casefold())[: 2 * count + 20]
    return (Counter(words) & Counter(start)).total() >= 0.7 * count


def _repeated(blocks: list[str], document: str, source: str) -> int:
    """How many of the first blocks of a part only repeat the very end of the document."""
    first = [" ".join(b.split()) for b in blocks]
    ended = [" ".join(b.split()) for b in _BLANK.split(document[-4000:])]
    for count in range(min(len(first), len(ended)), 0, -1):
        run = " ".join(first[:count])
        if len(run) >= _MIN_REPEATED and first[:count] == ended[-count:]:
            return 0 if _begins_with(source, _WORD.findall(run.casefold())) else count
    return 0


def join(parts: Iterable[str], sources: Sequence[str] = ()) -> str:
    """One document of the polished parts: one title, no heading twice in a row, and without
    what a part repeats from the very end of the one before it. ``sources`` are the raw texts of
    the parts: what was really said again there stays."""
    document = ""
    for number, part in enumerate(parts):
        if not document:
            document = part.strip()
            continue
        fenced = False
        lines = []
        for line in part.strip().splitlines():
            fenced ^= line.lstrip().startswith("```")
            lines.append("#" + line if line.startswith("# ") and not fenced else line)
        blocks = _BLANK.split("\n".join(lines))
        source = sources[number] if number < len(sources) else ""
        del blocks[: _repeated(blocks, document, source)]
        if blocks and blocks[0].startswith("## "):
            heading, _, rest = blocks[0].partition("\n")
            if _heading_text(heading) == last_heading(document).casefold():
                blocks[:1] = [rest] if rest.strip() else []
        document = "\n\n".join([document, *blocks])
    return document


def combine_tags(found: list[list[str]], limit: int) -> list[str]:
    """The tags of all parts: those of most parts first, then by their place in the lists."""
    places: dict[str, list[int]] = {}
    for tags in found:
        for place, tag in enumerate(tags):
            places.setdefault(tag, []).append(place)
    return sorted(places, key=lambda t: (-len(places[t]), min(places[t])))[:limit]
