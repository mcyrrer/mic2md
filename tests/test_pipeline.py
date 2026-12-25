"""The LLM chain without a terminal: no console, a fake model."""

import threading
import time

import pytest

from mic2md import llm, pipeline
from mic2md.locks import file_lock
from mic2md.pipeline import ConsentRequired, LlmConfig, process_session
from mic2md.writer import extract_notes, extract_summary, raw_path, split_front_matter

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
    with pytest.raises(NotImplementedError):
        process_session(session, tmp_path, CFG, ["polish", "actions"])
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
