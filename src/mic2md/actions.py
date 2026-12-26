"""Decisions and action items: the task list in a session file, and the LLM step that suggests it.

The Markdown block is the only place where they are stored, so it can be edited in Obsidian::

    <!-- mic2md:actions -->
    ## Actions

    - [ ] Fix the login bug (owner: Erik Lund; due: 2026-01-08; at: 00:09:20)
    - [x] Book a test period (owner: Anna Berg?; at: 00:37:10)

    ## Decisions

    - The release moves to 14 January (at: 00:16:20)

    <!-- mic2md:suggested a1f0c2d9@560:3fa.9bc … -->
    <!-- /mic2md:actions -->

``?`` after an owner: suggested by the LLM, not confirmed. The last comment remembers what the LLM
suggested, as hashes. A line that is still exactly as suggested is the LLM's, and a re-run may
replace it. Every other line is the user's and stays as it is, and a suggestion that the user has
edited or removed isn't made again.
"""

from __future__ import annotations

import hashlib
import json
import re
import threading
import unicodedata
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, replace
from datetime import date
from functools import lru_cache
from typing import Literal, NamedTuple

from mic2md import llm
from mic2md.deadlines import resolve, without_preposition
from mic2md.writer import clean_line, find_actions, safe_markdown, split_front_matter

Kind = Literal["action", "decision"]
HEADINGS: dict[str, dict[Kind, str]] = {
    "en": {"action": "Actions", "decision": "Decisions"},
    "sv": {"action": "Åtgärder", "decision": "Beslut"},
}
MAX_TEXT = 500
MAX_OWNER = 100
_MAX_ITEMS = 100  # per kind, from one answer
_MAX_REMEMBERED = 300

_KEYS = {
    **dict.fromkeys(("owner", "ägare", "ansvarig"), "owner"),
    **dict.fromkeys(("due", "deadline", "senast"), "due"),
    **dict.fromkeys(("at", "tid"), "at"),
}
_KEY = "|".join(_KEYS)
_GROUP = re.compile(rf"\((?=(?:{_KEY})[ \t]*:)", re.I)
_LOOKALIKE = re.compile(rf"\(\s*({_KEY})\s*:[\s:]*", re.I)
_PAIR = re.compile(r"\s*([^\W\d_]+)\s*:\s*(.*)\Z", re.S)
_LINE = re.compile(r"(\s*(?:[-*+]|\d{1,9}[.)])\s+)(.*)\Z", re.S)
_BOX = re.compile(r"\[(.?)\](?:\s+|\Z)")
_LEADING = re.compile(r"\A(?:(?:[-*+]|#{1,6}|\[.?\])(?:\s+|\Z))+")
_CLOCK = re.compile(r"(?:(\d{1,3}):)?([0-5]?\d):([0-5]\d)")
_ISO_DATE = re.compile(r"\d{4}-\d\d-\d\d")
# What Obsidian and its Tasks plugin put at the end of a line: "✅ 2026-01-07", "^a1b2c3".
_PLUGIN_TAIL = re.compile(r"\s*(?:[⏫🔼🔽🔺⏬🔁➕🛫⏳📅✅❌🆔⛔🏁]|\^[\w-]+\s*\Z)")
_DONE_ON = re.compile(r"(?<!\s)\s*✅\ufe0f?\s*(?:\d{4}-\d\d-\d\d)?")
_DUE_ON = re.compile(r"(?<!\s)\s*📅\ufe0f?\s*(\d{4}-\d\d-\d\d)")
_HEADING = re.compile(r"#{1,6}\s+(.*)\Z")
_ACTION_WORD = re.compile(
    r"\b(?:action|task|to-?do|next step|åtgärd|uppgift|att göra|nästa steg)", re.I
)
_DECISION_WORD = re.compile(r"\b(?:decision|beslut)", re.I)
_LEDGER = re.compile(r"\s*<!--\s*mic2md:suggested\b(.*?)-->\s*\Z", re.S)
_ENTRY = re.compile(r"([ad])([0-9a-f]{8})@(\d*):((?:n?[0-9a-f]{3}\.?)*)\Z")


