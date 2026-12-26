"""Recording through the API: a real server, engine and pipeline, with a fake microphone, a fake
Whisper and a fake Ollama."""

import contextlib
import hashlib
import json
import logging
import os
import signal
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest
from recording_fakes import FakeOllama, Studio

from mic2md import engine, llm, models, preferences
from mic2md.engine import RecordingEngine, recording_lock
from mic2md.locks import file_lock
from mic2md.meetings import CalendarError, Meeting
from mic2md.pipeline import LlmConfig, process_session
from mic2md.server import app as server
from mic2md.server import jobs, readiness, recordings
from mic2md.server.auth import Auth
from mic2md.server.preferences import LiveSettings
from mic2md.server.recordings import RecordingManager
from mic2md.writer import (
    SessionWriter,
    extract_notes,
    extract_summary,
    parse_document,
    raw_path,
    split_front_matter,
)

KEY = "0123456789abcdef" * 4
BEARER = {"Authorization": f"Bearer {KEY}"}
CURRENT = "/api/recordings/current"
STEPS = ["polish", "tags", "actions", "summary"]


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

    def seen(self):
        """What the user is told about the LLM, as the page sends it."""
        status = self.get("/api/status").json()
        return {"llm_shown": {name: status[name] for name in ("backend", "model", "llm_url")}}

    def begin(self, **body):
        """Start recording, and wait until the microphone is open."""
        if body.get("cloud_shown"):
            body |= self.seen()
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
            lambda: (
                (j := self.get(f"/api/jobs/{job_id}").json())["status"]
                not in ("waiting", "running")
                and j
            )
        )

    def processed(self, session_id):
        """The session, once nothing is being done with it."""
        path = f"/api/sessions/{session_id}"
        busy = ("waiting", "running")
        return until(
            lambda: (
                ((s := self.get(path).json())["job"] is None or s["job"]["status"] not in busy)
                and s
            )
        )

    def record(self, *texts, **body):
        """A whole recording; returns how it ended."""
        self.begin(**body)
        for i, text in enumerate(texts):
            self.studio.say(text)
            self.lines(i + 1)
        return self.finish()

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
        client.studio, client.ollama_url = studio, ollama.url
        running.append(client)
        return client

    yield make
    for event in (studio.loaded, studio.opening, studio.listening):
        event.set()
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


# --- the settings ---


def test_recording_keeps_to_the_settings_of_its_start(serve, studio, out):
    preferences.change({"beam_size": 2, "device": "USB", "keep_raw": False})
    client = serve(settings=LiveSettings())
    items = client.get("/api/devices").json()["items"]
    assert [d["name"] for d in items if d["default"]] == ["USB mic"]  # what null in the form means
    client.begin()
    client.patch("/api/settings", json={"beam_size": 3, "device": "Gone", "keep_raw": True})
    assert (studio.config.beam_size, studio.config.keep_raw) == (2, False)
    assert studio.mic.device == 2
    client.finish()
    r = client.post("/api/recordings", json={"cloud_shown": False})
    assert error(r) == (409, "microphone_not_found")
    client.patch("/api/settings", json={"device": None})
    client.begin()
    assert (studio.config.beam_size, studio.config.keep_raw) == (3, True)
    assert studio.mic.device is None
    client.finish()


def test_status_looks_for_microphones_again_but_not_while_recording(serve, studio, monkeypatch):
    monkeypatch.setattr(readiness.Microphones.__init__, "__defaults__", (0.0, 5.0))  # no memory
    client = serve()

    def missing():
        problems = client.get("/api/status").json()["problems"]
        return "microphone_missing" in [p["code"] for p in problems]

    assert not missing() and studio.refreshed == [True]
    client.begin()
    before = len(studio.refreshed)
    studio.devices = []
    assert not missing() and len(studio.refreshed) == before  # the engine uses the sound system
    client.finish()
    assert missing()


def test_job_keeps_the_original_as_the_settings_say_now(serve, studio, out):
    client = serve(settings=LiveSettings())
    changes = {"ollama_url": client.ollama_url, "llm_model_ollama": "fake", "threshold": 0.01}
    client.patch("/api/settings", json={**changes, "keep_raw": False})
    first = client.record("Hello there.")["session_id"]
    assert client.processed(first)["llm_model"] == "fake"
    client.patch("/api/settings", json={"keep_raw": True})
    second = client.record("Hello again.")["session_id"]
    assert client.processed(second)["llm_model"] == "fake"
    assert [p.name for p in out.rglob("*.raw.md")] == [f"{second}.raw.md"]


# --- the whole way ---


def test_record_annotate_stop_and_process(client, studio, out):
    assert client.state()["state"] == "idle"
    (out / "glossary.txt").write_text("KB-Whisper\n")
    first = client.begin(
        title="  Q4   plan ", participants=["Anna Berg", " "], tags=["Q4 Budget"], language="sv"
    )
    assert first["title"] == "Q4 plan" and first["participants"] == ["Anna Berg"]
    assert first["tags"] == ["q4-budget"] and first["session_id"] is None
    assert first["use_llm"] is True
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
    session = client.processed(done["session_id"])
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


