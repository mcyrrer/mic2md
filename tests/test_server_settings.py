import json
import threading
from concurrent.futures import ThreadPoolExecutor

import pytest
from fastapi.testclient import TestClient
from typer.testing import CliRunner

from mic2md import cli, llm, models, preferences, settings, templates
from mic2md.engine import RecordingConfig
from mic2md.preferences import Fixed
from mic2md.server import app as server
from mic2md.server import readiness
from mic2md.server.auth import Auth
from mic2md.server.preferences import LiveSettings
from mic2md.server.recordings import RecordingDeps
from mic2md.writer import SessionType

KEY = "0123456789abcdef" * 4
BASE = "http://127.0.0.1:8765"


@pytest.fixture(autouse=True)
def cache(tmp_path_factory, monkeypatch):
    monkeypatch.setenv("MIC2MD_CACHE_DIR", str(tmp_path_factory.mktemp("cache")))


@pytest.fixture
def out(tmp_path):
    folder = tmp_path / "out"
    folder.mkdir()
    return folder


def _client(out, fixed=None, **deps):
    deps.setdefault("check_llm", lambda *a, **k: None)
    devices = deps.pop("list_devices", lambda: [(0, "Built-in Microphone", True)])
    deps.setdefault("recording", RecordingDeps(list_devices=lambda refresh=False: devices()))
    deps.setdefault("auth", Auth(KEY))
    deps.setdefault("settings", LiveSettings(fixed))
    app = server.create_app(out, port=8765, deps=server.Deps(**deps))
    return TestClient(app, base_url=BASE, headers={"Authorization": f"Bearer {KEY}"})


@pytest.fixture
def client(out):
    return _client(out)


def _error(response):
    return response.status_code, response.json()["error"]["code"]


# --- settings ---


def test_defaults_and_sources(client):
    body = client.get("/api/settings").json()
    assert set(body) == {s.name for s in preferences.SETTINGS.values() if s.api} | {
        "sources",
        "locked",
        "choices",
        "problems",
    }
    assert "output_dir" not in body
    assert body["ui_language"] is None and body["backend"] == "ollama"
    assert body["locked"] == {} and set(body["sources"].values()) == {"default"}
    assert body["choices"]["whisper_model_sv"] == ["small", "medium", "large"]


def test_change_shows_at_once_in_the_status_and_the_file(out):
    checked = []
    client = _client(out, check_llm=lambda url, model, **k: checked.append((k["backend"], model)))
    assert client.get("/api/status").json()["cloud"] is False
    changes = {"backend": "claude", "llm_model_claude": "opus", "ui_language": "sv"}
    body = client.patch("/api/settings", json=changes).json()
    assert {k: body[k] for k in changes} == changes and body["sources"]["backend"] == "file"
    status = client.get("/api/status").json()
    assert (status["backend"], status["model"], status["cloud"]) == ("claude", "opus", True)
    assert checked == [("ollama", llm.DEFAULT_MODEL), ("claude", "opus")]  # not the old answer
    assert preferences.load().values == changes
    # A change in the terminal shows as soon, and null goes back to the default.
    preferences.change({"backend": "copilot"})
    assert client.get("/api/status").json()["backend"] == "copilot"
    body = client.patch("/api/settings", json={"backend": None}).json()
    assert body["backend"] == "ollama" and body["llm_model_claude"] == "opus"


def test_what_was_taken_for_a_run_does_not_change(out):
    """A recording or a job holds an LlmConfig, and compares it before it sends anything."""
    deps = server.Deps(Auth(KEY), settings=LiveSettings())
    shown = deps.llm_config()
    preferences.change({"ollama_url": "http://elsewhere:1"})
    assert shown.url == llm.DEFAULT_URL and deps.llm_config() != shown


def test_locked_settings(out):
    fixed = {"backend": Fixed("claude", "flag"), "language": Fixed("sv", "variable")}
    client = _client(out, fixed)
    body = client.get("/api/settings").json()
    assert body["locked"] == {"backend": "flag", "language": "variable"}
    assert (body["backend"], body["language"]) == ("claude", "sv")
    r = client.patch("/api/settings", json={"backend": "ollama", "beam_size": 1})
    assert _error(r) == (409, "locked") and "backend" in r.json()["error"]["message"]
    assert preferences.load().values == {}  # nothing of it
    preferences.change({"backend": "ollama"})
    assert client.get("/api/status").json()["backend"] == "claude"