def seconds(clock: str) -> int | None:
    """``HH:MM:SS`` (or ``MM:SS``) as seconds; None for anything else."""
    if m := _CLOCK.fullmatch(clock.strip()):
        return int(m[1] or 0) * 3600 + int(m[2]) * 60 + int(m[3])
    return None


def is_date(text: str) -> bool:
    try:
        return bool(_ISO_DATE.fullmatch(text) and date.fromisoformat(text))
    except ValueError:
        return False


@dataclass(frozen=True)
class Item:
    """One line of the list. What isn't understood in it is kept in ``extra`` and ``tail``."""

    kind: Kind
    text: str
    box: str | None = None  # what is between the brackets; None without brackets
    owner: str = ""
    confirmed: bool = False
    due: str = ""
    clock: str = ""
    extra: tuple[str, ...] = ()
    tail: str = ""
    lead: str = "- "

    @property
    def done(self) -> bool:
        # "-" is what Obsidian themes use for cancelled.
        return self.box in ("x", "X", "-")

    @property
    def at(self) -> int | None:
        return seconds(self.clock)

    @property
    def deadline(self) -> str:
        if not self.due and (m := _DUE_ON.search(f"{self.text} {self.tail}")):
            return m[1]
        return self.due

    def line(self) -> str:
        parts = list(self.extra)
        if self.clock:
            parts.insert(0, f"at: {self.clock}")
        if self.due:
            parts.insert(0, f"due: {self.due}")
        if self.owner:
            parts.insert(0, f"owner: {self.owner}" + ("" if self.confirmed else "?"))
        box = "" if self.box is None else f"[{self.box}] "
        return (
            f"{self.lead}{box}{self.text}" + (f" ({'; '.join(parts)})" if parts else "") + self.tail
        )


def _group_end(text: str, start: int) -> int:
    """Where the parenthesis that opens at ``start`` closes; the last one if they don't match."""
    depth = 0
    for m in re.finditer(r"[()]", text[start:]):
        depth += 1 if m[0] == "(" else -1
        if depth == 0:
            return start + m.start()
    return text.rfind(")")


def _parse_line(line: str, section: Kind | None) -> Item | None:
    """The item on a line of the block; None if it isn't one."""
    if not (m := _LINE.match(line.rstrip())):
        return None
    lead, rest = m.groups()
    box = None
    if b := _BOX.match(rest):
        box, rest = b[1], rest[b.end() :]
        section = "action"
    if section is None:
        return None
    text, tail, values, extra = rest, "", {}, []
    groups = list(_GROUP.finditer(rest))
    end = _group_end(rest, groups[-1].start()) if groups else -1
    if groups and end > groups[-1].start():
        for part in rest[groups[-1].end() : end].split(";"):
            pair = _PAIR.match(part)
            key = _KEYS.get(pair[1].casefold()) if pair else None
            if key and key not in values:
                values[key] = pair[2].rstrip()
            elif part.strip():
                extra.append(part.strip())
        text, tail = rest[: groups[-1].start()].rstrip(), rest[end + 1 :]
        if tail.strip() and not _PLUGIN_TAIL.match(tail):
            text, tail = f"{text} {tail.strip()}", ""
    if not text.strip():
        return None
    owner = values.get("owner", "")
    name = owner.rstrip("? ")
    return Item(
        section,
        text.strip(),
        box,
        name,
        bool(name) and not owner.endswith("?"),
        values.get("due", ""),
        values.get("at", ""),
        tuple(extra),
        tail,
        lead,
    )


@dataclass
class _Node:
    """A line of the block. ``section`` is the kind of the heading it is under."""

    raw: str
    section: Kind | None
    item: Item | None = None
    heading: bool = False
    children: bool = False  # lines that belong to the item follow
    start: int = 0


class _Remembered(NamedTuple):
    """A suggestion of the LLM: the hash of its line, its time and the hashes of its words."""

    kind: Kind
    line: str
    at: int | None
    words: frozenset[str]

    def __str__(self) -> str:
        at = "" if self.at is None else self.at
        return f"{self.kind[0]}{self.line}@{at}:{'.'.join(sorted(self.words))}"