def found(client, words):
    answer = client.get("/api/search", params={"q": words}).json()
    assert answer["indexing"] is None
    return [(i["session"]["id"], {h["field"] for h in i["hits"]}) for i in answer["items"]]


def test_actions_and_search_after_a_recording(client, ollama, out):
    client.begin()
    client.studio.say("Anna will call Bo about the greenhouse.")
    client.lines(1)
    session_id = client.state()["session_id"]
    assert found(client, "greenhouse") == [(session_id, {"original"})]  # already while recording
    client.finish()
    session = client.processed(session_id)
    (action,) = session["actions"]
    assert action["text"] == "Call Bo" and action["owner"] == "Anna"
    assert not action["owner_confirmed"] and session["open_actions"] == 1
    assert client.get("/api/actions").json()["counts"]["open"] == 1
    assert client.get("/api/sessions").json()["items"][0]["open_actions"] == 1
    # In the order polish, tags, actions, summary; the last one knows that there is a list.
    names = ["You are an editor", "You pick tags", "You read the transcript"]
    assert [s[: len(n)] for s, n in zip(ollama.systems, names, strict=False)] == names
    assert len(ollama.systems) == 4 and "listed separately" in ollama.systems[3]
    assert found(client, "polished text") == [(session_id, {"body"})]
    assert found(client, "call bo")[0][1] >= {"actions"}


def test_failed_actions_can_be_run_again(client, ollama, monkeypatch):
    """The other steps go on without them."""
    answer = FakeOllama.answer
    bad = lambda s: ["Private words."] if s.startswith("You read the t") else answer(s)  # noqa: E731
    monkeypatch.setattr(ollama, "answer", bad)
    session = client.processed(client.record("Some words.")["session_id"])
    assert session["failed_steps"] == ["actions"] and session["has_summary"]
    assert [s["status"] for s in session["job"]["steps"]] == ["done", "done", "failed", "done"]
    assert session["job"]["error"]["code"] == "llm_bad_answer"
    assert "Private" not in str(session["job"])
    monkeypatch.setattr(ollama, "answer", answer)
    body = {"steps": session["failed_steps"], "cloud_shown": False}
    client.post(f"/api/sessions/{session['id']}/process", json=body)
    session = client.processed(session["id"])
    assert session["failed_steps"] == [] and len(session["actions"]) == 1


def import_long(client, ollama):
    """The id of a session with a text that the model gets in parts."""
    ollama.context = 8192
    lines = [f"[00:{i // 60:02}:{i % 60:02}] We talk about item {i}." for i in range(450)]
    r = client.post("/api/import", json={"text": "\n".join(lines)})
    assert r.status_code == 201
    return r.json()["id"]


def test_a_long_text_shows_how_far_it_is(client, ollama, monkeypatch):
    go, answer = threading.Event(), FakeOllama.answer

    def slow(system):
        if len(ollama.prompts) == 2:
            go.wait(10)
        return answer(system)

    monkeypatch.setattr(ollama, "answer", slow)
    session_id = import_long(client, ollama)
    path = f"/api/sessions/{session_id}/process"
    job = client.post(path, json={"steps": ["polish"], "cloud_shown": False}).json()
    until(lambda: len(ollama.prompts) == 2)
    (step,) = client.get(f"/api/jobs/{job['id']}").json()["steps"]
    first = step["chars"]
    assert step["status"] == "running" and first >= len("".join(answer("You are an editor")))
    go.set()
    job = client.job(job["id"])
    assert job["status"] == "done" and job["steps"][0]["chars"] > first
    assert len(ollama.prompts) >= 2


def test_a_model_that_becomes_a_cloud_model_between_two_parts(client, ollama, monkeypatch, out):
    answer = FakeOllama.answer

    def move(system):
        ollama.remote_host = "https://ollama.com"
        return answer(system)

    monkeypatch.setattr(ollama, "answer", move)
    session_id = import_long(client, ollama)
    before = saved(out).text.split("---")[2]
    client.post(f"/api/sessions/{session_id}/process", json={"steps": STEPS, "cloud_shown": False})
    session = client.processed(session_id)
    assert len(ollama.prompts) == 1 and session["failed_steps"] == STEPS
    assert session["job"]["error"]["code"] == "cloud_moved"
    assert saved(out).text.split("---")[2] == before


def test_without_llm_nothing_is_sent(client, studio, ollama, out):
    assert client.begin(use_llm=False, type="thoughts")["use_llm"] is False
    studio.say("Just a thought.")
    client.lines(1)
    assert client.finish()["state"] == "done"
    assert ollama.prompts == []
    meta = saved(out).meta
    assert client.get("/api/jobs").json() == {"items": []}
    assert "failed" not in meta and "meeting" not in meta and meta["type"] == "thoughts"


def test_silence_leaves_nothing(client, out):
    client.begin()
    done = client.finish()
    assert done["state"] == "done" and done["session_id"] is None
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


