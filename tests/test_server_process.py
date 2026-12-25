"""Starting and stopping: the command as a user runs it, streams, and a second start."""

import asyncio
import contextlib
import json
import logging
import os
import resource
import signal
import socket
import subprocess
import sys
import threading
import time
from types import SimpleNamespace

import httpx
import pytest
from fastapi.responses import StreamingResponse
from typer.testing import CliRunner

from mic2md import cli, settings
from mic2md.server import app as server
from mic2md.server import running
from mic2md.server.auth import Auth
from mic2md.server.lifecycle import Lifecycle

KEY = "0123456789abcdef" * 4


@pytest.fixture(autouse=True)
def cache(tmp_path_factory, monkeypatch):
    """The search index, which the server builds when it starts."""
    monkeypatch.setenv("MIC2MD_CACHE_DIR", str(tmp_path_factory.mktemp("cache")))


@contextlib.contextmanager
def _serve(tmp_path, key=KEY, prepare=lambda app: None, **deps):
    """A server in a thread, on a free port."""
    sock = server.bind(0)
    port = sock.getsockname()[1]
    auth = Auth(key)
    app = server.create_app(tmp_path, port=port, deps=server.Deps(auth, **deps))
    prepare(app)
    uvicorn_server = server.make_server(app)
    thread = threading.Thread(target=uvicorn_server.run, kwargs={"sockets": [sock]}, daemon=True)
    thread.start()
    try:
        yield SimpleNamespace(port=port, auth=auth, server=uvicorn_server, thread=thread)
    finally:
        uvicorn_server.should_exit = True
        thread.join(10)


@contextlib.contextmanager
def _listener(answer):
    """Some other program on a port. ``answer(request) -> bytes``; collects what it was sent."""
    seen = []
    with socket.create_server(("127.0.0.1", 0)) as sock:

        def run():
            with contextlib.suppress(OSError):
                while True:
                    conn, _ = sock.accept()
                    with conn, contextlib.suppress(OSError):
                        while data := conn.recv(65536):
                            seen.append(data)
                            conn.sendall(answer(data))

        threading.Thread(target=run, daemon=True).start()
        yield sock.getsockname()[1], seen


def _http(status, body):
    return f"HTTP/1.1 {status} X\r\nContent-Length: {len(body)}\r\n\r\n{body}".encode()


# --- a server that already runs ---


def test_login_code_from_a_running_server(tmp_path):
    with _serve(tmp_path) as s:
        code = running.login_code(s.port, Auth(KEY), 60)
        assert code and s.auth.redeem(code)


def test_server_with_another_key_is_not_ours(tmp_path):
    with _serve(tmp_path, key="f" * 64) as s:
        assert running.login_code(s.port, Auth(KEY), 60) is None


@pytest.mark.parametrize(
    "answer",
    [
        _http(200, '{"proof": "%s"}' % ("0" * 64)),
        _http(200, '{"proof": null}'),
        _http(200, "[]"),
        _http(200, "<html>"),
        _http(200, "x" * 50_000),
        _http(404, "{}"),
        b"SSH-2.0-OpenSSH\r\n",
    ],
)
def test_other_program_never_gets_the_key(answer):
    with _listener(lambda request: answer) as (port, seen):
        assert running.login_code(port, Auth(KEY), 60, timeout=1) is None
    assert seen and KEY.encode() not in b"".join(seen)


def test_other_program_cannot_pass_on_our_servers_answer(tmp_path):
    with _serve(tmp_path) as s:

        def relay(request):
            with socket.create_connection(("127.0.0.1", s.port)) as real:
                real.sendall(request.replace(str(port).encode(), str(s.port).encode()))
                return real.recv(65536)

        with _listener(relay) as (port, seen):
            assert running.login_code(port, Auth(KEY), 60, timeout=2) is None
        assert len(seen) == 1 and KEY.encode() not in seen[0]


