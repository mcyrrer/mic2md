"""Recording through the API: a real server, engine and pipeline, with a fake microphone, a fake
Whisper and a fake Ollama."""

import contextlib
import json
import logging
import os
import signal
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest
from recording_fakes import FakeOllama, Studio

from mic2md import llm
from mic2md.engine import RecordingEngine, recording_lock
from mic2md.meetings import CalendarError, Meeting
from mic2md.server import app as server
from mic2md.server.auth import Auth
from mic2md.writer import (
    extract_notes,
    extract_summary,
    parse_document,
    raw_path,
    split_front_matter,
)

KEY = "0123456789abcdef" * 4
BEARER = {"Authorization": f"Bearer {KEY}"}
CURRENT = "/api/recordings/current"
STEPS = ["polish", "tags", "summary"]


def until(condition, seconds=10):
    """Wait for ``condition`` to give something true, and return that."""
    end = time.monotonic() + seconds
    while not (found := condition()):
        assert time.monotonic() < end, "waited too long"
        time.sleep(0.005)
    return found


@pytest.fixture
def studio():
    return Studio()


@pytest.fixture
def ollama():
    ollama = FakeOllama()
    yield ollama
    ollama.close()


class Client(httpx.Client):
    """Talks to a server in this process, with the key."""

    def state(self):
        return self.get(CURRENT).json()

    def begin(self, **body):
        """Start recording, and wait until the microphone is open."""
        r = self.post("/api/recordings", json={"cloud_shown": False, **body})
        assert r.status_code == 201, r.text
        self.wait_for("recording")
        return r.json()

    def wait_for(self, *states):
        return until(lambda: (now := self.state())["state"] in states and now, 20)

    def lines(self, count):
        return until(lambda: len(now := self.state()["lines"]) >= count and now)

    def finish(self):
        assert self.post(f"{CURRENT}/stop").status_code == 202
        return self.wait_for("done", "failed")

    def job(self, job_id):
        """The job, once it has stopped."""
        return until(
            lambda: (j := self.get(f"/api/jobs/{job_id}").json())["status"] != "running" and j
        )

    @contextlib.contextmanager
    def events(self, last_id=None):
        """An iterator over (id, name, data)."""
        headers = {} if last_id is None else {"Last-Event-ID": str(last_id)}
        with self.stream("GET", f"{CURRENT}/events", headers=headers) as r:
            assert r.status_code == 200
            assert r.headers["content-type"].startswith("text/event-stream")
            yield _events(r.iter_lines())


def _events(lines):
    event = {}
    for line in lines:
        if line and not line.startswith(":"):
            name, _, value = line.partition(": ")
            event[name] = value
        elif "data" in event:
            yield int(event["id"]), event["event"], json.loads(event["data"])
            event = {}


@pytest.fixture
def out(tmp_path):
    folder = tmp_path / "out"
    folder.mkdir()
    return folder


@pytest.fixture
def serve(out, studio, ollama):
    running = []

    def make(**changes):
        sock = server.bind(0)
        port = sock.getsockname()[1]
        changes = {"model": "fake", "llm_url": ollama.url, **changes}
        deps = server.Deps(Auth(KEY), recording=studio.deps(), **changes)
        web = server.make_server(server.create_app(out, port=port, deps=deps))
        thread = threading.Thread(target=web.run, kwargs={"sockets": [sock]}, daemon=True)
        thread.start()
        client = Client(
            base_url=f"http://127.0.0.1:{port}", headers=BEARER, trust_env=False, timeout=10
        )
        client.web, client.thread, client.recording = web, thread, deps.recording
        running.append(client)
        return client

    yield make
    studio.loaded.set()
    studio.listening.set()
    ollama.mode = "ok"
    for client in running:
        client.close()
        client.web.should_exit = True
        client.thread.join(15)
        assert not client.thread.is_alive()


@pytest.fixture
def client(serve):
    return serve()


