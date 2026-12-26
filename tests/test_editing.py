"""Changing, deleting and restoring sessions over the API."""

import hashlib
import json
import os
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime

import pytest
from fastapi.testclient import TestClient
from typer.testing import CliRunner

from mic2md import cli, edit, index, llm, trash
from mic2md.engine import recording_lock
from mic2md.locks import file_lock
from mic2md.search import SearchIndex
from mic2md.server import app as server
from mic2md.server import editing
from mic2md.server.auth import Auth
from mic2md.server.errors import ApiError
from mic2md.server.preferences import LiveSettings
from mic2md.server.recordings import RecordingManager
from mic2md.writer import (
    extract_notes,
    originals,
    raw_path,
    read_raw,
    session_path,
    split_front_matter,
    write_final,
)

KEY = "0123456789abcdef" * 4
BASE = "http://127.0.0.1:8765"
LIST = "## Actions\n\n- [ ] Fix it (owner: Bo?)\n\n## Decisions\n\n- Ship"


def make(out, day=1, title="Secret merger", polished="# T\n\nPolished body.", **meta):
    path = session_path(out, datetime(2026, 9, day, 10), title)
    path.parent.mkdir(parents=True, exist_ok=True)
    meta = {
        "date": f"2026-09-{day:02d}T10:00:00",
        "language": "en",
        "duration": "00:10:00",
        "meeting": title,
        "participants": "Bo, Åsa",
        "odd": "kept: as is",
        "tags": "[mine, theirs]",
        "user_tags": "[mine]",
        **({"llm_model": "m"} if polished else {}),
        **meta,
    }
    raw = "[00:00:01] Raw words."
    summary = "The summary." if polished else None
    write_final(path, meta, raw, polished, summary, ["[00:00:05] typed"], LIST)
    if polished:
        raw_path(path).write_text(raw + "\n")
    return path


@pytest.fixture
def out(tmp_path):
    folder = tmp_path / "out"
    folder.mkdir()
    return folder


@pytest.fixture
def path(out):
    return make(out)


@pytest.fixture
def client(out, path, monkeypatch):
    monkeypatch.setattr(llm, "is_remote_model", lambda *a, **k: False)
    monkeypatch.setattr(llm, "check", lambda *a, **k: None)
    monkeypatch.setattr(editing, "JOB_STOPS_S", 2.0)
    deps = server.Deps(auth=Auth(KEY), check_llm=lambda *a, **k: None, settings=LiveSettings())
    app = server.create_app(out, port=8765, deps=deps)
    client = TestClient(app, base_url=BASE, headers={"Authorization": f"Bearer {KEY}"})
    yield client
    app.state.search.stop()


@pytest.fixture
def model(monkeypatch):
    """A model that waits until the test lets it go on; ``started`` says that it was asked."""

    class Model:
        started, go = threading.Event(), threading.Event()
        calls = 0

    fake = Model()
    fake.started, fake.go = threading.Event(), threading.Event()

    def chat(messages, name, url, on_token=None, timeout=0, backend="ollama", cancel=None):
        fake.calls += 1
        fake.started.set()
        while not fake.go.wait(0.01):
            if cancel is not None and cancel.is_set():
                raise llm.Cancelled
        return "New from the model."

    monkeypatch.setattr(llm, "chat", chat)
    yield fake
    fake.go.set()


def get(client, session_id):
    r = client.get(f"/api/sessions/{session_id}")
    assert r.status_code == 200, r.text
    return r.json()


def patch(client, path, revision=None, **change):
    change["revision"] = revision or hashlib.sha256(path.read_bytes()).hexdigest()
    return client.patch(f"/api/sessions/{path.stem}", json=change)


def error(r):
    return r.status_code, r.json()["error"]["code"]


def process(client, path, *steps, **more):
    body = {"steps": steps, "cloud_shown": False, **more}
    return client.post(f"/api/sessions/{path.stem}/process", json=body)


def ended(client, r):
    assert r.status_code == 202, r.text
    end = time.monotonic() + 10
    while (job := client.get(f"/api/jobs/{r.json()['id']}").json())["status"] in (
        "waiting",
        "running",
    ):
        assert time.monotonic() < end
        time.sleep(0.01)
    return job