def test_key_is_not_sent_on_a_new_connection(monkeypatch):
    """The program that proved itself hangs up, and another one could now have the port."""

    def answer(request):
        nonce = request.split(b"nonce=")[1][:64].decode()
        body = json.dumps({"proof": Auth(KEY).proof(port, nonce)})
        return _http(200, body).replace(b"\r\n\r\n", b"\r\nConnection: close\r\n\r\n", 1)

    with _listener(answer) as (port, seen):
        assert running.login_code(port, Auth(KEY), 60, timeout=1) is None
    assert len(seen) == 1


def test_second_start_signs_in_at_the_first(tmp_path, monkeypatch):
    (tmp_path / "config").mkdir()
    (tmp_path / "config" / "api-key").write_text(KEY)
    monkeypatch.setenv("MIC2MD_CONFIG_DIR", str(tmp_path / "config"))
    opened = []
    monkeypatch.setattr("webbrowser.open", lambda url: opened.append(url) or True)
    with _serve(tmp_path) as s:
        args = ["web", "-o", str(tmp_path), "-p", str(s.port)]
        result = CliRunner().invoke(cli.app, args)
        assert result.exit_code == 0, result.output
        assert "already runs" in result.output and "/login?code=" not in result.output
        assert httpx.get(opened[0], trust_env=False).status_code == 303
        result = CliRunner().invoke(cli.app, [*args, "--no-open"])
        link = result.output.split()[-1]
        assert httpx.get(link, trust_env=False).status_code == 303
    assert len(opened) == 1


# --- stopping ---


def test_hooks_run_before_streams_end():
    async def run():
        lifecycle, order = Lifecycle(), []

        async def source():
            try:
                while True:
                    yield "x"
                    await asyncio.sleep(0.01)
            finally:
                order.append("source closed")

        async def follow():
            async for _ in lifecycle.stream(source()):
                pass
            order.append("stream ended")

        async def broken():
            raise RuntimeError

        async def save():
            assert lifecycle.stopping
            await asyncio.sleep(0.2)
            order.append("saved")

        lifecycle.on_stop(broken)
        lifecycle.on_stop(save)
        client = asyncio.ensure_future(follow())
        await asyncio.sleep(0.05)
        await lifecycle.stop()
        await asyncio.wait_for(client, 1)
        return order

    assert asyncio.run(run()) == ["saved", "source closed", "stream ended"]


def test_impatient_stop_does_not_wait_for_a_hook():
    async def run():
        lifecycle = Lifecycle()
        lifecycle.on_stop(lambda: asyncio.sleep(60))
        await asyncio.wait_for(lifecycle.stop(impatient=lambda: True), 2)

    asyncio.run(run())


def test_stream_passes_everything_on_and_closes_when_the_client_leaves():
    async def run():
        lifecycle, closed = Lifecycle(), []

        async def source(n):
            try:
                for i in range(n):
                    yield i
            finally:
                closed.append(n)

        assert [i async for i in lifecycle.stream(source(3))] == [0, 1, 2]
        half = lifecycle.stream(source(9))
        assert await anext(half) == 0
        await half.aclose()

        async def silent():
            try:
                await asyncio.sleep(60)
                yield
            finally:
                closed.append("silent")

        waiting = asyncio.ensure_future(anext(lifecycle.stream(silent())))
        await asyncio.sleep(0.05)
        waiting.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await waiting
        assert closed == [3, 9, "silent"]
        assert len(asyncio.all_tasks()) == 1

    asyncio.run(run())