def error(r):
    return r.status_code, r.json()["error"]["code"]


def saved(out):
    """The front matter and text of the only session."""
    paths = [p for p in (out / "transcripts").rglob("*.md") if not p.name.endswith(".raw.md")]
    assert len(paths) == 1
    text = paths[0].read_text()
    return SimpleNamespace(path=paths[0], text=text, meta=split_front_matter(text)[0])


# --- the whole way ---


def test_record_annotate_stop_and_process(client, studio, out):
    assert client.state()["state"] == "idle"
    (out / "glossary.txt").write_text("KB-Whisper\n")
    first = client.begin(
        title="  Q4   plan ", participants=["Anna Berg", " "], tags=["Q4 Budget"], language="sv"
    )
    assert first["title"] == "Q4 plan" and first["participants"] == ["Anna Berg"]
    assert first["tags"] == ["q4-budget"] and first["session_id"] is None
    assert [(s["name"], s["status"]) for s in first["steps"]] == [(s, "waiting") for s in STEPS]
    assert client.get("/api/status").json()["recording"] is True
    studio.say("We start maybe now.")
    (line,) = client.lines(1)
    assert line["id"] == 1 and line["at"] == 0
    assert line["text"] == "We start maybe now." and line["uncertain"] == ["maybe"]
    r = client.post(f"{CURRENT}/notes", json={"text": " ask\nAnna "})
    assert r.status_code == 201 and r.json()["text"] == "ask Anna"
    assert client.state()["notes"] == [r.json()]
    studio.speak("The last words.")  # no pause: still in the middle of the sentence

    r = client.post(f"{CURRENT}/stop")
    assert r.status_code == 202 and r.json()["state"] == "finishing"
    done = client.wait_for("done", "failed")
    assert done["state"] == "done" and done["error"] is None and done["partial"] == ""
    assert [line["text"] for line in done["lines"]] == ["We start maybe now.", "The last words."]
    assert [(s["name"], s["status"]) for s in done["steps"]] == [(s, "done") for s in STEPS]
    assert done["steps"][0]["chars"] == len("# Polished\n\nThe polished text.")
    session = client.get(f"/api/sessions/{done['session_id']}").json()
    assert session["title"] == "Q4 plan" and session["language"] == "sv"
    assert session["failed_steps"] == [] and session["job"] is None
    assert session["tags"] == ["q4-budget", "budget", "planning"]
    assert session["user_tags"] == ["q4-budget"]
    assert [n["text"] for n in session["notes"]] == ["ask Anna"]
    assert [o["text"] for o in session["original"]] == ["We start maybe now.", "The last words."]
    text = saved(out).text
    assert "The polished text." in text and extract_summary(text)
    assert "KB-Whisper" in studio.vocabulary and "Q4 plan" in studio.vocabulary
    assert "Q4 plan" in (out / "index.md").read_text()
    assert client.get("/api/status").json()["recording"] is False


def test_without_llm_nothing_is_sent(client, studio, ollama, out):
    assert client.begin(use_llm=False, type="thoughts")["steps"] == []
    studio.say("Just a thought.")
    client.lines(1)
    assert client.finish()["state"] == "done"
    assert ollama.prompts == []
    meta = saved(out).meta
    assert "failed" not in meta and "meeting" not in meta and meta["type"] == "thoughts"


def test_model_size_is_only_used_for_its_language(client, studio):
    config = client.recording.config
    config.model_size = "base.en"
    for language, size in (("en", "base.en"), ("sv", None)):
        client.begin(language=language)
        assert studio.config.model_size == size
        client.finish()


def test_silence_leaves_nothing(client, out):
    client.begin()
    done = client.finish()
    assert done["state"] == "done" and done["session_id"] is None
    assert {s["status"] for s in done["steps"]} == {"skipped"}
    assert not list((out / "transcripts").rglob("*.md"))


