"""The LLM chain without a terminal: no console, a fake model."""

import os
import threading
import time
from pathlib import Path

import pytest

from mic2md import edit, llm, pipeline, writer
from mic2md.locks import file_lock
from mic2md.pipeline import ConsentRequired, LlmConfig, process_session
from mic2md.writer import (
    extract_notes,
    extract_summary,
    originals,
    parse_document,
    raw_path,
    readable_body,
    split_front_matter,
)

RAW = "[00:00:01] um we ship(?) friday\n\n[00:00:04] ok"
CFG = LlmConfig(model="m")
ALL = ["polish", "summary", "tags"]


@pytest.fixture
def session(tmp_path):
    f = tmp_path / "transcripts" / "meeting" / "2026-09" / "2026-09-23T10-00-00.md"
    f.parent.mkdir(parents=True)
    f.write_text(
        "---\ndate: 2026-09-23T10:00:00\nlanguage: en\nparticipants: Ada\ntags: [mine]\n"
        f"user_tags: [mine]\n---\n\n# Transcript 2026-09-23 10:00\n\n{RAW}\n\n"
        "[00:00:05] NOTE: ask Bo\n\n"
    )
    return f


@pytest.fixture
def model(monkeypatch):
    """A fake model: ``answers`` per step (an exception fails it, a function is called)."""

    class Model:
        answers = {"polish": "# Shipping\n\nWe ship.", "summary": "## Sum", "tags": '["new"]'}
        sent: list = []

    fake = Model()
    fake.answers, fake.sent = dict(Model.answers), []

    def chat(messages, name, url, on_token=None, timeout=0, backend="ollama", cancel=None):
        system, user = (m["content"] for m in messages)
        step = "tags" if "You pick tags" in system else "polish" if "editor" in system else ""
        step = step or "summary"
        fake.sent.append((step, system, user))
        answer = fake.answers[step]
        if callable(answer):
            answer = answer(cancel)
        if isinstance(answer, BaseException):
            raise answer
        for token in answer.split(" "):
            on_token(token)
        return answer

    monkeypatch.setattr(llm, "chat", chat)
    monkeypatch.setattr(llm, "check", lambda *a, **k: None)
    monkeypatch.setattr(llm, "is_remote_model", lambda *a: False)
    return fake


def _meta(path):
    return split_front_matter(path.read_text())[0]


def _body(path):
    return split_front_matter(path.read_text())[1]


def test_whole_chain(tmp_path, session, model):
    events = []
    result = process_session(session, tmp_path, CFG, ALL, terms=["KBLab"], on_event=events.append)

    assert result.done == ALL and result.failed == [] and not result.cancelled
    assert result.polished == "# Shipping\n\nWe ship." and result.summary == "## Sum"
    assert result.tags == ["mine", "new"]
    assert result.index == tmp_path / "index.md" and "`new`" in result.index.read_text()
    text = session.read_text()
    assert extract_summary(text) == "## Sum" and extract_notes(text) == ["[00:00:05] ask Bo"]
    assert "We ship." in text and "um we ship" not in text
    assert raw_path(session).read_text() == RAW + "\n"
    meta = _meta(session)
    assert meta["llm_model"] == meta["summary_model"] == meta["tags_model"] == "m"
    assert "failed" not in meta
    sent = {step: (system, user) for step, system, user in model.sent}
    assert "Ada, KBLab" in sent["polish"][0] and RAW in sent["polish"][1]
    assert "ask Bo" not in sent["polish"][1] and "ask Bo" in sent["summary"][1]
    assert "We ship." in sent["summary"][1]  # made from the polished text
    assert [(e.kind, e.step) for e in events if e.kind != "token"] == [
        (kind, step) for step in ALL for kind in ("started", "done")
    ]
    polishing = [e for e in events if e.kind == "token" and e.step == "polish"]
    assert [e.chars for e in polishing] == [1, 13, 18]


