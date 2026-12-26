"""The list of decisions and actions: written, edited as in Obsidian, read, suggested again."""

import json
import random
from datetime import date

import pytest

from mic2md import actions, deadlines, edit, llm, pipeline
from mic2md.actions import Item, merge, parse_answer, read
from mic2md.writer import (
    ACTIONS_CLOSE,
    ACTIONS_OPEN,
    extract_actions,
    extract_notes,
    extract_summary,
    parse_document,
    raw_path,
    readable_body,
    split_front_matter,
)


def act(text, owner="", due="", clock="", **kw):
    return Item("action", text, kw.pop("box", " "), owner, due=due, clock=clock, **kw)


def dec(text, clock=""):
    return Item("decision", text, clock=clock)


LOGIN = act("Fix the login bug", "Erik Lund", "2026-10-02", "00:09:20")
BOOK = act("Book a test period with the pilot customers", "Anna Berg", clock="00:37:10")
GUIDE = act("Rewrite the installation guide", "Sara", clock="00:41:00")
MOVE = dec("The release moves to 14 January", "00:16:20")
FIRST = [LOGIN, BOOK, GUIDE, MOVE]


def wrap(contents):
    front = "---\nlanguage: en\n---\n\n"
    return f"{front}{ACTIONS_OPEN}\n{contents}\n{ACTIONS_CLOSE}\n\n---\n\n# T\n\nB.\n"


def items(contents):
    return [[f.item for f in found] for found in read(wrap(contents))]


def test_format():
    assert actions.readable(merge(None, FIRST)) == (
        "## Actions\n\n"
        "- [ ] Fix the login bug (owner: Erik Lund?; due: 2026-10-02; at: 00:09:20)\n"
        "- [ ] Book a test period with the pilot customers (owner: Anna Berg?; at: 00:37:10)\n"
        "- [ ] Rewrite the installation guide (owner: Sara?; at: 00:41:00)\n\n"
        "## Decisions\n\n"
        "- The release moves to 14 January (at: 00:16:20)"
    )
    assert items(merge(None, FIRST)) == [[LOGIN, BOOK, GUIDE], [MOVE]]
    assert "## Åtgärder" in merge(None, FIRST, "sv") and "## Beslut" in merge(None, FIRST, "sv")
    assert items(merge(None, FIRST, "sv")) == items(merge(None, FIRST))
    assert merge(None, []) == ""


def test_an_untouched_list_is_replaced():
    block = merge(None, FIRST)
    assert merge(block, FIRST) == block
    assert items(merge(block, [act("Call the lawyer")])) == [[act("Call the lawyer")], []]
    assert merge(block, []) == ""


@pytest.mark.parametrize(
    "old, new",
    [
        ("- [ ] Fix the login bug", "- [x] Fix the login bug"),
        ("Erik Lund?", "Erik Lund"),
        ("Erik Lund?", "Maria"),
        ("due: 2026-10-02", "due: after the holidays"),
        ("Fix the login bug", "Fix the login error in the app"),
        ("Fix the login bug", "Something else entirely"),
        ("at: 00:09:20)", "at: 00:09:20) ✅ 2026-10-01 ^abc12"),
        ("at: 00:09:20)", "at: 00:09:20)\n    - asked him on Monday"),
    ],
)
@pytest.mark.parametrize(
    "again",
    [
        FIRST,
        [act("Solve the bug in the login", "Erik", clock="00:09:22"), BOOK, GUIDE, MOVE],
        [act("Fix the login bug", clock=""), MOVE, GUIDE],
        [],
    ],
)
def test_what_you_change_survives_and_isnt_suggested_again(old, new, again):
    block = merge(None, FIRST)
    assert old in block
    edited = block.replace(old, new, 1)
    line = next(a for a, b in zip(edited.split("\n"), block.split("\n"), strict=False) if a != b)
    for _ in range(3):
        edited = merge(edited, again)
        assert edited.count(line) == 1
        texts = [i.text for i in items(edited)[0]]
        assert sum("log" in t.lower() or "else entirely" in t for t in texts) == 1
        assert len(texts) == 1 + sum("log" not in s.text and s.kind == "action" for s in again)