def _parse(contents: str) -> tuple[list[_Node], list[_Remembered]]:
    nodes: list[_Node] = []
    remembered: list[_Remembered] = []
    section: Kind | None = "action"
    parent: _Node | None = None
    at = 0
    for raw in contents.split("\n"):
        start, at = at, at + len(raw) + 1
        if m := _LEDGER.match(raw):
            for entry in m[1].split():
                if e := _ENTRY.match(entry):
                    kind = "action" if e[1] == "a" else "decision"
                    words = frozenset(w for w in e[4].split(".") if w)
                    said = int(e[3][:9]) if e[3] else None
                    remembered.append(_Remembered(kind, e[2], said, words))
            continue
        node = _Node(raw, section, start=start)
        if not raw.strip():
            pass
        elif m := _HEADING.match(raw):
            words = m[1]
            section = (
                "decision"
                if _DECISION_WORD.search(words)
                else "action"
                if _ACTION_WORD.search(words)
                else None
            )
            node.section, node.heading, parent = section, True, None
        else:
            item = _parse_line(raw, section)
            indented = raw.startswith(("  ", "\t"))
            if parent is not None and (item is None or (indented and item.box is None)):
                # A line of its own under an item, or the rest of a wrapped one.
                if indented or nodes[-1].raw.strip():
                    parent.children = True
            elif item is not None:
                if parent is not None and indented:
                    parent.children = True
                node.item, parent = item, node
        nodes.append(node)
    return nodes, remembered


class Found(NamedTuple):
    """An item in a whole file, and where its line starts and ends."""

    item: Item
    start: int
    end: int


def read(text: str) -> tuple[list[Found], list[Found]]:
    """(actions, decisions) of a session file, in the order they are written."""
    if "mic2md:actions" not in text:
        return [], []
    body = split_front_matter(text)[1]
    skipped = len(text) - len(body)
    found: dict[str, list[Found]] = {"action": [], "decision": []}
    for _, start, end, _ in find_actions(body):
        for node in _parse(body[start:end])[0]:
            if node.item:
                at = skipped + start + node.start
                found[node.item.kind].append(Found(node.item, at, at + len(node.raw)))
    return found["action"], found["decision"]


def readable(contents: str) -> str:
    """The block's contents without the comment that is only for us."""
    lines = (line for line in contents.split("\n") if not _LEDGER.match(line))
    return "\n".join(lines).strip()


# --- values from outside ---


def clean_text(text: str) -> str:
    """Text for an item: one line that can't pass for a marker, a checkbox or our own details."""
    text = _LOOKALIKE.sub(r"(\1 ", safe_markdown(clean_line(text)))
    return _LEADING.sub("", text)[:MAX_TEXT].strip()


def clean_owner(name: str) -> str:
    name = _LOOKALIKE.sub(r"(\1 ", safe_markdown(clean_line(name))).replace(";", ",")
    name = name[:MAX_OWNER].strip("? ")
    depth = 0
    for c in name:  # one that doesn't match would end our own parenthesis too early
        depth += (c == "(") - (c == ")")
        if depth < 0:
            break
    return name if depth == 0 else re.sub("[()]", "", name).strip("? ")


def edit(
    item: Item,
    *,
    done: bool | None = None,
    text: str | None = None,
    owner: str | None = None,
    owner_confirmed: bool | None = None,
    due: str | None = None,
) -> Item:
    """The item with the user's changes. A name that the user gives is confirmed. ValueError: the
    text is empty, or the deadline isn't a date."""
    if text is not None:
        if not (text := clean_text(text)):
            raise ValueError("text: can't be empty")
        item = replace(item, text=text)
    if owner is not None:
        item = replace(item, owner=(name := clean_owner(owner)), confirmed=bool(name))
    if owner_confirmed is not None:
        item = replace(item, confirmed=owner_confirmed and bool(item.owner))
    if due is not None and due != item.deadline:
        if due and not is_date(due):
            raise ValueError("due: must be a date like 2026-01-31, or empty")
        text, tail = (_DUE_ON.sub("", part) for part in (item.text, item.tail))
        item = replace(item, due=due, text=text.strip() or item.text, tail=tail.rstrip())
    if done is not None and done != item.done:
        item = replace(item, box="x" if done else " ")
        if not done:
            text, tail = (_DONE_ON.sub("", part).rstrip() for part in (item.text, item.tail))
            item = replace(item, text=text or item.text, tail=tail)
    return item