_STREAMING = """
import asyncio, sys
from pathlib import Path
from fastapi.responses import StreamingResponse
from mic2md.server import app as server
from mic2md.server.auth import Auth

sock = server.bind(0)
port = sock.getsockname()[1]
app = server.create_app(Path("."), port=port, deps=server.Deps(Auth(sys.argv[1])))
lifecycle = app.state.lifecycle

async def events():
    while True:
        yield "data: x\\n\\n"
        await asyncio.sleep(3600)

@app.get("/api/events")
async def stream():
    return StreamingResponse(lifecycle.stream(events()), media_type="text/event-stream")

async def save():
    await asyncio.sleep(float(sys.argv[2]))
    print("saved", flush=True)

lifecycle.on_stop(save)
print(port, flush=True)
try:
    server.make_server(app).run(sockets=[sock])
except KeyboardInterrupt:
    print("stopped", flush=True)
"""


@pytest.mark.parametrize(
    "signals, hook_s, out", [(1, 0.2, "saved\nstopped\n"), (2, 60, "stopped\n")]
)
def test_ctrl_c_with_an_open_stream_is_quick_and_quiet(tmp_path, signals, hook_s, out):
    process = subprocess.Popen(
        [sys.executable, "-c", _STREAMING, KEY, str(hook_s)],
        cwd=tmp_path,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    try:
        port = int(process.stdout.readline())
        url = f"http://127.0.0.1:{port}/api/events"
        headers = {"Authorization": f"Bearer {KEY}"}
        with httpx.stream("GET", url, headers=headers, trust_env=False) as r:
            lines = r.iter_lines()
            assert next(lines) == "data: x"
            began = time.monotonic()
            for _ in range(signals):
                process.send_signal(signal.SIGINT)
                time.sleep(0.4)
            assert list(lines) == [""]  # ends properly, not with a broken connection
        stdout, stderr = process.communicate(timeout=10)
    finally:
        process.kill()
    assert time.monotonic() - began < 2.5
    assert (stdout, stderr, process.returncode) == (out, "", 0)


def test_a_new_key_ends_open_streams_at_once(tmp_path):
    old = settings.api_key()

    def prepare(app):
        async def events():
            while True:
                yield "data: x\n\n"
                await asyncio.sleep(3600)

        @app.get("/api/events")
        async def stream():
            return StreamingResponse(app.state.lifecycle.stream(events()))

    with (
        _serve(tmp_path, old, prepare, new_key=settings.rotate_key) as s,
        httpx.Client(base_url=f"http://127.0.0.1:{s.port}", trust_env=False) as browser,
        httpx.Client(base_url=browser.base_url, trust_env=False) as program,
    ):
        program.headers["Authorization"] = f"Bearer {old}"
        browser.get("/login", params={"code": s.auth.new_code()})
        link = s.auth.new_code()
        cookie = browser.cookies["mic2md_session"]
        with program.stream("GET", "/api/events") as a, browser.stream("GET", "/api/events") as b:
            lines = [a.iter_lines(), b.iter_lines()]
            assert [next(i) for i in lines] == ["data: x"] * 2
            began = time.monotonic()
            answer = browser.post("/api/key/rotate", headers={"X-Mic2md": "1"})
            assert [list(i) for i in lines] == [[""], [""]]  # both end, properly
            assert time.monotonic() - began < 2
        new = settings.api_key()  # a browser is not given the key itself
        assert answer.status_code == 200 and answer.json() == {"key": None} and new != old
        # The browser that asked stays signed in; everything old is refused.
        assert browser.cookies["mic2md_session"] != cookie
        assert browser.get("/api/tags").status_code == 200
        assert program.get("/api/tags").status_code == 401
        old_cookie = {"Cookie": f"mic2md_session={cookie}"}
        assert (
            httpx.get(
                f"{program.base_url}/api/tags", headers=old_cookie, trust_env=False
            ).status_code
            == 401
        )
        assert program.get("/login", params={"code": link}).status_code == 403
        program.headers["Authorization"] = f"Bearer {new}"
        with program.stream("GET", "/api/events") as c:
            assert next(c.iter_lines()) == "data: x"
        # A second `mic2md web` reads the new key from the file and is recognized.
        assert running.login_code(s.port, Auth(settings.api_key()), 60)


def test_requests_opened_before_a_new_key_are_refused_after_it(tmp_path):
    """Their headers were accepted, but the body comes when the key and cookie no longer work."""
    old = settings.api_key()
    out = tmp_path / "out"
    with _serve(out, old, new_key=settings.rotate_key) as s:
        cookie = {"Cookie": f"mic2md_session={s.auth.cookie}", "X-Mic2md": "1"}
        bearer = {"Authorization": f"Bearer {old}"}
        body = {
            "/api/settings": {"beam_size": 2},
            "/api/glossary": {"text": "x"},
            "/api/templates/meeting": {"text": "x"},
            "/api/import": {"text": "x"},
            "/api/recordings": {"cloud_shown": False},
            "/api/recordings/current/notes": {"text": "x"},
            "/api/sessions/2026-01-01T10-00-00/polish": {"cloud_shown": False},
        }
        schema = httpx.get(f"http://127.0.0.1:{s.port}/api/openapi.json", headers=bearer).json()
        calls = [
            (method.upper(), path)
            for path, methods in schema["paths"].items()
            for method in methods
            if method != "get"
        ]
        assert len(calls) > 12 and ("POST", "/api/recordings") in calls
        waiting = []
        for method, path in calls:
            text = json.dumps(body.get(path, {})).encode()
            for who in (cookie, bearer):
                sock = socket.create_connection(("127.0.0.1", s.port), 5)
                headers = {"Host": f"127.0.0.1:{s.port}", "Content-Type": "application/json"}
                headers |= {"Content-Length": str(len(text)), **who}
                path = path.replace("{session_id}", "2026-01-01T10-00-00")
                head = "".join(f"{k}: {v}\r\n" for k, v in headers.items())
                sock.sendall(f"{method} {path} HTTP/1.1\r\n{head}\r\n".encode())
                waiting.append((method, path, sock, text))
        time.sleep(0.3)  # the headers have been read
        s.auth.rotate("f" * 64)
        for method, path, sock, text in waiting:
            with sock:
                sock.sendall(text)
                assert sock.recv(4000).startswith(b"HTTP/1.1 401 "), (method, path)
        assert not settings.config_path().joinpath("settings.json").exists()
        assert settings.api_key() == old  # none of them replaced it


def test_stream_of_a_request_that_was_let_in_with_the_old_key_does_not_start(tmp_path):
    """The key can be replaced between the check of a request and the start of its stream."""

    auths = []

    def prepare(app):
        @app.get("/api/events")
        async def stream():
            async def source():
                yield "data: x\n\n"
                await asyncio.sleep(3600)

            auths[0].rotate("f" * 64)
            return StreamingResponse(app.state.lifecycle.stream(source()))

    with _serve(tmp_path, prepare=prepare) as s:
        auths.append(s.auth)
        began = time.monotonic()
        httpx.get(
            f"http://127.0.0.1:{s.port}/api/events",
            headers={"Authorization": f"Bearer {KEY}"},
            trust_env=False,
            timeout=5,
        )
        assert time.monotonic() - began < 2


def test_ctrl_c_during_the_search_index_build(tmp_path):
    folder = tmp_path / "transcripts" / "meeting" / "2026-01"
    folder.mkdir(parents=True)
    text = "[00:00:01] budget och annat\n" * 3000
    for n in range(600):
        (folder / f"2026-01-01T10-{n // 60:02d}-{n % 60:02d}.md").write_text(text)
    process = subprocess.Popen(
        [sys.executable, "-c", _STREAMING, KEY, "0"],
        cwd=tmp_path,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    try:
        port = int(process.stdout.readline())
        with httpx.Client(headers={"Authorization": f"Bearer {KEY}"}, trust_env=False) as client:
            until = time.monotonic() + 20
            done = 0
            while not done and time.monotonic() < until:
                time.sleep(0.05)
                r = client.get(f"http://127.0.0.1:{port}/api/search?q=budget", timeout=20)
                indexing = r.json()["indexing"]
                done = indexing["done"] if indexing else 600
        began = time.monotonic()
        process.send_signal(signal.SIGINT)
        stdout, stderr = process.communicate(timeout=10)
    finally:
        process.kill()
    assert time.monotonic() - began < 2.5
    assert (stdout, stderr, process.returncode) == ("saved\nstopped\n", "", 0)
    assert 0 < done < 600  # else it wasn't during the build


# --- many connections ---


def test_file_limit_is_raised_but_never_lowered():
    soft, hard = resource.getrlimit(resource.RLIMIT_NOFILE)
    try:
        resource.setrlimit(resource.RLIMIT_NOFILE, (256, hard))
        server.raise_file_limit()
        raised = resource.getrlimit(resource.RLIMIT_NOFILE)[0]
        assert raised == (4096 if hard == resource.RLIM_INFINITY else min(4096, hard))
        server.raise_file_limit(512)
        assert resource.getrlimit(resource.RLIMIT_NOFILE)[0] == raised
    finally:
        resource.setrlimit(resource.RLIMIT_NOFILE, (soft, hard))


def test_full_server_logs_one_line_and_recovers(tmp_path):
    """Idle connections use up all files; the log stays short, and it works again afterwards."""
    script = (
        "import resource, sys\n"
        "from mic2md import cli\nfrom mic2md.server import app as server\n"
        "server.raise_file_limit = lambda: resource.setrlimit(resource.RLIMIT_NOFILE, (60, 60))\n"
        "cli.app(sys.argv[1:])\n"
    )
    process = subprocess.Popen(
        [sys.executable, "-c", script, "web", "-o", str(tmp_path), "-p", "0", "--no-open"],
        env={**os.environ, "MIC2MD_CONFIG_DIR": str(tmp_path / "config")},
        stderr=subprocess.PIPE,
        text=True,
    )
    idle = []
    try:
        while "/login?code=" not in (line := process.stderr.readline()):
            assert line
        port = httpx.URL(line.split()[-1]).port
        idle = [socket.create_connection(("127.0.0.1", port)) for _ in range(90)]
        time.sleep(2.5)
        for s in idle:
            s.close()
        r = httpx.get(f"http://127.0.0.1:{port}/api/tags", trust_env=False, timeout=10)
        assert r.status_code == 401
        process.send_signal(signal.SIGINT)
        stderr = process.communicate(timeout=10)[1]
    finally:
        process.kill()
    assert stderr.count("Too many open connections") == 1
    assert "Traceback" not in stderr and len(stderr.splitlines()) == 1


def test_other_asyncio_messages_are_still_logged(caplog):
    quiet = server._QuietAccept()

    def record(text):
        return logging.LogRecord("asyncio", logging.ERROR, "", 0, text, (), None)

    assert quiet.filter(record("Task was destroyed"))
    assert quiet.filter(record("socket.accept() out of system resource"))
    assert not quiet.filter(record("socket.accept() out of system resource"))
    assert quiet.filter(record("Task was destroyed"))


def test_browser_that_does_not_return_does_not_block_the_server(tmp_path, monkeypatch):
    monkeypatch.setenv("MIC2MD_CONFIG_DIR", str(tmp_path / "config"))
    release, started = threading.Event(), []
    monkeypatch.setattr("webbrowser.open", lambda url: release.wait(20))

    class Fake:
        def run(self, sockets):
            started.append(True)

    monkeypatch.setattr(server, "make_server", lambda app: Fake())
    monkeypatch.setattr(server, "raise_file_limit", lambda: None)
    began = time.monotonic()
    result = CliRunner().invoke(cli.app, ["web", "-o", str(tmp_path), "-p", "0"])
    release.set()
    assert result.exit_code == 0 and started and time.monotonic() - began < 5