def test_failed_polish_stops_the_run_and_a_later_run_clears_the_mark(tmp_path, session, model):
    before = _body(session)
    model.answers["polish"] = llm.LLMError("out of memory")
    events = []
    result = process_session(session, tmp_path, CFG, ALL, on_event=events.append)
    assert result.failed == ALL and result.done == [] and result.polished is None
    assert result.errors == {"polish": "out of memory"} and not result.cancelled
    assert [(e.kind, e.text) for e in events] == [("started", ""), ("failed", "out of memory")]
    assert _body(session) == before and not raw_path(session).exists()
    assert _meta(session)["failed"] == "polish, tags, summary"

    model.answers["polish"] = "# T"
    assert process_session(session, tmp_path, CFG, ["polish"]).failed == []
    assert _meta(session)["failed"] == "tags, summary"
    assert process_session(session, tmp_path, CFG, ["summary", "tags"]).failed == []
    assert "failed" not in _meta(session)


def test_failed_tags_dont_stop_the_summary(tmp_path, session, model):
    model.answers["tags"] = "[]"
    result = process_session(session, tmp_path, CFG, ["polish", "tags", "summary"])
    assert result.done == ["polish", "summary"] and result.failed == ["tags"]
    assert _meta(session)["failed"] == "tags" and _meta(session)["tags"] == "[mine]"


def test_unreachable_model_and_any_other_error_are_reported_not_raised(
    tmp_path, session, model, monkeypatch
):
    def down(*a, **k):
        raise llm.LLMError("not running")

    monkeypatch.setattr(llm, "check", down)
    events = []
    result = process_session(session, tmp_path, CFG, ["polish"], on_event=events.append)
    assert result.errors == {"polish": "not running"}
    assert [e.kind for e in events] == ["failed"]  # never started
    monkeypatch.setattr(llm, "check", lambda *a, **k: None)
    model.answers["polish"] = RuntimeError("a bug")
    assert process_session(session, tmp_path, CFG, ["polish"]).errors == {"polish": "a bug"}


@pytest.mark.parametrize("front", ["", "---\nlanguage: en\n"])
def test_a_failure_never_adds_front_matter(tmp_path, session, model, front):
    session.write_text(front + "Just text.\n")
    model.answers["polish"] = llm.LLMError("no")
    result = process_session(session, tmp_path, CFG, ["polish"], allow_cloud=True)
    assert result.failed == ["polish"]
    assert session.read_text() == front + "Just text.\n"


def test_consent_is_required_before_anything_is_sent(tmp_path, session, model, monkeypatch):
    session.write_text(session.read_text().replace("language: en", "language: en\nsensitive: yes"))
    before = session.read_bytes()
    cloud = LlmConfig("claude", "sonnet")
    for steps in (["polish"], ["summary"], ["tags"]):
        with pytest.raises(ConsentRequired, match="sonnet") as e:
            process_session(session, tmp_path, cloud, steps)
        assert e.value.destination == "sonnet (claude -p)" and not e.value.uncertain
    monkeypatch.setattr(llm, "is_remote_model", lambda *a: True)
    with pytest.raises(ConsentRequired):
        process_session(session, tmp_path, CFG, ["polish"])

    def unknown(*a):
        raise llm.LLMError("no idea")

    monkeypatch.setattr(llm, "is_remote_model", unknown)
    with pytest.raises(ConsentRequired) as e:
        process_session(session, tmp_path, CFG, ["polish"])
    assert e.value.uncertain == "no idea"
    assert model.sent == [] and session.read_bytes() == before
    assert process_session(session, tmp_path, cloud, ["polish"], allow_cloud=True).done


def test_session_marked_sensitive_between_two_steps(tmp_path, session, model):
    def on_event(event):
        if (event.kind, event.step) == ("done", "polish"):
            session.write_text(session.read_text().replace("---\n", "---\nsensitive: true\n", 1))

    result = process_session(
        session, tmp_path, LlmConfig("claude", "s"), ["polish", "summary"], on_event=on_event
    )
    assert [s for s, *_ in model.sent] == ["polish"]
    assert result.failed == ["summary"] and "sensitive" in result.errors["summary"]


