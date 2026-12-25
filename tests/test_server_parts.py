"""Parts of the server on their own: the event feed, cloud consent, the calendar, error texts."""

import asyncio
import time

import pytest

from mic2md import llm
from mic2md.pipeline import LlmConfig
from mic2md.server import inputs
from mic2md.server.cloud import CloudGuard, Refused
from mic2md.server.errors import MAX_ERROR_CHARS, public_text
from mic2md.server.feed import Feed, parse_id
from mic2md.server.schemas import PartialEvent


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
    consent = guard.agree(shown=accepted[2], allow_cloud=accepted[2], sensitive=True)
    current[0] = now
    if allowed:
        cfg, allow_cloud = guard.verify(consent)
        assert (cfg.backend, cfg.model) == now[:2] and allow_cloud is now[2]
    else:
        with pytest.raises(Refused):
            guard.verify(consent)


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