@pytest.mark.parametrize(
    "change",
    [
        {"output_dir": "/"},
        {"nope": 1},
        {"language": "de"},
        {"beam_size": "5"},
        {"beam_size": 0},
        {"calendar": 0},
        {"threshold": 0},
        {"llm_model_claude": "--mcp-config=x"},
        {"llm_model_ollama": "a b"},
        {"ollama_url": "file:///etc/passwd"},
        {"device": "\u0000"},
        [],
    ],
)
def test_refused_values(client, change):
    assert _error(client.patch("/api/settings", json=change)) == (422, "invalid")
    assert preferences.load().values == {}


def test_password_in_the_address_is_never_shown_and_not_lost(client):
    preferences.change({"ollama_url": "https://me:hidden@example.com/token-x"})
    r = client.get("/api/settings")
    assert r.json()["ollama_url"] == "https://example.com/…"
    # Saving the form as it was shown changes nothing.
    r = client.patch("/api/settings", json={"ollama_url": r.json()["ollama_url"], "beam_size": 1})
    assert r.status_code == 200 and "hidden" not in r.text and "token-x" not in r.text
    assert "hidden" in preferences.load().values["ollama_url"]
    r = client.patch("/api/settings", json={"ollama_url": "https://me:other@example.com"})
    assert _error(r) == (422, "invalid") and "other@" not in r.text
    text = client.get("/api/status").text
    assert "hidden" not in text and "token-x" not in text


def test_damaged_file(out, client):
    path = preferences.settings_path()
    path.write_text("{ language: sv")
    body = client.get("/api/settings").json()
    assert body["problems"][0]["key"] == "" and body["language"] == "en"
    assert _error(client.patch("/api/settings", json={"language": "sv"})) == (409, "not_saved")
    assert path.read_text() == "{ language: sv"
    codes = [p["code"] for p in client.get("/api/status").json()["problems"]]
    assert "settings_invalid" in codes


def test_changes_at_the_same_time(client):
    values = {"language": "sv", "beam_size": 2, "silence_ms": 500, "vad": "energy"}
    threads = [
        threading.Thread(target=client.patch, args=("/api/settings",), kwargs={"json": {k: v}})
        for k, v in values.items()
    ]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert preferences.load().values == values


def test_web_command_tells_what_is_locked(out, monkeypatch):
    seen = []
    monkeypatch.setattr("webbrowser.open", lambda url: True)

    class Fake:
        def run(self, sockets):
            raise KeyboardInterrupt

    create = server.create_app
    monkeypatch.setattr(
        server, "create_app", lambda *a, **k: seen.append(k["deps"]) or create(*a, **k)
    )
    monkeypatch.setattr(server, "make_server", lambda app: Fake())
    preferences.change({"llm_model_claude": "opus", "type": "thoughts"})
    args = ["-m", "small.en", "--no-calendar", "web", "-b", "claude", "-o", str(out), "-p", "0"]
    result = CliRunner().invoke(cli.app, args, env={"MIC2MD_BEAM_SIZE": "2", "OLLAMA_HOST": "h:1"})
    assert result.exit_code == 0, result.output
    live = seen[0].settings
    assert {name: f.source for name, f in live.fixed.items()} == {
        "backend": "flag",
        "beam_size": "variable",
        "calendar": "flag",
        "ollama_url": "variable",
        "output_dir": "flag",
        "whisper_model_en": "flag",
        "whisper_model_sv": "flag",
    }
    assert live.value("calendar") is False and live.value("whisper_model_en") == "small.en"
    assert live.value("whisper_model_sv") is None and live.value("type") == "thoughts"
    cfg = live.llm_config()
    assert (cfg.backend, cfg.model, cfg.url) == ("claude", "opus", "h:1")


# --- what is missing ---


def _problems(client):
    return {p["code"]: p["data"] for p in client.get("/api/status").json()["problems"]}


def test_nothing_is_missing(out):
    (models.cache_dir() / models.get_spec("en").local_file).touch()
    assert _problems(_client(out)) == {}


def test_everything_is_missing(out):
    preferences.change({"language": "sv", "whisper_model_sv": "small"})

    def check(url, model, **kwargs):
        raise llm.LLMError("Run `ollama pull x`.", code="llm_model_missing")

    client = _client(out, check_llm=check, list_devices=lambda: [])
    assert _problems(client) == {
        "llm_model_missing": {
            "backend": "ollama",
            "model": llm.DEFAULT_MODEL,
            "url": llm.DEFAULT_URL,
        },
        "whisper_model_missing": {"language": "sv", "model": "small"},
        "microphone_missing": {},
    }
    assert client.get("/api/status").json()["llm_code"] == "llm_model_missing"