def test_only_notes_are_saved_without_llm(client, ollama, out):
    client.begin()
    client.post(f"{CURRENT}/notes", json={"text": "remember"})
    done = client.finish()
    assert done["state"] == "done" and done["session_id"]
    assert [n.split("] ")[1] for n in extract_notes(saved(out).text)] == ["remember"]
    assert ollama.prompts == [] and "failed" not in saved(out).meta


def test_two_recordings_after_each_other(client, studio):
    ids = set()
    for text in ("First one.", "Second one."):
        client.begin(use_llm=False)
        assert client.state()["lines"] == []
        studio.say(text)
        client.lines(1)
        ids.add(client.finish()["session_id"])
    assert len(ids) == 2


# --- one at a time ---


def test_of_many_starts_exactly_one_wins(client, studio):
    with ThreadPoolExecutor(12) as pool:
        body = {"cloud_shown": False}
        found = list(pool.map(lambda _: client.post("/api/recordings", json=body), range(12)))
    assert sorted(r.status_code for r in found) == [201] + [409] * 11
    assert {error(r)[1] for r in found if r.status_code == 409} == {"already_recording"}
    client.wait_for("recording")
    assert studio.opened == 1


def test_recording_elsewhere(client):
    with recording_lock():  # as another mic2md has it
        r = client.post("/api/recordings", json={"cloud_shown": False})
        assert error(r) == (409, "already_recording")
        assert client.state()["state"] == "idle"
        assert error(client.post(f"{CURRENT}/stop")) == (409, "not_recording")
    client.begin()


def test_no_start_while_processing(client, studio, ollama):
    ollama.mode = "hang"
    client.begin()
    studio.say("Some words.")
    client.lines(1)
    client.post(f"{CURRENT}/stop")
    session_id = client.wait_for("processing")["session_id"]
    until(lambda: ollama.prompts)
    r = client.post("/api/recordings", json={"cloud_shown": False})
    assert error(r) == (409, "already_recording")
    body = {"steps": ["tags"], "cloud_shown": False}
    r = client.post(f"/api/sessions/{session_id}/process", json=body)
    assert error(r) == (409, "conflict")
    # The session shows the same work as a job, which can be cancelled.
    job = client.get(f"/api/sessions/{session_id}").json()["job"]
    assert job["status"] == "running"
    assert client.post(f"/api/jobs/{job['id']}/cancel").status_code == 200
    done = client.wait_for("done", "failed")
    assert done["state"] == "done" and {s["status"] for s in done["steps"]} == {"cancelled"}
    session = client.get(f"/api/sessions/{session_id}").json()
    assert session["failed_steps"] == STEPS and session["job"]["status"] == "cancelled"


def test_a_session_being_recorded_is_left_alone(client):
    client.begin()
    path = f"/api/sessions/{client.state()['session_id']}/process"
    r = client.post(path, json={"steps": ["polish"], "cloud_shown": False})
    assert error(r) == (409, "conflict")


def test_nothing_to_stop_or_annotate(client):
    for _ in range(2):  # before the first recording, and after it
        assert error(client.post(f"{CURRENT}/stop")) == (409, "not_recording")
        r = client.post(f"{CURRENT}/notes", json={"text": "x"})
        assert error(r) == (409, "not_recording")
        client.begin(use_llm=False)
        client.finish()


def test_stop_while_loading(client, studio):
    studio.loaded.clear()
    r = client.post("/api/recordings", json={"cloud_shown": False})
    assert r.json()["state"] == "loading"
    assert error(client.post(f"{CURRENT}/notes", json={"text": "x"})) == (409, "not_recording")
    assert client.post(f"{CURRENT}/stop").json()["state"] == "finishing"
    assert error(client.post(f"{CURRENT}/stop")) == (409, "not_recording")
    studio.loaded.set()
    done = client.wait_for("done", "failed")
    assert done["state"] == "done" and done["session_id"] is None and studio.opened == 0