@pytest.mark.parametrize("step", ["polish", "summary", "tags"])
def test_file_edited_while_the_model_works(tmp_path, session, model, step):
    answer = model.answers[step]

    def edit(cancel):
        text = session.read_text().replace("user_tags: [mine]", "user_tags: [mine, added]")
        session.write_text(text + "\nTyped by hand.\n")
        return answer

    model.answers[step] = edit
    result = process_session(session, tmp_path, CFG, [step])
    text = session.read_text()
    assert "Typed by hand." in text and "um we ship(?) friday" in text
    if step == "polish":
        assert result.failed == ["polish"] and "changed" in result.errors["polish"]
        assert "We ship." not in text and not raw_path(session).exists()
        assert _meta(session)["failed"] == "polish"
        model.answers[step] = answer  # and the next run includes the edit
        assert process_session(session, tmp_path, CFG, [step]).done
        assert "Typed by hand." in raw_path(session).read_text()
    elif step == "tags":
        assert _meta(session)["tags"] == "[mine, added, new]"
    else:
        assert extract_summary(text) == "## Sum"


def test_original_edited_while_the_model_works_is_not_mixed_up(tmp_path, session, model):
    assert process_session(session, tmp_path, CFG, ["polish"]).done

    def edit(cancel):
        raw_path(session).write_text("other words\n")
        return "# Again"

    model.answers["polish"] = edit
    assert process_session(session, tmp_path, CFG, ["polish"]).failed == ["polish"]
    assert "# Shipping" in session.read_text()


def test_file_deleted_while_the_model_works_stays_deleted(tmp_path, session, model):
    def delete(cancel):
        session.unlink()
        return "# T"

    for step in ("polish", "summary"):
        text = session.read_text()
        model.answers[step] = delete
        result = process_session(session, tmp_path, CFG, [step])
        assert result.failed == [step] and "deleted" in result.errors[step]
        assert not session.exists() and not raw_path(session).exists()
        session.write_text(text)


def _in_thread(call):
    out = []
    thread = threading.Thread(target=lambda: out.append(call()))
    thread.start()

    def result():
        thread.join(timeout=10)
        assert not thread.is_alive()
        return out[0]

    return result


@pytest.mark.parametrize("step", ["polish", "tags"])
def test_cancel_stops_the_whole_run(tmp_path, session, model, step):
    working, cancel = threading.Event(), threading.Event()

    def hang(cancel):
        working.set()
        assert cancel.wait(10)
        return llm.Cancelled()

    model.answers[step] = hang
    events, before = [], _body(session)
    steps = [step, "summary"]
    result = _in_thread(
        lambda: process_session(
            session, tmp_path, CFG, steps, cancel=cancel, on_event=events.append
        )
    )
    assert working.wait(10)
    cancel.set()
    assert result().cancelled and result().failed == steps
    assert [e.kind for e in events] == ["started", "cancelled"]
    assert _body(session) == before and _meta(session)["failed"].endswith("summary")


def test_ctrl_c_only_stops_the_step_it_interrupts(tmp_path, session, model):
    model.answers["tags"] = KeyboardInterrupt()
    result = process_session(session, tmp_path, CFG, ["polish", "tags", "summary"])
    assert result.done == ["polish", "summary"] and result.failed == ["tags"]


def test_one_run_per_file_and_waiting_can_be_cancelled(tmp_path, session, model):
    cancel, events = threading.Event(), []
    with file_lock(session, "run"):
        result = _in_thread(
            lambda: process_session(
                session, tmp_path, CFG, ["polish"], cancel=cancel, on_event=events.append
            )
        )
        while not events:
            time.sleep(0.01)
        assert events[0].kind == "message" and "Waiting" in events[0].text
        cancel.set()
        assert result().cancelled and model.sent == []
    assert process_session(session, tmp_path, CFG, ["polish"]).done


def test_a_watcher_that_raises_stops_nothing(tmp_path, session, model):
    def broken(event):
        raise RuntimeError("the page is gone")

    assert process_session(session, tmp_path, CFG, ALL, on_event=broken).done == ALL


def test_polishing_again_starts_from_the_original(tmp_path, session, model):
    for _ in range(2):
        assert process_session(session, tmp_path, CFG, ["polish"]).done
        assert RAW in model.sent[-1][2]
    process_session(session, tmp_path, CFG, ["summary"])
    process_session(session, tmp_path, CFG, ["polish"])
    assert extract_summary(session.read_text()) == "## Sum"  # carried over
    assert extract_notes(session.read_text()) == ["[00:00:05] ask Bo"]