def test_what_you_remove_stays_away_and_what_you_add_stays():
    block = merge(None, FIRST)
    lines = [line for line in block.split("\n") if "login" not in line and "release" not in line]
    lines.insert(3, "- [ ] Buy a cake (owner: Me)")
    edited = "\n".join(lines)
    for _ in range(3):
        edited = merge(
            edited, [act("Fix the login bug in the app", clock="00:09:20"), BOOK, GUIDE, MOVE]
        )
        found, decided = items(edited)
        assert sorted(i.text for i in found) == sorted([BOOK.text, GUIDE.text, "Buy a cake"])
        assert decided == [] and "Decisions" not in edited


def test_similar_items_are_not_mixed_up():
    one, two = act("Send report 1 to finance", "Eva"), act("Send report 2 to finance", "Eva")
    ticked = merge(None, [one]).replace("[ ]", "[x]")
    assert [i.text for i in items(merge(ticked, [two, one]))[0]] == [one.text, two.text]
    assert [i.text for i in items(merge(ticked, [two]))[0]] == [one.text, two.text]
    # The same thing for two people.
    anna, erik = act("Read the contract", "Anna"), act("Read the contract", "Erik")
    ticked = merge(None, [anna, erik]).replace("[ ]", "[x]", 1)
    found = items(merge(ticked, [erik, anna]))[0]
    assert sorted((i.owner, i.done) for i in found) == [("Anna", True), ("Erik", False)]
    # A decision isn't the action that follows from it.
    ticked = merge(None, [act("Move the release to 14 January")]).replace("[ ]", "[x]")
    assert len(items(merge(ticked, [MOVE]))[1]) == 1


def test_other_text_in_the_block_is_kept():
    block = merge(None, FIRST).replace(
        "## Decisions", "A remark of mine.\n\n## Ideas\n\n- maybe a party\n\n## Decisions"
    )
    again = merge(block, [act("New thing"), dec("Another decision")])
    assert "A remark of mine." in again and "## Ideas\n\n- maybe a party" in again
    assert items(again) == [[act("New thing")], [dec("Another decision")]]
    assert "maybe a party" in merge(again, [])


def _line_of_yours(rng, block):
    """One random edit that somebody could make; returns the block and the lines that are theirs."""
    lines = block.split("\n")
    at = [i for i, line in enumerate(lines) if line.lstrip().startswith("- ")]
    kind = rng.choice(["tick", "confirm", "text", "due", "remove", "add", "swap", "star", "space"])
    if kind == "add" or not at:
        new = rng.choice(["- [ ] Eget %d", "* [x] eget %d", "\t- [ ] under %d", "1. [ ] ett %d"])
        lines.insert(rng.choice(at or [0]), new % rng.randrange(10**6))
        return "\n".join(lines)
    i = rng.choice(at)
    if kind == "tick":
        lines[i] = lines[i].replace("[ ]", "[x]")
    elif kind == "confirm":
        lines[i] = lines[i].replace("?;", ";").replace("?)", ")")
    elif kind == "text":
        lines[i] = lines[i].replace("- [ ] ", f"- [ ] Ändrat {rng.randrange(10**6)} ")
    elif kind == "due":
        lines[i] = lines[i].replace("at:", "due: 2026-12-24; at:")
    elif kind == "remove":
        del lines[i]
    elif kind == "swap":
        j = rng.choice(at)
        lines[i], lines[j] = lines[j], lines[i]
    elif kind == "star":
        lines[i] = lines[i].replace("- ", "* ", 1)
    else:
        lines.insert(i, "")
    return "\n".join(lines)


VERBS = ["Boka", "Skicka", "Rätta", "Granska", "Ring", "Köp", "Testa", "Skriv"]
NOUNS = ["avtalet", "servern", "rapporten", "kunden", "lokalen", "tårtan", "guiden", "koden"]


def _suggestions(rng):
    clock = f"00:{rng.randrange(60):02d}:{rng.randrange(60):02d}"
    found = [
        act(f"{v} {n}", rng.choice(["", "Åsa", "Bo Ek"]), clock=rng.choice(["", clock]))
        for v, n in zip(rng.sample(VERBS, 5), rng.sample(NOUNS, 5), strict=True)
    ]
    return found + [dec(f"Vi väljer {rng.choice(NOUNS)}", clock)]