def test_note_has_the_time_of_the_request(client, monkeypatch):
    client.begin(use_llm=False)
    add_note, seen = RecordingEngine.add_note, []

    def spy(self, text, at=None):
        seen.append((at, self.elapsed))
        return add_note(self, text, at)

    monkeypatch.setattr(RecordingEngine, "add_note", spy)
    r = client.post(f"{CURRENT}/notes", json={"text": "now"})
    ((at, elapsed),) = seen
    assert r.json()["at"] == int(at) and at <= elapsed


# --- failures ---


def test_microphone_that_does_not_open(client, studio, caplog):
    studio.mic_error = RuntimeError("Error opening InputStream: Invalid device [-9996]")
    client.post("/api/recordings", json={"cloud_shown": False})
    failed = client.wait_for("failed")
    assert failed["error"]["code"] == "mic" and failed["session_id"] is None
    assert "Invalid device" in caplog.text
    assert client.state() == failed  # still there for who asks later
    assert client.get("/api/status").json()["recording"] is False
    studio.mic_error = None
    client.begin()
    assert client.state()["error"] is None


def test_model_error_has_no_path(client, studio, caplog):
    studio.load_error = OSError(2, "No such file", "/Users/anna/secret/model.bin")
    client.post("/api/recordings", json={"cloud_shown": False})
    failed = client.wait_for("failed")
    assert failed["error"]["code"] == "model"
    assert "secret" not in json.dumps(failed) + caplog.text and "Traceback" not in caplog.text


def test_lost_microphone_keeps_the_text(client, studio, ollama, out):
    client.begin(title="Budget")
    studio.say("Before it broke.")
    client.lines(1)
    studio.unplug()
    failed = client.wait_for("failed")
    assert failed["error"]["code"] == "mic"
    assert "Before it broke." in saved(out).text and ollama.prompts == []
    session = client.get(f"/api/sessions/{failed['session_id']}").json()
    assert session["failed_steps"] == STEPS  # can be run from its page
    assert "Budget" in (out / "index.md").read_text()


def test_failed_transcription_does_not_tell_what_was_said(client, studio, out, caplog):
    client.begin(use_llm=False)
    studio.say("Before it broke.")
    client.lines(1)
    studio.whisper_error = RuntimeError("Heard this")
    with client.events() as events:
        next(events)
        studio.say("Not heard.")
        problem = next(data for _, name, data in events if name == "problem")
    assert problem["code"] == "transcription" and "Heard" not in problem["message"] + caplog.text
    if client.state()["state"] == "recording":
        client.finish()
    client.wait_for("done", "failed")
    assert "Before it broke." in saved(out).text


def test_failed_llm_and_retry(client, studio, ollama, out, caplog):
    ollama.mode = "fail"
    client.begin(title="Budget")
    studio.say("Very private words.")
    client.lines(1)
    done = client.finish()
    assert done["state"] == "done"
    assert [s["status"] for s in done["steps"]] == ["failed", "skipped", "skipped"]
    path = f"/api/sessions/{done['session_id']}"
    session = client.get(path).json()
    assert session["failed_steps"] == STEPS and "Ollama returned 500" in session["job"]["error"]
    assert "private" not in session["job"]["error"] + caplog.text

    ollama.mode = "ok"
    r = client.post(f"{path}/process", json={"steps": STEPS, "cloud_shown": False})
    assert r.status_code == 202 and r.json()["status"] == "running"
    job = client.job(r.json()["id"])
    assert job["status"] == "done" and {s["status"] for s in job["steps"]} == {"done"}
    session = client.get(path).json()
    assert session["failed_steps"] == [] and session["polished"] and session["job"] is None
    assert raw_path(saved(out).path).is_file()