def test_back_to_back_meetings(client, ollama, out):
    """The next recording can start at once; the LLM takes the sessions one after the other."""
    ollama.mode = "hang"
    first = client.record("The first meeting.")["session_id"]
    until(lambda: ollama.prompts)
    assert client.get("/api/status").json()["recording"] is False
    second = client.record("The second meeting.")["session_id"]
    assert second != first and len(ollama.prompts) == 1
    jobs = client.get("/api/jobs").json()["items"]
    assert [(j["session_id"], j["status"]) for j in jobs] == [
        (first, "running"),
        (second, "waiting"),
    ]
    session = client.get(f"/api/sessions/{second}").json()
    assert session["job"]["status"] == "waiting" and session["failed_steps"] == []
    ollama.mode = "ok"
    for session_id in (first, second):
        assert client.processed(session_id)["polished"]
    assert client.get("/api/jobs").json() == {"items": []}


def test_queued_steps_are_in_the_file_in_case_of_a_crash(client, ollama, out):
    ollama.mode = "hang"
    ids = [client.record(f"Meeting {n}.")["session_id"] for n in (1, 2)]
    until(lambda: ollama.prompts)
    for path in (out / "transcripts").rglob("*.md"):
        meta = split_front_matter(path.read_text())[0]
        assert meta["failed"] == ", ".join(STEPS)
    # But nothing has failed yet.
    assert [i["failed_steps"] for i in client.get("/api/sessions").json()["items"]] == [[], []]
    assert client.get(f"/api/sessions/{ids[0]}").json()["failed_steps"] == []
    ollama.mode = "ok"
    for session_id in ids:
        assert client.processed(session_id)["failed_steps"] == []


def test_a_session_that_another_program_works_on_lets_the_next_pass(client, out):
    first = client.record("The first.", use_llm=False)["session_id"]
    with file_lock(saved(out).path, "run"):  # as `mic2md polish` in a terminal has it
        body = {"steps": ["polish"], "cloud_shown": False}
        client.post(f"/api/sessions/{first}/process", json=body)
        second = client.record("The second.")["session_id"]
        assert client.processed(second)["polished"]
        (job,) = client.get("/api/jobs").json()["items"]
        assert (job["session_id"], job["status"]) == (first, "waiting")
    assert client.processed(first)["polished"]


def test_notes_without_speech_have_no_steps_to_run(client, studio):
    client.begin()
    client.post(f"{CURRENT}/notes", json={"text": "remember"})
    studio.mic_error = OSError("gone")
    studio.unplug()
    failed = client.wait_for("failed")
    path = f"/api/sessions/{failed['session_id']}"
    assert client.get(path).json()["failed_steps"] == []
    r = client.post(f"{path}/process", json={"steps": STEPS, "cloud_shown": False})
    assert client.job(r.json()["id"])["error"]["code"] == "no_transcript"
    assert client.get(path).json()["failed_steps"] == []


def test_a_note_for_the_recording_before_is_refused(client):
    first = client.record("One.", use_llm=False)["session_id"]
    client.begin(use_llm=False)
    r = client.post(f"{CURRENT}/notes", json={"text": "for the first", "session_id": first})
    assert error(r) == (409, "not_recording") and client.state()["notes"] == []
    now = client.state()["session_id"]
    r = client.post(f"{CURRENT}/notes", json={"text": "for this one", "session_id": now})
    assert r.status_code == 201


def test_one_job_per_session_that_can_be_cancelled(client, ollama):
    ollama.mode = "hang"
    first = client.record("Some words.")["session_id"]
    until(lambda: ollama.prompts)
    second = client.record("More words.")["session_id"]
    body = {"steps": ["tags"], "cloud_shown": False}
    for session_id in (first, second):  # it runs; it waits
        r = client.post(f"/api/sessions/{session_id}/process", json=body)
        assert error(r) == (409, "conflict")
    running, waiting = client.get("/api/jobs").json()["items"]
    r = client.post(f"/api/jobs/{waiting['id']}/cancel")  # doesn't wait for its turn
    assert r.json()["status"] == "cancelled" and r.json()["error"] is None
    client.post(f"/api/jobs/{running['id']}/cancel")
    assert client.job(running["id"])["status"] == "cancelled"
    for session_id in (first, second):
        session = client.processed(session_id)
        assert session["failed_steps"] == STEPS and session["job"]["status"] == "cancelled"
        assert {s["status"] for s in session["job"]["steps"]} == {"cancelled"}
    assert len(ollama.prompts) == 1


def test_only_the_latest_jobs_are_kept(client, monkeypatch):
    monkeypatch.setattr(jobs, "KEEP_FINISHED", 2)
    session_id = client.record("Some words.", use_llm=False)["session_id"]
    ids = []
    for _ in range(4):
        body = {"steps": ["tags"], "cloud_shown": False}
        ids.append(client.post(f"/api/sessions/{session_id}/process", json=body).json()["id"])
        client.job(ids[-1])
    found = [client.get(f"/api/jobs/{i}").status_code for i in ids]
    assert found == [404, 404, 200, 200]


