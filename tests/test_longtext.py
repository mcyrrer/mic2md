"""Texts longer than the model's window: nothing may be cut off without a word."""

import json
import random
import re

import httpx
import pytest

from mic2md import actions, llm, longtext, pipeline
from mic2md.longtext import estimate_tokens, join, split, tail
from mic2md.writer import extract_summary, parse_document, raw_path, split_front_matter


def _lines(count, start=0):
    return "\n\n".join(
        f"[{i // 3600:02d}:{i // 60 % 60:02d}:{i % 60:02d}] Mening nummer w{i} handlar om något "
        "som vi behöver återkomma till längre fram."
        for i in range(start, start + count)
    )


class Ollama:
    """Cuts what doesn't fit like the real server: without a word, from the start of the prompt,
    unless ``truncate`` and ``shift`` are off and it is new enough to know them."""

    def __init__(self, monkeypatch, *, context=262_144, old=False, density=1.0):
        self.context, self.old, self.density = context, old, density
        self.calls, self.shown, self.digests = [], 0, 0
        self.answer = self.default_answer
        real = httpx.Client

        def client(**kw):
            return real(transport=httpx.MockTransport(self.handle))

        monkeypatch.setattr(llm.httpx, "Client", client)
        monkeypatch.setattr(llm.httpx, "post", lambda url, **kw: self.show(url, kw))
        monkeypatch.setattr(llm, "check", lambda *a, **k: None)
        monkeypatch.setattr(llm, "is_remote_model", lambda *a: False)
        monkeypatch.setattr(llm, "_has_room", lambda *a: False)

    def show(self, url, kw):
        self.shown += 1
        assert url.endswith("/api/show") and kw["json"] == {"model": "m"}
        info = {"general.architecture": "qwen", "qwen.context_length": self.context}
        return httpx.Response(200, json={"model_info": info}, request=httpx.Request("POST", url))

    def tokens(self, text):
        return int(estimate_tokens(text) * self.density)

    def handle(self, request):
        body = json.loads(request.content)
        window = min(body["options"]["num_ctx"], self.context)
        system, user = (m["content"] for m in body["messages"])
        words = (system + " " + user).split(" ")
        read = self.tokens(system) + self.tokens(user)
        if read >= window:
            if not self.old and body["truncate"] is False:
                error = "the prompt is longer than the context length currently available"
                return httpx.Response(400, json={"error": error})
            words = words[-int(len(words) * window / read) :]
            system, user, read = "", " ".join(words), window
        self.calls.append((system, user, body))
        answer = self.answer(system, user)
        written = self.tokens(answer)
        last = {"done": True, "done_reason": "stop"}
        if read + written >= window and not self.old:
            answer = answer[: len(answer) // 2]
            last["done_reason"], written = "length", window - read
        last |= {"prompt_eval_count": read, "eval_count": written}
        chunks = [{"message": {"content": t}} for t in re.findall(r"\S+\s*|\s+", answer)]
        return httpx.Response(200, content="\n".join(json.dumps(c) for c in [*chunks, last]))

    def default_answer(self, system, user):
        text = re.search(r"<transcript>\n(.*)\n</transcript>", user, re.S)
        said = re.findall(r"^(?!\[.*\] \(not).*?\] (.*)", text[1] if text else user, re.M)
        if "You pick tags" in system:
            return json.dumps(["gemensam", f"del-{len(self.calls)}"])
        if "detailed notes of one part" in system:
            self.digests += 1
            return f"- viktigt i del {self.digests} (00:00:0{self.digests})"
        if "You are an editor" in system:
            title = "# Mötet (00:00:00)\n\n" if "is part 1" in system else "# Del\n\n"
            return title + "\n\n".join(said)
        return "## Sammanfattning\n\nKlart."


@pytest.fixture
def server(monkeypatch):
    return Ollama(monkeypatch)


def _words(text):
    return re.findall(r"\bw\d+\b", text)


def test_short_texts_are_sent_as_before(server):
    server.answer = lambda *a: "# T"
    llm.polish(_lines(20), "sv", model="m", terms=["KBLab"])
    llm.summarize(_lines(20), "sv", model="m", notes=["[00:00:01] x"])
    polish, summary = server.calls
    messages = llm.build_messages(_lines(20), "sv", ["KBLab"])
    assert polish[:2] == tuple(m["content"] for m in messages)
    messages = llm.build_summary_messages(_lines(20), "sv", notes=["[00:00:01] x"])
    assert summary[:2] == tuple(m["content"] for m in messages)
    assert [c[2]["options"]["num_ctx"] for c in server.calls] == [16384] * 2


def test_long_polish_keeps_every_sentence_in_order(server):
    text, tokens = _lines(1500), []
    gap = "[00:12:29] (not transcribed, 4 s)"
    text = text.replace("[00:12:30]", f"{gap}\n\n[00:12:30]")
    result = llm.polish(text, "sv", model="m", on_token=tokens.append)
    assert _words(result) == _words(text)
    titles = [line for line in result.splitlines() if line.startswith("# ")]
    assert titles == ["# Mötet"] and result.count("## Del") == 1  # then the same heading goes on
    at = result.index(gap)  # the fake model leaves it out: it comes back at the end of its part
    assert result.index("w749") < at < result.index("w1499")
    assert len(server.calls) > 3
    assert _words("".join(tokens)) == _words(text)
    for system, user, _ in server.calls[1:]:
        assert "<before>" in user and "already has a `# ` title" in system
        before = _words(user.split("</before>")[0])
        after = _words(user.split("</before>")[1])
        assert before and int(before[-1][1:]) + 1 == int(after[0][1:])


@pytest.mark.parametrize("old", [False, True])
def test_a_text_that_takes_more_tokens_than_estimated_is_cut_smaller(monkeypatch, old):
    server = Ollama(monkeypatch, old=old, density=1.9)
    result = llm.polish(_lines(400), "sv", model="m")
    assert _words(result) == _words(_lines(400))
    assert len(server.calls) > 2


@pytest.mark.parametrize("old", [False, True])
def test_it_fails_rather_than_leaving_something_out(monkeypatch, old):
    Ollama(monkeypatch, old=old, density=9)
    with pytest.raises(llm.LLMError, match="too long"):
        llm.polish(_lines(400), "sv", model="m")


def test_a_model_with_a_small_window(monkeypatch):
    server = Ollama(monkeypatch, context=4096)
    assert _words(llm.polish(_lines(300), "sv", model="m")) == _words(_lines(300))
    assert {c[2]["options"]["num_ctx"] for c in server.calls} == {4096}


def test_a_bigger_window_only_when_needed_and_when_there_is_memory(server, monkeypatch):
    for room, expected in ((False, 16384), (True, 32768)):
        monkeypatch.setattr(llm, "_has_room", lambda *a, room=room: room)
        server.calls.clear()
        llm.summarize(_lines(100), "sv", model="m")
        llm.summarize(_lines(600), "sv", model="m")
        used = [c[2]["options"]["num_ctx"] for c in server.calls]
        assert used[0] == 16384 and set(used[1:]) == {expected}


def test_long_summary_is_made_of_notes_of_every_part(server):
    result = llm.summarize(_lines(2500), "sv", model="m", notes=["[00:00:01] min not"])
    assert result == "## Sammanfattning\n\nKlart."
    *digests, (system, user, _) = server.calls
    assert [w for _, u, _ in digests for w in _words(u)] == _words(_lines(2500))
    assert all("Swedish" in s for s, _, _ in server.calls)
    assert llm.DIGEST_RULE in system and "min not" in user
    assert all(f"viktigt i del {n} " in user for n in range(1, len(digests) + 1))


def test_notes_that_are_still_too_long_are_shortened_again(server, monkeypatch):
    answer, wordy_left = server.answer, [11]

    def wordy(system, user):
        if "detailed notes of one part" in system and wordy_left[0] > 0:
            wordy_left[0] -= 1
            return _lines(120)
        return answer(system, user)

    server.answer = wordy
    assert llm.summarize(_lines(2500), "sv", model="m").startswith("## Samm")
    server.answer = lambda system, user: (
        re.search(r"<transcript>\n(.*)\n</transcript>", user, re.S)[1]
        if "one part" in system
        else "x"
    )
    server.calls.clear()
    with pytest.raises(llm.LLMError, match="too long to summarize"):
        llm.summarize(_lines(700), "sv", model="m")
    assert len(server.calls) < 10


def test_long_tags_come_from_all_parts(server):
    tags = llm.extract_tags(_lines(2500), "sv", known_tags=["annat"], model="m")
    assert tags[0] == "gemensam" and tags[1:3] == ["del-1", "del-2"] and len(tags) <= 8
    assert "Existing tags: gemensam, del-1, annat" in server.calls[1][1]


def test_cancel_between_the_parts(server):
    import threading

    cancel = threading.Event()
    seen = []

    def on_token(token):
        seen.append(token)
        if "w50" in token:
            cancel.set()

    with pytest.raises(llm.Cancelled):
        llm.polish(_lines(1500), "sv", model="m", on_token=on_token, cancel=cancel)
    assert len(server.calls) == 1


@pytest.fixture
def session(tmp_path):
    f = tmp_path / "transcripts" / "meeting" / "2026-09" / "2026-09-23T10-00-00.md"
    f.parent.mkdir(parents=True)
    f.write_text(f"---\nlanguage: sv\n---\n\n# Transcript 2026-09-23 10:00\n\n{_lines(1500)}\n")
    return f


CFG = pipeline.LlmConfig(model="m")
STEPS = ["polish", "tags", "summary"]


def test_a_part_that_fails_fails_the_step(tmp_path, server, session):
    answer, before = server.answer, session.read_text()

    def second_fails(system, user):
        return "" if "This is part 2" in system else answer(system, user)

    server.answer = second_fails
    result = pipeline.process_session(session, tmp_path, CFG, STEPS)
    assert result.failed == STEPS and result.done == []
    assert split_front_matter(session.read_text())[1] == split_front_matter(before)[1]
    assert not raw_path(session).exists()

    server.answer = answer
    events = []
    result = pipeline.process_session(session, tmp_path, CFG, STEPS, on_event=events.append)
    assert result.done == STEPS
    text = session.read_text()
    assert _words(parse_document(text)[1]) == _words(_lines(1500))
    assert extract_summary(text) == "## Sammanfattning\n\nKlart."
    assert _words(raw_path(session).read_text()) == _words(_lines(1500))
    chars = [e.chars for e in events if e.kind == "token" and e.step == "polish"]
    assert chars == sorted(chars) and len(chars) > 1500


def test_marked_sensitive_between_the_parts(tmp_path, server, session, monkeypatch):
    monkeypatch.setattr(llm, "leaves_machine", lambda *a: True)
    answer = server.answer

    def mark(system, user):
        session.write_text(session.read_text().replace("---\n", "---\nsensitive: true\n", 1))
        return answer(system, user)

    server.answer = mark
    result = pipeline.process_session(session, tmp_path, CFG, ["polish"])
    assert len(server.calls) == 1 and "sensitive" in result.errors["polish"]


def test_consent_is_asked_before_every_call_but_the_first(tmp_path, server, session):
    asked = []  # how many calls there were each time
    run = lambda step: pipeline.process_session(  # noqa: E731
        session, tmp_path, CFG, [step], before_send=lambda: asked.append(len(server.calls))
    )
    for step in ("polish", "summary", "actions"):
        if step == "actions":
            server.answer = lambda *a: '{"actions": [], "decisions": []}'
        asked.clear()
        server.calls.clear()
        assert run(step).done == [step]
        assert len(server.calls) > 2 and asked == list(range(len(server.calls)))


@pytest.mark.parametrize("backend", ["ollama", "claude"])
def test_consent_is_asked_again_when_it_starts_over(monkeypatch, backend):
    done, asked = [], []

    def chat(messages, *args, **options):
        done.append(messages)
        if len(done) == 1:
            raise llm.TooLong
        return "# T"

    monkeypatch.setattr(llm, "chat", chat)
    monkeypatch.setattr(llm, "model_context", lambda *a: 16384)
    before = lambda: asked.append(len(done))  # noqa: E731
    llm.polish(_lines(3), "sv", model="m", backend=backend, before_part=before)
    assert len(done) == 2 and asked == [1]


def test_ollama_is_told_not_to_cut(server):
    llm.extract_tags(_lines(3), "sv", model="m")
    body = server.calls[0][2]
    assert body["truncate"] is False and body["shift"] is False


@pytest.mark.parametrize("window", [2048, 4096])
def test_short_texts_fit_in_a_small_window(monkeypatch, window):
    server = Ollama(monkeypatch, context=window)
    text = _lines(12)
    llm.summarize(text, "sv", model="m")
    llm.extract_tags(text, "sv", model="m")
    server.answer = lambda *a: '{"actions": [], "decisions": []}'
    actions.suggest(text, "sv", model="m")
    assert len(server.calls) == 3
    server.answer = server.default_answer
    assert _words(llm.polish(_lines(60), "sv", model="m")) == _words(_lines(60))


@pytest.mark.parametrize(
    "last, cut",
    [
        ({"prompt_eval_count": 4000}, True),
        ({"prompt_eval_count": 5100}, False),
        ({}, False),
        ({"prompt_eval_count": 0}, False),
        ({"prompt_eval_count": None}, False),
        ({"prompt_eval_count": 12}, False),  # only what wasn't in the cache
        ({"prompt_eval_count": 1500, "prompt_eval_cached_count": 8000}, False),
    ],
)
def test_far_fewer_tokens_read_than_sent(last, cut):
    if not cut:
        return llm._check_counts({"eval_count": 9, **last}, 16_384, 10_000)
    with pytest.raises(llm.TooLong):
        llm._check_counts({"eval_count": 9, **last}, 16_384, 10_000)


def test_an_old_server_with_less_room_than_asked(monkeypatch):
    """It doesn't say how much the model holds, and cuts off the start without a word."""
    Ollama(monkeypatch, context=3000, old=True)
    monkeypatch.setattr(llm, "model_context", lambda *a: None)
    text = _lines(300)
    assert _words(llm.polish(text, "sv", model="m")) == _words(text)


@pytest.mark.parametrize("name", ["claude", "copilot"])
def test_a_cli_that_says_the_text_is_too_long(name):
    for detail in ("Prompt is too long", llm._TOO_LONG):
        assert isinstance(llm._cli_error(name, 1, detail, "x"), llm.TooLong)
    assert not isinstance(llm._cli_error(name, 1, "Not logged in", "x"), llm.TooLong)


def test_a_cli_only_gets_parts_far_later(tmp_path, monkeypatch):
    calls = []

    def chat(messages, *args, **options):
        assert not options
        calls.append(messages)
        return "# T"

    monkeypatch.setattr(llm, "chat", chat)
    for call in (llm.polish, llm.summarize):
        call(_lines(700), "sv", model="m", backend="claude")
    assert len(calls) == 2
    llm.polish(_lines(4000), "sv", model="m", backend="claude")
    assert len(calls) > 4


def test_copilot_argument_that_the_system_refuses_is_cut(tmp_path, monkeypatch):
    script = tmp_path / "copilot"
    script.write_text("#!/bin/sh\necho '# T'\n")
    script.chmod(0o755)
    monkeypatch.setenv("PATH", f"{tmp_path}:/usr/bin:/bin")
    calls = []
    real = llm._run_cli

    def run(name, cmd, *args):
        calls.append(len(cmd[2]))
        if len(cmd[2]) > 30_000:  # Linux allows 128 kB, macOS 1 MB
            cmd = [*cmd[:2], "x" * 20_000_000, *cmd[3:]]
        return real(name, cmd, *args)

    monkeypatch.setattr(llm, "_run_cli", run)
    long = _lines(1000)
    llm.polish(long, "sv", model="", backend="copilot")
    assert calls[0] > 30_000 and all(c <= 30_000 for c in calls[-2:])


def test_a_runaway_answer_is_not_tried_again(server):
    server.answer = lambda system, user: "bla " * 20_000
    with pytest.raises(llm.LLMError, match="answer got too long"):
        llm.polish(_lines(3), "sv", model="m")
    assert len(server.calls) == 1


def test_split_loses_nothing_and_keeps_the_size():
    rng = random.Random(1)
    for _ in range(200):
        text = "".join(
            rng.choice(
                ["ord ", "åäö ", "\n", "\n\n", "## Rubrik\n", "Slut. ", "x" * 90, "🎉", "\t"]
            )
            for _ in range(rng.randrange(1, 300))
        )
        size = rng.choice([20, 60, 200])
        parts = split(text, size)
        assert "".join(parts).split() == text.split()
        assert all(p in text for p in parts)
        assert all(estimate_tokens(p) <= size for p in parts)


def test_a_heading_stays_with_its_text():
    text = "\n\n".join(f"## Rubrik {i}\n\nText nummer {i} om något." for i in range(40))
    parts = split(text, 60)
    assert len(parts) > 5
    assert all(p.lstrip().startswith("## ") for p in parts)
    assert not any(p.rstrip().splitlines()[-1].startswith("#") for p in parts)


def test_text_on_one_line_is_cut_after_a_sentence():
    text = "En mening som slutar här. " * 100
    parts = split(text, 80)
    assert "".join(parts) == text and all(p.rstrip().endswith("här.") for p in parts)


def test_tail_is_whole_lines_without_gaps():
    text = _lines(50) + "\n\n[00:01:00] (not transcribed, 4 s)"
    end = tail(text, 100)
    assert end.endswith("längre fram.") and end.startswith("[00:00:4") and len(end) < 400


def test_join():
    long = "Det här stycket är ganska långt och kommer från delen innan."
    first = f"# Titel\n\nA.\n\n## Budget (00:01:00)\n\nB.\n\n{long}"
    second = f"{long}\n\nJa.\n\n```\n# kod\n```"
    third = "# Budget\n\nC.\n\n## Slut\n\nD."
    assert join([first, second, third]) == (
        f"{first}\n\nJa.\n\n```\n# kod\n```\n\nC.\n\n## Slut\n\nD."
    )
    assert longtext.last_heading(first) == "Budget"


def test_join_only_removes_what_the_model_repeated():
    said = "Ja, det är precis så som vi har tänkt hela tiden."
    # Not from further back, and not something short.
    first, second = f"# T\n\n{said}\n\nB.", f"{said}\n\nC."
    assert join([first, second]) == f"{first}\n\n{second}"
    assert join(["# T\n\nJa, precis.", "Ja, precis.\n\nC."]).count("Ja, precis.") == 2
    # A run at the very end.
    assert join([f"# T\n\n{said}\n\nB.", f"{said}\n\nB.\n\nC."]) == f"{first}\n\nC."
    # Unless that is what was said in this part too.
    first, second = f"# T\n\n{said}", f"{said}\n\nC."
    raw = ["[00:00:01] ja det är precis så som vi har tänkt hela tiden", "[00:00:09] c"]
    assert join([first, second], raw) == f"{first}\n\nC."
    raw[1] = raw[0] + "\n\n" + raw[1]
    assert join([first, second], raw) == f"{first}\n\n{second}"


def test_the_same_sentence_over_and_over_is_all_kept(server):
    line = "Detta är exakt samma mening som upprepas gång på gång av talaren."
    server.answer = lambda *said: server.default_answer(*said).split("\n\n", 1)[1]  # no title
    result = llm.polish("\n\n".join(f"[00:00:01] {line}" for _ in range(1000)), "sv", model="m")
    assert result.count(line) == 1000 and len(server.calls) > 2


def test_split_always_ends():
    for text in ("# a\n" * 500, "# a\n\n" * 500 + "b", "#" * 3000, "\n" * 900, "# å" * 900):
        for size in (1, 2, 5, 40):
            assert "".join("".join(split(text, size)).split()) == "".join(text.split())


def test_estimate_and_split_take_linear_time():
    import time

    start = time.monotonic()
    for text in ("a" * 2_000_000, "\n" * 500_000, "# a\n" * 200_000, ". " * 300_000):
        split(text, 7000)
    assert time.monotonic() - start < 20
