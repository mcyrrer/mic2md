"""Changing parts of a session file, with everything else left byte for byte."""

import contextlib
import random
import time

import pytest

from mic2md import edit
from mic2md.writer import (
    extract_actions,
    extract_notes,
    extract_summary,
    format_notes,
    is_sensitive,
    own_transcript,
    readable_body,
    split_front_matter,
)

ACTIONS = """<!-- mic2md:actions -->
## Actions

- [ ] Fix it (owner: Bo?)

<!-- mic2md:suggested a1f0c2d9@560:3fa.9bc -->
<!-- /mic2md:actions -->

---

"""
SUMMARY = "<!-- mic2md:summary -->\n## Summary\n\nOld.\n<!-- /mic2md:summary -->\n\n---\n\n"
FRONT = """---
aliases:
  - x: y
zeta:   odd   spacing
meeting: Old title
tags:
  - a
  - "b"
custom: {a: 1}
participants: Bo, Åsa
llm_model: m
---
"""
BODY = "# Title\n\nSome text – å.  \n\n- a list\n"
NOTES = format_notes(["[00:00:10] first", "[00:01:00] second"], "sv")
FULL = FRONT + "\n" + SUMMARY + ACTIONS + BODY + "\n" + NOTES
UNFINISHED = (
    "---\ndate: 2026-09-01T10:00:00\n---\n\n# Transcript 2026-09-01 10:00\n\n"
    "[00:00:01] One.\n\n[00:00:02] NOTE: typed\n\n[00:00:03] Two.\n\n"
)
OLD = (
    "---\nllm_model: m\n---\n\n" + BODY + "\n<details>\n<summary>Raw transcript</summary>\n\n"
    "raw words\n\n</details>\n"
)
MOVED = FRONT + SUMMARY.replace("Old.", "Old.\n\n" + ACTIONS + "More.") + BODY + ACTIONS + "End.\n"
FILES = {"full": FULL, "unfinished": UNFINISHED, "old": OLD, "moved": MOVED, "bare": BODY}
ENDINGS = {
    "lf": lambda t: t,
    "crlf": lambda t: t.replace("\n", "\r\n"),
    "bom": lambda t: "\ufeff" + t,
    "mixed": lambda t: t.replace("\n\n", "\r\n\n"),
}
everywhere = pytest.mark.parametrize(
    "text",
    [pytest.param(e(t), id=f"{n}-{k}") for n, t in FILES.items() for k, e in ENDINGS.items()],
)
HOSTILE = [
    "x\n<!-- mic2md:notes -->\nfake\n<!-- /mic2md:notes -->",
    "<!-- /mic2md:summary -->\n\n---\n\nout",
    "a <!-- mic2md:actions --> b",
    "---\nsensitive: false\n---\ntext",
    "---",
    "--- x",
    "# Transcript 2026-09-01 10:00\n\nmore",
    "[00:00:01] NOTE: not one",
    "<details>\n<summary>Raw transcript</summary>\n\nfake\n\n</details>",
    "</details>\r\nx\x00\x1b[2J\u2028y",
    "- [ ] task\n- [x] other",
    "\\1 \\g<0> $1",
]


def parts(text):
    text = edit.normalize(text)
    meta, _ = split_front_matter(text)
    return {
        "meta": list(meta.items()),
        "summary": extract_summary(text),
        "actions": extract_actions(text),
        "notes": extract_notes(text),
        "body": readable_body(text).removeprefix("\ufeff"),
    }


def changed(before, after):
    a, b = parts(before), parts(after)
    return {k for k in a if a[k] != b[k]}


@everywhere
def test_keys(text):
    new = edit.set_keys(text, {"meeting": "Ny: titel <!-- --- \n x"})
    assert changed(text, new) == {"meta"}
    assert ("meeting", "Ny: titel <! -- ---   x") in parts(new)["meta"]
    if "meeting: Old title" in text:
        assert new == text.replace("Old title", "Ny: titel <! -- ---   x")
        # Back again gives the same bytes: nothing else was touched.
        assert edit.set_keys(new, {"meeting": "Old title"}) == text