def test_an_old_error_goes_away_with_its_cause(client, ollama, out):
    ollama.mode = "fail"
    session_id = client.record("Some words.")["session_id"]
    assert client.processed(session_id)["job"]["status"] == "failed"
    ollama.mode = "ok"
    path = saved(out).path  # as `mic2md polish` in a terminal does
    process_session(path, out, LlmConfig("ollama", "fake", ollama.url), STEPS)
    session = client.get(f"/api/sessions/{session_id}").json()
    assert session["failed_steps"] == [] and session["job"] is None


def test_the_microphone_opens_after_the_list_is_read(client, studio, monkeypatch):
    """Looking for devices restarts the sound system, which would break a microphone just opened."""
    entered, go = threading.Event(), threading.Event()

    def slow(refresh=False):
        if not entered.is_set():  # only the first, from the page
            entered.set()
            go.wait(10)
        return studio.devices

    monkeypatch.setattr(client.recording, "list_devices", slow)
    with ThreadPoolExecutor(2) as pool:
        listing = pool.submit(client.get, "/api/devices")
        entered.wait(10)
        starting = pool.submit(client.post, "/api/recordings", json={"cloud_shown": False})
        time.sleep(0.2)
        opened = studio.opened
        go.set()
        assert listing.result(10).status_code == 200 and starting.result(10).status_code == 201
    assert opened == 0


def test_no_start_when_the_server_begins_to_stop(client, studio, monkeypatch):
    """Between the first look and the start, there is a check of the LLM."""
    monkeypatch.setattr(RecordingManager, "_find_device", lambda self, *args: self.shutdown())
    r = client.post("/api/recordings", json={"cloud_shown": False})
    assert error(r) == (409, "conflict") and studio.opened == 0


def test_a_session_being_recorded_is_left_alone(client):
    client.begin()
    path = f"/api/sessions/{client.state()['session_id']}/process"
    r = client.post(path, json={"steps": ["polish"], "cloud_shown": False})
    assert error(r) == (409, "conflict")


def test_marked_sensitive_while_it_is_recorded(client, studio, ollama, out):
    client.begin(title="Secret plan")
    studio.say("One.")
    client.lines(1)
    session_id = client.state()["session_id"]
    url = f"/api/sessions/{session_id}"

    def patch(**change):
        change["revision"] = client.get(url).json()["revision"]
        return client.patch(url, json=change)

    assert error(patch(title="x")) == (409, "busy")
    assert error(client.post(f"{url}/notes", json={"text": "x"})) == (409, "busy")
    s = patch(sensitive=True).json()
    assert s["sensitive"] and s["id"] == session_id and s["name_shows_title"]
    studio.say("Two.")
    client.lines(2)
    client.finish()
    client.processed(session_id)
    assert client.post(f"{url}/notes", json={"text": "late", "at": 1}).status_code == 201
    s = patch(sensitive=True).json()
    assert "plan" not in s["id"] and s["notes"] == [{"at": 1, "text": "late"}]
    assert [line["text"] for line in s["original"]] == ["One.", "Two."]
    assert not list(out.rglob("*plan*")) and "Secret" not in (out / "index.md").read_text()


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
    assert done["error"] is None
    assert not any("microphone" in text for text in studio.said)


def test_the_state_never_goes_back(client, studio):
    """Stopped while the microphone opens: the engine reports that it records after that."""
    studio.opening.clear()
    client.post("/api/recordings", json={"cloud_shown": False})
    with client.events() as events:
        next(events)
        time.sleep(0.1)
        client.post(f"{CURRENT}/stop")
        studio.opening.set()
        states = []
        for _, name, data in events:
            if name == "state":
                states.append(data["state"])
                if data["state"] in ("done", "failed"):
                    break
    assert "recording" not in states and states[-1] == "done"


def test_the_terminal_tells_when_the_microphone_is_on(client, studio):
    client.record("Some words.", title="Secret title", use_llm=False)
    on, off = studio.said
    assert "microphone is on" in on and "microphone is off" in off
    assert "Secret" not in on + off


def test_a_slow_terminal_does_not_hold_up_the_page(client, monkeypatch):
    go = threading.Event()
    monkeypatch.setattr(client.recording, "say", lambda message: go.wait(10))
    client.post("/api/recordings", json={"cloud_shown": False})
    time.sleep(0.2)
    began = time.monotonic()
    client.state()
    assert time.monotonic() - began < 2
    go.set()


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


def test_lost_microphone_keeps_the_text(client, studio, ollama, out, monkeypatch):
    monkeypatch.setattr(engine, "MIC_RETRY_S", (0.0,))
    client.begin(title="Budget")
    studio.say("Before it broke.")
    client.lines(1)
    studio.mic_error = RuntimeError("gone")
    studio.unplug()
    failed = client.wait_for("failed")
    assert failed["error"]["code"] == "mic"
    assert "Before it broke." in saved(out).text and ollama.prompts == []
    session = client.get(f"/api/sessions/{failed['session_id']}").json()
    assert session["failed_steps"] == STEPS  # can be run from its page
    assert "Budget" in (out / "index.md").read_text()