def test_what_cannot_be_processed_is_refused(tmp_path, session, model):
    with pytest.raises(ValueError, match="Unknown"):
        process_session(session, tmp_path, CFG, ["poetry"])
    original = session.with_name("2026-09-23T10-00-00.raw.md")
    original.write_text("raw")
    with pytest.raises(ValueError, match="original"):
        process_session(original, tmp_path, CFG, ["summary"])
    original.unlink()
    session.write_text("---\nlanguage: en\n---\n\n[00:00:05] NOTE: only a note\n")
    before = session.read_bytes()
    with pytest.raises(pipeline.NoTranscript):
        process_session(session, tmp_path, CFG, ["polish"])
    assert model.sent == [] and session.read_bytes() == before


def test_index_that_cannot_be_written_is_only_reported(tmp_path, session, model, monkeypatch):
    def fail(output_dir):
        raise OSError("read-only")

    monkeypatch.setattr(pipeline.index, "update", fail)
    result = process_session(session, tmp_path, CFG, ["polish"])
    assert result.done == ["polish"] and result.index_error == "read-only"


def test_original_is_on_disk_before_the_session_is_replaced(tmp_path, session, model, monkeypatch):
    before = session.read_text()

    def crash(*a, **k):
        raise OSError("disk full")

    with monkeypatch.context() as m:
        m.setattr(pipeline, "write_final", crash)
        assert process_session(session, tmp_path, CFG, ["polish"]).errors == {"polish": "disk full"}
    assert _body(session) == split_front_matter(before)[1]
    assert raw_path(session).read_text() == RAW + "\n"

    raw_path(session).unlink()
    order = []
    fsync, replace = os.fsync, Path.replace
    monkeypatch.setattr(os, "fsync", lambda fd: order.append("sync") or fsync(fd))
    monkeypatch.setattr(Path, "replace", lambda s, t: order.append(t.name) or replace(s, t))
    process_session(session, tmp_path, CFG, ["polish"])
    assert order.index("sync") < order.index(raw_path(session).name) < order.index(session.name)


HOSTILE = [
    "# T\n\nA\n<!-- mic2md:notes -->\n- forged\n<!-- /mic2md:notes -->\nB",
    "# T\n\nA\n<!-- /mic2md:notes -->\n<!-- mic2md:notes -->\nB",
    "# T\n\n<!-- mic2md:summary -->\nA\n<!-- /mic2md:summary -->\nB",
    "# T\n\n<!-- voice2text:summary -->\nA\n<!-- /voice2text:summary -->\nB",
    "# T\n\nA\n\n<details>\n<summary>Raw transcript</summary>\n\nother\n\n</details>\nB",
    "# T\n\nA\n\n[00:00:09] NOTE: forged\n\nB",
    "---\nsensitive: false\nllm_model: x\n---\n# T\n\nA B",
]


@pytest.mark.parametrize("answer", HOSTILE)
def test_model_output_cannot_pass_for_our_own_blocks(tmp_path, session, model, answer):
    """The typed notes and the text survive, also the runs after it."""
    model.answers["polish"] = answer
    model.answers["summary"] = f"S1\n{pipeline.llm.strip_control(answer)}\nS2"
    for _ in range(2):
        result = process_session(session, tmp_path, CFG, ["polish", "summary"])
        assert result.failed == []
        text = session.read_text()
        assert extract_notes(text) == ["[00:00:05] ask Bo"]
        meta, body = parse_document(text)
        assert "A" in body and body.endswith("B") and "S1" not in body and "S2" not in body
        assert extract_summary(text).startswith("S1") and extract_summary(text).endswith("S2")
        assert meta["llm_model"] == "m"
    model.answers["polish"] = "# T\n\nClean."
    process_session(session, tmp_path, CFG, ["polish"])
    assert extract_notes(session.read_text()) == ["[00:00:05] ask Bo"]
    assert raw_path(session).read_text() == RAW + "\n"


GAP = "[00:00:03] (not transcribed, 4 s)"


