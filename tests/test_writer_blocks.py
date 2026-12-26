"""Finding the summary, notes and raw sections in a session file, also in hostile ones."""

import random
import re
import time

import pytest

from mic2md import writer

# What writer.py used before: the same rules in single expressions, but quadratic time.
_RAW = re.compile(r"<details>\s*<summary>Raw transcript</summary>\s*(.*?)\s*</details>", re.S)
_SUMMARY = re.compile(
    r"<!-- (?:mic2md|voice2text):summary -->\n?(.*?)\n?<!-- /(?:mic2md|voice2text):summary -->"
    r"\s*(?:---\s*)?",
    re.S,
)
_NOTES = re.compile(r"\s*<!-- mic2md:notes -->\n?(.*?)\n?<!-- /mic2md:notes -->\s*", re.S)
_NOTE_LINE = re.compile(r"^\[(\d\d:\d\d:\d\d)\] NOTE: (.*)$", re.M)
_NOTE_ITEM = re.compile(r"^- (?:\*\*(\d\d:\d\d:\d\d)\*\* )?(.*)$", re.M)

PIECES = [
    "<!-- mic2md:summary -->",
    "<!-- voice2text:summary -->",
    "<!-- /mic2md:summary -->",
    "<!-- /voice2text:summary -->",
    "<!-- mic2md:notes -->",
    "<!-- /mic2md:notes -->",
    "<details>",
    "<summary>Raw transcript</summary>",
    "<details>\n<summary>Raw transcript</summary>",
    "</details>",
    "[00:00:05] NOTE: typed",
    "[00:00:05] NOTE: ",
    "[00:00:05] said",
    "- **00:00:07** note",
    "- plain",
    "---",
    *["\n"] * 8,
    *[" ", "\t", "\n\n", "\n\n\n", "\u00a0", "text", "å"],
]


def _old_body(body):
    body = _SUMMARY.sub("", body, count=1)
    body = _NOTES.sub("\n", body, count=1)
    return re.sub(r"\n*" + _NOTE_LINE.pattern + r"\n?", "\n", body, flags=re.M)


def _old_notes(body):
    if m := _NOTES.search(body):
        notes = []
        for line in m[1].split("\n"):
            if item := _NOTE_ITEM.fullmatch(line):
                notes += [f"[{item[1]}] {item[2]}" if item[1] else item[2]] * bool(item[2].strip())
            elif line.strip().strip("-"):  # typed in an editor
                notes.append(line.strip())
        return notes
    return [f"[{t}] {n}" for t, n in _NOTE_LINE.findall(body)]


def test_same_results_as_the_single_expressions():
    rng = random.Random(7)
    found = {"summary": 0, "raw": 0, "notes": 0}
    for _ in range(20_000):
        body = "x" + "".join(rng.choices(PIECES, k=rng.randint(0, 14)))
        text = "---\nmeeting: M\n---\n" + body
        old = _old_body(body)
        raw, summary = _RAW.search(old), _SUMMARY.search(body)
        assert writer._strip_blocks(text)[1] == old, repr(body)
        assert writer.extract_summary(text) == (summary[1].strip() if summary else None), repr(body)
        assert writer.extract_notes(text) == _old_notes(body), repr(body)
        assert writer.parse_document(text)[1] == (raw[1] if raw else old).strip(), repr(body)
        assert writer.readable_body(text) == _RAW.sub("", old).strip(), repr(body)
        found["summary"] += summary is not None
        found["raw"] += raw is not None
        found["notes"] += _NOTES.search(body) is not None
    assert min(found.values()) > 100, found  # the comparison covered real blocks


@pytest.mark.parametrize(
    "piece",
    [
        "\n",
        " ",
        "<!-- mic2md:summary -->\n",
        "<!-- mic2md:notes -->\n",
        "<details><summary>Raw transcript</summary>",
        "<details>",
        "<details>\n\n\n",
        "\n\n\n<!-- mic2md:notes",
        "<details><summary>Raw transcript</summary> </details>",
        "[00:00:05] NOTE: x\n",
        "# Transcript ",
    ],
)
@pytest.mark.parametrize("end", ["x", "<!-- /mic2md:summary -->", "<!-- /mic2md:notes -->"])
def test_hostile_text_takes_no_time(piece, end):
    text = "---\nmeeting: M\n---\na" + piece * (200_000 // len(piece)) + end
    began = time.perf_counter()
    writer.parse_document(text)
    writer.readable_body(text)
    writer.extract_notes(text)
    writer.extract_summary(text)
    assert time.perf_counter() - began < 2  # quadratic: minutes


def test_only_the_generated_heading_is_dropped():
    def bodies(body):
        text = "---\nllm_model: q\n---\n\n" + body
        return {writer.readable_body(text), writer.parse_document(text)[1]}

    for heading in ("# Transcript 2026-09-23 20:15", "# Transcript 2026-09-23", "# Transcript "):
        assert bodies(f"{heading}\n\ntext") == {"text"}
    for heading in ("# Transcript review", "# Transcript 2026-09-23 20:15 of the call"):
        assert bodies(f"{heading}\n\ntext") == {f"{heading}\n\ntext"}


def test_tags_are_composed_before_other_characters_are_dropped():
    assert writer.normalize_tag("A\u030are") == "åre"
    assert writer.normalize_tags(["re\u0301sume\u0301", "résumé"]) == ["résumé"]