def test_a_microphone_that_comes_back(client, studio, out):
    client.begin(use_llm=False)
    studio.say("Before the break.")
    client.lines(1)
    with client.events() as events:
        next(events)
        studio.unplug()
        problem = next(data for _, name, data in events if name == "problem")
        assert problem["code"] == "mic"
        until(lambda: studio.opened == 2)
        studio.pause()
        # The page learns that it works again, without the user doing anything.
        next(d for _, name, d in events if name == "state" and d["error"] is None)
    assert client.state()["state"] == "recording"
    studio.say("After the break.")
    client.lines(2)
    done = client.finish()
    assert done["state"] == "done" and done["error"] is None
    text = saved(out).text
    assert text.index("Before the") < text.index("(no sound from") < text.index("After the")


def test_a_sentence_that_fails_does_not_end_the_recording(client, studio, out, caplog):
    client.begin(use_llm=False)
    studio.whisper_error = RuntimeError("Heard this")
    with client.events() as events:
        next(events)
        studio.say("Not heard.")
        problem = next(data for _, name, data in events if name == "problem")
        assert next(data for _, name, data in events if name == "state")["missing"] == 1
    assert problem["code"] == "transcription" and "Heard" not in problem["message"] + caplog.text
    studio.texts.get()
    studio.whisper_error = None
    studio.say("Heard again.")
    client.lines(1)
    now = client.state()
    assert now["state"] == "recording" and now["error"] is None and now["missing"] == 1
    studio.texts.put("Not heard.")  # tried once more when it stops
    done = client.finish()
    assert done["state"] == "done" and done["missing"] == 0 and len(done["lines"]) == 2


def test_transcription_that_keeps_failing_ends_the_recording(client, studio, out, caplog):
    client.begin()
    studio.say("Before it broke.")
    client.lines(1)
    studio.whisper_error = RuntimeError("Heard this")
    for i in range(engine.MAX_FAILED_IN_ROW):
        assert client.state()["state"] == "recording"
        studio.say("Not heard.")
        until(lambda n=i: client.state()["missing"] > n)
    failed = client.wait_for("done", "failed")
    assert failed["state"] == "failed" and failed["error"]["code"] == "transcription"
    assert failed["missing"] == engine.MAX_FAILED_IN_ROW
    assert "Heard" not in json.dumps(failed) + caplog.text
    session = client.get(f"/api/sessions/{failed['session_id']}").json()
    assert session["failed_steps"] == STEPS and session["missing"] == failed["missing"]
    assert "Before it broke." in saved(out).text


def test_failed_llm_and_retry(client, studio, ollama, out, caplog):
    ollama.mode = "fail"
    client.begin(title="Budget")
    studio.say("Very private words.")
    client.lines(1)
    done = client.finish()
    assert done["state"] == "done"
    path = f"/api/sessions/{done['session_id']}"
    session = client.processed(done["session_id"])
    assert [s["status"] for s in session["job"]["steps"]] == [
        "failed",
        "skipped",
        "skipped",
        "skipped",
    ]
    problem = session["job"]["error"]
    assert session["failed_steps"] == STEPS
    assert problem["code"] == "llm_failed" and "Ollama returned HTTP 500" in problem["message"]
    assert "private" not in problem["message"] + caplog.text

    ollama.mode = "ok"
    r = client.post(f"{path}/process", json={"steps": STEPS, "cloud_shown": False})
    assert r.status_code == 202 and r.json()["status"] == "waiting"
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
    for steps in ([], ["index"], ["polish"] * 5, "polish"):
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
    assert len(client.get("/api/devices").json()["items"]) == 2
    assert studio.refreshed == [True, False]  # not looked for while a microphone is open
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
    assert client.get("/api/settings").json()["ui_language"] is None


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


def test_states_as_events(client, studio):
    client.begin()
    studio.say("Hello there.")
    client.lines(1)
    states = []
    with client.events() as events:
        next(events)
        client.post(f"{CURRENT}/stop")
        for _, name, data in events:
            if name == "state":
                states.append(data["state"])
                if data["state"] == "done":
                    break
    assert list(dict.fromkeys(states)) == ["finishing", "done"]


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
    body |= client.seen()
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
    job = client.processed(done["session_id"])["job"]
    assert ollama.prompts == [] and done["state"] == "done"
    assert [s["status"] for s in job["steps"]] == ["failed", "skipped", "skipped", "skipped"]
    assert saved(out).meta["failed"] == "polish, tags, actions, summary"
    assert job["error"]["code"] == "cloud_moved"


def test_model_that_becomes_a_cloud_model_between_two_steps(client, ollama, monkeypatch, out):
    """Each step asks where its text would go, not only the first."""
    answer = FakeOllama.answer

    def move(system):
        ollama.remote_host = "https://ollama.com"
        return answer(system)

    monkeypatch.setattr(ollama, "answer", move)
    session = client.processed(client.record("Not for others.")["session_id"])
    assert len(ollama.prompts) == 1 and session["polished"]
    assert session["failed_steps"] == ["tags", "actions", "summary"]
    assert session["job"]["error"]["code"] == "cloud_moved"