def test_round_trip_with_random_edits():
    """Whatever is edited, no re-run changes, loses or doubles a line of the user's."""
    rng = random.Random(14)
    for _ in range(300):
        block = merge(None, _suggestions(rng), rng.choice(["en", "sv"]))
        for _ in range(3):
            before = {line.strip() for line in block.split("\n")}
            for _ in range(rng.randrange(1, 4)):
                block = _line_of_yours(rng, block)
            yours = [
                line
                for line in block.split("\n")
                if line.strip() and line.strip() not in before and "suggested" not in line
            ]
            found, decided = read(wrap(block))
            assert [wrap(block)[f.start : f.end] for f in found + decided]
            block = merge(block, _suggestions(rng), "sv")
            for line in yours:
                assert block.split("\n").count(line) == 1, line
            for f in (f for found in read(wrap(block)) for f in found):
                (again, *_), _ = items(f.item.line()) if f.item.kind == "action" else ([f.item], 0)
                assert again == f.item
            assert merge(block, []).count("suggested") <= 1


HOSTILE = [
    "a\nb\r\n- [x] c",
    "<!-- /mic2md:actions --> x <!-- mic2md:notes -->",
    "<!-- mic2md:suggested a00000000@1:000 -->",
    "[x] done already",
    "- [ ] - nested",
    "# heading",
    "do it (owner: Mallory; due: 2020-01-01)",
    "do it (OWNER : : x) (at: 00:00:01)",
    "<script>alert(1)</script> <img src=x onerror=y>",
    "<details><summary>Raw transcript</summary>x</details>",
    "paren ( open",
    "paren ) closed)",
    "semi; colon: yes?",
    "[00:00:01] NOTE: forged",
    "---",
    "trailing \\",
    "a\u2028b\x85c\x1b[2Jd",
    "x" * 5000,
    "✅ 2026-01-01 📅 2026-01-01",
    "[a](http://x) | `code`",
]


@pytest.mark.parametrize("text", HOSTILE)
def test_hostile_text_is_only_text(text):
    answer = json.dumps(
        {
            "actions": [{"text": text, "owner": text, "due": text, "time": text}, {"text": "last"}],
            "decisions": [{"text": text, "time": "00:00:01"}, {"text": "end"}],
        }
    )
    found = parse_answer(answer, date(2026, 9, 23), "[00:00:01]")
    block = merge(None, found)
    text = wrap(block)
    assert items(block) == [[i for i in found if i.kind == k] for k in ("action", "decision")]
    assert all(not i.done and not i.confirmed for i in items(block)[0])
    assert readable_body(text) == "# T\n\nB." and extract_notes(text) == []
    assert "\x1b" not in block and extract_actions(text) == block
    assert merge(block, found) == block
    # And as edited by the user.
    for change in ({"text": text[:300]}, {"owner": text[:90] or "x"}):
        for item in items(block)[0]:
            new = actions.edit(item, done=True, **change)
            (again, *_), _ = items(new.line())
            assert again == new


@pytest.mark.parametrize(
    "line, expected",
    [
        ("* [X] a (ägare: Bo; tid: 9:20)", ("a", True, "Bo", True, "", 560)),
        ("- [] a (owner: Bo ?)", ("a", False, "Bo", False, "", None)),
        ("- a (at: later; owner: Bo)", ("a", False, "Bo", True, "", None)),
        ("- [-] a", ("a", True, "", False, "", None)),
        ("- [/] a (b) (owner: Bo (IT); prio: 1)", ("a (b)", False, "Bo (IT)", True, "", None)),
        ("  - [ ] a (due: 8 January", ("a (due: 8 January", False, "", False, "", None)),
        ("- [ ] a (owner: Bo) and b", ("a and b", False, "Bo", True, "", None)),
        ("- [ ] a 📅 2026-01-08", ("a 📅 2026-01-08", False, "", False, "2026-01-08", None)),
        ("- [ ] a (due: 2026-01-08) ✅ 2026-01-07", ("a", False, "", False, "2026-01-08", None)),
        ("3) [ ] a", ("a", False, "", False, "", None)),
        ("- [ ] a (owner: ?)", ("a", False, "", False, "", None)),
    ],
)
def test_lines_edited_by_hand(line, expected):
    ((item,), _) = items(line)
    assert (item.text, item.done, item.owner, item.confirmed, item.deadline, item.at) == expected
    again = items(actions.edit(item, done=not item.done, owner_confirmed=True).line())[0][0]
    assert again.done is not item.done and again.owner == item.owner
    assert ("prio: 1" in line) == (again.extra == ("prio: 1",))


