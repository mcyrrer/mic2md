import logging
import os
import re
import socket
import subprocess
import sys
import threading
import time
import webbrowser
from datetime import datetime
from types import SimpleNamespace

import httpx
import pytest
from fastapi.testclient import TestClient
from typer.testing import CliRunner

from mic2md import cli, index, llm, models
from mic2md.server import app as server
from mic2md.server import markdown, sessions
from mic2md.server.auth import Auth
from mic2md.server.recordings import RecordingDeps
from mic2md.writer import SessionType, raw_path, session_path, write_final

KEY = "0123456789abcdef" * 4
PORT = 8765
BASE = f"http://127.0.0.1:{PORT}"
BEARER = {"Authorization": f"Bearer {KEY}"}
OWN = {"Origin": BASE}


def _session(out, started, title="", kind=SessionType.meeting, raw="hello", polished=None, **kw):
    summary, notes = kw.pop("summary", None), kw.pop("notes", None)
    path = session_path(out, started, title, kind)
    path.parent.mkdir(parents=True, exist_ok=True)
    meta = {"date": started.isoformat(), "language": "en", "type": kind.value, "meeting": title}
    write_final(path, {**meta, **kw}, raw, polished, summary=summary, notes=notes)
    return path


@pytest.fixture(autouse=True)
def cache(tmp_path_factory, monkeypatch):
    """The search index, which the server builds when it starts."""
    monkeypatch.setenv("MIC2MD_CACHE_DIR", str(tmp_path_factory.mktemp("cache")))


@pytest.fixture
def out(tmp_path):
    folder = tmp_path / "out"
    folder.mkdir()
    _session(folder, datetime(2026, 9, 1, 10), "Old plan", tags="[release, q4-budget]")
    _session(folder, datetime(2026, 9, 2, 11), "Ideas", SessionType.thoughts, tags="[release]")
    return folder


@pytest.fixture
def static(tmp_path):
    folder = tmp_path / "static"
    (folder / "js").mkdir(parents=True)
    (folder / "index.html").write_text("<!doctype html><title>UI fixture</title>")
    (folder / "js" / "app.js").write_text("export {};")
    return folder


@pytest.fixture
def auth():
    return Auth(KEY)


def _client(out, auth, static, headers=None, **deps):
    deps.setdefault("check_llm", lambda *a, **k: None)
    devices = lambda refresh=False: [(0, "Built-in", True)]  # noqa: E731
    deps.setdefault("recording", RecordingDeps(list_devices=devices))
    app = server.create_app(out, port=PORT, deps=server.Deps(auth=auth, static_dir=static, **deps))

    # Stands in for the writing calls that come later.
    @app.post("/api/write")
    def write():
        return {"ok": True}

    @app.get("/api/crash")
    def crash():
        raise RuntimeError("secret detail")

    return TestClient(app, base_url=BASE, headers=headers, follow_redirects=False)


@pytest.fixture
def anonymous(out, auth, static):
    return _client(out, auth, static)


@pytest.fixture
def client(out, auth, static):
    return _client(out, auth, static, BEARER)


def _code(response):
    body = response.json()
    assert set(body) == {"error"} and set(body["error"]) == {"code", "message"}
    return response.status_code, body["error"]["code"]


# --- access ---


@pytest.mark.parametrize(
    "path",
    ["/api/status", "/api/sessions", "/api/sessions/x", "/api/tags", "/api/openapi.json"]
    + ["/api/devices", "/api/calendar/current", "/api/settings", "/api/jobs/x"]
    + ["/api/recordings/current", "/api/recordings/current/events"]
    + ["/api", "/api/", "/api/unknown", "/api/../api/sessions", "/%61pi/sessions"],
)
def test_api_needs_a_key(anonymous, path):
    r = anonymous.get(path)
    assert _code(r) == (401, "unauthorized")
    assert r.headers["www-authenticate"] == "Bearer"


def test_every_call_in_the_api_needs_a_key(anonymous, client, auth):
    """Also the ones that are added later."""
    paths = client.get("/api/openapi.json").json()["paths"]
    calls = [(method, path) for path, methods in paths.items() for method in methods]
    assert {("post", "/api/recordings"), ("post", "/api/import"), ("get", "/api/search")} < {*calls}
    assert len(calls) >= 25
    for method, path in calls:
        path = path.replace("{", "").replace("}", "")
        assert _code(anonymous.request(method, path)) == (401, "unauthorized"), path
        if method != "get":  # with the cookie alone, as another page could
            anonymous.cookies.set("mic2md_session", auth.cookie)
            assert _code(anonymous.request(method, path)) == (403, "forbidden"), path
            anonymous.cookies.clear()


def test_every_call_that_writes_has_a_size_limit(client):
    paths = client.get("/api/openapi.json").json()["paths"]
    calls = [(m, path) for path, methods in paths.items() for m in methods if m != "get"]
    assert len(calls) >= 10
    for method, path in calls:
        size = (2 if path == "/api/import" else 1) * 1024 * 1024
        path = path.replace("{", "").replace("}", "")
        r = client.request(method, path, content=b" " * (size + 1))
        assert _code(r) == (413, "too_large"), path


@pytest.mark.parametrize(
    "value",
    ["", "Bearer", "Bearer ", f"Bearer {KEY[:-1]}", f"Bearer {KEY}x", f"Basic {KEY}", KEY]
    + ["Bearer å".encode()],
)
def test_wrong_bearer(anonymous, auth, value):
    anonymous.cookies.set("mic2md_session", auth.cookie)  # a given key decides alone
    assert anonymous.get("/api/tags", headers={"Authorization": value}).status_code == 401