def test_a_yes_to_the_cloud_is_for_what_was_known_then(client, ollama, out):
    client.begin(sensitive=True, allow_cloud=True)  # the model runs on this computer
    client.studio.say("Not for others.")
    client.lines(1)
    ollama.remote_host = "https://ollama.com"
    session = client.processed(client.finish()["session_id"])
    assert ollama.prompts == [] and session["job"]["error"]["code"] == "cloud_moved"


def test_process_asks_again(client, studio, ollama):
    client.begin(sensitive=True, use_llm=False)
    studio.say("Not for others.")
    client.lines(1)
    path = f"/api/sessions/{client.finish()['session_id']}/process"
    ollama.remote_host = "https://ollama.com"
    body = {"steps": ["tags"], "cloud_shown": False}
    assert error(client.post(path, json=body)) == (409, "cloud_changed")
    body["cloud_shown"] = True
    assert error(client.post(path, json=body | {"allow_cloud": True})) == (409, "cloud_changed")
    body |= client.seen()
    assert error(client.post(path, json=body)) == (409, "cloud_consent_required")
    assert ollama.prompts == []
    job = client.post(path, json={**body, "allow_cloud": True}).json()
    assert client.job(job["id"])["status"] == "done" and len(ollama.prompts) == 1


@pytest.mark.parametrize(
    "change", [{"backend": "copilot"}, {"llm_model_claude": "opus"}, {"ollama_url": "http://b:1"}]
)
@pytest.mark.parametrize("what", ["process", "recordings"])
def test_a_yes_is_for_the_service_that_was_named(serve, studio, change, what):
    """The dialog said Claude; meanwhile another tab chose something else."""
    preferences.change({"threshold": 0.01})
    client = serve(settings=LiveSettings())
    client.patch("/api/settings", json={"backend": "claude", "llm_model_claude": "sonnet"})
    path = "/api/recordings"
    body = {"cloud_shown": True, "allow_cloud": True, "sensitive": True, **client.seen()}
    if what == "process":
        client.begin(use_llm=False, cloud_shown=True)
        studio.say("Not for others.")
        client.lines(1)
        path = f"/api/sessions/{client.finish()['session_id']}/process"
        body = {"steps": ["tags"], **{k: v for k, v in body.items() if k != "sensitive"}}
    preferences.change(change)
    assert error(client.post(path, json=body)) == (409, "cloud_changed")
    without = {k: v for k, v in body.items() if k != "llm_shown"}
    assert error(client.post(path, json=without)) == (409, "cloud_changed")
    assert client.state()["state"] in ("idle", "done")
    assert client.get("/api/jobs").json()["items"] == []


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
        until(lambda: any("Saving" in text for text in studio.said))
        before = len(studio.said)
        client.web.handle_exit(signal.SIGINT, None)  # impatient
        until(lambda: any("last words" in text for text in studio.said[before - 1 :]))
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
    assert found.meta["duration"] and found.meta["failed"] == "polish, tags, actions, summary"
    assert ollama.prompts == []
    assert studio.said[-1].startswith("Saved as 20")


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
    assert saved(out).meta["failed"] == "polish, tags, actions, summary"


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
    assert saved(out).meta["failed"] == "polish, tags, actions, summary"


def test_shutdown_while_loading_does_not_wait_for_the_model(client, studio):
    studio.loaded.clear()
    client.post("/api/recordings", json={"cloud_shown": False})
    client.web.handle_exit(signal.SIGINT, None)
    client.web.handle_exit(signal.SIGINT, None)  # impatient
    client.thread.join(8)
    assert not client.thread.is_alive()
    assert studio.said == ["Stopping. Nothing was recorded."]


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


# --- a full disk ---


class Disk:
    """``full``: nothing more can be written to a session file."""

    def __init__(self, monkeypatch):
        self.full = False
        for name in ("_append_unsaved", "finalize"):
            monkeypatch.setattr(SessionWriter, name, self._refuse(getattr(SessionWriter, name)))

    def _refuse(self, method):
        def refuse(*args):
            if self.full:
                raise OSError(28, "No space left on device")
            return method(*args)

        return refuse


@pytest.fixture
def disk(monkeypatch):
    return Disk(monkeypatch)


def fill_up(client, disk, **body):
    """A recording whose second line doesn't fit on the disk."""
    client.begin(**body)
    client.studio.say("It is on the disk.")
    client.lines(1)
    disk.full = True
    client.studio.say("It is not.")
    client.lines(2)
    until(lambda: client.state()["error"])
    failed = client.finish()
    assert failed["state"] == "failed" and failed["error"]["code"] == "disk"
    assert [line["text"] for line in failed["lines"]][1] == "It is not."  # to copy from the page
    return failed["session_id"]


def test_a_file_that_was_replaced_while_recording_is_a_notice(client, studio, out, caplog):
    client.begin(use_llm=False)
    empty = saved(out).text
    studio.say("Secret words.")
    client.lines(1)
    saved(out).path.write_text(empty)  # as a sync program does
    done = client.finish()
    assert done["state"] == "done" and done["error"]["code"] == "edited"
    assert "Secret words." in saved(out).text and "Secret" not in done["error"]["message"]
    client.begin()
    assert client.state()["error"] is None