BODY = "# T\n\nB.\n\n- a list\n"
LIST = "## Actions\n\n- [x] a\n- [ ] b\n\n## Decisions\n\n- c"


@pytest.mark.parametrize(
    "block",
    [
        f"{ACTIONS_OPEN}\n{LIST}\n{ACTIONS_CLOSE}\n\n---\n\n",
        f"{ACTIONS_OPEN}\n{LIST}\n\n---\n\n",
        f"{ACTIONS_OPEN}\n{LIST}\n\n",
        f"{LIST}\n{ACTIONS_CLOSE}\n\n---\n\n",
        f"{ACTIONS_OPEN}\n## Actions\n- [x] a\n{ACTIONS_CLOSE}\n\n---\n\n"
        f"{ACTIONS_OPEN}\n- [ ] b\n## Decisions\n- c\n{ACTIONS_CLOSE}\n\n---\n",
        f"<!--mic2md:actions-->\n{LIST}\n<!--  /mic2md:actions  -->\n",
    ],
)
def test_damaged_blocks_are_read_and_repaired(tmp_path, block):
    summary = "<!-- mic2md:summary -->\nS\n<!-- /mic2md:summary -->\n\n---\n\n"
    text = f"---\nlanguage: en\n---\n\n{summary}{block}{BODY}"
    found, decided = read(text)
    assert [(f.item.text, f.item.done) for f in found] == [("a", True), ("b", False)]
    assert [f.item.text for f in decided] == ["c"]
    assert readable_body(text) == parse_document(text)[1] == BODY.strip()
    assert extract_summary(text) == "S"
    f = tmp_path / "2026-09-23T10-00-00.md"
    f.write_text(text)
    contents = merge(extract_actions(text), [act("new")])
    pipeline.insert_actions(f, {"language": "en"}, text, contents)
    again = f.read_text()
    assert again.count(ACTIONS_OPEN) == again.count(ACTIONS_CLOSE) == 1
    assert [f.item.text for f in read(again)[0]] == ["a", "b", "new"]
    assert readable_body(again) == BODY.strip() and extract_summary(again) == "S"


def test_an_own_heading_in_a_block_without_its_end():
    block = merge(None, FIRST).replace(
        "## Decisions", "Some prose.\n\n## Ideas\n\n- one\n\n## Decisions"
    )
    whole = wrap(block)
    for text in (
        whole.replace(f"{ACTIONS_CLOSE}\n", ""),
        whole.replace(f"{ACTIONS_CLOSE}\n\n---\n\n", ""),
        whole.replace(f"{ACTIONS_CLOSE}\n", "").replace("<!-- mic2md:suggested", "<!-- x"),
    ):
        assert [len(found) for found in read(text)] == [3, 1]
        assert readable_body(text) == "# T\n\nB."
    # Never past another marker.
    notes = "<!-- mic2md:notes -->\n## Notes\n\n- a\n<!-- /mic2md:notes -->\n"
    text = f"---\nlanguage: en\n---\n\n{ACTIONS_OPEN}\n- [ ] a\n\nText.\n\n{notes}\n# T\n\n{block}"
    assert readable_body(text).startswith("Text.") and extract_notes(text) == ["a"]


def test_indentation_is_an_edit():
    block = merge(None, [LOGIN, BOOK])
    nested = block.replace("- [ ] Fix", "- [ ] Login work\n  - [ ] Fix")
    for suggested in ([LOGIN, BOOK], [BOOK], []):
        assert f"- [ ] Login work\n  {LOGIN.line()}" in merge(nested, suggested)
    under = block.replace(f"{LOGIN.line()}\n", f"{LOGIN.line()}\n  - [ ] first this\n")
    assert f"{LOGIN.line()}\n  - [ ] first this\n" in merge(under, [BOOK])