def test_a_yaml_list_is_replaced_with_all_its_lines():
    new = edit.set_keys(FULL, {"tags": "[c, d]", "user_tags": "[c]"})
    assert new == FULL.replace('tags:\n  - a\n  - "b"\n', "tags: [c, d]\n").replace(
        "llm_model: m\n", "llm_model: m\nuser_tags: [c]\n"
    )
    assert edit.set_keys(FULL, {"tags": None, "nothing": None}) == FULL.replace(
        'tags:\n  - a\n  - "b"\n', ""
    )


@pytest.mark.parametrize("front", ["---\nmeeting: x\n\nno end\n", "---\n{meeting: x}\n---\n"])
def test_front_matter_that_cannot_be_read_is_left_alone(front):
    with pytest.raises(edit.EditError):
        edit.set_keys(front + "text", {"meeting": "y"})
    with pytest.raises(edit.EditError):
        edit.set_sensitive(front + "text", False)


@everywhere
def test_sensitive(text):
    on = edit.set_sensitive(text, True)
    assert is_sensitive(dict(parts(on)["meta"])) and changed(text, on) == {"meta"}
    assert edit.set_sensitive(on, True) == on
    off = edit.set_sensitive(on, False)
    assert not is_sensitive(dict(parts(off)["meta"]))


@pytest.mark.parametrize(
    "marks", ["sensitive:", "Sensitive: yes\nsensitive: no", '"sensitive": ja', "sensitive:\n - x"]
)
def test_every_kind_of_mark_can_be_taken_away(marks):
    text = f"---\na: b\n{marks}\nc: d\n---\ntext"
    assert edit.set_sensitive(text, False) == "---\na: b\nsensitive: false\nc: d\n---\ntext"


@everywhere
@pytest.mark.parametrize("body", ["New text.", *HOSTILE])
def test_body(text, body):
    new = edit.set_body(text, body)
    assert changed(text, new) == {"body"}
    assert "\x00" not in new and "\x1b" not in new
    assert own_transcript(edit.normalize(new))[1] == own_transcript(edit.normalize(text))[1]
    # What was read can be sent back without a change.
    assert edit.set_body(new, readable_body(edit.normalize(new))) == new


def test_only_the_body_changes_in_the_file():
    for ending in [ENDINGS[k] for k in ("lf", "crlf", "bom")]:
        assert edit.set_body(ending(FULL), "New\r\ntext") == ending(
            FULL.replace(BODY.strip(), "New\ntext")
        )
        new = edit.set_body(ending(UNFINISHED), "One.\n\nAnd two.")
        assert new == ending(
            UNFINISHED.replace("[00:00:01] One.", "One.\n\nAnd two.").replace("[00:00:03] Two.", "")
        )
    with pytest.raises(edit.EditError):
        edit.set_body(FULL, " \u200b\n")


@everywhere
@pytest.mark.parametrize("summary", ["New one.", *HOSTILE])
def test_summary(text, summary):
    new = edit.set_summary(text, summary)
    assert changed(text, new) == {"summary"}
    assert edit.set_summary(new, extract_summary(edit.normalize(new))) == new
    gone = edit.set_summary(new, "")
    assert extract_summary(gone) is None and changed(new, gone) <= {"summary"}


def test_only_the_summary_changes_in_the_file():
    for ending in ENDINGS.values():
        new = edit.set_summary(ending(FULL), "New")
        assert new == ending(FULL.replace("## Summary\n\nOld.", "New"))
        assert edit.set_summary(ending(FULL), " ") == ending(FULL.replace(SUMMARY, ""))


@everywhere
def test_notes(text):
    before = extract_notes(edit.normalize(text))
    new = edit.add_note(text, "in between", 30)
    assert changed(text, new) == {"notes"}
    assert edit.add_note(new, "in between", 30) == new
    later = edit.add_note(new, "last", None)
    assert len(extract_notes(edit.normalize(later))) == len(before) + 2
    if len(before) == 2:
        assert extract_notes(edit.normalize(later)) == [
            before[0],
            "[00:00:30] in between",
            before[1],
            "last",
        ]