def meta(path):
    return split_front_matter(path.read_text())[0]


def test_change_the_details(client, path):
    before, original = path.read_text(), read_raw(path)
    r = patch(client, path, title=" Nytt\nnamn ", participants=["Bo", "Eva, Åsa"], tags=None)
    assert r.status_code == 200 and r.json()["title"] == "Nytt namn"
    assert r.json()["participants"] == ["Bo", "Eva", "Åsa"] and r.json()["id"] == path.stem
    assert r.json()["revision"] == get(client, path.stem)["revision"]
    assert path.read_text() == before.replace(
        "meeting: Secret merger", "meeting: Nytt namn"
    ).replace("Bo, Åsa", "Bo, Eva, Åsa")
    assert read_raw(path) == original
    assert "Nytt namn" in (path.parents[3] / "index.md").read_text()
    same = path.stat().st_ino
    assert patch(client, path, title="Nytt namn", sensitive=False).status_code == 200
    assert path.stat().st_ino == same  # nothing to write


def test_a_stale_revision_changes_nothing(client, path):
    old = get(client, path.stem)["revision"]
    path.write_text(path.read_text() + "\nadded in Obsidian\n")
    before = path.read_bytes()
    for change in ({"title": "x"}, {"body": "x"}, {"sensitive": True}, {}):
        assert error(patch(client, path, old, **change)) == (409, "conflict")
    assert error(client.delete(f"/api/sessions/{path.stem}?revision={old}")) == (409, "conflict")
    assert path.read_bytes() == before and len(originals(path)) == 1


def test_saved_by_an_editor_in_the_last_moment(client, path, monkeypatch):
    real = editing.Editor._apply

    def apply(self, *args):
        path.write_text("from Obsidian")
        return real(self, *args)

    monkeypatch.setattr(editing.Editor, "_apply", apply)
    assert error(patch(client, path, title="x")) == (409, "conflict")
    assert path.read_text() == "from Obsidian"


def test_tags(client, path):
    s = patch(client, path, tags=["Q4 Budget", "theirs", "mine"]).json()
    assert s["tags"] == ["q4-budget", "theirs", "mine"]
    assert s["user_tags"] == ["q4-budget", "mine"]  # "theirs" is still the LLM's
    s = patch(client, path, tags=[]).json()
    assert s["tags"] == s["user_tags"] == [] and "user_tags" not in meta(path)
    assert error(patch(client, path, tags=[f"t{i}" for i in range(9)])) == (422, "invalid")


@pytest.mark.parametrize(
    "change",
    [{"title": "x" * 201}, {"title": "\u200b"}, {"body": " \n"}, {"body": "\ud800"}, {"titel": "x"}]
    + [{"sensitive": "no"}, {"tags": "x"}, {"revision": None}],
)
def test_wrong_changes(client, path, change):
    before = path.read_bytes()
    body = {"revision": get(client, path.stem)["revision"], **change}

    r = client.patch(f"/api/sessions/{path.stem}", content=json.dumps(body))
    assert error(r) == (422, "invalid") and path.read_bytes() == before


def test_a_file_that_cannot_be_changed(client, path):
    path.write_bytes(b"\xff\xfe" + path.read_bytes())
    assert error(patch(client, path, title="x")) == (409, "not_editable")
    path.write_text("---\nmeeting: x\n\nno end")
    assert error(patch(client, path, title="x")) == (409, "not_editable")
    # But it can be deleted.
    revision = get(client, path.stem)["revision"]
    assert client.delete(f"/api/sessions/{path.stem}?revision={revision}").status_code == 200


def test_edited_text_is_not_replaced_without_a_yes(client, path, model):
    model.go.set()
    s = patch(client, path, body="Mine.\n<!-- mic2md:summary -->", summary="My summary").json()
    assert s["body_edited"] and s["summary_edited"]
    assert s["body_markdown"] == "Mine.\n<! -- mic2md:summary -->" and s["summary"] == "My summary"
    assert len(s["actions"]) == len(s["decisions"]) == len(s["notes"]) == 1
    assert read_raw(path) == "[00:00:01] Raw words."
    before = path.read_bytes()
    for steps in (["polish"], ["summary"], ["tags", "summary"]):
        assert error(process(client, path, *steps)) == (409, "edited")
    assert path.read_bytes() == before and model.calls == 0
    job = ended(client, process(client, path, "polish", "summary", replace_edited=True))
    assert job["status"] == "done"
    s = get(client, path.stem)
    assert not s["body_edited"] and not s["summary_edited"]
    assert s["summary"] == s["body_markdown"] == "New from the model."


