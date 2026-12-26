"""Decisions and actions over the API."""

import threading
from datetime import datetime

import pytest
from fastapi.testclient import TestClient

from mic2md import actions
from mic2md.server import app as server
from mic2md.server.auth import Auth
from mic2md.server.sessions import SessionStore
from mic2md.writer import session_path, write_final

KEY = "0123456789abcdef" * 4
BASE = "http://127.0.0.1:8765"
LIST = """## Actions

- [ ] Fix the login bug (owner: Erik Lund?; due: 2026-01-08; at: 00:09:20)
- [x] Book a test period (owner: Anna Berg)

## Decisions

- The release moves (at: 00:16:20)"""


def _session(out, day, **meta):
    path = session_path(out, datetime(2026, 9, day, 10))
    path.parent.mkdir(parents=True, exist_ok=True)
    meta = {"language": "en", "meeting": f"M{day}", "participants": "Bo", "llm_model": "m", **meta}
    write_final(path, meta, "raw", "# T\n\nBody.", summary="S", actions=LIST)
    return path


@pytest.fixture
def path(tmp_path):
    return _session(tmp_path, 1)


@pytest.fixture
def client(tmp_path, path):
    app = server.create_app(
        tmp_path, port=8765, deps=server.Deps(auth=Auth(KEY), check_llm=lambda *a, **k: None)
    )
    return TestClient(app, base_url=BASE, headers={"Authorization": f"Bearer {KEY}"})


def _get(client, path):
    return client.get(f"/api/sessions/{path.stem}").json()


def _patch(client, path, n=1, revision=None, **change):
    change["revision"] = revision or _get(client, path)["revision"]
    return client.patch(f"/api/sessions/{path.stem}/actions/{n}", json=change)


def test_session_has_its_actions(client, path):
    s = _get(client, path)
    assert s["actions"][0] == {
        "n": 1,
        "text": "Fix the login bug",
        "done": False,
        "owner": "Erik Lund",
        "owner_confirmed": False,
        "due": "2026-01-08",
        "at": 560,
    }
    assert [a["done"] for a in s["actions"]] == [False, True] and s["open_actions"] == 1
    assert s["decisions"] == [{"n": 1, "text": "The release moves", "at": 980}]
    assert "login" not in s["body_html"] + s["summary_html"]


def test_lists(client, path, tmp_path):
    _session(tmp_path, 2, sensitive="true")
    everything = client.get("/api/actions").json()
    assert everything["counts"] == {"open": 2, "done": 2, "unconfirmed": 2, "decisions": 2}
    private, own = everything["items"][0], everything["items"][2]
    assert own["session"]["title"] == "M1" and own["revision"] == _get(client, path)["revision"]
    # Nothing of what a sensitive session says; open it to read that.
    assert private["session"]["title"] == "" and private["session"]["participants"] == []
    assert private["action"]["text"] == private["action"]["owner"] == ""
    assert private["action"]["due"] == "2026-01-08"
    for status, count in (("open", 2), ("done", 2), ("unconfirmed", 2), ("all", 4)):
        found = client.get("/api/actions", params={"status": status}).json()
        assert len(found["items"]) == count and found["counts"] == everything["counts"]
    assert client.get("/api/actions?status=x").status_code == 422
    decisions = client.get("/api/decisions").json()["items"]
    assert [d["decision"]["text"] for d in decisions] == ["", "The release moves"]


@pytest.mark.parametrize("due", ["efter Annas operation", "2026-13-01"])
def test_a_deadline_in_words_is_private_too(client, tmp_path, due):
    path = _session(tmp_path, 2, sensitive="true")
    path.write_text(path.read_text().replace("2026-01-08", due))
    item = client.get("/api/actions").json()["items"][0]
    assert item["session"]["sensitive"] and item["action"]["due"] == ""
    assert _get(client, path)["actions"][0]["due"] == due


@pytest.mark.parametrize("url", ["/api/actions", "/api/decisions", "/api/search?q=login"])
def test_marked_sensitive_while_it_is_listed(client, path, monkeypatch, url):
    real, text = SessionStore.by_path, path.read_text()
    marked = text.replace("language: en", "language: en\nsensitive: true")
    change = [marked]

    def by_path(self):
        found = real(self)
        if change:
            path.write_text(change.pop())
        return found

    monkeypatch.setattr(SessionStore, "by_path", by_path)
    for _ in range(3):
        r = client.get(url)
        assert r.json()["items"][0]["session"]["sensitive"]
        assert not any(s in r.text for s in ("Fix", "login", "Erik", "release", "M1", "Bo"))
    change.append(text)  # and no longer
    client.get(url)
    r = client.get(url)
    assert "M1" in r.text and ("login" in r.text or "release" in r.text)