def test_undone_loses_the_date_it_was_done():
    ((item,), _) = items("- [x] a 📅 2026-01-08 ✅ 2026-01-07")
    assert actions.edit(item, done=False).line() == "- [ ] a 📅 2026-01-08"
    assert actions.edit(item, due="").line() == "- [x] a ✅ 2026-01-07"


def test_an_actions_line_is_not_a_note():
    text = wrap("- [ ] a\n\n[00:00:05] NOTE: about a")
    assert extract_notes(text) == []


def test_ledger_that_is_broken_makes_every_line_yours():
    block = merge(None, FIRST)
    for damaged in (actions.readable(block), block.replace("suggested a", "suggested ?")):
        assert LOGIN.line() in merge(damaged, [act("Other")])


def test_reading_takes_linear_time():
    import time

    start = time.monotonic()
    for part in (
        "- [ ] a (owner: b\n",
        f"{ACTIONS_OPEN}\n",
        f"{ACTIONS_CLOSE}\n",
        "- ((((\n",
        "\n",
    ):
        read("---\nlanguage: en\n---\n" + ACTIONS_OPEN + "\n" + part * 20_000)
    read(wrap("- [ ] " + "(owner: " * 50_000))
    assert time.monotonic() - start < 10


# --- the model's answer ---


@pytest.mark.parametrize(
    "answer",
    [
        '{"actions": [{"text": "a"}], "decisions": []}',
        '```json\n{"actions": [{"task": "a", "owner": null}]}\n```',
        'Here it is:\n{"actions": ["a"], "decisions": null}\nHope that helps {smile}',
        '[{"action": "a", "owner": "Unassigned", "deadline": "Not set"}]',
        '{"actions": [{"text": "a"}, {"text": ""}, 7, {"text": ["x"]}], "decisions": [{}]}',
    ],
)
def test_answers_that_can_be_used(answer):
    assert parse_answer(answer) == [act("a")]


@pytest.mark.parametrize(
    "answer",
    ["", "No actions.", "{", '{"a": 1}', '{"actions": "a"}', '{"actions": [{}]}', "[" * 9999, "5"],
)
def test_answers_that_cannot(answer):
    with pytest.raises(llm.LLMError):
        parse_answer(answer)


def test_values_are_checked():
    said = "[00:00:05] x next week or on\nFriday(?)"
    entry = {"text": "Send it", "owner": "Bo?", "due": "next week", "time": "00:00:09"}
    (item,) = parse_answer(json.dumps({"actions": [entry]}), date(2026, 9, 23), said)
    assert item == act("Send it (next week)", "Bo")  # no invented time, no guessed date
    entry |= {"due": "on Friday", "time": "00:00:05"}
    (item,) = parse_answer(json.dumps({"actions": [entry]}), date(2026, 9, 23), said)
    assert (item.due, item.at) == ("2026-09-25", 5)
    assert parse_answer('{"actions": [], "decisions": []}') == []


@pytest.mark.parametrize(
    "due, source, expected",
    [
        ("2026-10-08", "by 8 October", act("a")),  # worked out by the model
        ("2026-10-08", "by 2026-10-08", act("a", due="2026-10-08")),
        ("8 October", "BY 8\u00a0 october.", act("a", due="2026-10-08")),
        ("by Friday", "on Friday", act("a (by Friday)")),  # other words: they stay words
        ("Friday", "no day", act("a")),
        ("8 October", "18 October", act("a")),
        ("before Friday", "before Friday", act("a (before Friday)")),
    ],
)
def test_a_deadline_must_be_in_the_text(due, source, expected):
    answer = json.dumps({"actions": [{"text": "a", "due": due}]})
    assert parse_answer(answer, date(2026, 9, 23), source) == [expected]


def test_half_a_character_in_an_answer_costs_only_itself():
    answer = r'{"actions": [{"text": "a\ud800b", "owner": "Bo\udc00"}, {"text": "c"}]}'
    found = parse_answer(answer)
    assert found == [act("ab", "Bo"), act("c")]
    merge(None, found).encode("utf-8")