def test_remove_the_summary(client, path):
    patch(client, path, summary="Mine")
    s = patch(client, path, summary="").json()
    assert s["summary"] is None and not s["summary_edited"]
    assert "summary_edited" not in meta(path)


def test_the_recorded_words_are_kept_before_the_first_edit(client, out, model):
    path = make(out, 2, polished=None)
    s = patch(client, path, body="Corrected words.").json()
    assert not s["body_edited"] and s["original"][0]["text"] == "Corrected words."
    assert read_raw(path) == "[00:00:01] Raw words."
    patch(client, path, body="Corrected again.")
    assert read_raw(path) == "[00:00:01] Raw words."
    model.go.set()
    assert ended(client, process(client, path, "polish"))["status"] == "done"
    # Polished from the corrected words, and both versions are kept.
    assert sorted(p.read_text() for p in originals(path)) == [
        "Corrected again.\n",
        "[00:00:01] Raw words.\n",
    ]


# --- sensitive ---


def test_marked_sensitive(client, out, path):
    app = client.app
    assert client.get("/api/search?q=merger").json()["items"][0]["hits"]
    patch(client, path, tags=["hush"])
    r = patch(client, path, sensitive=True)
    s = r.json()
    assert r.status_code == 200 and s["sensitive"] and not s["name_shows_title"]
    assert s["id"] == "2026-09-01T10-00-00" and s["title"] == "Secret merger"
    assert client.get(f"/api/sessions/{path.stem}").status_code == 404
    new = path.with_name(s["id"] + ".md")
    assert not path.exists() and read_raw(new) == "[00:00:01] Raw words."
    for shown in (
        (out / "index.md").read_text(),
        client.get("/api/sessions").text,
        client.get("/api/tags").text,
        client.get("/api/search?q=summary").text,
        client.get("/api/actions").text,
    ):
        assert not any(w in shown.lower() for w in ("merger", "hush", "åsa", "fix it"))
    app.state.search.stop()
    assert SearchIndex(out).search("merger", [str(new)]).total <= 1  # by its text only
    s = patch(client, new, sensitive=False).json()
    assert not s["sensitive"] and s["id"] == new.stem and "sensitive: false" in new.read_text()
    assert "Secret merger" in (out / "index.md").read_text()


def test_a_mark_ends_the_job(client, path, model):
    r = process(client, path, "polish", "summary")
    assert model.started.wait(5)
    waiting = make(path.parents[3], 2)
    second = process(client, waiting, "summary")
    s = patch(client, path, sensitive=True).json()
    assert s["sensitive"] and s["id"] == "2026-09-01T10-00-00" and "polish" in s["failed_steps"]
    assert client.get(f"/api/jobs/{r.json()['id']}").json()["status"] == "cancelled"
    s = patch(client, waiting, sensitive=True).json()
    assert s["id"] == "2026-09-02T10-00-00"
    assert ended(client, second)["status"] == "cancelled" and model.calls <= 2


def test_a_name_that_could_not_be_changed_can_be_changed_later(client, path, monkeypatch):
    with file_lock(path, "run"):  # the terminal is polishing it
        s = patch(client, path, sensitive=True).json()
    assert s["sensitive"] and s["id"] == path.stem and s["name_shows_title"]
    s = patch(client, path, sensitive=True).json()
    assert s["id"] == "2026-09-01T10-00-00" and not s["name_shows_title"]


def test_a_yes_for_an_ordinary_session_does_not_cover_a_sensitive_one(client, path, monkeypatch):
    sent = []
    monkeypatch.setattr(llm, "is_remote_model", lambda *a, **k: True)
    monkeypatch.setattr(llm, "chat", lambda *a, **k: sent.append(1) or '["x"]')
    real = llm.check

    def check(*args, **kwargs):
        if "sensitive" not in path.read_text():
            path.write_text(edit.set_sensitive(path.read_text(), True))  # in Obsidian
        return real(*args, **kwargs)

    monkeypatch.setattr(llm, "check", check)
    status = client.get("/api/status").json()
    seen = {name: status[name] for name in ("backend", "model", "llm_url")}
    yes = {"cloud_shown": True, "allow_cloud": True, "llm_shown": seen}
    job = ended(client, process(client, path, "tags", **yes))
    assert job["error"]["code"] == "cloud_consent_required" and not sent