def test_bearer_scheme_is_case_insensitive(anonymous):
    r = anonymous.get("/api/tags", headers={"Authorization": f"bearer {KEY}"})
    assert r.status_code == 200


def test_unknown_api_path_and_method(client):
    assert _code(client.get("/api/unknown")) == (404, "not_found")
    assert _code(client.post("/api/unknown")) == (404, "not_found")
    assert _code(client.get("/api/status/")) == (404, "not_found")
    assert _code(client.post("/api/sessions")) == (405, "method_not_allowed")


@pytest.mark.parametrize(
    "host",
    ["evil.example", "evil.example:8765", "127.0.0.1", "localhost", "127.0.0.1:8766", ""]
    + ["127.0.0.1:8765.evil.example", "[::1]:8765", "0.0.0.0:8765", "x@127.0.0.1:8765"],
)
@pytest.mark.parametrize("path", ["/", "/login", "/api/sessions"])
def test_foreign_host_is_refused(client, host, path):
    assert _code(client.get(path, headers={"Host": host})) == (403, "forbidden")


def test_both_local_names_work(client):
    assert client.get("/api/tags", headers={"Host": "localhost:8765"}).status_code == 200
    assert client.get("/api/tags", headers={"Host": "LOCALHOST:8765"}).status_code == 200


@pytest.mark.parametrize(
    "origin",
    ["null", "", "https://evil.example", "http://127.0.0.1", "http://127.0.0.1:3000"]
    + ["https://127.0.0.1:8765", "http://localhost:8765", "http://127.0.0.1:8765.evil.example"],
)
@pytest.mark.parametrize("path", ["/", "/api/sessions"])
def test_foreign_origin_is_refused_even_with_the_key(client, origin, path):
    r = client.get(path, headers={"Origin": origin})
    assert _code(r) == (403, "forbidden")
    assert not [h for h in r.headers if h.startswith("access-control")]
    assert client.options(path, headers={"Origin": origin}).status_code == 403


@pytest.mark.parametrize("site", ["cross-site", "same-site", "Same-Site"])
def test_browser_requests_from_other_pages_are_refused(client, site):
    assert _code(client.get("/api/tags", headers={"Sec-Fetch-Site": site})) == (403, "forbidden")
    # A link to the page itself is fine, and holds no data.
    assert client.get("/", headers={"Sec-Fetch-Site": site}).status_code == 200


def test_browser_requests_from_our_own_page_are_fine(client):
    for site in ("same-origin", "none"):
        assert client.get("/api/tags", headers={"Sec-Fetch-Site": site}).status_code == 200


def test_own_origin_is_fine(client):
    assert client.get("/api/sessions", headers=OWN).status_code == 200


def test_login_works_once(anonymous, auth, out):
    code = auth.new_code()
    r = anonymous.get("/login", params={"code": code})
    assert r.status_code == 303 and r.headers["location"] == "/"
    cookie = r.headers["set-cookie"]
    assert "HttpOnly" in cookie and "SameSite=strict" in cookie and "Path=/" in cookie
    assert KEY not in cookie and "Domain" not in cookie
    assert r.headers["cache-control"] == "no-store"
    assert anonymous.get("/api/sessions").status_code == 200

    anonymous.cookies.clear()
    again = anonymous.get("/login", params={"code": code})
    assert again.status_code == 403 and "set-cookie" not in again.headers
    assert code not in again.text


@pytest.mark.parametrize("query", ["", "?code=", "?code=wrong", "?code=%C3%A5", "?code=a&code=b"])
def test_wrong_code_sets_no_cookie_and_leaves_the_real_one(anonymous, auth, query):
    code = auth.new_code()
    r = anonymous.get("/login" + query)
    assert r.status_code == 403 and "set-cookie" not in r.headers
    assert auth.redeem(code)


def test_codes_expire_and_are_random(auth, monkeypatch):
    first, second = auth.new_code(), auth.new_code()
    assert first != second and len(first) >= 43
    now = time.monotonic()
    monkeypatch.setattr("mic2md.server.auth.time.monotonic", lambda: now + 61)
    assert not auth.redeem(first)


def test_cookie_follows_the_key(auth):
    before = auth.cookie
    assert before == auth.cookie
    auth.key = "f" * 64
    assert auth.cookie != before
    assert not auth.cookie_ok("") and not auth.cookie_ok(KEY)
    with pytest.raises(ValueError):
        Auth("")


def test_cookie_dies_with_the_server(auth):
    restarted = Auth(KEY)
    assert not restarted.cookie_ok(auth.cookie)


def test_login_code_needs_the_key_itself(anonymous, client, auth):
    r = client.post("/api/login-code")
    assert r.status_code == 201 and auth.redeem(r.json()["code"])
    assert client.post("/api/login-code?ttl=301").status_code == 422
    assert anonymous.post("/api/login-code").status_code == 401
    anonymous.cookies.set("mic2md_session", auth.cookie)
    r = anonymous.post("/api/login-code", headers={"X-Mic2md": "1"})
    assert _code(r) == (403, "forbidden")