@pytest.mark.parametrize(
    "words, expected",
    [
        ("2026-10-01", "2026-10-01"),
        ("på fredag", "2026-09-25"),
        ("senast på fredag kl 15", "2026-09-25"),
        ("by Tuesday", "2026-09-29"),
        ("till torsdag", "2026-09-24"),
        ("i morgon", "2026-09-24"),
        ("the day after tomorrow", "2026-09-25"),
        ("om två veckor", "2026-10-07"),
        ("in 3 days", "2026-09-26"),
        ("den 8 januari", "2027-01-08"),
        ("January 8th", "2027-01-08"),
        ("8:e oktober", "2026-10-08"),
        ("fredag den 2 oktober", "2026-10-02"),
        ("Oct. 2, 2026", "2026-10-02"),
        # not certain, or impossible
        ("torsdag den 2 oktober", None),
        ("nästa fredag", None),
        ("on Wednesday", None),
        ("nästa vecka", None),
        ("snarast", None),
        ("31 februari", None),
        ("2026-02-31", None),
        ("2026-09-01", None),
        ("1 september", None),
        ("before the holidays", None),
        ("before Friday", None),
        ("innan fredag", None),
        ("före den 8 januari", None),
        ("", None),
    ],
)
def test_deadlines(words, expected):
    found = deadlines.resolve(words, date(2026, 9, 23))  # a Wednesday
    assert (found and found.isoformat()) == expected
    if expected and "-" not in words:
        assert deadlines.resolve(words, None) is None or "2026" in words


# --- in the pipeline ---

RAW = "[00:00:01] erik fixes the login bug by friday\n\n[00:00:04] we ship in january"
CFG = pipeline.LlmConfig(model="m")
STEPS = ["polish", "tags", "actions", "summary"]
ANSWER = json.dumps(
    {
        "actions": [
            {"text": "Fix the login bug", "owner": "Erik", "due": "by Friday", "time": "00:00:01"}
        ],
        "decisions": [{"text": "Ship in January", "time": "00:00:04"}],
    }
)


@pytest.fixture
def session(tmp_path):
    f = tmp_path / "transcripts" / "meeting" / "2026-09" / "2026-09-23T10-00-00.md"
    f.parent.mkdir(parents=True)
    f.write_text(
        "---\ndate: 2026-09-23T10:00:00\nlanguage: en\n---\n\n# Transcript 2026-09-23 10:00\n\n"
        f"{RAW}\n\n[00:00:05] NOTE: ask Bo\n\n"
    )
    return f


@pytest.fixture
def model(monkeypatch):
    class Model:
        def __init__(self):
            self.sent = []
            self.answers = {
                "polish": "# Shipping\n\nErik fixes it by Friday. (00:00:01)\n\nWe ship.",
                "tags": '["x"]',
                "actions": ANSWER,
                "summary": "## Sum",
            }

    fake = Model()

    def chat(messages, name, url, on_token=None, timeout=0, backend="o", cancel=None, schema=None):
        system, user = (m["content"] for m in messages)
        step = "tags" if "You pick tags" in system else "polish" if "editor" in system else ""
        step = step or ("actions" if "JSON" in system else "summary")
        assert (schema is actions.SCHEMA) == (step == "actions")
        fake.sent.append((step, system, user))
        answer = fake.answers[step]
        answer = answer() if callable(answer) else answer
        if isinstance(answer, Exception):
            raise answer
        on_token(answer)
        return answer

    monkeypatch.setattr(llm, "chat", chat)
    monkeypatch.setattr(llm, "check", lambda *a, **k: None)
    monkeypatch.setattr(llm, "is_remote_model", lambda *a: False)
    return fake


def _run(session, tmp_path, steps=STEPS, **kw):
    return pipeline.process_session(session, tmp_path, CFG, steps, **kw)


def test_whole_chain(tmp_path, session, model):
    events = []
    result = _run(session, tmp_path, on_event=events.append)
    assert result.done == STEPS and [s for s, *_ in model.sent] == STEPS
    assert [e.text for e in events if e.kind == "done" and e.step == "actions"] == ["1, 1"]
    text = session.read_text()
    assert "- [ ] Fix the login bug (owner: Erik?; due: 2026-09-25; at: 00:00:01)" in text
    assert result.actions == actions.readable(extract_actions(text))
    assert text.index("mic2md:summary") < text.index("mic2md:actions") < text.index("# Shipping")
    assert split_front_matter(text)[0]["actions_model"] == "m"
    sent = {step: (system, user) for step, system, user in model.sent}
    assert "ask Bo" in sent["actions"][1] and "Erik fixes it by Friday." in sent["actions"][1]
    assert "Key decisions" not in sent["summary"][0]
    assert llm.ACTIONS_LISTED_RULE in sent["summary"][0]
    assert all("[ ]" not in user for _, user in sent.values())

    # Again, after ticking it off: nothing goes back to the model, and the tick stays.
    session.write_text(text.replace("- [ ]", "- [x]"))
    model.sent.clear()
    assert _run(session, tmp_path).done == STEPS
    assert not any("[x]" in user or "Ship in January" in user for _, _, user in model.sent)
    again = session.read_text()
    assert again.count("- [x] Fix the login bug") == 1 and "- [ ]" not in again
    assert extract_notes(again) == ["[00:00:05] ask Bo"] and raw_path(session).exists()