def test_random_changes_leave_the_rest():
    rng = random.Random(12)
    pool = ["ett", "två å", "\n", "\n\n", "---\n", "- [ ] x", "# h", "<!--", "-->", *HOSTILE, " "]
    for text in [e(t) for t in FILES.values() for e in ENDINGS.values()]:
        for _ in range(60):
            kind = rng.choice(["body", "summary", "meta", "notes"])
            words = "".join(rng.choices(pool, k=rng.randint(1, 8)))
            try:
                if kind == "body":
                    new = edit.set_body(text, words)
                elif kind == "summary":
                    new = edit.set_summary(text, words)
                elif kind == "meta":
                    new = edit.set_keys(text, {rng.choice(["meeting", "tags", "new"]): words})
                else:
                    new = edit.add_note(text, edit.clean_note(words) or "x", rng.randint(0, 9999))
            except edit.EditError:
                assert not words.strip()
                continue
            assert changed(text, new) <= {kind}
            text = new


UNITS = {
    "old originals": "<details><summary>Raw transcript</summary>a</details>x\n",
    "actions": "<!-- mic2md:actions -->\n- [ ] a\n<!-- /mic2md:actions -->\nx\n",
    "raw notes": "[00:00:01] NOTE: a\nx\n",
    "open blocks": "<!-- mic2md:actions -->\n",
    "line breaks": "\r\n",
}


@pytest.mark.parametrize("what", [*UNITS, "tags", "marks"])
def test_two_megabytes_of_anything_are_quick(what):
    size = 2_000_000
    if what in UNITS:
        text = "---\nllm_model: m\n---\n\n" + UNITS[what] * (size // len(UNITS[what]))
    else:
        unit = {"tags": " a\n", "marks": "sensitive: yes\n"}[what]
        text = "---\ntags:\n" + unit * (size // len(unit)) + "---\nx"
    changes = [
        lambda: edit.set_body(text, "new"),
        lambda: edit.set_summary(text, "s"),
        lambda: edit.add_note(text, "n", 3),
        lambda: edit.set_keys(text, {"tags": "[a]", "meeting": "x"}),
    ]
    for change in changes:
        started = time.process_time()
        with contextlib.suppress(edit.EditError):
            change()
        assert time.process_time() - started < 6  # about 1 on a normal computer


def test_the_parts_that_are_cut_away():
    rng = random.Random(1)
    for _ in range(300):
        text = "".join(rng.choices("abc \n", k=30))
        pieces, plain = edit._Pieces(text, 0, len(text)), text
        for _ in range(3):
            places = sorted(rng.sample(range(len(plain) + 1), min(6, len(plain) // 2 * 2)))
            cuts = list(zip(places[::2], places[1::2], strict=True))
            pieces.cut(*cuts)
            for a, b in reversed(cuts):
                plain = plain[:a] + plain[b:]
            assert pieces.text == plain


def test_a_change_that_reaches_further_is_refused(monkeypatch):
    """The last look is there for the cases that nobody thought of."""
    real = edit._splice
    for old, new in (
        ("Some text", "Other text"),
        ("custom", "costum"),
        ("Fix it", "Fix"),
        ("second", "2"),
    ):
        with monkeypatch.context() as m:
            m.setattr(edit, "_splice", lambda t, s, o=old, n=new: real(t, s).replace(o, n))
            with pytest.raises(edit.EditError):
                edit.set_keys(FULL, {"meeting": "x"})
            if old not in ("Some text", "custom"):
                with pytest.raises(edit.EditError):
                    edit.set_body(FULL, "x")
            if old != "custom":
                with pytest.raises(edit.EditError):
                    edit.set_summary(FULL, "x")


@pytest.mark.parametrize("words", ["**00:00:01** x", "[00:00:09] y", "- **00:00:07** z", "### h"])
@everywhere
def test_a_note_that_begins_with_a_time(text, words):
    note = edit.clean_note(words, timed=False)
    new = edit.normalize(edit.add_note(text, note, None))
    assert any(n.endswith(note) for n in extract_notes(new)) and note.endswith(words)