def test_unknown_jobs_and_sessions(client):
    assert error(client.get("/api/jobs/nope")) == (404, "not_found")
    assert error(client.post("/api/jobs/nope/cancel")) == (404, "not_found")
    body = {"steps": ["polish"], "cloud_shown": False}
    for name in ("nope", "2026-01-01T10-00-00", "..%2F..%2Fx"):
        assert error(client.post(f"/api/sessions/{name}/process", json=body)) == (404, "not_found")


# --- validation ---


@pytest.mark.parametrize(
    "body",
    [
        None,
        {"cloud_shown": "false"},
        {"title": "x" * 201},
        {"participants": ["x" * 201]},
        {"participants": ["x"] * 201},
        {"tags": list("abcdefghi")},
        {"language": "de"},
        {"type": "party"},
        {"sensitive": 1},
        {"sensitve": True},
        {"device": 2},
        {"device": "9:Other mic"},
        {"device": "0:USB mic"},
    ],
)
def test_wrong_recordings_are_refused(client, studio, body):
    r = client.post("/api/recordings", json={} if body is None else {"cloud_shown": False, **body})
    assert error(r) == (422, "invalid")
    assert "xxx" not in r.text and "Other mic" not in r.text
    assert client.state()["state"] == "idle" and studio.opened == 0


def test_wrong_notes_and_steps_are_refused(client):
    client.begin()
    for text in ("", " \n ", "x" * 2001, None):
        assert error(client.post(f"{CURRENT}/notes", json={"text": text})) == (422, "invalid")
    for steps in ([], ["actions"], ["polish"] * 5, "polish"):
        r = client.post("/api/sessions/x/process", json={"steps": steps, "cloud_shown": False})
        assert error(r) == (422, "invalid")


# --- devices and calendar ---


def test_devices(client, studio):
    assert client.get("/api/devices").json()["items"] == [
        {"id": "0:Built-in", "name": "Built-in", "default": True},
        {"id": "2:USB mic", "name": "USB mic", "default": False},
    ]
    client.begin(device="2:USB mic")
    assert studio.mic.device == 2
    client.get("/api/devices")
    assert studio.refreshed == [True, False, False]  # never while a microphone is open
    client.finish()
    client.begin()
    assert studio.mic.device is None and studio.refreshed[-1] is True


def test_no_sound_system(client, studio, caplog):
    studio.devices = None
    r = client.get("/api/devices")
    assert error(r) == (500, "internal")
    assert "secret" not in r.text + caplog.text
    client.begin()  # the default may work all the same


def test_calendar(serve):
    client = serve(find_meetings=lambda: [Meeting("Plan", ["Lund, Erik"])])
    assert client.get("/api/calendar/current").json() == {
        "items": [{"title": "Plan", "participants": ["Lund, Erik"], "start": None, "end": None}],
        "error": None,
    }


@pytest.mark.parametrize(
    "raised, text", [(CalendarError("no access"), "no access"), (KeyError("/x/y"), "not be read")]
)
def test_calendar_error_is_a_text(serve, raised, text):
    def find():
        raise raised

    r = serve(find_meetings=find).get("/api/calendar/current")
    assert r.status_code == 200 and r.json()["items"] == []
    assert text in r.json()["error"] and "/x/y" not in r.text


def test_slow_calendar_blocks_nobody_and_is_asked_once(serve):
    answer, calls = threading.Event(), []

    def find():
        calls.append(1)
        answer.wait(10)
        return []

    client = serve(find_meetings=find)
    with ThreadPoolExecutor(60) as pool:
        waiting = [pool.submit(client.get, "/api/calendar/current") for _ in range(50)]
        until(lambda: calls)
        assert client.get("/api/tags").status_code == 200
        assert not any(f.done() for f in waiting)
        answer.set()
        assert {f.result().status_code for f in waiting} == {200}
    assert len(calls) == 1


def test_settings(client):
    assert client.get("/api/settings").json() == {"ui_language": None}


# --- events (the feed itself is in test_server_parts.py) ---