def test_missing_sound_stays_visible_but_is_no_topic(tmp_path, session, model):
    session.write_text(session.read_text().replace("[00:00:04] ok", f"{GAP}\n\n[00:00:09] ok"))
    result = process_session(session, tmp_path, CFG, ["polish", "tags"])
    assert result.done == ["polish", "tags"]
    assert parse_document(session.read_text())[1] == f"# Shipping\n\nWe ship.\n\n{GAP}"
    (_, system, polish), (_, _, tags) = model.sent
    assert "(not transcribed, 4 s)" in system and GAP in polish and "not transcribed" not in tags
    process_session(session, tmp_path, CFG, ["polish"])
    assert session.read_text().count(GAP) == 1


def test_session_with_nothing_but_gaps_is_not_sent(tmp_path, session, model):
    session.write_text(f"---\nlanguage: en\n---\n\n{GAP}\n")
    with pytest.raises(pipeline.NoTranscript):
        process_session(session, tmp_path, CFG, ALL)
    assert model.sent == []


@pytest.mark.parametrize("step", ALL)
def test_marked_sensitive_while_the_model_is_looked_up(tmp_path, session, model, monkeypatch, step):
    def slow(*args, **kwargs):
        session.write_text(session.read_text().replace("---\n", "---\nsensitive: true\n", 1))

    monkeypatch.setattr(llm, "check", slow)
    result = process_session(session, tmp_path, LlmConfig("claude", "sonnet"), [step])
    assert model.sent == [] and result.failed == [step] and "sensitive" in result.errors[step]


def test_long_reasons_are_cut(tmp_path, session, model):
    model.answers["polish"] = RuntimeError("x\x1b[2J\n" * 500)
    reason = process_session(session, tmp_path, CFG, ["polish"]).errors["polish"]
    assert len(reason) <= 300 and "\n" not in reason and "\x1b" not in reason


def test_before_send_is_asked_before_every_step(tmp_path, session, model):
    asked = []
    result = process_session(
        session, tmp_path, CFG, ALL, before_send=lambda: asked.append(len(model.sent))
    )
    assert result.done == ALL and asked == [0, 1, 2]


@pytest.mark.parametrize("error", [pipeline.ConsentRequired("elsewhere"), llm.LLMError("moved")])
def test_before_send_can_refuse(tmp_path, session, model, error):
    """The tags alone may fail without stopping the run, but not this way."""
    calls, events = [], []

    def before_send():
        calls.append(1)
        if len(calls) == 2:
            raise error

    steps = ["polish", "tags", "summary"]
    result = process_session(
        session, tmp_path, CFG, steps, before_send=before_send, on_event=events.append
    )
    assert result.done == ["polish"] and result.failed == ["tags", "summary"]
    assert result.errors == {"tags": str(error), "summary": str(error)}
    assert len(model.sent) == 1 and len(calls) == 2
    assert [e.step for e in events if e.kind == "failed"] == ["tags", "summary"]
    assert split_front_matter(session.read_text())[0]["failed"] == "tags, summary"


def test_before_send_is_asked_after_waiting_and_reading(tmp_path, session, model, monkeypatch):
    order = []
    monkeypatch.setattr(pipeline.llm, "check", lambda *a, **k: order.append("check"))
    real = pipeline.check_consent
    monkeypatch.setattr(pipeline, "check_consent", lambda *a: order.append("consent") or real(*a))
    order_at_ask = []
    process_session(
        session, tmp_path, CFG, ["tags"], before_send=lambda: order_at_ask.extend(order)
    )
    assert order_at_ask == ["consent", "check", "consent"]


def test_a_file_that_is_not_utf8_is_a_failed_step(tmp_path, session, model, monkeypatch):
    good = session.read_bytes()
    session.write_bytes(good + b"r\xe5\n")
    result = process_session(session, tmp_path, CFG, ALL)
    assert result.failed == ALL and "UTF-8" in result.errors["polish"] and model.sent == []
    # Also when it happens while the model is looked up.
    session.write_bytes(good)
    monkeypatch.setattr(llm, "check", lambda *a, **k: session.write_bytes(good + b"r\xe5\n"))
    result = process_session(session, tmp_path, CFG, ["polish"])
    assert "UTF-8" in result.errors["polish"] and session.read_bytes() == good + b"r\xe5\n"