# --- busy ---


def test_what_may_change_during_a_job(client, path, model):
    r = process(client, path, "polish")
    assert model.started.wait(5)
    for change in ({"body": "x"}, {"summary": "x"}, {"title": "x", "summary": "x"}):
        assert error(patch(client, path, **change)) == (409, "busy")
    revision = get(client, path.stem)["revision"]
    assert error(client.delete(f"/api/sessions/{path.stem}?revision={revision}")) == (409, "busy")
    assert patch(client, path, title="New", tags=["mine"]).status_code == 200
    note = client.post(f"/api/sessions/{path.stem}/notes", json={"text": "late", "at": 7})
    assert note.status_code == 201
    model.go.set()
    assert ended(client, r)["status"] == "done"
    s = get(client, path.stem)
    assert (s["title"], s["tags"], s["body_markdown"]) == ("New", ["mine"], "New from the model.")
    assert [n["text"] for n in s["notes"]] == ["typed", "late"]


def test_run_in_the_terminal(client, path):
    revision = get(client, path.stem)["revision"]
    with file_lock(path, "run"):
        assert error(patch(client, path, body="x")) == (409, "busy")
        assert error(client.delete(f"/api/sessions/{path.stem}?revision={revision}")) == (
            409,
            "busy",
        )
        assert patch(client, path, title="x").status_code == 200


@pytest.mark.parametrize("code,expected", [("conflict", "busy"), ("disk", "disk")])
def test_while_it_is_recorded(out, path, monkeypatch, code, expected):
    def refuse(self, session_id):
        raise ApiError(409, code, "Not now.")

    monkeypatch.setattr(RecordingManager, "refuse_unfinished", refuse)
    app = server.create_app(out, port=8765, deps=server.Deps(auth=Auth(KEY)))
    client = TestClient(app, base_url=BASE, headers={"Authorization": f"Bearer {KEY}"})
    before = path.read_bytes()
    assert error(patch(client, path, title="x")) == (409, expected)
    assert error(patch(client, path, title="x", sensitive=True)) == (409, expected)
    assert error(patch(client, path, sensitive=False)) == (409, expected)
    url = f"/api/sessions/{path.stem}"
    assert error(client.post(f"{url}/notes", json={"text": "x"})) == (409, expected)
    revision = hashlib.sha256(before).hexdigest()
    assert error(client.delete(f"{url}?revision={revision}")) == (409, expected)
    assert path.read_bytes() == before
    s = patch(client, path, sensitive=True).json()  # this can't wait; the name can
    assert s["sensitive"] and s["id"] == path.stem and s["name_shows_title"]


def test_recorded_in_a_terminal(client, out):
    path = make(out, 2, polished=None, whisper_model="w")
    path.write_text(path.read_text().replace("duration: 00:10:00\n", ""))
    with recording_lock():
        assert error(patch(client, path, title="x")) == (409, "busy")
    assert patch(client, path, title="x").status_code == 200


def test_many_at_once(client, path):
    """Edits, notes, an editor and a job: nothing that was accepted is lost."""
    url = f"/api/sessions/{path.stem}"

    def note(i):
        r = client.post(f"{url}/notes", json={"text": f"n{i}", "at": i})
        return ("note", i, r.status_code)

    def title(i):
        for _ in range(100):
            r = patch(client, path, title=f"t{i}")
            if r.status_code == 200:
                return ("title", i, 200)
            assert error(r)[0] == 409
        return ("title", i, 409)

    with ThreadPoolExecutor(8) as pool:
        done = [f.result() for f in [pool.submit(f, i) for i in range(12) for f in (note, title)]]
    notes = extract_notes(path.read_text())
    for kind, i, status in done:
        if kind == "note":
            assert (status == 201) == any(n.endswith(f" n{i}") for n in notes), status
    assert sum(d[2] == 201 for d in done) >= 10
    assert meta(path)["meeting"].startswith("t") and "Polished body." in path.read_text()