def test_a_model_with_the_wrong_checksum(out):
    spec = models.get_spec("en")
    file = models.cache_dir() / spec.local_file
    file.write_bytes(b"wrong")
    models._set_mark(spec, file, file.stat(), right=False)
    client = _client(out)
    assert _problems(client) == {"whisper_model_wrong": {"language": "en", "model": spec.size}}
    (model, _) = client.get("/api/models").json()["items"]
    assert not model["downloaded"] and model["error"]["code"] == "model_wrong"


def test_model_file_of_your_own(out, tmp_path):
    """--model-path: "custom" is no size, and nothing is downloaded."""
    file = tmp_path / "custom.bin"
    fixed = {f"whisper_model_{lang}": preferences.Fixed("custom", "flag") for lang in ("en", "sv")}
    devices = [(0, "Built-in Microphone", True)]
    client = _client(
        out,
        settings=LiveSettings(fixed),
        recording=RecordingDeps(
            config=RecordingConfig(model_path=file), list_devices=lambda refresh=False: devices
        ),
    )
    assert set(_problems(client)) == {"whisper_file_missing"}
    file.touch()
    assert _problems(client) == {}


def test_codes_of_the_real_check(out, monkeypatch):
    monkeypatch.setattr(llm.shutil, "which", lambda name: None)
    preferences.change({"ollama_url": "http://127.0.0.1:1"})
    client = _client(out, check_llm=llm.check)
    assert "llm_unreachable" in _problems(client)
    client.patch("/api/settings", json={"backend": "claude"})
    assert "llm_cli_missing" in _problems(client)


def test_microphones():
    def broken():
        raise OSError("PortAudio library not found")

    assert readiness.Microphones(broken).problem(None).code == "microphone_unavailable"
    two = readiness.Microphones(lambda: [(1, "MacBook Pro Microphone", True), (4, "Jabra", False)])
    for wanted in (None, "4", "jabra", "macbook microphone", "Jabra, Core Audio"):
        assert two.problem(wanted) is None
    for wanted in ("2", "Yeti"):
        assert two.problem(wanted).data == {"name": wanted}
    release = threading.Event()
    slow = readiness.Microphones(lambda: release.wait(10) and [], wait=0.01)
    assert slow.problem(None) is None  # not known yet
    release.set()


# --- the glossary ---


def test_glossary(client, out):
    first = client.get("/api/glossary").json()
    assert (first["text"], first["editable"]) == ("", True)
    text = "# People\nÅsa Öberg\n\n  # more\nKubernetes\n"
    body = client.put("/api/glossary", json={"text": text}).json()
    assert body["text"] == text and (out / "glossary.txt").read_text(encoding="utf-8") == text
    assert cli._glossary_terms(None, out) == ["Åsa Öberg", "Kubernetes"]
    r = client.put("/api/glossary", json={"text": "x", "revision": first["revision"]})
    assert _error(r) == (409, "conflict") and client.get("/api/glossary").json() == body
    r = client.put("/api/glossary", json={"text": "x\r\n", "revision": body["revision"]})
    assert r.json()["text"] == "x\r\n" and (out / "glossary.txt").read_bytes() == b"x\r\n"


@pytest.mark.parametrize(
    "text",
    [
        "a" * 101,
        "\n".join(f"term number {i}" for i in range(1000)),
        "a\0b",
        "\x1b[2J",
        "#" * 50_001,
    ],
)
def test_glossary_limits(client, out, text):
    assert _error(client.put("/api/glossary", json={"text": text})) == (422, "invalid")
    assert not (out / "glossary.txt").exists()


def test_glossary_links(client, out, tmp_path):
    outside = tmp_path / "secret"
    outside.write_text("secret")
    (out / "transcripts").mkdir()
    session = out / "transcripts" / "x.md"
    session.write_text("session")
    (out / "words.txt").write_text("inside")
    link = out / "glossary.txt"
    for target in (outside, session):
        link.symlink_to(target)
        before = target.read_text()
        assert _error(client.get("/api/glossary")) == (409, "unusable_file")
        assert _error(client.put("/api/glossary", json={"text": "x"})) == (409, "unusable_file")
        assert target.read_text() == before
        link.unlink()
    link.symlink_to(out / "words.txt")
    assert client.put("/api/glossary", json={"text": "new"}).status_code == 200
    assert link.is_symlink() and (out / "words.txt").read_text() == "new"
    link.unlink()
    link.write_bytes(b"\xff")
    assert _error(client.put("/api/glossary", json={"text": "x"})) == (409, "unusable_file")
    assert link.read_bytes() == b"\xff"