def test_proof_is_no_signing_oracle(anonymous, auth):
    nonce = "ab" * 32
    r = anonymous.get("/identify", params={"nonce": nonce})
    assert r.status_code == 200 and r.json() == {"proof": auth.proof(PORT, nonce)}
    proof = r.json()["proof"]
    assert auth.proof_ok(proof, PORT, nonce)
    assert not auth.proof_ok(proof, PORT + 1, nonce)  # relayed from another port
    assert not auth.proof_ok(proof, PORT, "cd" * 32)  # replayed
    assert not auth.cookie_ok(proof) and not auth.bearer_ok(f"Bearer {proof}")
    for bad in ("", "x" * 64, "AB" * 32, nonce + "a", nonce + "\n", nonce[:-1], auth._start + "\0"):
        assert anonymous.get("/identify", params={"nonce": bad}).status_code == 422
    for headers in ({"Host": "evil.example"}, {"Origin": "null"}):
        r = anonymous.get("/identify", params={"nonce": nonce}, headers=headers)
        assert r.status_code == 403


def test_cookie_writes_need_the_header(anonymous, auth):
    anonymous.cookies.set("mic2md_session", auth.cookie)
    assert _code(anonymous.post("/api/write")) == (403, "forbidden")
    assert anonymous.post("/api/write", headers={"X-Mic2md": "0"}).status_code == 403
    assert anonymous.post("/api/write", headers={"X-Mic2md": "1"}).status_code == 200
    anonymous.cookies.clear()
    assert anonymous.post("/api/write", headers={"X-Mic2md": "1"}).status_code == 401
    assert anonymous.post("/api/write", headers=BEARER).status_code == 200


def test_headers_on_every_answer(client, anonymous):
    csp = (
        "default-src 'none'; script-src 'self'; style-src 'self'; font-src 'self'; "
        "img-src 'self' data:; connect-src 'self'; base-uri 'none'; form-action 'self'; "
        "frame-ancestors 'none'"
    )
    answers = [client.get(p) for p in ("/", "/js/app.js", "/nope", "/api/status", "/api/crash")]
    answers += [anonymous.get("/api/status"), client.get("/", headers={"Host": "x"})]
    for r in answers:
        assert r.headers["content-security-policy"] == csp
        assert r.headers["x-content-type-options"] == "nosniff"
        assert r.headers["referrer-policy"] == "no-referrer"
        assert r.headers["cross-origin-resource-policy"] == "same-origin"
    assert {r.headers["cache-control"] for r in answers[3:6]} == {"no-store"}


def test_crash_gives_no_details(client, caplog):
    with caplog.at_level(logging.ERROR):
        r = client.get("/api/crash?q=private")
    assert _code(r) == (500, "internal")
    assert "secret detail" not in r.text
    assert "/api/crash" in caplog.text and "private" not in caplog.text


def test_validation_error_has_our_shape_and_no_input(client):
    for query in ("limit=<b>x</b>", "limit=0", "limit=99999", "offset=-1", "type=<b>x</b>"):
        r = client.get(f"/api/sessions?{query}")
        assert _code(r) == (422, "invalid")
        assert "<b>" not in r.text and query.split("=")[0] in r.json()["error"]["message"]


def test_openapi_and_no_docs_pages(client):
    spec = client.get("/api/openapi.json").json()
    assert {"/api/status", "/api/sessions", "/api/sessions/{session_id}"} <= set(spec["paths"])
    assert "HTTPValidationError" not in str(spec)
    documented = spec["paths"]["/api/sessions/{session_id}"]["get"]["responses"]
    assert {"200", "401", "403", "404", "409", "422", "500"} <= set(documented)
    assert "HTTPBearer" in spec["components"]["securitySchemes"]
    for path in ("/docs", "/redoc", "/openapi.json"):
        assert client.get(path).status_code == 404


# --- static files ---


def test_static_files_need_no_login(anonymous):
    assert "UI fixture" in anonymous.get("/").text
    js = anonymous.get("/js/app.js")
    assert js.headers["content-type"].startswith("text/javascript")
    assert js.headers["cache-control"] == "no-cache"
    assert _code(anonymous.post("/")) == (405, "method_not_allowed")


def test_static_files_stay_in_their_folder(anonymous, static):
    (static.parent / "secret.txt").write_text("secret")
    for path in ("/../secret.txt", "/%2e%2e/secret.txt", "/..%2fsecret.txt", "/js/%2e%2e/%2e%2e/"):
        r = anonymous.get(path + ("secret.txt" if path.endswith("/") else ""))
        assert r.status_code == 404 and "secret" not in r.text, path
    assert anonymous.get("/%00").status_code == 404
    assert anonymous.get(f"//{static.parent}/secret.txt").status_code == 404


def test_missing_ui_says_so(out, auth, tmp_path):
    client = _client(out, auth, tmp_path / "none")
    r = client.get("/")
    assert r.status_code == 503 and "index.html" in r.text
    assert str(tmp_path) not in r.text
    assert client.get("/api/tags", headers=BEARER).status_code == 200


# --- status ---


def test_status(client, out):
    path = models.cache_dir() / models.get_spec("en").local_file
    path.touch()
    body = client.get("/api/status").json()
    assert body.pop("version")
    assert body == {
        "output_dir": str(out),
        "backend": "ollama",
        "model": llm.DEFAULT_MODEL,
        "cloud": False,
        "llm_ok": True,
        "llm_code": "",
        "llm_message": "",
        "recording": False,
        "problems": [],
        "unsaved": [],
        "llm_url": "http://localhost:11434",
    }


def test_status_reports_a_failed_check_and_remembers_it(out, auth, static):
    calls = []

    def check(url, model, timeout, backend):
        calls.append((model, timeout, backend))
        raise llm.LLMError("Ollama model `x` is not installed. Run ollama pull x")

    client = _client(out, auth, static, BEARER, backend="claude", model="opus", check_llm=check)
    for _ in range(3):
        body = client.get("/api/status").json()
        assert body["cloud"] and not body["llm_ok"] and "not installed" in body["llm_message"]
        assert body["llm_code"] == "llm_model_missing"
    assert calls == [("opus", 1.0, "claude")]