def test_listeners_that_join_at_any_moment_get_everything_once(client, studio):
    client.begin(use_llm=False)
    ready = threading.Barrier(9)

    def follow(i):
        lines, notes = [], []
        ready.wait()
        time.sleep(i * 0.01)
        with client.events() as events:
            for number, (_, name, data) in enumerate(events):
                assert (name == "snapshot") == (number == 0)
                if name == "snapshot":
                    lines, notes = data["lines"], data["notes"]
                elif name == "line":
                    lines.append(data)
                elif name == "note":
                    notes.append(data)
                if data.get("state") == "done":
                    return lines, notes

    texts = [f"Sentence {i}." for i in range(30)]
    with ThreadPoolExecutor(8) as pool:
        followers = [pool.submit(follow, i) for i in range(8)]
        ready.wait()
        for i, text in enumerate(texts):
            studio.say(text)
            if i % 5 == 0:
                client.post(f"{CURRENT}/notes", json={"text": f"note {i}"})
        client.lines(len(texts))
        done = client.finish()
        for follower in followers:
            assert follower.result(10) == (done["lines"], done["notes"])
    assert [line["text"] for line in done["lines"]] == texts


def test_last_event_id_gives_what_was_missed(client, studio):
    client.begin(use_llm=False)
    with client.events() as events:
        last, name, _ = next(events)
        assert name == "snapshot"
    studio.say("One.")
    studio.say("Two.")
    client.lines(2)
    with client.events(last) as events:
        missed = [next(events), next(events)]
    assert [(i, name, data["text"]) for i, name, data in missed] == [
        (last + 1, "line", "One."),
        (last + 2, "line", "Two."),
    ]
    with client.events(last + 1) as events:
        assert next(events)[2]["text"] == "Two."
    for unknown in ("0", "5", str(last + 1000), "x", "-1", "9" * 30):
        with client.events(unknown) as events:
            assert next(events)[1] == "snapshot"
    client.finish()
    client.begin()  # another recording: the old id says nothing about it
    with client.events(last + 1) as events:
        assert next(events)[1] == "snapshot"


def test_open_stream_goes_on_with_the_next_recording(client, studio):
    with client.events() as events:
        assert next(events)[2]["state"] == "idle"
        client.begin(use_llm=False)
        assert next(events)[1] == "snapshot"
        studio.say("Hello there.")
        assert next(data for _, name, data in events if name == "line")["text"] == "Hello there."


def test_states_and_steps_as_events(client, studio):
    client.begin()
    studio.say("Hello there.")
    client.lines(1)
    steps, states = [], []
    with client.events() as events:
        next(events)
        client.post(f"{CURRENT}/stop")
        for _, name, data in events:
            if name == "step":
                steps.append((data["name"], data["status"]))
            if name == "state":
                states.append(data["state"])
                if data["state"] == "done":
                    break
    assert list(dict.fromkeys(steps)) == [(n, s) for n in STEPS for s in ("running", "done")]
    assert list(dict.fromkeys(states)) == ["finishing", "processing", "done"]


# --- cloud ---


@pytest.mark.parametrize(
    "sensitive, use_llm, where, shown, allow, code",
    [
        # where: whether the model is really a cloud's; None: Ollama doesn't say
        (False, True, False, False, False, None),
        (False, True, True, True, False, None),
        (False, True, True, False, False, "cloud_changed"),
        (False, True, False, True, False, "cloud_changed"),
        (False, True, None, False, False, None),  # nothing is sent yet
        (False, True, None, True, False, "cloud_changed"),
        (True, True, False, False, False, None),
        (True, True, True, True, False, "cloud_consent_required"),
        (True, True, True, True, True, None),
        (True, True, True, False, True, "cloud_changed"),  # comes before the consent
        (True, True, None, False, False, "cloud_consent_required"),
        (True, True, None, False, True, None),
        (True, False, True, True, False, None),
        (True, False, None, False, False, None),
    ],
)
def test_consent_to_start(
    client, studio, monkeypatch, sensitive, use_llm, where, shown, allow, code
):
    def remote(url, model, timeout=0):
        if where is None:
            raise llm.LLMError("no answer")
        return where

    monkeypatch.setattr(llm, "is_remote_model", remote)
    body = {"sensitive": sensitive, "use_llm": use_llm, "cloud_shown": shown, "allow_cloud": allow}
    r = client.post("/api/recordings", json=body)
    if code:
        assert error(r) == (409, code)
        assert client.state()["state"] == "idle" and studio.opened == 0
    else:
        assert r.status_code == 201