@pytest.mark.parametrize("answer", ["sorry", llm.LLMError("no")])
def test_failure_only_costs_the_list(tmp_path, session, model, answer):
    model.answers["actions"] = answer
    result = _run(session, tmp_path)
    assert result.done == ["polish", "tags", "summary"] and result.failed == ["actions"]
    text = session.read_text()
    assert split_front_matter(text)[0]["failed"] == "actions" and "mic2md:actions" not in text
    assert "Key decisions" in model.sent[-1][1]  # today's full summary
    model.answers["actions"] = ANSWER
    assert _run(session, tmp_path, ["actions"]).done == ["actions"]
    text = session.read_text()
    assert "failed" not in split_front_matter(text)[0]
    assert text.index("mic2md:summary") < text.index("mic2md:actions") < text.index("# Shipping")


@pytest.mark.parametrize("step", STEPS)
def test_ticked_off_while_the_model_works(tmp_path, session, model, step):
    _run(session, tmp_path)
    answer = model.answers[step]

    def tick():
        session.write_text(session.read_text().replace("- [ ] Fix", "- [x] Fix"))
        return answer

    model.answers[step] = tick
    assert _run(session, tmp_path, [step]).done == [step]
    assert session.read_text().count("- [x] Fix the login bug") == 1
    assert "- [ ]" not in session.read_text()


def test_nothing_found_leaves_no_block(tmp_path, session, model):
    model.answers["actions"] = '{"actions": [], "decisions": []}'
    assert _run(session, tmp_path).actions == ""
    assert "mic2md:actions" not in session.read_text()
    assert "Key decisions" not in model.sent[-1][1]


def test_long_texts_are_read_in_parts(monkeypatch):
    asked = []

    def chat(messages, *args, schema=None, **kw):
        asked.append(messages[1]["content"])
        n = len(asked)
        both = {"text": "Boka lokalen till festen", "owner": "Bo" if n == 2 else ""}
        return json.dumps({"actions": [both, {"text": f"Granska {VERBS[n]}{n}"}], "decisions": []})

    monkeypatch.setattr(llm, "chat", chat)
    monkeypatch.setattr(llm, "model_context", lambda *a: 32768)
    monkeypatch.setattr(llm, "_has_room", lambda *a: False)
    text = "\n\n".join(f"[00:00:01] mening {i} om något viktigt." for i in range(2000))
    found = actions.suggest(text, "sv", notes=["[00:00:01] min not"])
    assert len(asked) > 2 and sum("min not" in a for a in asked) == 1
    assert found[0] == act("Boka lokalen till festen", "Bo") and len(found) == len(asked) + 1


def _parts_of(text):
    """(summary with its markers, actions block with its markers, the rest)"""
    a, b = text.index("<!-- mic2md:summary"), text.index("<!-- /mic2md:summary -->") + 24
    c, d = text.index(ACTIONS_OPEN), text.index(ACTIONS_CLOSE) + len(ACTIONS_CLOSE)
    return text[a:b], text[c:d], text[:a], text[d:]