def test_llm_status_does_not_wait_for_a_slow_check():
    release, calls = threading.Event(), []

    def check(subject):
        calls.append(1)
        release.wait(10)

    status = server.LlmStatus(check, wait=0.05)
    began = time.monotonic()
    assert status.get()[0] is False and status.get()[0] is False
    assert time.monotonic() - began < 2 and len(calls) == 1
    release.set()
    for _ in range(100):
        if status.get()[0]:
            break
    assert status.get()[0] and len(calls) == 1


def test_llm_status_survives_an_unexpected_error():
    def check(subject):
        raise ValueError("odd")

    ok, problem = server.LlmStatus(check).get()
    assert not ok and problem.code == "llm_failed"
    assert problem.message == "The LLM check failed (ValueError)."


# --- the list ---


def test_list_is_newest_first(client):
    body = client.get("/api/sessions").json()
    assert body["total"] == 2
    assert [i["title"] for i in body["items"]] == ["Ideas", "Old plan"]
    item = body["items"][1]
    assert item["id"] == "2026-09-01T10-00-00-old-plan"
    assert item["type"] == "meeting" and item["tags"] == ["release", "q4-budget"]
    assert datetime.fromisoformat(item["started"]).tzinfo is not None


def test_list_fields(out, client):
    _session(
        out,
        datetime(2026, 9, 5, 9),
        "Full",
        polished="Text",
        summary="S",
        duration="01:02:03",
        participants="Anna Berg, Erik Lund",
        llm_model="qwen",
        failed="summary, polish, bogus",
    )
    item = client.get("/api/sessions?limit=1").json()["items"][0]
    assert item["duration"] == 3723 and item["participants"] == ["Anna Berg", "Erik Lund"]
    assert item["polished"] and item["has_summary"] and item["open_actions"] == 0
    assert item["failed_steps"] == ["summary", "polish"]


def test_has_summary_with_long_front_matter(out, client):
    people = ", ".join(f"Person Number {i}" for i in range(500))
    _session(out, datetime(2026, 9, 5, 9), "Big", summary="S", participants=people)
    item = client.get("/api/sessions?limit=1").json()["items"][0]
    assert item["title"] == "Big" and item["has_summary"] and len(item["participants"]) == 500


def test_list_filters_and_pages(client):
    def titles(query):
        body = client.get("/api/sessions?" + query).json()
        return body["total"], [i["title"] for i in body["items"]]

    assert titles("type=thoughts") == (1, ["Ideas"])
    assert titles("tag=q4-budget") == (1, ["Old plan"])
    assert titles("tag=%23Q4 Budget") == (1, ["Old plan"])
    assert titles("tag=nope") == titles("tag=!!") == (0, [])
    assert titles("limit=1&offset=1") == (2, ["Old plan"])
    assert titles("offset=9") == (2, [])


def test_empty_folder(tmp_path, auth, static):
    client = _client(tmp_path / "gone", auth, static, BEARER)
    assert client.get("/api/sessions").json() == {"total": 0, "items": []}
    assert client.get("/api/tags").json() == {"items": []}


def test_changes_by_other_programs_show_at_once(out, client):
    client.get("/api/sessions")
    path = next(out.rglob("*ideas.md"))
    path.write_text(path.read_text().replace("meeting: Ideas", "meeting: Better ideas"))
    assert client.get("/api/sessions").json()["items"][0]["title"] == "Better ideas"
    path.unlink()
    assert client.get("/api/sessions").json()["total"] == 1


def test_unchanged_files_are_not_read_again(out, monkeypatch):
    store = sessions.SessionStore(out)
    first = store.items()
    monkeypatch.setattr(sessions, "_describe", lambda *a: pytest.fail("read again"))
    assert store.items() == first


def test_list_agrees_with_index(out):
    old = out / "transcripts" / "2026-08"
    old.mkdir()
    (old / "2026-08-01T08-00-00.md").write_text("no front matter\n")
    (out / "transcripts" / "2026-99-01T08-00-00.md").write_text("impossible date\n")
    (out / "transcripts" / "notes.md").write_text("not a session\n")
    listed = [i.id for i in sessions.SessionStore(out).items()]
    assert listed == [e.path.stem for e in index.collect(out)]
    assert sessions.SessionStore(out).tag_counts() == index.tag_counts(out)


def test_same_id_twice_is_marked_and_not_guessed(out, client):
    path = next(out.rglob("*ideas.md"))
    old = out / "transcripts" / "2026-09"
    old.mkdir()
    copy = old / path.name
    copy.write_text(path.read_text().replace("meeting: Ideas", "meeting: Old copy"))
    items = client.get("/api/sessions").json()["items"]
    assert {i["title"]: i["duplicate"] for i in items} == {
        "Ideas": True,
        "Old copy": True,
        "Old plan": False,
    }
    r = client.get(f"/api/sessions/{path.stem}")
    assert _code(r) == (409, "duplicate_id") and "rename" in r.json()["error"]["message"]
    index.migrate_flat(out)  # reindex leaves both, so the message can't recommend it
    assert client.get(f"/api/sessions/{path.stem}").status_code == 409

    copy = next(p for p in out.rglob(path.name) if "Old copy" in p.read_text())
    copy.rename(copy.with_name("2026-09-02T11-00-01-ideas.md"))
    assert client.get(f"/api/sessions/{path.stem}").json()["duplicate"] is False
    assert not any(i["duplicate"] for i in client.get("/api/sessions").json()["items"])