def test_status_shows_what_start_compares_with(client, ollama):
    assert client.get("/api/status").json()["cloud"] is False
    ollama.remote_host = "https://ollama.com"
    r = client.post("/api/recordings", json={"cloud_shown": False})
    assert error(r) == (409, "cloud_changed")
    assert client.get("/api/status").json()["cloud"] is True  # at once, not after 10 seconds
    client.begin(cloud_shown=True)


@pytest.mark.parametrize("sensitive", [False, True])
def test_model_that_became_a_cloud_model_gets_nothing(client, studio, ollama, sensitive, out):
    client.begin(sensitive=sensitive)
    studio.say("Not for others.")
    client.lines(1)
    ollama.remote_host = "https://ollama.com"
    done = client.finish()
    assert ollama.prompts == [] and done["state"] == "done"
    assert [s["status"] for s in done["steps"]] == ["failed", "skipped", "skipped"]
    assert saved(out).meta["failed"] == "polish, tags, summary"
    job = client.get(f"/api/sessions/{done['session_id']}").json()["job"]
    assert "another service" in job["error"]


def test_process_asks_again(client, studio, ollama):
    client.begin(sensitive=True, use_llm=False)
    studio.say("Not for others.")
    client.lines(1)
    path = f"/api/sessions/{client.finish()['session_id']}/process"
    ollama.remote_host = "https://ollama.com"
    body = {"steps": ["tags"], "cloud_shown": False}
    assert error(client.post(path, json=body)) == (409, "cloud_changed")
    body["cloud_shown"] = True
    assert error(client.post(path, json=body)) == (409, "cloud_consent_required")
    assert ollama.prompts == []
    job = client.post(path, json={**body, "allow_cloud": True}).json()
    assert client.job(job["id"])["status"] == "done" and len(ollama.prompts) == 1


# --- stopping the server ---


def test_shutdown_while_recording_saves_the_last_words(client, studio, ollama, out):
    client.begin()
    studio.say("First sentence.")
    client.lines(1)
    studio.listening.clear()
    studio.speak("And the last words.")
    with client.events() as events:
        next(events)
        client.web.handle_exit(signal.SIGINT, None)
        until(lambda: studio.said)
        client.web.handle_exit(signal.SIGINT, None)  # impatient
        until(lambda: len(studio.said) == 2)
        r = client.post("/api/recordings", json={"cloud_shown": False})
        assert error(r) == (409, "conflict")
        assert client.thread.is_alive()
        studio.listening.set()
        states = [data["state"] for _, name, data in events if name == "state"]
    client.thread.join(10)
    assert not client.thread.is_alive()
    assert "finishing" in states and states[-1] == "done"
    found = saved(out)
    text = parse_document(found.text)[1]
    assert "First sentence." in text and "And the last words." in text
    assert found.meta["duration"] and found.meta["failed"] == "polish, tags, summary"
    assert ollama.prompts == []
    assert "Saving" in studio.said[0] and studio.said[-1].startswith("Saved as 20")