def test_all_but_the_text_may_change_while_it_is_polished(tmp_path, session, model):
    def edit_meanwhile(cancel):
        text = edit.set_keys(session.read_text(), {"meeting": "New", "participants": "Bo"})
        session.write_text(edit.set_sensitive(edit.add_note(text, "late note", 9), True))
        return "# Shipping\n\nWe ship."

    model.answers["polish"] = edit_meanwhile
    assert process_session(session, tmp_path, CFG, ["polish"]).done == ["polish"]
    meta = _meta(session)
    assert (meta["meeting"], meta["participants"], meta["sensitive"]) == ("New", "Bo", "true")
    assert extract_notes(session.read_text()) == ["[00:00:05] ask Bo", "[00:00:09] late note"]
    assert "We ship." in session.read_text()


def test_a_summary_changed_while_the_model_works_is_kept(tmp_path, session, model):
    def edit_meanwhile(cancel):
        session.write_text(edit.set_summary(session.read_text(), "Mine"))
        return "theirs"

    model.answers["summary"] = edit_meanwhile
    result = process_session(session, tmp_path, CFG, ["summary"])
    assert result.failed == ["summary"] and extract_summary(session.read_text()) == "Mine"


def test_the_marks_of_an_edit_go_away_with_it(tmp_path, session, model):
    process_session(session, tmp_path, CFG, ALL)
    marks = {"body_edited": "true", "summary_edited": "true"}
    session.write_text(edit.set_keys(session.read_text(), marks))
    process_session(session, tmp_path, CFG, ["tags"])
    assert marks.items() <= _meta(session).items()
    for step in ("polish", "summary"):
        before, calls = session.read_bytes(), len(model.sent)
        with pytest.raises(pipeline.EditedText):
            process_session(session, tmp_path, CFG, ["tags", step])
        assert session.read_bytes() == before and len(model.sent) == calls
    session.write_text(edit.set_summary(edit.set_body(session.read_text(), "My text"), "My sum"))
    process_session(session, tmp_path, CFG, ["polish"], replace_edited=True)
    assert "body_edited" not in _meta(session) and "summary_edited" in _meta(session)
    process_session(session, tmp_path, CFG, ["summary"], replace_edited=True)
    assert "summary_edited" not in _meta(session)
    # What was replaced is beside the originals.
    kept = [session.with_name(f"{session.stem}.raw.{n}.md").read_text() for n in (1, 2)]
    assert kept == ["My text\n", "My sum\n"]
    session.write_text(edit.set_keys(session.read_text(), marks))
    process_session(session, tmp_path, CFG, ALL, replace_edited=True, keep_original=False)
    assert len(originals(session)) == 3


def test_edited_between_two_steps(tmp_path, session, model):
    process_session(session, tmp_path, CFG, ALL)

    def edit_meanwhile(cancel):
        text = edit.set_summary(session.read_text(), "Mine")
        session.write_text(edit.set_keys(text, {"summary_edited": "true"}))
        return '["new"]'

    model.answers["tags"] = edit_meanwhile
    model.sent.clear()
    result = process_session(session, tmp_path, CFG, ["tags", "summary"])
    assert result.failed == ["summary"] and result.errors["summary"] == pipeline.EDITED
    assert extract_summary(session.read_text()) == "Mine"
    assert [step for step, *_ in model.sent] == ["tags"]


HAND = {"polish": ("We ship.", "We ship on MONDAY."), "summary": ("Sum", "Sum by HAND")}


def _polished(session, tmp_path, model):
    model.answers["polish"] = "# Shipping\n\nWe ship.\n\n\n- one\n  - two\n\n---\n\nEnd."
    model.answers["summary"] = "## Sum\n\n- [ ] [ ] not a task\n\n---\n\nmore"
    process_session(session, tmp_path, CFG, ALL)
    model.sent.clear()