# --- notes ---


def test_a_late_note(client, path):
    url = f"/api/sessions/{path.stem}/notes"
    r = client.post(url, json={"text": " two\nlines <!-- x ", "at": 2})
    assert r.status_code == 201 and r.json() == {"at": 2, "text": "two lines <! -- x"}
    client.post(url, json={"text": " two\nlines <!-- x ", "at": 2})  # sent again
    assert client.post(url, json={"text": "no time", "at": None}).json()["at"] is None
    notes = get(client, path.stem)["notes"]
    assert [n["at"] for n in notes] == [2, 5, None]
    for body in ({"text": " "}, {"text": "\u200b"}, {"text": "x", "at": -1}, {"text": "x" * 2001}):
        assert error(client.post(url, json=body)) == (422, "invalid")
    assert error(client.post(url + "x", json={"text": "x"}))[0] == 404


# --- the trash ---


def test_delete_and_restore(client, out, path):
    before, revision = path.read_bytes(), get(client, path.stem)["revision"]
    assert client.get("/api/search?q=polished").json()["total"] == 1
    url = f"/api/sessions/{path.stem}"
    assert error(client.delete(url)) == (422, "invalid")
    trash_id = client.delete(f"{url}?revision={revision}").json()["trash_id"]
    assert client.get(url).status_code == 404 and not originals(path)
    assert client.get("/api/sessions").json()["total"] == 0
    assert client.get("/api/search?q=polished").json()["total"] == 0
    assert "merger" not in (out / "index.md").read_text()
    for hidden in (f"/{trash.TRASH_DIR}/{trash_id}/{path.name}", f"/api/trash/{trash_id}"):
        assert client.get(hidden).status_code == 404
    r = client.post(f"/api/trash/{trash_id}/restore")
    assert r.status_code == 200 and r.json()["revision"] == revision
    assert path.read_bytes() == before and read_raw(path) == "[00:00:01] Raw words."
    assert client.get("/api/search?q=polished").json()["total"] == 1
    assert error(client.post(f"/api/trash/{trash_id}/restore")) == (404, "not_found")


def test_restore_when_the_id_is_taken(client, path):
    revision = get(client, path.stem)["revision"]
    trash_id = client.delete(f"/api/sessions/{path.stem}?revision={revision}").json()["trash_id"]
    path.write_text("another")
    assert error(client.post(f"/api/trash/{trash_id}/restore")) == (409, "conflict")
    assert path.read_text() == "another"


@pytest.mark.parametrize(
    "trash_id", ["..%2F..", "%2e%2e", "x", "20260901T100000Z-0123456789abcdef"]
)
def test_unknown_trash(client, trash_id):
    assert client.post(f"/api/trash/{trash_id}/restore").status_code == 404


def test_a_disk_that_fails(client, path, monkeypatch):
    revision, before = get(client, path.stem)["revision"], path.read_bytes()

    def full(*args, **kwargs):
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(trash, "atomic_write", full)
    monkeypatch.setattr(editing, "atomic_write", full)
    assert error(client.delete(f"/api/sessions/{path.stem}?revision={revision}")) == (409, "disk")
    assert error(patch(client, path, title="x")) == (409, "disk")
    assert path.read_bytes() == before and len(originals(path)) == 1


# --- after the review ---


def test_no_original_is_kept_when_that_is_turned_off_later(client, out):
    path = make(out, 2, polished=None)
    assert client.patch("/api/settings", json={"keep_raw": False}).status_code == 200
    patch(client, path, body="Mine")
    assert not originals(path)
    assert client.patch("/api/settings", json={"keep_raw": True}).status_code == 200
    patch(client, path, body="Mine again")
    assert read_raw(path) == "Mine"


def test_no_edit_of_the_text_while_a_job_waits(client, out, path, model):
    first = process(client, make(out, 2), "polish")
    assert model.started.wait(5)
    second = process(client, path, "polish")
    for change in ({"body": "x"}, {"summary": "x"}):
        assert error(patch(client, path, **change)) == (409, "busy")
    model.go.set()
    ended(client, first)
    ended(client, second)