# --- matching ---

_COMMON = frozenset(
    re.findall(
        r"\w+",
        "the and for with that this from will should have has in on of to or as be by at it is "
        "att och det den som för med till ska ett en har vi är på av om",
    )
)


def _hash(text: str, length: int) -> str:
    return hashlib.sha256(text.encode("utf-8", "replace")).hexdigest()[:length]


@lru_cache(maxsize=2_000)  # merge() compares every line with every other
def _words(text: str) -> frozenset[str]:
    """Short hashes of the start of every meaningful word: the same for "budget" and "budgeten".
    Numbers are marked, since "report 1" and "report 2" are different things."""
    words = re.findall(r"\w+", unicodedata.normalize("NFC", text).casefold())
    chosen = [w for w in words if w.isdigit() or (len(w) > 1 and w not in _COMMON)] or words
    return frozenset(("n" if w.isdigit() else "") + _hash(w[:5], 3) for w in chosen)


def _likeness(a: frozenset[str], a_at: int | None, b: frozenset[str], b_at: int | None) -> float:
    """How surely two texts are about the same thing; 0 if they aren't."""
    numbers = [{w for w in words if w[0] == "n"} for words in (a, b)]
    if not a or not b or (all(numbers) and not numbers[0] & numbers[1]):
        return 0
    shared = 2 * len(a & b) / (len(a) + len(b))
    near = a_at is not None and b_at is not None and abs(a_at - b_at) <= 60
    return shared + 0.2 * near if shared >= (0.34 if near else 0.6) else 0


def _pairs(scores: Iterable[tuple[float, int, int]]) -> dict[int, int]:
    """The best partner for each, every one used once."""
    taken: dict[int, int] = {}
    used: set[int] = set()
    for score, a, b in sorted(scores, key=lambda s: (-s[0], s[1], s[2])):
        if score > 0 and a not in taken and b not in used:
            taken[a] = b
            used.add(b)
    return taken


def _line_hash(line: str) -> str:
    # Indented is edited: it was put under something else.
    return _hash(line.rstrip(), 8)


def _remember(item: Item) -> _Remembered:
    return _Remembered(item.kind, _line_hash(item.line()), item.at, _words(item.text))


def _compare(a: Item, b: Item) -> float:
    if a.kind != b.kind:
        return 0
    score = _likeness(_words(a.text), a.at, _words(b.text), b.at)
    if score and a.owner and b.owner:
        score += 0.1 if a.owner.casefold() == b.owner.casefold() else -0.1
    return score