def test_ticked_in_obsidian_and_in_the_app(client, path):
    path.write_text(path.read_text().replace("- [ ] Fix", "- [x] Fix"))
    assert client.get("/api/actions?status=open").json()["items"] == []
    r = _patch(client, path, done=False)
    assert r.status_code == 200 and not r.json()["action"]["done"]
    assert r.json()["revision"] == _get(client, path)["revision"]
    assert "- [ ] Fix the login bug (owner: Erik Lund?;" in path.read_text()


def test_only_the_line_changes(client, path):
    before = path.read_bytes().replace(b"\n", b"\r\n") + "sist å".encode()
    path.write_bytes(before)
    r = _patch(client, path, done=True, owner_confirmed=True, due="", text="Fix <!-- it (due: x)")
    assert r.json()["action"]["text"] == "Fix <! -- it (due x)"
    old = b"- [ ] Fix the login bug (owner: Erik Lund?; due: 2026-01-08; at: 00:09:20)"
    new = b"- [x] Fix <! -- it (due x) (owner: Erik Lund; at: 00:09:20)"
    assert path.read_bytes() == before.replace(old, new)
    r = _patch(client, path, owner="Åsa; (IT)", due="2026-02-01")
    assert r.json()["action"]["owner"] == "Åsa, (IT)" and r.json()["action"]["owner_confirmed"]


def test_a_change_survives_the_next_run(client, path):
    _patch(client, path, text="Fix the whole login", owner="Me")
    contents = actions.merge(actions.readable(LIST), [])
    assert "Fix" in contents
    kept = actions.merge(path.read_text().split("actions -->")[1], [])
    assert "- [ ] Fix the whole login (owner: Me;" in kept


def test_stale_revision_changes_nothing(client, path):
    revision = _get(client, path)["revision"]
    path.write_text(path.read_text() + "edited\n")
    before = path.read_bytes()
    r = _patch(client, path, revision=revision, done=True)
    assert r.status_code == 409 and r.json()["error"]["code"] == "conflict"
    assert path.read_bytes() == before


@pytest.mark.parametrize(
    "change",
    [{"text": " "}, {"text": "x" * 501}, {"due": "friday"}, {"due": "2026-02-30"}, {"done": "yes"}]
    + [{"at": 5}, {"text": "- [ ] "}],
)
def test_invalid_changes(client, path, change):
    before = path.read_bytes()
    r = _patch(client, path, **change)
    assert r.status_code == 422 and r.json()["error"]["code"] == "invalid"
    assert path.read_bytes() == before


def test_what_is_not_there(client, path, tmp_path):
    revision = _get(client, path)["revision"]
    for n in (0, 3, 10**30):
        assert _patch(client, path, n, revision, done=True).status_code == 404
    r = client.patch("/api/sessions/nope/actions/1", json={"revision": "x"})
    assert r.status_code == 404
    path.write_bytes(path.read_bytes() + b"\xff")
    assert _patch(client, path, done=True).status_code == 409
    copy = tmp_path / "transcripts" / "thoughts" / "2026-09" / path.name
    copy.parent.mkdir(parents=True)
    copy.write_bytes(path.read_bytes())
    assert _patch(client, path, revision=revision).json()["error"]["code"] == "duplicate_id"


def test_changed_just_before_writing(client, path, monkeypatch):
    revision, real = _get(client, path)["revision"], actions.edit

    def edit(item, **change):
        path.write_text(path.read_text() + "\nMore.\n")  # Obsidian doesn't know our lock
        return real(item, **change)

    monkeypatch.setattr(actions, "edit", edit)
    r = _patch(client, path, revision=revision, done=True)
    assert r.status_code == 409 and r.json()["error"]["code"] == "conflict"
    assert path.read_text().endswith("More.\n") and "- [ ] Fix" in path.read_text()


def test_a_link_stays_a_link(client, path):
    target = path.with_name("elsewhere.md")
    path.rename(target)
    path.symlink_to(target.name)
    assert _patch(client, path, done=True).status_code == 200
    assert path.is_symlink() and "- [x] Fix" in target.read_text()


def test_two_at_once(client, path):
    """With the same revision only one of them gets through."""
    revision = _get(client, path)["revision"]
    codes = []

    def tick(n):
        codes.append(_patch(client, path, n, revision, text=f"T{n}").status_code)

    threads = [threading.Thread(target=tick, args=(n,)) for n in (1, 2)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert sorted(codes) == [200, 409]


def test_needs_the_key(client, path):
    for method, url in (("GET", "/api/actions"), ("GET", "/api/decisions")):
        assert client.request(method, url, headers={"Authorization": ""}).status_code == 401
    url = f"/api/sessions/{path.stem}/actions/1"
    assert client.patch(url, json={}, headers={"Authorization": ""}).status_code == 401