def test_no_new_name_while_the_job_goes_on(client, path, model, monkeypatch):
    monkeypatch.setattr(editing, "JOB_STOPS_S", 0.05)
    monkeypatch.setattr(
        llm, "chat", lambda *a, **k: (model.started.set(), model.go.wait(10), "New.")[-1]
    )
    r = process(client, path, "polish")
    assert model.started.wait(5)
    s = patch(client, path, sensitive=True).json()
    assert s["id"] == path.stem and s["name_shows_title"]
    model.go.set()
    ended(client, r)
    assert patch(client, path, sensitive=True).json()["id"] == "2026-09-01T10-00-00"


def test_an_edit_while_the_cloud_is_checked(client, path, model, monkeypatch):
    real = server.CloudGuard.agree

    def agree(self, **kwargs):
        assert patch(client, path, summary="Mine").status_code == 200
        return real(self, **kwargs)

    monkeypatch.setattr(server.CloudGuard, "agree", agree)
    assert error(process(client, path, "summary")) == (409, "edited")
    assert model.calls == 0 and get(client, path.stem)["job"] is None


def test_the_old_name_is_gone_from_jobs(client, path, model):
    job_id = process(client, path, "polish").json()["id"]
    assert model.started.wait(5)
    s = patch(client, path, sensitive=True).json()
    assert s["job"]["id"] == job_id and s["job"]["session_id"] == s["id"]
    assert "merger" not in client.get(f"/api/jobs/{job_id}").text


def test_index_that_could_not_be_written(client, out, path, monkeypatch):
    index.update(out)

    def fail(*args):
        raise TimeoutError

    with monkeypatch.context() as m:
        m.setattr(index, "update", fail)
        s = patch(client, path, sensitive=True).json()
    assert "Secret merger" in (out / "index.md").read_text()
    new = path.with_name(s["id"] + ".md")
    assert patch(client, new, sensitive=True).status_code == 200
    assert "merger" not in (out / "index.md").read_text().lower()


def test_leftovers_of_a_rename(client, out, path):
    s = patch(client, path, sensitive=True).json()
    new = path.with_name(s["id"] + ".md")
    raw_path(path).write_bytes(raw_path(new).read_bytes())
    assert get(client, new.stem)["name_shows_title"]
    assert not patch(client, new, sensitive=True).json()["name_shows_title"]
    assert not raw_path(path).exists()
    raw_path(path).write_bytes(raw_path(new).read_bytes())
    revision = get(client, new.stem)["revision"]
    client.delete(f"/api/sessions/{new.stem}?revision={revision}")
    assert not list(path.parent.iterdir())


def test_what_the_server_does_at_the_start(client, out, path):
    s = patch(client, path, sensitive=True).json()
    raw_path(path).write_bytes(raw_path(path.with_name(s["id"] + ".md")).read_bytes())
    (out / "index.md").write_text("Secret merger")
    for hook in client.app.state.lifecycle._start_hooks:
        hook()
    end = time.monotonic() + 5
    while raw_path(path).exists() or "merger" in (out / "index.md").read_text():
        assert time.monotonic() < end
        time.sleep(0.01)


def test_a_date_that_does_not_exist(client, path):
    odd = path.with_name("2026-02-31T10-00-00-secret.md")
    path.rename(odd)
    assert patch(client, odd, sensitive=True).json()["id"] == "2026-02-31T10-00-00"


def test_a_note_that_begins_with_a_time(client, path):
    url = f"/api/sessions/{path.stem}/notes"
    for text in ("**00:00:01** x", "[00:00:09] y"):
        r = client.post(url, json={"text": text})
        assert r.status_code == 201 and r.json() == {"at": None, "text": "\\" + text}
    assert [n["at"] for n in get(client, path.stem)["notes"]] == [5, None, None]