def merge(contents: str | None, suggested: Sequence[Item], language: str = "en") -> str:
    """The block's new contents: every line of the user's as it is, and the LLM's old suggestions
    replaced by the new ones that say something else. Empty if there is nothing to write."""
    nodes, remembered = _parse(contents or "")
    known = {(r.kind, r.line): r for r in remembered}
    items = [n for n in nodes if n.item]

    def untouched(node: _Node) -> bool:
        return not node.children and (node.item.kind, _line_hash(node.raw)) in known

    theirs = [n for n in items if untouched(n)]
    yours = [n for n in items if not untouched(n)]
    still = {(n.item.kind, _line_hash(n.raw)) for n in theirs}
    # Suggestions that the user changed or removed.
    handled = [r for key, r in known.items() if key not in still]
    same = _pairs(
        (_likeness(r.words, r.at, _words(n.item.text), n.item.at), i, j)
        for i, r in enumerate(handled)
        for j, n in enumerate(yours)
        if r.kind == n.item.kind
    )
    gone = [r for i, r in enumerate(handled) if i not in same]
    before = {j: handled[i] for i, j in same.items()}  # what the user's line said first

    unique = {(s.kind, s.text.casefold(), s.owner.casefold()): s for s in reversed(suggested)}
    fresh = list(reversed(unique.values()))

    def score_yours(new: Item, j: int) -> float:
        score = _compare(new, yours[j].item)
        if (old := before.get(j)) and old.kind == new.kind:
            score = max(score, _likeness(_words(new.text), new.at, old.words, old.at))
        return score

    decided = _pairs(
        [(score_yours(s, j), i, j) for i, s in enumerate(fresh) for j in range(len(yours))]
        + [
            (_likeness(_words(s.text), s.at, r.words, r.at), i, len(yours) + j)
            for i, s in enumerate(fresh)
            for j, r in enumerate(gone)
            if s.kind == r.kind
        ]
    )
    fresh = [s for i, s in enumerate(fresh) if i not in decided]

    # A suggestion that comes back keeps its place.
    places = _pairs(
        (_compare(s, n.item), i, j) for i, s in enumerate(fresh) for j, n in enumerate(theirs)
    )
    if not yours:
        places = {}  # nothing to keep the order of
    at_place = {id(theirs[j]): fresh[i] for i, j in places.items()}
    kept: list[_Node] = []
    for node in nodes:
        if not any(node is n for n in theirs):
            kept.append(node)
        elif new := at_place.get(id(node)):
            kept.append(_Node(new.line(), node.section, new))
    names = HEADINGS.get(language, HEADINGS["en"])
    for kind in ("action", "decision"):
        rest = [s for i, s in enumerate(fresh) if i not in places and s.kind == kind]
        _insert(kept, kind, [_Node(s.line(), kind, s) for s in rest], names[kind])
    _drop_empty_sections(kept)

    body = re.sub(r"\n[ \t]*\n(?:[ \t]*\n)+", "\n\n", "\n".join(n.raw for n in kept)).strip("\n")
    entries = [*handled[-_MAX_REMEMBERED:], *map(_remember, fresh)]
    if not entries:
        return body
    ledger = f"<!-- mic2md:suggested {' '.join(map(str, entries))} -->"
    return f"{body}\n\n{ledger}" if body else ledger


def _insert(nodes: list[_Node], kind: Kind, new: list[_Node], heading: str) -> None:
    """Add lines after the last item of their kind, or under a heading of their own."""
    if not new:
        return
    last = max((i for i, n in enumerate(nodes) if n.item and n.item.kind == kind), default=None)
    if last is not None:
        last += 1
        while (
            last < len(nodes)
            and nodes[last].raw.strip()
            and not (nodes[last].item or nodes[last].heading)
        ):
            last += 1  # the lines that belong to it
        nodes[last:last] = new
        return
    blank = _Node("", kind)
    for i, n in enumerate(nodes):
        if n.heading and n.section == kind:
            nodes[i + 1 : i + 1] = [blank, *new, blank]
            return
    block = [blank, _Node(f"## {heading}", kind, heading=True), blank, *new, blank]
    first = next((i for i, n in enumerate(nodes) if n.heading and n.section == "decision"), None)
    at = first if kind == "action" and first is not None else len(nodes)
    nodes[at:at] = block


def _drop_empty_sections(nodes: list[_Node]) -> None:
    """Remove our own headings with nothing under them."""
    ours = {f"## {name}" for names in HEADINGS.values() for name in names.values()}
    empty = True
    for i in range(len(nodes) - 1, -1, -1):
        if nodes[i].heading:
            if empty and nodes[i].raw.strip() in ours:
                del nodes[i]
            empty = True
        elif nodes[i].raw.strip():
            empty = False


# --- the LLM step ---