def test_original_is_not_a_session(out, client):
    path = next(out.rglob("*ideas.md"))
    raw_path(path).write_text("raw")
    assert client.get("/api/sessions").json()["total"] == 2
    assert client.get(f"/api/sessions/{path.stem}.raw").status_code == 404


@pytest.mark.parametrize("digits", [4, 4299, 5000])
def test_absurd_times_do_not_hide_the_list(out, client, digits):
    long = "9" * digits + ":00:00"
    path = _session(out, datetime(2026, 9, 5, 9), "Odd", duration=long, raw=f"[{long}] hi")
    items = client.get("/api/sessions").json()["items"]
    assert [i["title"] for i in items] == ["Odd", "Ideas", "Old plan"]
    assert items[0]["duration"] is None
    s = client.get(f"/api/sessions/{path.stem}").json()
    assert s["original"][0] == {"at": None, "text": f"[{long}] hi", "uncertain": []}


def test_one_odd_file_is_listed_by_name(out, client, monkeypatch):
    describe = sessions._describe

    def fail(path, text):
        if "Ideas" in text:
            raise RecursionError
        return describe(path, text)

    monkeypatch.setattr(sessions, "_describe", fail)
    items = client.get("/api/sessions").json()["items"]
    assert [(i["id"], i["title"]) for i in items] == [
        ("2026-09-02T11-00-00-ideas", ""),
        ("2026-09-01T10-00-00-old-plan", "Old plan"),
    ]


def test_change_with_the_old_time_and_size_is_seen(out, client):
    client.get("/api/sessions")
    path = next(out.rglob("*ideas.md"))
    info = path.stat()
    path.write_text(path.read_text().replace("meeting: Ideas", "meeting: Other"))
    os.utime(path, ns=(info.st_atime_ns, info.st_mtime_ns))
    assert path.stat().st_size == info.st_size
    assert client.get("/api/sessions").json()["items"][0]["title"] == "Other"


def test_empty_filters_mean_no_filter(client):
    assert client.get("/api/sessions?type=&tag=").json()["total"] == 2


# --- sensitive sessions ---


def test_sensitive_session_is_neutral_except_in_detail(out, client):
    path = _session(
        out,
        datetime(2026, 9, 9, 9),
        "Layoffs",
        tags="[secret]",
        sensitive="true",
        participants="Eva Ek",
    )
    r = client.get("/api/sessions")
    item = r.json()["items"][0]
    assert item["sensitive"] and item["title"] == "" and item["tags"] == []
    assert item["participants"] == [] and "Eva" not in r.text
    assert client.get("/api/sessions?tag=secret").json()["total"] == 0
    assert client.get("/api/tags?q=secret").json() == {"items": []}
    detail = client.get(f"/api/sessions/{path.stem}").json()
    assert detail["participants"] == ["Eva Ek"]
    assert detail["title"] == "Layoffs" and detail["tags"] == ["secret"] and detail["sensitive"]


# --- one session ---


def test_polished_session(out, client):
    path = _session(
        out,
        datetime(2026, 9, 5, 9),
        "Full",
        polished="# Plan\n\nThe **text**.",
        summary="## Decisions\n\n- One",
        notes=["[00:00:05] remember this", "no time"],
        tags="[mine, other]",
        user_tags="[mine]",
        llm_model="qwen",
        summary_model="opus (claude -p)",
        whisper_model="base.en",
    )
    raw_path(path).write_text("[00:00:01] Hello Åsa(?) and Åsa(?)\n\n[01:00:02] bye now(?).\n")
    s = client.get(f"/api/sessions/{path.stem}").json()
    assert s["body_markdown"] == "# Plan\n\nThe **text**."
    assert s["body_html"] == "<h1>Plan</h1>\n<p>The <strong>text</strong>.</p>\n"
    assert s["summary"] == "## Decisions\n\n- One" and "<li>One</li>" in s["summary_html"]
    assert s["notes"] == [
        {"at": 5, "text": "remember this"},
        {"at": None, "text": "no time"},
    ]
    assert s["original"] == [
        {"at": 1, "text": "Hello Åsa and Åsa", "uncertain": ["Åsa"]},
        {"at": 3602, "text": "bye now.", "uncertain": ["now"]},
    ]
    assert s["user_tags"] == ["mine"] and s["actions"] == s["decisions"] == []
    assert (s["llm_model"], s["summary_model"]) == ("qwen", "opus (claude -p)")
    assert s["whisper_model"] == "base.en" and s["job"] is None


def test_never_polished_session_is_its_own_original(out, client):
    raw = "[00:00:01] Hello there(?)\n\n[00:00:04] NOTE: typed\n\n[00:00:09] Bye"
    path = _session(out, datetime(2026, 9, 5, 9), raw=raw)
    s = client.get(f"/api/sessions/{path.stem}").json()
    assert [(line["at"], line["text"]) for line in s["original"]] == [
        (1, "Hello there"),
        (9, "Bye"),
    ]
    assert s["notes"] == [{"at": 4, "text": "typed"}]
    assert "# Transcript" not in s["body_markdown"] and s["summary_html"] is None


def test_polished_without_original_has_none(out, client):
    path = _session(out, datetime(2026, 9, 5, 9), polished="Text", llm_model="qwen")
    assert client.get(f"/api/sessions/{path.stem}").json()["original"] is None


def test_never_polished_session_with_another_original_shows_its_own_text(out, client):
    path = _session(out, datetime(2026, 9, 5, 9), raw="[00:00:01] corrected")
    raw_path(path).write_text("[00:00:01] before")
    s = client.get(f"/api/sessions/{path.stem}").json()
    assert [line["text"] for line in s["original"]] == ["corrected"]