def test_room_on_the_disk_again_while_recording(client, studio, disk, out):
    client.begin(use_llm=False)
    disk.full = True
    studio.say("First.")
    until(lambda: (client.state()["error"] or {}).get("code") == "disk")
    disk.full = False
    studio.say("Second.")
    client.lines(2)
    until(lambda: client.state()["error"] is None)
    assert client.finish()["state"] == "done"
    assert "First." in saved(out).text and "Second." in saved(out).text


def test_lines_from_a_full_disk_are_saved_by_the_next_start(client, disk, out):
    session_id = fill_up(client, disk)
    r = client.post(
        f"/api/sessions/{session_id}/process", json={"steps": STEPS, "cloud_shown": False}
    )
    assert error(r) == (409, "disk")  # not half the text to the LLM
    disk.full = False
    client.begin()
    (path,) = (p for p in (out / "transcripts").rglob("*.md") if p.stem == session_id)
    text = path.read_text()
    assert text.count("It is on the disk.") == text.count("It is not.") == 1
    assert "duration:" in text and "failed: polish, tags, actions, summary" in text


def test_lines_from_a_full_disk_are_shown_and_saved_by_themselves(client, disk, out, monkeypatch):
    monkeypatch.setattr(recordings, "SAVE_AGAIN_S", 0.05)
    session_id = fill_up(client, disk)
    client.begin(use_llm=False)  # the page of the next recording doesn't have them
    path = f"/api/sessions/{session_id}"
    (line,) = client.get(path).json()["unsaved"]
    assert line["text"] == "It is not." and line["at"] is not None
    assert client.get("/api/status").json()["unsaved"] == [session_id]
    disk.full = False
    until(lambda: client.get("/api/status").json()["unsaved"] == [])
    assert client.state()["state"] == "recording"
    session = client.get(path).json()
    assert session["unsaved"] == [] and session["failed_steps"] == STEPS
    assert [o["text"] for o in session["original"]] == ["It is on the disk.", "It is not."]


def test_lines_from_a_full_disk_are_saved_when_the_next_recording_ends(client, disk):
    """The timer is a long way off."""
    session_id = fill_up(client, disk)
    client.begin(use_llm=False)
    disk.full = False
    client.finish()
    assert client.get(f"/api/sessions/{session_id}").json()["unsaved"] == []


@pytest.mark.parametrize("room", [True, False])
def test_shutdown_long_after_a_full_disk(client, studio, disk, out, room):
    """Nothing is being recorded any more, and there has even been another recording."""
    fill_up(client, disk, use_llm=False)
    disk.full = not room
    client.web.handle_exit(signal.SIGINT, None)
    client.thread.join(10)
    assert not client.thread.is_alive()
    if room:
        assert "It is not." in saved(out).text and studio.rescued == []
    else:
        assert "It is not." not in saved(out).text
        assert ["It is not." in line for line in studio.rescued] == [True]
        assert not any(text.startswith("Saved as") for text in studio.said)


def test_nothing_said_is_logged(client, studio, caplog):
    caplog.set_level(logging.DEBUG, logger="mic2md.server")
    client.begin(title="Secret title")
    studio.say("Secret words.")
    client.lines(1)
    client.post(f"{CURRENT}/notes", json={"text": "Secret note"})
    client.finish()
    assert "Secret" not in "".join(r.getMessage() for r in caplog.records)


# --- the speech recognition models ---


class ModelHost:
    """Where the models come from: sends half of one, and waits for ``go``."""

    def __init__(self):
        self.go = threading.Event()
        self.asked = 0
        self.status = 200
        host = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_GET(self):
                host.asked += 1
                self.send_response(host.status)
                self.send_header("Content-Length", "2000")
                self.end_headers()
                with contextlib.suppress(OSError):
                    self.wfile.write(b"x" * 1000)
                    self.wfile.flush()
                    while not host.go.wait(0.02):
                        pass
                    self.wfile.write(b"x" * 1000)

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.server.daemon_threads = True
        threading.Thread(target=self.server.serve_forever, args=(0.02,), daemon=True).start()


@pytest.fixture
def host(monkeypatch, client):
    host = ModelHost()
    url = f"http://127.0.0.1:{host.server.server_port}/model"
    monkeypatch.setattr(models.ModelSpec, "url", property(lambda self: url))
    english = models.REGISTRY["en"]
    right = hashlib.sha256(b"x" * 2000).hexdigest()
    monkeypatch.setitem(english, "base.en", replace(english["base.en"], sha256=right))
    monkeypatch.setenv("NO_PROXY", "127.0.0.1")
    client.recording.config.model_path = None
    client.recording.config.model_size = "base.en"
    yield host
    host.go.set()
    host.server.shutdown()
    host.server.server_close()


def english(client):
    return client.get("/api/models").json()["items"][0]