@pytest.mark.parametrize("command,change", [("polish", "body"), ("summarize", "summary")])
def test_the_terminal_asks_before_it_replaces_an_edit(
    client, out, path, model, monkeypatch, command, change
):
    model.go.set()
    patch(client, path, **{change: "HANDWRITTEN"})
    before = path.read_bytes()

    def run(*args, answers=None):
        monkeypatch.setattr(cli, "_interactive", lambda: answers is not None)
        monkeypatch.setattr(cli, "_ask", lambda question, default="": answers.pop(0))
        return CliRunner().invoke(cli.app, [command, str(path), "-o", str(out), *args])

    monkeypatch.setattr(llm, "extract_tags", lambda *a, **k: ["x"])
    for refused in (run(), run(answers=["n"])):
        assert refused.exit_code == 1 and "--replace-edited" in refused.output
        assert path.read_bytes() == before and model.calls == 0
    r = CliRunner().invoke(cli.app, ["tag", str(path), "-o", str(out)])
    assert r.exit_code == 0 and "HANDWRITTEN" in path.read_text()
    done = run("--replace-edited") if command == "polish" else run(answers=["y"])
    assert done.exit_code == 0, done.output
    assert "HANDWRITTEN" not in path.read_text()
    assert path.with_name(path.stem + ".raw.1.md").read_text() == "HANDWRITTEN\n"


def test_changed_while_the_job_waited(client, out, path, model):
    first = process(client, make(out, 2), "polish")
    assert model.started.wait(5)
    second = process(client, path, "summary")
    path.write_text(edit.set_keys(path.read_text(), {"summary_edited": "true"}))
    model.go.set()
    ended(client, first)
    job = ended(client, second)
    assert job["error"]["code"] == "would_replace_edited" and model.calls == 1
    assert "The summary." in path.read_text()


def test_leftovers_of_a_killed_program_do_not_keep_the_title(client, out, path):
    left = [path.with_name(f"{n}.abcd_123.tmp") for n in (path.name, raw_path(path).name)]
    for file in left:
        file.write_text("[00:00:01] Raw words.")
    assert patch(client, path, sensitive=True).status_code == 200
    assert not [p for p in out.rglob("*") if "merger" in p.name]


def test_old_leftovers_go_when_the_server_starts(client, out, path):
    left = path.with_name(raw_path(path).name + ".abcd_123.tmp")
    left.write_text("[00:00:01] Raw words.")
    os.utime(left, (0, 0))
    client.app.state.editor.tidy()
    assert not left.exists()


def test_an_edit_in_an_editor_is_known(client, out, path, model, monkeypatch):
    model.go.set()
    assert not get(client, path.stem)["body_edited"]
    path.write_text(path.read_text().replace("Polished body", "HANDWRITTEN body"))
    s = get(client, path.stem)
    assert s["body_edited"] and not s["summary_edited"]
    r = process(client, path, "polish")
    assert r.status_code == 409 and r.json()["error"]["code"] == "edited"
    monkeypatch.setattr(cli, "_interactive", lambda: False)
    r = CliRunner().invoke(cli.app, ["polish", str(path), "-o", str(out)])
    assert r.exit_code == 1 and "--replace-edited" in r.output and not model.calls
    ended(client, process(client, path, "polish", replace_edited=True))
    assert "HANDWRITTEN" in path.with_name(path.stem + ".raw.1.md").read_text()
    assert not get(client, path.stem)["body_edited"]


def test_text_typed_among_the_notes(client, path):
    text = path.read_text().replace("- **00:00:05** typed", "Typed para\n\n- **00:00:05** typed")
    path.write_text(text)
    url = f"/api/sessions/{path.stem}"
    assert client.post(f"{url}/notes", json={"text": "late", "at": 3}).status_code == 201
    assert patch(client, path, body="Mine", summary="Sum", title="Plan").status_code == 200
    notes = [(n["at"], n["text"]) for n in get(client, path.stem)["notes"]]
    assert notes == [(None, "Typed para"), (3, "late"), (5, "typed")]
    assert (
        "\n## Notes\n\nTyped para\n\n- **00:00:03** late\n- **00:00:05** typed\n"
        in path.read_text()
    )
    exported = client.get(f"{url}/export", params={"format": "md", "notes": 1}).text
    assert "Typed para" in exported


@pytest.mark.parametrize("body", ["", "\n\n", "\n# Transcript 2026-09-01 10:00\n\n"])
def test_a_title_stays_in_a_leftover_that_may_be_the_only_copy(client, out, path, body):
    raw_path(path).unlink()
    path.write_text("---\nmeeting: Secret\n---\n" + body)
    left = path.with_name(path.name + ".abcd_123.tmp")
    left.write_text("the whole text")
    assert patch(client, path, sensitive=True).status_code == 200
    assert left.exists()