def test_original_that_is_no_file_is_ignored(out, client):
    path = _session(out, datetime(2026, 9, 5, 9), polished="Text", llm_model="qwen")
    os.mkfifo(raw_path(path))
    done = []
    thread = threading.Thread(
        target=lambda: done.append(client.get(f"/api/sessions/{path.stem}")), daemon=True
    )
    thread.start()
    thread.join(5)
    assert done and done[0].json()["original"] is None


def test_old_file_with_raw_section(out, client):
    body = (
        "# Title\n\nPolished.\n\n<details>\n<summary>Raw transcript</summary>\n\n"
        "raw words\n\n</details>"
    )
    path = _session(out, datetime(2026, 9, 5, 9), polished=body, llm_model="qwen")
    path.write_text(path.read_text().replace("<details >", "<details>"))
    s = client.get(f"/api/sessions/{path.stem}").json()
    assert s["body_markdown"] == "# Title\n\nPolished."
    assert [line["text"] for line in s["original"]] == ["raw words"]


def test_revision_follows_the_bytes(out, client):
    path = next(out.rglob("*ideas.md"))
    url = f"/api/sessions/{path.stem}"
    first = client.get(url).json()["revision"]
    assert client.get(url).json()["revision"] == first
    path.write_bytes(path.read_bytes().replace(b"\n", b"\r\n"))
    crlf = client.get(url).json()
    assert crlf["revision"] != first and crlf["title"] == "Ideas"


@pytest.mark.parametrize(
    "session_id",
    ["../index", "..%2F..%2Findex", "%2e%2e%2findex", "%2Fetc%2Fpasswd", "index", "x%00"]
    + ["2026-09-01T10-00-00-*", "2026-09-01T10-00-00-old-plan.md", "2026-09-01T10-00-00%0A"]
    + ["..%2Fmeeting%2F2026-09%2F2026-09-01T10-00-00-old-plan", "%FF", "2026-99-99T10-00-00"],
)
def test_other_ids_are_not_found(out, client, session_id):
    (out / "index.md").write_text("# secret\n")
    (out / "transcripts" / "2026-99-99T10-00-00.md").write_text("x")
    r = client.get(f"/api/sessions/{session_id}")
    assert _code(r) == (404, "not_found") and "secret" not in r.text


def test_symlink_out_of_the_folder_is_neither_listed_nor_read(out, client, tmp_path):
    (tmp_path / "private.md").write_text("---\nmeeting: Private\n---\nx")
    link = out / "transcripts" / "2026-09-07T10-00-00.md"
    link.symlink_to(tmp_path / "private.md")
    assert client.get("/api/sessions").json()["total"] == 2
    assert client.get(f"/api/sessions/{link.stem}").status_code == 404
    path = next(out.rglob("*ideas.md"))
    raw_path(path).symlink_to(tmp_path / "private.md")
    assert "Private" not in client.get(f"/api/sessions/{path.stem}").text


@pytest.mark.parametrize(
    "content",
    [
        b"",
        b"\xff\xfe\x00broken",
        b"---\nmeeting: Never closed\ntags: [a",
        b"no front matter, just text",
        b"---\ndate: yesterday\nduration: long\ntype: party\ntags: ][\nfailed: ,,\n---\n",
        b"---\nmeeting: M\xf6te\n---\n\n<!-- mic2md:summary -->\nnever closed",
        b"---\ndate: 0001-01-01\n---\ntext",
        b"---\r\nmeeting: Windows\r\n---\r\n\r\n[00:00:01] Hi\r\n",
    ],
)
def test_broken_files_do_not_fail(out, client, content):
    path = out / "transcripts" / "2026-09-08T10-00-00.md"
    path.write_bytes(content)
    raw_path(path).write_bytes(b"\xff raw")
    assert client.get("/api/sessions").json()["total"] == 3
    r = client.get(f"/api/sessions/{path.stem}")
    assert r.status_code == 200
    if content.startswith(b"---\r"):
        assert r.json()["original"] == [{"at": 1, "text": "Hi", "uncertain": []}]
    elif not r.json()["body_markdown"]:
        assert r.json()["original"] == [{"at": None, "text": "\ufffd raw", "uncertain": []}]
    assert client.get("/api/tags").status_code == 200


def test_unreadable_file(out, client, monkeypatch):
    path = next(out.rglob("*ideas.md"))
    read = type(path).read_bytes

    def fail(self):
        if self.name == path.name:
            raise PermissionError(13, "Permission denied", str(self))
        return read(self)

    monkeypatch.setattr(type(path), "read_bytes", fail)
    body = client.get("/api/sessions").json()
    assert body["total"] == 2 and body["items"][0]["title"] == ""
    r = client.get(f"/api/sessions/{path.stem}")
    assert _code(r) == (500, "internal") and str(out) not in r.text


def test_reading_changes_nothing(out, client):
    before = {p: (p.stat().st_mtime_ns, p.read_bytes()) for p in out.rglob("*") if p.is_file()}
    for i in client.get("/api/sessions").json()["items"]:
        client.get(f"/api/sessions/{i['id']}")
    after = {p: (p.stat().st_mtime_ns, p.read_bytes()) for p in out.rglob("*") if p.is_file()}
    assert before == after


# --- tags ---