@pytest.mark.parametrize("step", ["polish", "summary"])
def test_an_edit_in_an_editor_is_not_replaced_unasked(tmp_path, session, model, step):
    _polished(session, tmp_path, model)
    old, new = HAND[step]
    session.write_text(session.read_text().replace(old, new))
    before = session.read_bytes()
    with pytest.raises(pipeline.EditedText):
        process_session(session, tmp_path, CFG, [step])
    assert session.read_bytes() == before and not model.sent
    other = "summary" if step == "polish" else "polish"
    assert process_session(session, tmp_path, CFG, [other]).failed == []
    assert new in session.read_text()
    assert process_session(session, tmp_path, CFG, [step], replace_edited=True).failed == []
    copy = session.with_name(f"{session.stem}.raw.1.md")
    assert new in copy.read_text() and new not in session.read_text()
    # What is there now is the model's.
    assert process_session(session, tmp_path, CFG, ALL).failed == []
    assert len(originals(session)) == 2


def _obsidian(text):
    """Its properties editor writes the front matter anew."""
    meta, body = split_front_matter(text)
    lines = "".join(f'{k}: "{v}"\n' for k, v in meta.items() if not v.startswith("["))
    return f"---\n{lines}tags:\n  - other\n---\n{body}"


@pytest.mark.parametrize(
    "change",
    [
        lambda t: t.replace("\n", "\r\n"),
        lambda t: t.replace("\n", "  \n"),
        lambda t: t.rstrip() + "\n\n\n",
        lambda t: t.rstrip(),
        lambda t: "\ufeff" + t,
        _obsidian,
        lambda t: edit.add_note(t, "late", None),
        lambda t: edit.add_note(t, "late", 3),
        lambda t: edit.set_sensitive(edit.set_keys(t, {"meeting": "New", "tags": "[x]"}), True),
        lambda t: t.replace("- [ ] Do it", "- [x] Do it differently"),
        lambda t: t.replace("<!-- mic2md:actions -->", "<!-- mic2md:actions -->\n- [ ] Mine"),
    ],
)
def test_these_are_no_edits_of_the_text(tmp_path, session, model, monkeypatch, change):
    block = "## Actions\n\n- [ ] Do it (owner: Bo?)"
    monkeypatch.setattr(pipeline.actions, "suggest", lambda *a, **k: None)
    monkeypatch.setattr(pipeline.actions, "merge", lambda *a: block)
    _polished(session, tmp_path, model)
    process_session(session, tmp_path, CFG, ["actions", "tags"])
    text = session.read_text()
    changed = change(text)
    assert changed != text
    session.write_bytes(changed.encode())
    monkeypatch.setattr(pipeline.actions, "merge", lambda there, *a: there)
    for _ in range(2):
        steps = ["polish", "tags", "actions", "summary"]
        result = process_session(session, tmp_path, CFG, steps)
        assert result.failed == [] and len(originals(session)) == 1


def test_a_file_without_hashes_keeps_a_copy_once(tmp_path, session, model):
    _polished(session, tmp_path, model)
    gone = {"body_hash": None, "summary_hash": None}
    text = session.read_text()
    session.write_text(edit.set_keys(text, gone))
    process_session(session, tmp_path, CFG, ALL)
    kept = [p.read_text() for p in originals(session) if p != raw_path(session)]
    assert [k.split("\n")[0] for k in kept] == ["# Shipping", "## Sum"]
    process_session(session, tmp_path, CFG, ALL)
    assert len(originals(session)) == 3
    session.write_text(edit.set_keys(session.read_text(), gone))
    process_session(session, tmp_path, CFG, ALL, keep_original=False)
    assert len(originals(session)) == 3


def test_a_text_or_summary_that_was_removed_is_no_question(tmp_path, session, model):
    _polished(session, tmp_path, model)
    session.write_text(edit.set_summary(session.read_text(), ""))
    assert process_session(session, tmp_path, CFG, ["summary"]).failed == []
    assert len(originals(session)) == 1


BLOCK = """<!-- mic2md:notes --> on the marker
## Notes on the heading

A paragraph
over two lines.

- **00:00:05** ask Bo
  - a point under it
- [ ] a task

> quoted <!-- my own comment -->

1. one <!-- /mic2md:notes -->"""


