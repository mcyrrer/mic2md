"""Parts of the server on their own: the event feed, cloud consent, the calendar, error texts."""

import asyncio
import sys
import threading
import time
from datetime import datetime
from types import SimpleNamespace

import pytest

from mic2md import actions, cli, engine, index, llm
from mic2md.pipeline import LlmConfig
from mic2md.server import inputs, recordings
from mic2md.server.cloud import CloudGuard, Refused
from mic2md.server.errors import MAX_ERROR_CHARS, ApiError, llm_problem, public_text
from mic2md.server.feed import Feed, parse_id
from mic2md.server.schemas import LlmShown, PartialEvent, Recording
from mic2md.writer import SessionWriter


def _text(value):
    return PartialEvent(text=str(value))


def test_feed_never_waits_for_a_slow_listener():
    async def run():
        feed, state = Feed(size=50), []
        stream = feed.stream(lambda: _text(len(state)))
        assert (await anext(stream)).startswith("retry")
        assert "event: snapshot" in await anext(stream)

        def record():
            for i in range(1000):
                with feed.lock:
                    state.append(i)
                    feed.publish("line", _text(i))
                    feed.publish_latest("partial", _text(i))

        await asyncio.wait_for(asyncio.to_thread(record), 5)
        # It missed too much: one snapshot, and nothing twice.
        message = await anext(stream)
        assert "event: snapshot" in message and '"1000"' in message
        feed.publish("line", _text("next"))
        assert "next" in await anext(stream)
        await stream.aclose()
        assert not feed._listeners

    asyncio.run(run())


def test_feed_snapshot_and_events_fit_together():
    """A thread publishes all the time; every listener counts to the same."""

    async def run():
        feed, state = Feed(size=20), [0]

        def record():
            for i in range(1, 3001):
                with feed.lock:
                    state[0] = i
                    feed.publish("line", _text(i))

        async def follow():
            last = None
            async for message in feed.stream(lambda: _text(state[0])):
                if "data: " not in message:
                    continue
                number = int(message.split('"text":"')[1].split('"')[0])
                assert last is None or number == last + 1 or "snapshot" in message
                assert last is None or number >= last
                last = number
                if number == 3000:
                    return
                await asyncio.sleep(0)

        followers = [asyncio.ensure_future(follow()) for _ in range(5)]
        await asyncio.to_thread(record)
        await asyncio.wait_for(asyncio.gather(*followers), 10)

    asyncio.run(run())


def test_feed_passes_on_only_the_latest_partial():
    async def run():
        feed = Feed()
        stream = feed.stream(lambda: _text(""), heartbeat=0.02)
        await anext(stream), await anext(stream)
        for i in range(5):
            feed.publish_latest("partial", _text(i))
        feed.publish_latest("level", _text("loud"))
        feed.drop("level")
        feed.publish("line", _text("sentence"))
        assert "sentence" in await anext(stream)
        assert '"4"' in await anext(stream)
        assert await anext(stream) == ":\n\n"  # nothing more, so a heartbeat
        feed.publish("line", _text("another"))
        assert "another" in await anext(stream)
        assert await anext(stream) == ":\n\n"  # the partial isn't sent again
        await stream.aclose()

    asyncio.run(run())


def test_feed_ids_of_an_earlier_server_are_unknown():
    old = Feed()
    old.publish("line", _text(1))
    time.sleep(0.01)
    assert Feed()._before > old._last
    assert parse_id("12") == 12 and parse_id(None) is None and parse_id("1²") is None