@pytest.mark.parametrize("retry", [False, True])
def test_shutdown_while_processing(client, studio, ollama, out, retry):
    ollama.mode = "hang"
    client.begin(use_llm=not retry)
    studio.say("Some words.")
    client.lines(1)
    if retry:
        body = {"steps": STEPS, "cloud_shown": False}
        client.post(f"/api/sessions/{client.finish()['session_id']}/process", json=body)
    else:
        client.post(f"{CURRENT}/stop")
    until(lambda: ollama.prompts)
    client.web.handle_exit(signal.SIGTERM, None)
    client.thread.join(8)
    assert not client.thread.is_alive()
    assert "Some words." in saved(out).text
    assert saved(out).meta["failed"] == "polish, tags, summary"


def test_shutdown_ends_the_llm_program(serve, studio, out, tmp_path, monkeypatch):
    """No `claude` goes on when the server has stopped."""
    pid_file = tmp_path / "pid"
    program = tmp_path / "bin" / "claude"
    program.parent.mkdir()
    program.write_text(f"#!/bin/sh\necho $$ > {pid_file}.new\nmv {pid_file}.new {pid_file}\n"
                       "exec sleep 60\n")  # fmt: skip
    program.chmod(0o755)
    monkeypatch.setenv("PATH", f"{program.parent}:{os.environ['PATH']}")
    client = serve(backend="claude", model="sonnet")
    client.begin(cloud_shown=True)
    studio.say("Some words.")
    client.lines(1)
    client.post(f"{CURRENT}/stop")
    until(pid_file.exists)
    client.web.handle_exit(signal.SIGTERM, None)
    client.thread.join(10)
    assert not client.thread.is_alive()
    with pytest.raises(ProcessLookupError):
        os.kill(int(pid_file.read_text()), 0)
    assert saved(out).meta["failed"] == "polish, tags, summary"


def test_shutdown_while_loading_does_not_wait_for_the_model(client, studio):
    studio.loaded.clear()
    client.post("/api/recordings", json={"cloud_shown": False})
    client.web.handle_exit(signal.SIGINT, None)
    client.thread.join(8)
    assert not client.thread.is_alive()


REAL_SERVER = Path(__file__).with_name("ui") / "real_server.py"


@pytest.mark.parametrize("names", ["SIGINT", "SIGTERM", "SIGHUP", "SIGTERM SIGINT"])
def test_signals_to_a_real_process(out, names):
    signals = [getattr(signal, name) for name in names.split()]
    process = subprocess.Popen(
        [sys.executable, REAL_SERVER, "--output-dir", out],
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
    )  # fmt: skip

    def do(**command):
        process.stdin.write(json.dumps(command) + "\n")
        process.stdin.flush()
        return json.loads(process.stdout.readline())["answer"]

    try:
        hello = json.loads(process.stdout.readline())
        headers = {"Authorization": f"Bearer {hello['key']}"}
        with Client(base_url=hello["url"], headers=headers, trust_env=False) as client:
            client.begin()
            do(do="say", text="A whole sentence.")
            client.lines(1)
            do(do="listening", on=False)
            do(do="speak", text="Half a sentence")
            for sig in signals:
                process.send_signal(sig)
                time.sleep(0.3)
            assert process.poll() is None
            do(do="listening", on=True)
        stderr = process.communicate(timeout=15)[1]
    finally:
        process.kill()
    text = saved(out).text
    assert "A whole sentence." in text and "Half a sentence" in text and "duration:" in text
    assert "Saving the recording" in stderr and "Saved as" in stderr
    assert "Traceback" not in stderr and "sentence" not in stderr
    assert process.returncode == (-signal.SIGTERM if "SIGTERM" in names else 0)


def test_nothing_said_is_logged(client, studio, caplog):
    caplog.set_level(logging.DEBUG, logger="mic2md.server")
    client.begin(title="Secret title")
    studio.say("Secret words.")
    client.lines(1)
    client.post(f"{CURRENT}/notes", json={"text": "Secret note"})
    client.finish()
    assert "Secret" not in "".join(r.getMessage() for r in caplog.records)