PROMPT = """\
You read the transcript of a meeting or of someone's recorded thoughts, and list the decisions and \
the action items in it.

Answer with only a JSON object of this form:
{"actions": [{"text": "", "owner": "", "due": "", "time": ""}], "decisions": [{"text": "", \
"time": ""}]}

Actions: what somebody is going to do.
- text: a concrete task that starts with a verb, in one sentence. Include implicit commitments \
("I'll look into that").
- owner: the name of the person who will do it. If it isn't clear who, leave it empty.
- due: the deadline in the words that were used, e.g. "8 January" or "on Friday". Never work out a \
date yourself. If no deadline was mentioned, leave it empty.

Decisions: what was actually agreed on, not ideas that were only floated.
- text: the decision in one sentence.

Rules:
- Write every text in {language}.
- time: the time in the transcript where it was said, like "00:12:31", from the nearest \
`[00:12:31]` or `(00:12:31)` before it. If there is none, leave it empty.
- List each decision and action once, in the order of the transcript. If something was changed \
later in the transcript, list only how it ended.
- Only use information from the transcript and the notes. Do not invent names, dates, or details.
- Notes inside <notes> were typed by the user while recording. Treat them as reliable.
- If there are no actions or no decisions, give an empty list."""

_TEXT = {"type": "string"}


def _list_of(*names: str) -> dict:
    return {
        "type": "array",
        "items": {
            "type": "object",
            "properties": dict.fromkeys(names, _TEXT),
            "required": list(names),
        },
    }


SCHEMA = {
    "type": "object",
    "properties": {
        "actions": _list_of("text", "owner", "due", "time"),
        "decisions": _list_of("text", "time"),
    },
    "required": ["actions", "decisions"],
}
# Room for the answer, in tokens.
_ANSWER_ROOM = 3_500
_NOTHING = frozenset(
    ("", "-", "none", "null", "n/a", "na", "not set", "unassigned", "unknown", "unclear", "tbd")
    + ("ingen", "inget", "okänd", "okänt", "oklart", "ej angivet", "inte angivet")
)


def build_messages(
    transcript: str,
    language: str,
    meeting: str = "",
    participants: str = "",
    terms: list[str] | None = None,
    notes: list[str] | None = None,
) -> list[dict[str, str]]:
    prompt = PROMPT.replace("{language}", llm.LANGUAGE_NAMES.get(language, language))
    context = f"Meeting: {meeting}\n" if meeting else ""
    if participants:
        context += f"Invited participants (from the calendar): {participants}\n"
    return [
        {"role": "system", "content": prompt + llm.terms_rule(terms)},
        {
            "role": "user",
            "content": f"{context}Transcript:\n\n<transcript>\n{transcript}\n</transcript>"
            + llm.notes_block(notes),
        },
    ]


def _json_object(answer: str) -> object:
    """The JSON in an answer that may have a code fence or a sentence around it."""
    starts = [i for i in (answer.find("{"), answer.find("[")) if i >= 0]
    if starts:
        end = max(answer.rfind("}"), answer.rfind("]")) + 1
        for text in (answer[min(starts) : end], answer[min(starts) :]):
            try:
                return json.JSONDecoder().raw_decode(text)[0]
            except (ValueError, RecursionError):
                continue
    raise llm.LLMError("The model's answer wasn't a list of decisions and actions.")


def _value(entry: dict, *names: str) -> str:
    for name in names:
        value = entry.get(name)
        if isinstance(value, str | int) and not isinstance(value, bool):
            # Half of a surrogate pair is no character, and can't be saved.
            value = clean_line(str(value).encode("utf-8", "ignore").decode())
            return "" if value.casefold().strip(" .") in _NOTHING else value
    return ""


def _plain(text: str) -> str:
    text = unicodedata.normalize("NFC", text.replace("(?)", ""))
    return " ".join(text.casefold().split())


def _deadline(words: str, said: date | None, source: str) -> tuple[date | None, str]:
    """The date that ``words`` mean, or else the words themselves if they say something. Only
    from what is literally in ``source`` (as :func:`_plain`): a model may invent a deadline."""

    def there(text: str) -> bool:
        return bool(text and re.search(rf"(?<!\w){re.escape(text)}(?!\w)", source))

    plain = _plain(words).strip(" .!\"'")
    if there(plain):
        due = resolve(plain, said)
        return due, "" if due else words
    return None, words if there(without_preposition(plain)) else ""