def test_glossary_given_at_the_start_is_only_read(out, tmp_path):
    (tmp_path / "mine.txt").write_text("Term")
    client = _client(out, glossary=tmp_path / "mine.txt")
    body = client.get("/api/glossary").json()
    assert body["text"] == "Term" and body["editable"] is False
    assert _error(client.put("/api/glossary", json={"text": "x"})) == (409, "locked")
    assert (tmp_path / "mine.txt").read_text() == "Term" and not (out / "glossary.txt").exists()


# --- templates ---


def test_templates(client):
    builtin = client.get("/api/templates/meeting").json()
    assert builtin["builtin"] is True and builtin["text"].startswith("1. Executive summary")
    assert "Action items" not in builtin["text"] and "{" not in builtin["text"]
    body = client.put("/api/templates/meeting", json={"text": "Mine"}).json()
    assert body == {"text": "Mine", "builtin": False, "problem": None}
    assert templates.own(SessionType.meeting) == "Mine"
    assert client.get("/api/templates/thoughts").json()["builtin"] is True
    for bad in ("", "  ", "x" * 4001, "x" * 20_001):
        r = client.put("/api/templates/meeting", json={"text": bad})
        assert _error(r) == (422, "invalid")
    assert client.delete("/api/templates/meeting").json() == builtin
    assert client.get("/api/templates/..%2Fsettings").status_code in (404, 422)
    assert _error(client.put("/api/templates/other", json={"text": "x"})) == (422, "invalid")


# --- the key ---


def test_rotate_with_the_key(out):
    old = settings.api_key()
    client = _client(out, auth=Auth(old), new_key=settings.rotate_key)
    client.headers["Authorization"] = f"Bearer {old}"
    r = client.post("/api/key/rotate")
    assert r.json() == {"key": settings.api_key()} and "set-cookie" not in r.headers
    assert r.headers["cache-control"] == "no-store"
    assert _error(client.post("/api/key/rotate")) == (401, "unauthorized")


def test_rotate_that_can_not_be_done(out):
    assert _error(_client(out).post("/api/key/rotate")) == (409, "locked")

    def full():
        raise OSError(28, "No space left on device")

    client = _client(out, new_key=full)
    assert _error(client.post("/api/key/rotate")) == (409, "not_saved")
    assert client.get("/api/tags").status_code == 200  # the old key still works


def _browser(out, auth, **deps):
    client = _client(out, auth=auth, **deps)
    del client.headers["Authorization"]
    client.cookies.set("mic2md_session", auth.cookie, domain="127.0.0.1")
    client.headers["X-Mic2md"] = "1"
    return client


def test_rotate_by_cookie(out):
    """The cookie ends with the server. The key doesn't, so a cookie must not be enough for it."""
    auth = Auth(KEY)
    client = _browser(out, auth, new_key=lambda: "f" * 64)
    assert _error(client.post("/api/key/rotate", headers={"X-Mic2md": ""})) == (403, "forbidden")
    r = client.post("/api/key/rotate")
    assert r.status_code == 200 and r.json() == {"key": None} and "f" * 64 not in r.text
    assert f"mic2md_session={auth.cookie}" in r.headers["set-cookie"] and auth.key == "f" * 64


def test_two_new_keys_at_the_same_time(out):
    """Both came with the old key; the second must not replace the new one."""
    auth, saved = Auth(KEY), []
    slow = threading.Event()

    def new_key():
        saved.append(slow.wait(0.3))
        return "f" * 64

    client = _client(out, auth=auth, new_key=new_key)
    with client, ThreadPoolExecutor(2) as pool:
        codes = pool.map(lambda _: client.post("/api/key/rotate").status_code, range(2))
        assert sorted(codes) == [200, 401]
    assert len(saved) == 1