def test_tags(out, client):
    _session(out, datetime(2026, 9, 6, 9), "A", tags="[pre-release, hiring]")
    _session(out, datetime(2026, 9, 6, 10), "B", tags="[pre-release]")
    _session(out, datetime(2026, 9, 6, 11), "C", tags="[pre-release]")

    def tags(query=""):
        return [(i["tag"], i["count"]) for i in client.get("/api/tags?" + query).json()["items"]]

    assert tags() == [("pre-release", 3), ("release", 2), ("hiring", 1), ("q4-budget", 1)]
    assert tags("q=rel") == [("release", 2), ("pre-release", 3)]  # prefix first
    assert tags("q=%23Q4 b") == [("q4-budget", 1)]
    _session(out, datetime(2026, 9, 6, 12), "D", tags="[ärende, zon, A\u030are, öppet]")
    assert tags("limit=20")[2:] == [
        (t, 1) for t in ("hiring", "q4-budget", "zon", "åre", "ärende", "öppet")
    ]
    assert tags("q=å") == tags("q=A%CC%8A") == [("åre", 1)]
    assert index.tag_counts(out) == tags("limit=20")
    assert tags("q=zzz") == [] and len(tags("limit=2")) == 2


# --- Markdown ---


@pytest.mark.parametrize(
    "text",
    [
        "<script>alert(1)</script>",
        "hi <img src=x onerror=alert(1)>",
        "<svg/onload=alert(1)>",
        "[a](javascript:alert(1))",
        "[a](JaVaScRiPt:alert(1))",
        "[a](java\nscript:alert(1))",
        "[a](&#106;avascript:alert(1))",
        "[a](<javascript:alert(1)>)",
        "[a]( \x01javascript:alert(1))",
        "[a](vbscript:x)",
        "[a](data:text/html;base64,PHNjcmlwdD4=)",
        "[a](file:///etc/passwd)",
        "[a](//evil.example/x)",
        "[a](/api/sessions)",
        "[a](obsidian://open)",
        "<javascript:alert(1)>",
        "[a][r]\n\n[r]: javascript:alert(1)",
        "![x](https://evil.example/pixel.png)",
        "![x](data:image/png;base64,AAAA)",
        "![x][r]\n\n[r]: https://evil.example/p.png",
        "```<script>\nx\n```",
        "|a|\n|-|\n|<script>x</script>|",
        "<!-- mic2md:x --><iframe src=x>",
    ],
)
def test_hostile_markdown_is_harmless(text):
    html = markdown.render(text)
    tags = re.findall(r"<\s*/?\s*([a-zA-Z!][^\s>/]*)", html)
    assert set(tags) <= {"p", "a", "pre", "code", "table", "thead", "tbody", "tr", "th", "td", "br"}
    for href in re.findall(r'href="([^"]*)"', html):
        assert href.startswith("https://evil.example/")  # an image can at most become a link
    assert not re.search(r"<[^>]*\s(on\w+|src|style)=", html)


def test_attribute_values_cannot_break_out():
    html = markdown.render('[a](https://x.example/"onclick="y \'t"><script>\')')
    assert "<script" not in html and '"onclick="' not in html
    html = markdown.render("[a](https://x.example '\"><script>')")
    assert "<script" not in html


def test_allowed_markdown():
    assert 'href="https://x.example"' in markdown.render("[a](https://x.example)")
    assert 'href="mailto:a@b.se"' in markdown.render("[a](mailto:a@b.se)")
    assert 'href="#t=5"' in markdown.render("[a](#t=5)")
    assert "<td>1</td>" in markdown.render("|a|\n|-|\n|1|")


def test_table_alignment_uses_classes():
    html = markdown.render("|a|b|c|d|\n|:-|:-:|-:|-|\n|1|2|3|4|")
    assert "style" not in html and "<td>4</td>" in html
    for side, cell in (("left", 1), ("center", 2), ("right", 3)):
        assert f'<td class="ta-{side}">{cell}</td>' in html


def test_deep_nesting_does_not_crash():
    markdown.render(">" * 5000 + " x")
    markdown.render("[" * 5000 + "x" + "](y)" * 5000)


# --- the command, and a real server ---


def test_help_does_not_import_the_server():
    code = (
        "import sys\nfrom typer.testing import CliRunner\nfrom mic2md import cli\n"
        "r = CliRunner().invoke(cli.app, sys.argv[1:])\nassert r.exit_code == 0, r.output\n"
        "assert not {'fastapi', 'uvicorn', 'mic2md.server'} & set(sys.modules)\n"
    )
    for args in (["--help"], ["web", "--help"]):
        subprocess.run([sys.executable, "-c", code, *args], check=True)


def test_cli_missing_folder(tmp_path):
    result = CliRunner().invoke(cli.app, ["web", "-o", str(tmp_path / "nope")])
    assert result.exit_code == 1 and "No such folder:" in result.output
    assert not (tmp_path / "nope").exists()  # it may be misspelled


def test_cli_makes_the_default_folder_at_the_first_start(tmp_path, monkeypatch):
    folder = tmp_path / "Documents" / "mic2md"
    monkeypatch.setattr(cli, "DEFAULT_OUTPUT_DIR", folder)
    monkeypatch.setattr(server, "make_server", lambda app: SimpleNamespace(run=lambda sockets: 0))
    result = CliRunner().invoke(cli.app, ["web", "-o", str(folder), "-p", "0", "--no-open"])
    assert result.exit_code == 0 and folder.is_dir()


def test_cli_without_the_web_packages(out, monkeypatch):
    monkeypatch.setitem(sys.modules, "mic2md.server.app", None)
    monkeypatch.delattr("mic2md.server.app")
    result = CliRunner().invoke(cli.app, ["web", "-o", str(out)])
    assert result.exit_code == 1 and "not complete" in result.output