@pytest.mark.parametrize(
    "accepted, now, allowed",
    [
        (("ollama", "a", False), ("ollama", "a", False), True),
        (("ollama", "a", False), ("ollama", "a", True), False),
        (("ollama", "a", True), ("ollama", "a", True), True),
        (("claude", "sonnet", True), ("claude", "sonnet", True), True),
        (("claude", "sonnet", True), ("claude", "opus", True), False),
        (("claude", "sonnet", True), ("copilot", "", True), False),
        (("claude", "sonnet", True), ("ollama", "a", False), True),  # stays here after all
        (("ollama", "a", False), ("ollama", "a", None), False),
        (("ollama", "a", True), ("ollama", "a", None), False),
    ],
)
def test_consent_holds_for_one_destination(monkeypatch, accepted, now, allowed):
    current = [accepted]

    def remote(url, model, timeout=0):
        if current[0][2] is None:
            raise llm.LLMError("no answer")
        return current[0][2]

    monkeypatch.setattr(llm, "is_remote_model", remote)
    guard = CloudGuard(lambda: LlmConfig(*current[0][:2]), check_llm=lambda *a, **k: None)
    seen = LlmShown(backend=accepted[0], model=accepted[1], llm_url=llm.DEFAULT_URL)
    consent = guard.agree(shown=accepted[2], seen=seen, allow_cloud=accepted[2], sensitive=True)
    current[0] = now
    if allowed:
        cfg, allow_cloud = guard.verify(consent)
        assert (cfg.backend, cfg.model) == now[:2] and allow_cloud is now[2]
    else:
        with pytest.raises(Refused):
            guard.verify(consent)


SEEN = {"backend": "ollama", "model": "a", "llm_url": "http://box:11434/…"}


@pytest.mark.parametrize(
    "changes, code",
    [
        ({}, None),
        ({"backend": "claude"}, "cloud_changed"),
        ({"model": "b"}, "cloud_changed"),
        ({"llm_url": "http://other:11434/…"}, "cloud_changed"),
        (None, "cloud_changed"),
    ],
)
@pytest.mark.parametrize("sensitive", [False, True])
def test_consent_is_for_the_llm_that_was_shown(changes, code, sensitive):
    cfg = LlmConfig("ollama", "a", "http://me:pw@box:11434/path")
    told = []
    guard = CloudGuard(lambda: cfg, on_changed=lambda: told.append(1))
    seen = None if changes is None else LlmShown(**SEEN | changes)
    if code is None:
        consent = guard.agree(shown=True, seen=seen, allow_cloud=True, sensitive=sensitive)
        assert consent.cfg == cfg and consent.cloud
        return
    with pytest.raises(ApiError) as e:
        guard.agree(shown=True, seen=seen, allow_cloud=True, sensitive=sensitive)
    assert (e.value.status, e.value.code) == (409, code) and told
    assert "box" not in e.value.message and "other" not in e.value.message


@pytest.mark.parametrize("allow", [False, True])
def test_consent_when_it_is_unknown_where_the_model_runs(monkeypatch, allow):
    def remote(url, model, timeout=0):
        raise llm.LLMError("no answer")

    monkeypatch.setattr(llm, "is_remote_model", remote)
    guard = CloudGuard(lambda: LlmConfig("ollama", "a"))
    if allow:  # this yes would cover a cloud, so it must say which
        with pytest.raises(ApiError):
            guard.agree(shown=False, seen=None, allow_cloud=True, sensitive=False)
    else:
        assert not guard.agree(shown=False, seen=None, allow_cloud=False, sensitive=False).cloud


def test_calendar_that_never_answers():
    lookup = inputs.CalendarLookup(lambda: time.sleep(0.3) or [], wait=0.02)
    assert "in time" in asyncio.run(lookup.get(lambda: False)).error
    stopping = inputs.CalendarLookup(lambda: [], wait=9).get(lambda: True)
    assert "in time" in asyncio.run(stopping).error


def test_public_text():
    full = "[Errno 28] No space left on device: '/Users/a/b c.md'"
    assert public_text(full) == "No space left on device"
    assert "secret" not in public_text("Can't open '/Users/my secret/file' now")
    text = public_text("Ollama is not reachable at http://me:pa@ss@localhost:11434 (x).")
    assert text == "Ollama is not reachable at http://localhost:11434 (x)."
    for kind in ("Ollama sent something unreadable", "copilot -p failed", "Ollama error"):
        assert "words" not in public_text(f"{kind}: the\nwords")
    assert len(public_text("x" * 9999)) == MAX_ERROR_CHARS
    assert all(public_text(t) == t for t in llm.CLI_INSTALL.values())