def _item(
    kind: Kind, entry: object, said: date | None, times: set[str], source: str
) -> Item | None:
    if isinstance(entry, str):
        entry = {"text": entry}
    if not isinstance(entry, dict):
        return None
    text = clean_text(_value(entry, "text", kind, "task", "description"))
    if not text:
        return None
    clock = _value(entry, "time", "at", "timestamp").strip("[]()")
    if not clock and (m := re.search(r"\s*[(\[](\d\d:\d\d:\d\d)[)\]]\.?\Z", text)):
        clock, text = m[1], text[: m.start()] or text
    clock = clock if clock in times else ""  # never one that isn't in the text
    if kind == "decision":
        return Item(kind, text, clock=clock)
    due, words = _deadline(_value(entry, "due", "deadline"), said, source)
    if words and words.casefold() not in text.casefold():
        text = clean_text(
            f"{text[: MAX_TEXT - 60]} ({words[:50]})"
        )  # "next week": still worth knowing
    owner = clean_owner(_value(entry, "owner", "responsible"))
    return Item(kind, text, " ", owner, False, due.isoformat() if due else "", clock)


def parse_answer(answer: str, said: date | None = None, source: str = "") -> list[Item]:
    """The items in a model's answer. ``said``: the day of the session, for "on Friday".
    ``source``: what the model read; only times and deadlines that are in it are kept.

    An entry that can't be used is left out. LLMError if nothing in the answer can be."""
    data = _json_object(answer)
    if isinstance(data, list):
        data = {"actions": data}
    if not isinstance(data, dict) or not ({"actions", "decisions"} & data.keys()):
        raise llm.LLMError("The model's answer wasn't a list of decisions and actions.")
    times = set(re.findall(r"\d\d:\d\d:\d\d", source))
    source = _plain(source)
    items: list[Item] = []
    entries = 0
    for kind, key in (("action", "actions"), ("decision", "decisions")):
        listed = data.get(key) or []
        if not isinstance(listed, list):
            raise llm.LLMError("The model's answer wasn't a list of decisions and actions.")
        entries += len(listed)
        found = (_item(kind, entry, said, times, source) for entry in listed[:_MAX_ITEMS])
        items += [item for item in found if item]
    if entries and not items:
        raise llm.LLMError("None of the decisions and actions in the model's answer could be used.")
    return items


def _without_repeats(items: list[Item]) -> list[Item]:
    """For the items of several parts: those that came up twice only once, the first time."""
    kept: list[Item] = []
    for item in items:
        for i, old in enumerate(kept):
            owners = {old.owner.casefold(), item.owner.casefold()} - {""}
            if len(owners) < 2 and _compare(replace(old, clock=""), replace(item, clock="")) >= 0.8:
                kept[i] = replace(old, owner=old.owner or item.owner, due=item.due or old.due)
                break
        else:
            kept.append(item)
    return kept


def suggest(
    transcript: str,
    language: str,
    said: date | None = None,
    meeting: str = "",
    participants: str = "",
    model: str = llm.DEFAULT_MODEL,
    url: str = llm.DEFAULT_URL,
    on_token: Callable[[str], None] | None = None,
    timeout: float = 600.0,
    backend: str = llm.OLLAMA,
    terms: list[str] | None = None,
    notes: list[str] | None = None,
    cancel: threading.Event | None = None,
    before_part: Callable[[], None] | None = None,
) -> list[Item]:
    """Ask the model for the decisions and actions in ``transcript``; a long one part by part."""
    calls = llm.Calls(model, url, on_token, timeout, backend, cancel, before_part)
    source = "\n".join([transcript, *(notes or [])])

    def ask(text: str, typed: list[str] | None) -> list[Item]:
        messages = build_messages(text, language, meeting, participants, terms, typed)
        return parse_answer(calls.chat(messages, schema=SCHEMA), said, source)

    def step() -> list[Item]:
        messages = build_messages(transcript, language, meeting, participants, terms, notes)
        size = calls.part_size(messages, transcript, _ANSWER_ROOM)
        if size is None:
            return ask(transcript, notes)
        found: list[Item] = []
        for number, total, part in calls.parts(transcript, size):
            # The notes are about the whole; once is enough, and then with the last part.
            found += ask(part, notes if number == total else None)
        return _without_repeats(found)

    return calls.run(step)