def test_download_of_a_model_beforehand(client, studio, host):
    en, sv = client.get("/api/models").json()["items"]
    assert (en["language"], en["name"], en["downloaded"]) == ("en", "base.en", False)
    assert en["size_mb"] == 60 and en["download"] is None and en["error"] is None
    assert (sv["language"], sv["name"]) == ("sv", "large")  # base.en is only for English
    for _ in range(2):
        assert client.post("/api/models/en/download").status_code == 202
    until(lambda: (english(client)["download"] or {}).get("done") == 1000)
    assert english(client)["download"]["total"] == 2000
    host.go.set()
    until(lambda: english(client)["downloaded"])
    assert host.asked == 1
    client.begin()
    assert studio.config.model_path == models.local_path(models.get_spec("en", "base.en"))
    assert studio.config.model_name == "base.en" and host.asked == 1


def test_cancelled_and_failed_downloads(client, host):
    client.post("/api/models/en/download")
    until(lambda: (english(client)["download"] or {}).get("done"))
    assert client.post("/api/models/en/cancel").json()["download"] is None
    host.go.set()
    until(lambda: not list(models.cache_dir().glob("*.part")))
    assert not english(client)["downloaded"] and english(client)["error"] is None
    host.status = 500
    client.post("/api/models/en/download")
    assert until(lambda: english(client)["error"])["code"] == "download"
    assert "127.0.0.1" not in english(client)["error"]["message"]
    assert error(client.post("/api/models/de/download")) == (422, "invalid")


def test_a_recording_shows_the_download_and_stop_cancels_it(client, studio, host):
    with client.events() as events:
        next(events)
        client.post("/api/recordings", json={"cloud_shown": False})
        got = next(d for _, name, d in events if name == "download" and d["done"])
        assert got == {"done": 1000, "total": 2000}
    now = client.state()
    assert now["state"] == "loading" and now["download"] == got
    client.post(f"{CURRENT}/stop")
    until(lambda: english(client)["download"] is None)
    host.go.set()  # it looks for a stop with every piece
    done = client.wait_for("done", "failed")
    assert done["state"] == "done" and done["error"] is None and done["download"] is None
    assert studio.opened == 0 and not list(models.cache_dir().iterdir())


def test_stop_leaves_a_download_that_someone_else_began(client, host):
    client.post("/api/models/en/download")
    client.post("/api/recordings", json={"cloud_shown": False})
    until(lambda: client.state()["download"])
    client.post(f"{CURRENT}/stop")
    assert client.wait_for("done", "failed")["state"] == "done"
    assert english(client)["download"] is not None and host.asked == 1
    host.go.set()
    until(lambda: english(client)["downloaded"])


def test_cancelling_the_download_elsewhere_cancels_the_start(client, studio, host):
    client.post("/api/recordings", json={"cloud_shown": False})
    until(lambda: client.state()["download"])
    client.post("/api/models/en/cancel")
    done = client.wait_for("done", "failed")
    assert done["state"] == "done" and done["error"] is None and done["session_id"] is None


def test_a_failed_download_ends_the_start(client, studio, host, caplog):
    host.status = 404
    client.post("/api/recordings", json={"cloud_shown": False})
    failed = client.wait_for("done", "failed")
    assert failed["error"]["code"] == "download" and studio.opened == 0
    assert "Traceback" not in caplog.text
    host.status = 200
    host.go.set()
    client.begin()


def test_a_model_with_the_wrong_checksum_is_not_used(client, studio, host, monkeypatch):
    english_models = models.REGISTRY["en"]
    wrong = replace(english_models["base.en"], sha256="0" * 64)
    monkeypatch.setitem(english_models, "base.en", wrong)
    host.go.set()
    client.post("/api/models/en/download")
    problem = until(lambda: english(client)["error"])
    assert problem["code"] == "download_damaged" and "checksum" in problem["message"]
    client.post("/api/recordings", json={"cloud_shown": False})
    failed = client.wait_for("done", "failed")
    assert failed["error"] == problem and studio.opened == 0
    assert not list(models.cache_dir().iterdir())


def test_a_wrong_model_that_can_not_be_fetched_again(client, studio, host):
    spec = models.get_spec("en", "base.en")
    file = models.local_path(spec)
    file.parent.mkdir(parents=True, exist_ok=True)
    file.write_bytes(b"old")
    assert english(client)["downloaded"]  # not looked at yet
    host.status = 503
    client.post("/api/recordings", json={"cloud_shown": False})
    failed = client.wait_for("done", "failed")
    assert failed["error"]["code"] == "model_wrong" and studio.opened == 0
    now = english(client)
    assert not now["downloaded"] and now["error"] == failed["error"]
    assert "checksum" in now["error"]["message"] and "--model-path" in now["error"]["message"]
    host.status = 200
    host.go.set()
    client.post("/api/models/en/download")
    until(lambda: english(client)["downloaded"])
    assert english(client)["error"] is None and file.read_bytes() == b"x" * 2000


def test_shutdown_ends_a_download(client, host):
    client.post("/api/models/en/download")
    until(lambda: (english(client)["download"] or {}).get("done"))
    client.web.handle_exit(signal.SIGTERM, None)
    time.sleep(0.5)  # until it has been told
    host.go.set()
    client.thread.join(8)
    assert not client.thread.is_alive() and not list(models.cache_dir().iterdir())