@pytest.mark.parametrize(
    "message, code, kept",
    [
        ("Ollama is not reachable at http://me:pw@localhost:1 (words).", "llm_unreachable", ":1. "),
        ("Ollama model `x` is not installed. Run `ollama pull x`.", "llm_model_missing", "pull x"),
        ("The model sent no text for 60 minutes.", "llm_timeout", "60 minutes"),
        ("Ollama returned HTTP 500: words", "llm_failed", "HTTP 500."),
        ("Ollama request failed: words", "llm_failed", "The LLM failed"),
        ("The text is too long for the model.", "llm_text_too_long", "too long"),
        ("claude -p failed: The text is too long for the model", "llm_text_too_long", "too long"),
        ("The text is too long to summarize with this model.", "llm_text_too_long", "too long"),
        ("The model returned no usable tags.", "llm_bad_answer", "could not be used"),
        ("claude -p returned an empty response.", "llm_bad_answer", "could not be used"),
        ("The session is sensitive, and words", "cloud_consent_required", "sensitive"),
        ("something new with words", "llm_failed", "The LLM failed"),
        ("[Errno 28] No space left on device: '/words'", "disk", "full"),
    ],
)
def test_llm_problems_have_a_code_and_never_the_text(message, code, kept):
    problem = llm_problem(message)
    assert problem.code == code and kept in problem.message
    assert "words" not in problem.message and "pw" not in problem.message


def test_messages_of_the_steps_for_long_texts_and_actions_are_known():
    """Raised for real, so that a new wording there is noticed here."""
    with pytest.raises(llm.LLMError) as e:
        actions.parse_answer("words")
    assert llm_problem(str(e.value)).code == "llm_bad_answer"
    with pytest.raises(llm.LLMError) as e:
        actions.parse_answer('{"actions": [{"text": ""}], "decisions": []}')
    assert llm_problem(str(e.value)).code == "llm_bad_answer"
    assert llm_problem(str(llm.TooLong())).code == "llm_text_too_long"
    calls = llm.Calls("m", "http://localhost:1", None, 1, llm.CLAUDE, None, None)
    with pytest.raises(llm.LLMError) as e:
        calls.part_size([{"role": "user", "content": "word " * 200_000}], "word " * 99_000, 0)
    assert llm_problem(str(e.value)).code == "llm_no_room"


@pytest.mark.parametrize("terminal", [True, False])
def test_unsaved_lines_are_only_shown_in_a_terminal(monkeypatch, capsys, terminal):
    monkeypatch.setenv("FORCE_COLOR", "1")  # Rich then takes a log file for a terminal
    monkeypatch.setattr(sys.stderr, "isatty", lambda: terminal, raising=False)
    cli._rescue("2026-01-01T10-00-00", ["[00:00:01] Secret one.", "[00:00:02] Secret two."])
    said = capsys.readouterr().err
    assert ("Secret two." in said) is terminal and "2026-01-01T10-00-00" in said
    assert terminal or "2 lines are missing" in said


def test_two_index_updates_at_once_do_not_lose_a_session(tmp_path, monkeypatch):
    """The one that read the files first must not write last."""
    collect, begun, go = index.collect, threading.Event(), threading.Event()

    def slow(output_dir):
        found = collect(output_dir)
        if not begun.is_set():
            begun.set()
            go.wait(5)
        return found

    monkeypatch.setattr(index, "collect", slow)
    first = threading.Thread(target=index.update, args=(tmp_path,))
    first.start()
    begun.wait(5)
    SessionWriter(tmp_path, datetime(2026, 1, 1, 10), "en", "m", {"meeting": "New"})
    second = threading.Thread(target=index.update, args=(tmp_path,))
    second.start()
    second.join(0.3)
    go.set()
    first.join(5)
    second.join(5)
    assert "New" in (tmp_path / "index.md").read_text()


def test_a_finished_sentence_takes_the_place_of_the_partial_one():
    """In one step: a page that opens in between must not see the sentence twice."""
    manager = recordings.RecordingManager(None, None, None, None, recordings.RecordingDeps())
    manager._run = run = recordings._Run(Recording(state="recording"))
    run.engine = SimpleNamespace(writer=SimpleNamespace(unsaved=[]), missing=0, elapsed=1.0)
    manager._on_event(run, engine.Partial("Hello"))
    assert manager.snapshot().partial == "Hello"
    manager._on_event(run, engine.Line(1, 0.0, "Hello there.", ()))
    now = manager.snapshot()
    assert now.partial == "" and [line.text for line in now.lines] == ["Hello there."]