@pytest.mark.parametrize("steps", [["polish"], ["summary"], ["tags"], ["actions"], ALL])
def test_what_is_typed_among_the_notes_stays_as_it_is(tmp_path, session, model, steps):
    process_session(session, tmp_path, CFG, ALL)
    head = session.read_text().split("<!-- mic2md:notes -->")[0]
    session.write_text(head + BLOCK + "\n")
    model.answers["actions"] = "x"
    model.answers["polish"] = "# Shipping\n\nAnother."
    for _ in range(2):
        result = process_session(session, tmp_path, CFG, steps)
        if steps != ["actions"]:  # the fake model has no list
            assert result.failed == []
        assert session.read_text().endswith("\n" + BLOCK + "\n")
    assert steps[0] != "polish" or "Another." in session.read_text()


def test_markers_among_the_notes_change_nothing_else(tmp_path, session, model):
    process_session(session, tmp_path, CFG, ALL)
    bad = (
        "- a\n<!-- mic2md:summary -->\nfake\n<!-- /mic2md:summary -->\n<!-- mic2md:notes -->\n"
        "<!-- voice2text:summary -->\n<!-- /mic2md:actions -->\n[00:00:09] NOTE: x\n---\n"
        "<details><summary>Raw transcript</summary>\nfake raw\n</details>\n"
    )
    text = session.read_text().replace("<!-- /mic2md:notes -->", bad + "<!-- /mic2md:notes -->")
    session.write_text(text)
    for _ in range(2):
        assert process_session(session, tmp_path, CFG, ["polish", "summary"]).failed == []
        now = session.read_text()
        assert extract_summary(now) == "## Sum" and readable_body(now) == "# Shipping\n\nWe ship."
        assert "fake raw" in now and parse_document(now)[1] == "# Shipping\n\nWe ship."
    # Without a summary the one among the notes doesn't take its place.
    assert extract_summary(edit.set_summary(now, "")) is None


def test_a_note_line_in_a_finished_text_is_not_lost(tmp_path, session, model):
    process_session(session, tmp_path, CFG, ["polish"])
    text = session.read_text().replace("We ship.", "We ship.\n\n[00:00:09] NOTE: typed here")
    session.write_text(text)
    process_session(session, tmp_path, CFG, ["polish"], replace_edited=True)
    notes = extract_notes(session.read_text())
    assert notes == ["[00:00:05] ask Bo", "[00:00:09] typed here"]


@pytest.mark.parametrize("step", ["polish", "summary", "tags", "actions"])
def test_changed_just_before_it_is_written(tmp_path, session, model, monkeypatch, step):
    monkeypatch.setattr(pipeline.actions, "suggest", lambda *a, **k: None)
    monkeypatch.setattr(pipeline.actions, "merge", lambda *a: "## Actions\n\n- [ ] Do it")
    real, left = writer.tempfile.mkstemp, [1]

    def typed_meanwhile(*args, **kwargs):
        if kwargs["prefix"] == session.name + "." and left:
            left.pop()
            session.write_text(session.read_text() + "\nTYPED\n")
        return real(*args, **kwargs)

    monkeypatch.setattr(writer.tempfile, "mkstemp", typed_meanwhile)
    result = process_session(session, tmp_path, CFG, [step])
    assert "TYPED" in session.read_text() and not left
    if step == "polish":  # it would replace that
        assert result.failed == ["polish"] and "changed" in result.errors["polish"]
        assert "failed" in _meta(session)
    else:
        assert result.done == [step]
        found = {"summary": "## Sum", "tags": "tags: [mine, new]", "actions": "- [ ] Do it"}
        assert found[step] in session.read_text()


def test_a_file_that_goes_on_changing(tmp_path, session, model, monkeypatch):
    real, n = writer.tempfile.mkstemp, [0]

    def typed_meanwhile(*args, **kwargs):
        if kwargs["prefix"] == session.name + ".":
            n[0] += 1
            session.write_text(session.read_text() + f"\nTYPED{n[0]}\n")
        return real(*args, **kwargs)

    monkeypatch.setattr(writer.tempfile, "mkstemp", typed_meanwhile)
    result = process_session(session, tmp_path, CFG, ["tags"])
    assert result.failed == ["tags"] and "changed" in result.errors["tags"]
    assert all(f"TYPED{i + 1}" in session.read_text() for i in range(n[0]))