def test_cli_when_the_browser_does_not_open(out, tmp_path, monkeypatch):
    def broken(url):
        raise webbrowser.Error("could not locate runnable browser")

    printed = threading.Event()
    monkeypatch.setattr("webbrowser.open", broken)
    say = cli.console.print
    monkeypatch.setattr(
        cli.console, "print", lambda *a, **k: (say(*a, **k), "Sign in" in str(a) and printed.set())
    )
    fake = SimpleNamespace(run=lambda sockets: printed.wait(5))
    monkeypatch.setattr(server, "make_server", lambda app: fake)
    result = CliRunner().invoke(cli.app, ["web", "-o", str(out), "-p", "0"])
    assert result.exit_code == 0 and "/login?code=" in result.output


def test_cli_port_in_use(out, tmp_path, monkeypatch):
    monkeypatch.setenv("MIC2MD_CONFIG_DIR", str(tmp_path / "config"))
    with server.bind(0) as taken:
        port = taken.getsockname()[1]
        result = CliRunner().invoke(cli.app, ["web", "-o", str(out), "--port", str(port)])
    assert result.exit_code == 1 and "another program uses it" in result.output
    assert "--port" in result.output


def test_cli_bad_key_file(out, tmp_path, monkeypatch):
    monkeypatch.setenv("MIC2MD_CONFIG_DIR", str(tmp_path))
    (tmp_path / "api-key").write_text("")
    result = CliRunner().invoke(cli.app, ["w", "-o", str(out), "--no-open"])
    assert result.exit_code == 1 and "No API key" in result.output


def test_cli_opens_the_browser_and_takes_llm_options(out, tmp_path, monkeypatch):
    monkeypatch.setenv("MIC2MD_CONFIG_DIR", str(tmp_path / "config"))
    opened, seen = [], []
    monkeypatch.setattr("webbrowser.open", lambda url: opened.append(url) or True)

    class Fake:
        def run(self, sockets):
            for _ in range(100):  # the browser is opened in the background
                if opened:
                    break
                time.sleep(0.05)
            assert sockets[0].getsockname()[0] == "127.0.0.1"
            raise KeyboardInterrupt

    create = server.create_app
    monkeypatch.setattr(
        server, "create_app", lambda *a, **k: seen.append(k["deps"]) or create(*a, **k)
    )
    monkeypatch.setattr(server, "make_server", lambda app: Fake())
    before = ["-b", "claude", "-m", "base.en", "--silence-ms", "500"]
    args = [*before, "web", "-o", str(out), "-p", "0", "--no-keep-raw"]
    result = CliRunner().invoke(cli.app, args)
    assert result.exit_code == 0, result.output
    assert re.fullmatch(r"http://127\.0\.0\.1:\d+/login\?code=\S{43,}", opened[0])
    code = opened[0].split("=")[1]
    assert code not in result.output  # only the browser gets it
    assert seen[0].auth.redeem(code)
    cfg = seen[0].llm_config()
    assert (cfg.backend, cfg.model) == ("claude", "sonnet")
    config = seen[0].recording_config("en")
    assert (config.model_size, config.silence_ms, config.keep_raw) == ("base.en", 500, False)


def _raw_request(port, head):
    with socket.create_connection(("127.0.0.1", port), timeout=5) as s:
        s.sendall(head.replace("\n", "\r\n").encode() + b"\r\n\r\n")
        return s.makefile("rb").readline().decode()


def test_real_server(out, tmp_path):
    """The command as a user runs it: sign in, read, refuse, stop with Ctrl+C."""
    env = {
        **os.environ,
        "MIC2MD_CONFIG_DIR": str(tmp_path / "config"),
        "OLLAMA_HOST": "http://127.0.0.1:1",
    }
    args = ["web", "-o", str(out), "--port", "0", "--no-open"]
    process = subprocess.Popen(
        [sys.executable, "-m", "mic2md.cli", *args],
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    try:
        lines = []
        while not lines or "/login?code=" not in lines[-1]:
            line = process.stderr.readline()
            assert line, "".join(lines)
            lines.append(line)
        login = lines[-1].split()[-1]
        port = httpx.URL(login).port
        with httpx.Client(base_url=f"http://127.0.0.1:{port}", trust_env=False) as browser:
            assert browser.get("/api/sessions").status_code == 401
            assert browser.get(login).status_code == 303
            r = browser.get("/api/sessions")
            assert r.json()["total"] == 2 and "server" not in r.headers
            assert browser.get("/api/status").json()["llm_ok"] is False
        key = (tmp_path / "config" / "api-key").read_text().strip()
        r = httpx.get(
            f"http://127.0.0.1:{port}/api/tags",
            headers={"Authorization": f"Bearer {key}"},
            trust_env=False,
        )
        assert r.status_code == 200
        good = f"Host: 127.0.0.1:{port}\nAuthorization: Bearer {key}"
        assert " 200 " in _raw_request(port, f"GET /api/tags HTTP/1.1\n{good}")
        assert " 404 " in _raw_request(port, f"GET /api/sessions/../../x HTTP/1.1\n{good}")
        assert " 403 " in _raw_request(port, "GET / HTTP/1.1\nHost: evil.example")
        for hosts in ("", f"Host: 127.0.0.1:{port}\nHost: evil.example"):
            assert " 40" in _raw_request(port, f"GET / HTTP/1.1\n{hosts}".strip())
        process.send_signal(2)
        stdout, stderr = process.communicate(timeout=10)
    finally:
        process.kill()
    assert process.returncode == 0 and stdout == ""
    assert "Traceback" not in stderr and "/login" not in stderr and key not in "".join(lines)