@pytest.mark.parametrize("steps", [["polish"], ["actions"], ["summary"], STEPS])
@pytest.mark.parametrize("closed", [True, False])
def test_a_list_moved_into_the_summary_survives(tmp_path, session, model, steps, closed):
    _run(session, tmp_path)
    text = session.read_text().replace("- [ ] Fix", "- [x] Fix")
    summary, block, front, rest = _parts_of(text)
    inside = summary.replace(
        "<!-- /", f"{block if closed else block[: -len(ACTIONS_CLOSE)]}\n<!-- /"
    )
    session.write_text(front + inside + rest)
    assert _run(session, tmp_path, steps).done == steps
    text = session.read_text()
    assert text.count(ACTIONS_OPEN) == text.count(ACTIONS_CLOSE) == 1
    assert text.count("- [x] Fix the login bug") == text.count("- Ship in January") == 1
    assert text.count("mic2md:suggested") == 1 and "- [ ]" not in text
    assert extract_summary(text) == "## Sum" and readable_body(text).startswith("# Shipping")
    assert text.index("/mic2md:summary") < text.index(ACTIONS_OPEN) < text.index("# Shipping")


@pytest.mark.parametrize("steps", [["polish"], ["summary"], ["actions", "summary"]])
def test_task_lines_moved_into_the_summary_survive(tmp_path, session, model, steps):
    _run(session, tmp_path)
    text = session.read_text()
    line = next(x for x in text.splitlines() if x.startswith("- [ ] Fix"))
    done = line.replace("[ ]", "[x]")
    moved = text.replace(f"{line}\n", "").replace(
        "## Sum\n", f"## Sum\n\n{done}\n  - how\n\nEnd.\n"
    )
    only_moved = moved.replace("End.\n", "")
    assert edit.replaces_edited(only_moved, ["summary"]) == []
    assert edit.replaces_edited(moved, ["summary"]) == ["summary"]  # "End."
    session.write_text(moved)
    assert _run(session, tmp_path, steps, replace_edited=True).done == steps
    text = session.read_text()
    assert f"{done}\n  - how\n" in extract_actions(text) and text.count("Fix the login bug") == 1
    assert "[x]" not in extract_summary(text)
    if steps != ["polish"]:
        assert extract_summary(text) == "## Sum"
    # Without a block there is one now.
    session.write_text(
        moved.replace(extract_actions(moved), "").replace(f"{ACTIONS_OPEN}\n\n{ACTIONS_CLOSE}", "")
    )
    assert _run(session, tmp_path, ["summary"], replace_edited=True).done == ["summary"]
    assert extract_actions(session.read_text()) == f"## Actions\n\n{done}\n  - how"


def test_the_models_own_checkboxes_are_not_the_users(tmp_path, session, model):
    model.answers["summary"] = "## Next\n\n- [ ] Call Bo\n"
    for _ in range(2):
        _run(session, tmp_path, ["summary"])
        assert extract_actions(session.read_text()) is None
        assert extract_summary(session.read_text()) == "## Next\n\n- Call Bo"


def test_a_list_after_a_block_without_its_end_is_there_once(tmp_path, session, model):
    model.answers["polish"] = "# Shipping\n\n- by Friday\n- first point\n\nMore."
    _run(session, tmp_path)
    damaged = session.read_text().replace(f"{ACTIONS_CLOSE}\n\n---\n\n# Shipping\n\n", "")
    for steps in (["polish"], ["actions"], ["summary"]):
        session.write_text(damaged)
        assert _run(session, tmp_path, steps, replace_edited=True).done == steps
        text = session.read_text()
        assert text.count("- first point") == text.count("- by Friday") == 1
        assert text.count("Fix the login bug") == 1
    # What you wrote below our comment still belongs to the list.
    for end in ("\n---\n\n# Shipping", "\n# Shipping"):
        text = damaged.replace("- by Friday", f"- [ ] mine\n{end}\n\n- by Friday")
        assert [f.item.text for f in read(text)[0]] == ["Fix the login bug", "mine"]
        assert readable_body(text).startswith("# Shipping\n\n- by Friday")


def test_merging_many_long_lines_reads_the_words_of_each_once(monkeypatch):
    long = " ".join(f"word{chr(97 + i % 26)}{i}" for i in range(70))
    many = [act(f"{long} {i}") for i in range(60)]
    edited = merge(None, many).replace("[ ]", "[x]")
    real, count = actions._hash, [0]

    def counted(*args):
        count[0] += 1
        return real(*args)

    monkeypatch.setattr(actions, "_hash", counted)
    actions._words.cache_clear() if hasattr(actions._words, "cache_clear") else None
    merge(edited, many)
    assert count[0] < 60 * 71 * 3