def test_browser_can_not_send_text_elsewhere_for_good(out):
    """The address stays in the file after the cookie, and what is there now gets every text."""
    preferences.change({"ollama_url": "http://box:11434/x"})
    client = _browser(out, Auth(KEY))
    for wanted in ("http://127.0.0.1:9999", "http://evil.example", None):
        r = client.patch("/api/settings", json={"beam_size": 2, "ollama_url": wanted})
        assert _error(r) == (403, "key_required") and "mic2md settings set" in r.text
    assert preferences.load().values == {"ollama_url": "http://box:11434/x"}
    body = client.get("/api/settings").json()
    assert body["locked"] == {"ollama_url": "key"}
    changes = {"backend": "claude", "keep_raw": False, "ollama_url": body["ollama_url"]}
    assert client.patch("/api/settings", json=changes).status_code == 200
    status = client.get("/api/status").json()
    assert status["llm_url"] == "http://box:11434/…" and status["cloud"] is True
    program = _client(out)
    assert program.get("/api/settings").json()["locked"] == {}
    r = program.patch("/api/settings", json={"ollama_url": "http://127.0.0.1:9999"})
    assert r.status_code == 200


def test_nothing_new_without_a_key(out):
    client = _client(out)
    del client.headers["Authorization"]
    for method, path in (
        ("GET", "/api/settings"),
        ("PATCH", "/api/settings"),
        ("GET", "/api/glossary"),
        ("PUT", "/api/glossary"),
        ("PUT", "/api/templates/meeting"),
        ("DELETE", "/api/templates/meeting"),
        ("POST", "/api/key/rotate"),
    ):
        assert client.request(method, path).status_code == 401


def test_openapi_has_the_calls(client):
    paths = client.get("/api/openapi.json").json()["paths"]
    assert {"/api/settings", "/api/glossary", "/api/templates/{type}", "/api/key/rotate"} <= set(
        paths
    )
    assert "output_dir" not in json.dumps(
        client.get("/api/openapi.json").json()["components"]["schemas"]["Settings"]
    )


# --- what the review found ---


@pytest.mark.parametrize(
    ("method", "path", "body"),
    [
        ("PUT", "/api/templates/meeting", '{"text": "a \\ud800 b"}'),
        ("PUT", "/api/glossary", '{"text": "\\ud800"}'),
        ("PATCH", "/api/settings", '{"device": "\\ud800"}'),
        ("PATCH", "/api/settings", '{"threshold": 1' + "0" * 400 + "}"),
        ("PATCH", "/api/settings", '{"threshold": 1' + "0" * 5000 + "}"),
        ("PATCH", "/api/settings", '{"threshold": NaN}'),
    ],
)
def test_odd_values(client, method, path, body):
    r = client.request(method, path, content=body, headers={"content-type": "application/json"})
    assert _error(r) in [(422, "invalid"), (400, "invalid")]  # 400: Python can't read the JSON


def test_glossary_is_not_the_index(client, out):
    (out / "index.md").write_text("index")
    (out / "glossary.txt").symlink_to(out / "index.md")
    assert _error(client.put("/api/glossary", json={"text": "x"})) == (409, "unusable_file")
    assert (out / "index.md").read_text() == "index"


def test_setting_without_effect_is_a_problem_but_not_in_the_status(client):
    client.patch("/api/settings", json={"vad": "silero", "threshold": 0.02})
    assert [p["key"] for p in client.get("/api/settings").json()["problems"]] == ["vad"]
    assert "settings_invalid" not in _problems(client)


def test_late_answer_about_another_llm_is_not_used():
    """The check of the old LLM ends after the new one was chosen."""
    release, now = threading.Event(), ["old"]
    old_ended = threading.Event()

    def check(subject):
        if subject == "old":
            release.wait(10)
            threading.Timer(0.1, old_ended.set).start()
            raise llm.LLMError("old is gone")

    status = server.LlmStatus(check, wait=0.05, subject=lambda: now[0])
    assert status.get()[0] is False  # no answer yet
    now[0] = "new"
    assert status.get()[0] is True
    release.set()
    assert old_ended.wait(5) and status.get()[0] is True


def test_microphones_are_looked_for_every_30_seconds(monkeypatch):
    clock, calls = [1000.0], []
    monkeypatch.setattr(readiness.time, "monotonic", lambda: clock[0])
    found = readiness.Microphones(lambda: calls.append(1) or [(0, "Mic", True)], wait=5)
    for later, count in ((0, 1), (29, 1), (2, 2), (1, 2)):
        clock[0] += later
        assert found.problem(None) is None and len(calls) == count
