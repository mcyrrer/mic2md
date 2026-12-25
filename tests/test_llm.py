import json

import httpx
import pytest

from mic2md import llm


def test_strip_wrapping():
    assert llm.strip_wrapping("```markdown\n# T\n\nx\n```") == "# T\n\nx"
    assert llm.strip_wrapping("<think>hmm</think>\n# T") == "# T"
    assert llm.strip_wrapping("# plain") == "# plain"


def test_prompt_mentions_language():
    msgs = llm.build_messages("hej", "sv")
    assert "Swedish" in msgs[0]["content"]
    assert "<transcript>\nhej\n</transcript>" in msgs[1]["content"]


def _mock(monkeypatch, handler):
    real = httpx.Client

    def client(**kw):
        return real(transport=httpx.MockTransport(handler))

    def get(url, **kw):
        return real(transport=httpx.MockTransport(handler)).get(url)

    monkeypatch.setattr(llm.httpx, "Client", client)
    monkeypatch.setattr(llm.httpx, "get", get)


def test_polish_streams_tokens(monkeypatch):
    def handler(request):
        body = json.loads(request.content)
        assert body["model"] == "m" and body["think"] is False
        lines = [{"message": {"content": t}, "done": False} for t in ("# Ti", "tle\n\nText.")]
        lines.append({"done": True})
        return httpx.Response(200, content="\n".join(json.dumps(x) for x in lines))

    _mock(monkeypatch, handler)
    seen = []
    assert llm.polish("raw", "en", model="m", on_token=seen.append) == "# Title\n\nText."
    assert seen == ["# Ti", "tle\n\nText."]


def test_polish_http_error(monkeypatch):
    _mock(monkeypatch, lambda r: httpx.Response(404, json={"error": "model not found"}))
    with pytest.raises(llm.OllamaError, match="404"):
        llm.polish("raw", "en", model="m")


def test_check_missing_model(monkeypatch):
    _mock(monkeypatch, lambda r: httpx.Response(200, json={"models": [{"name": "other:latest"}]}))
    with pytest.raises(llm.OllamaError, match="ollama pull m"):
        llm.check("localhost:11434", "m")


def test_summary_prompt_has_language_and_calendar_context():
    msgs = llm.build_summary_messages("hej", "sv", meeting="Planering", participants="Ada, Bo")
    assert "Swedish" in msgs[0]["content"] and "Action items" in msgs[0]["content"]
    assert "Meeting: Planering" in msgs[1]["content"]
    assert "Ada, Bo" in msgs[1]["content"]
    assert "<transcript>\nhej\n</transcript>" in msgs[1]["content"]
    assert "Meeting:" not in llm.build_summary_messages("x", "en")[1]["content"]


def _fake_claude(tmp_path, monkeypatch, script: str, name: str = "claude"):
    """Put a fake `claude` (or other CLI) executable first on PATH."""
    exe = tmp_path / name
    exe.write_text("#!/usr/bin/env python3\n" + script)
    exe.chmod(0o755)
    monkeypatch.setenv("PATH", f"{tmp_path}:{__import__('os').environ['PATH']}")


def test_claude_backend_streams_text_and_sends_prompts(tmp_path, monkeypatch):
    log = tmp_path / "args.json"
    _fake_claude(
        tmp_path,
        monkeypatch,
        f"""
import json, sys
json.dump({{"argv": sys.argv[1:], "stdin": sys.stdin.read()}}, open({str(log)!r}, "w"))
def ev(d): print(json.dumps(d), flush=True)
ev({{"type": "system", "subtype": "init"}})
for t in ["# Ti", "tle\\n\\nText."]:
    ev({{"type": "stream_event", "event": {{"type": "content_block_delta",
        "delta": {{"type": "text_delta", "text": t}}}}}})
ev({{"type": "result", "subtype": "success", "is_error": False, "result": "# Title\\n\\nText."}})
""",
    )
    seen = []
    out = llm.polish("hej", "sv", model="sonnet", on_token=seen.append, backend=llm.CLAUDE)
    assert out == "# Title\n\nText."
    assert seen == ["# Ti", "tle\n\nText."]
    call = json.loads(log.read_text())
    argv = call["argv"]
    assert argv[:3] == ["-p", "--model", "sonnet"]
    assert "Swedish" in argv[argv.index("--system-prompt") + 1]
    assert argv[argv.index("--tools") + 1] == ""
    assert "<transcript>\nhej\n</transcript>" in call["stdin"]


def test_claude_backend_reports_errors(tmp_path, monkeypatch):
    _fake_claude(
        tmp_path,
        monkeypatch,
        """
import json, sys
sys.stdin.read()
print(json.dumps({"type": "result", "is_error": True, "result": "Not logged in"}))
""",
    )
    with pytest.raises(llm.LLMError, match="Not logged in"):
        llm.polish("x", "en", model="sonnet", backend=llm.CLAUDE)


def test_claude_check_needs_cli(monkeypatch):
    monkeypatch.setattr(llm.shutil, "which", lambda name: None)
    with pytest.raises(llm.LLMError, match="claude"):
        llm.check("", "sonnet", backend=llm.CLAUDE)


def test_describe():
    assert llm.describe(llm.CLAUDE, "sonnet") == "sonnet (claude -p)"
    assert llm.describe(llm.OLLAMA, "qwen3.5:9b") == "qwen3.5:9b"
    assert llm.describe(llm.COPILOT, "") == "copilot -p"
    assert llm.describe(llm.COPILOT, "gpt-5.4") == "gpt-5.4 (copilot -p)"


def test_copilot_backend_puts_everything_in_the_prompt(tmp_path, monkeypatch):
    log = tmp_path / "args.json"
    _fake_claude(
        tmp_path,
        monkeypatch,
        f"""
import json, sys
json.dump(sys.argv[1:], open({str(log)!r}, "w"))
print("```markdown")
print("# Title")
print("")
print("Text.")
print("```")
""",
        name="copilot",
    )
    seen = []
    out = llm.summarize("we ship friday", "en", model="", on_token=seen.append, backend=llm.COPILOT)
    assert out == "# Title\n\nText."
    assert "".join(seen).startswith("```markdown\n# Title")
    argv = json.loads(log.read_text())
    assert argv[0] == "-p" and "-s" in argv and "--no-ask-user" in argv
    assert "--no-custom-instructions" in argv and "--disable-builtin-mcps" in argv
    assert "--model" not in argv  # no model given: Copilot's default
    prompt = argv[1]
    assert prompt.index("Action items") < prompt.index("<transcript>\nwe ship friday")
    assert "--allow-all-tools" not in argv


def test_copilot_backend_passes_model_and_reports_failure(tmp_path, monkeypatch):
    log = tmp_path / "args.json"
    _fake_claude(
        tmp_path,
        monkeypatch,
        f"""
import json, sys
json.dump(sys.argv[1:], open({str(log)!r}, "w"))
print("Error: not authenticated", file=sys.stderr)
sys.exit(1)
""",
        name="copilot",
    )
    with pytest.raises(llm.LLMError, match="not authenticated"):
        llm.polish("x", "en", model="gpt-5.4", backend=llm.COPILOT)
    argv = json.loads(log.read_text())
    assert argv[argv.index("--model") + 1] == "gpt-5.4"


def test_parse_tags_json_and_fallbacks():
    assert llm.parse_tags('["Q4 Budget", "#hiring", "q4-budget", "Kund_Möte"]') == [
        "q4-budget",
        "hiring",
        "kund-möte",
    ]
    assert llm.parse_tags('```json\n["release"]\n```') == ["release"]
    assert llm.parse_tags("roadmap, ci/cd") == ["roadmap", "ci-cd"]
    assert llm.parse_tags("- roadmap\n- ci/cd") == ["roadmap", "ci-cd"]
    assert len(llm.parse_tags(json.dumps([f"t{i}" for i in range(20)]))) == llm.MAX_TAGS


def test_tags_prompt_passes_known_tags_and_language():
    msgs = llm.build_tags_messages("hej", "sv", ["q4-budget", "hiring"])
    assert "Swedish" in msgs[0]["content"]
    assert "Existing tags: q4-budget, hiring" in msgs[1]["content"]
    assert "(none yet)" in llm.build_tags_messages("x", "en")[1]["content"]


def test_extract_tags_rejects_empty(monkeypatch):
    monkeypatch.setattr(llm, "chat", lambda *a, **k: "[]")
    with pytest.raises(llm.LLMError):
        llm.extract_tags("x", "en")


def test_prompts_keep_timestamps_as_section_times():
    system = llm.build_messages("[00:00:01] hi", "en")[0]["content"]
    assert "`## Budget (00:12:31)`" in system and "Never invent or change times" in system
    summary = llm.build_summary_messages("[00:00:01] hi", "en")[0]["content"]
    assert "Context/notes column" in summary


def test_drop_title_time_only_touches_the_title():
    text = "# Budget and hiring (00:00:02)\n\n## Budget (00:00:02)\nText."
    assert llm.drop_title_time(text) == "# Budget and hiring\n\n## Budget (00:00:02)\nText."
    assert llm.drop_title_time("# Plain\n\nx") == "# Plain\n\nx"


def test_summary_messages_include_typed_notes():
    from mic2md import llm

    msgs = llm.build_summary_messages("hi", "en", notes=["[00:00:05] Bo owns it"])
    assert "<notes>\n[00:00:05] Bo owns it\n</notes>" in msgs[1]["content"]
    assert "<notes>" in msgs[0]["content"]  # the rule explaining them
    assert "<notes>\n" not in llm.build_summary_messages("hi", "en")[1]["content"]


def test_thoughts_get_their_own_summary_prompt():
    thoughts = llm.build_summary_messages("an idea", "sv", session_type="thoughts")[0]["content"]
    meeting = llm.build_summary_messages("an idea", "sv")[0]["content"]
    assert thoughts.startswith(llm.THOUGHTS_SUMMARY_PROMPT.format(language="Swedish")[:60])
    assert "Key ideas" in thoughts and "Action items" not in thoughts
    assert "Action items" in meeting
    # An unknown type falls back to the meeting prompt.
    assert llm.build_summary_messages("x", "en", session_type="podcast")[0]["content"].startswith(
        llm.SUMMARY_PROMPT.format(language="English")[:60]
    )


def test_notes_and_tags_wording_fits_every_type():
    assert "meeting" not in llm.notes_block(["[00:00:01] x"])
    assert "meeting notes" not in llm.TAGS_PROMPT


@pytest.mark.parametrize(
    ("backend", "model", "url", "leaves"),
    [
        ("ollama", "qwen3.5:9b", "http://localhost:11434", False),
        ("ollama", "qwen3.5:9b", "127.0.0.1:11434", False),
        ("ollama", "qwen3.5:9b", "0.0.0.0", False),
        ("ollama", "qwen3.5:9b", "http://[::1]:11434", False),
        ("ollama", "qwen3.5:9b", "http://gpu.example.com:11434", True),
        ("ollama", "qwen3.5:9b", "http://localhost.example.com", True),
        ("ollama", "qwen3.5:9b", "http://[broken", True),
        ("ollama", "gpt-oss:120b-cloud", "http://localhost:11434", True),
        ("ollama", "glm-4.6:cloud", "http://localhost:11434", True),
        ("claude", "sonnet", "http://localhost:11434", True),
        ("copilot", "", "http://localhost:11434", True),
    ],
)
def test_leaves_machine(backend, model, url, leaves):
    assert llm.leaves_machine(backend, model, url) is leaves


class _Server:
    """A real HTTP server on this machine, for what a mocked transport would hide."""

    def __init__(self, models=()):
        import threading
        from http.server import BaseHTTPRequestHandler, HTTPServer

        requests = self.requests = []

        class Handler(BaseHTTPRequestHandler):
            def _reply(self, data):
                body = json.dumps(data).encode()
                self.send_response(200)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self):
                requests.append(self.path)
                self._reply({"models": list(models)})

            def do_POST(self):
                requests.append(self.path)
                self.rfile.read(int(self.headers["Content-Length"]))
                self._reply({"message": {"content": "# T"}, "done": True})

            def log_message(self, *args):
                pass

        self.server = HTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_port}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.server.shutdown()
        self.server.server_close()


@pytest.mark.parametrize("variable", ["HTTP_PROXY", "http_proxy", "ALL_PROXY"])
def test_local_ollama_is_never_called_through_a_proxy(monkeypatch, variable):
    for name in ("HTTP_PROXY", "ALL_PROXY", "NO_PROXY"):
        monkeypatch.delenv(name, raising=False)
        monkeypatch.delenv(name.lower(), raising=False)
    with _Server() as proxy, _Server([{"name": "m"}]) as ollama:
        monkeypatch.setenv(variable, proxy.url)
        llm.check(ollama.url, "m")
        assert llm.is_remote_model(ollama.url, "m") is False
        assert llm.polish("SECRET", "en", model="m", url=ollama.url) == "# T"
        assert proxy.requests == []
        assert ollama.requests == ["/api/tags", "/api/tags", "/api/chat"]
        # Another computer may well need the proxy.
        assert llm.polish("x", "en", model="m", url="http://ollama.invalid:1") == "# T"
        assert len(proxy.requests) == 1


def test_remote_model_behind_a_local_name(monkeypatch):
    models = [
        {"name": "my-notes:latest", "remote_model": "gpt-oss:120b", "remote_host": "https://x"},
        {"name": "qwen:9b"},
    ]
    _mock(monkeypatch, lambda r: httpx.Response(200, json={"models": models}))
    assert llm.is_remote_model("localhost", "my-notes")
    assert llm.is_remote_model("localhost", "My-Notes:latest")
    assert not llm.is_remote_model("localhost", "qwen:9b")
    with pytest.raises(llm.LLMError, match="not installed"):
        llm.is_remote_model("localhost", "other")


@pytest.mark.parametrize(
    "response",
    [
        lambda r: httpx.Response(500),
        lambda r: httpx.Response(200, content=b"no json"),
        lambda r: httpx.Response(200, json=[]),
        lambda r: httpx.Response(200, json={"models": None}),
    ],
)
def test_remote_model_lookup_never_guesses(monkeypatch, response):
    _mock(monkeypatch, response)
    with pytest.raises(llm.LLMError, match="didn't say"):
        llm.is_remote_model("localhost", "m")


def test_destination_names_the_host_without_the_password():
    url = "http://me:hunter2@gpu.example.com:11434"
    assert llm.destination("ollama", "m", url) == "m on gpu.example.com"
    assert "could not be read" in llm.destination("ollama", "m", "http://x:port")
    assert llm.destination("claude", "sonnet", url) == "sonnet (claude -p)"
    assert "cloud model" in llm.destination("ollama", "x:cloud", "localhost")


def _cancelled_run(cancel, ready, call):
    """Run ``call`` in a thread, cancel it once ``ready()``; returns what it raised."""
    import threading
    import time

    raised = []

    def run():
        try:
            call()
        except BaseException as e:
            raised.append(e)

    thread = threading.Thread(target=run)
    thread.start()
    give_up = time.monotonic() + 20
    while not ready() and time.monotonic() < give_up:
        time.sleep(0.01)
    cancel.set()
    thread.join(timeout=20)
    assert not thread.is_alive()
    return raised[0]


@pytest.mark.parametrize("tokens", [0, 1], ids=["before the first token", "while streaming"])
def test_cancel_a_hanging_ollama_closes_the_connection(monkeypatch, tokens):
    import socket
    import threading

    monkeypatch.setenv("NO_PROXY", "*")
    cancel, connected, closed = (threading.Event() for _ in range(3))

    def serve():
        conn, _ = server.accept()
        with conn:
            conn.recv(65536)
            connected.set()
            if tokens:
                line = json.dumps({"message": {"content": "Hi"}}).encode() + b"\n"
                head = b"HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\n\r\n"
                conn.sendall(head + b"%x\r\n%s\r\n" % (len(line), line))
            conn.settimeout(20)
            while conn.recv(65536):
                pass
            closed.set()

    with socket.create_server(("127.0.0.1", 0)) as server:
        threading.Thread(target=serve, daemon=True).start()
        url, seen = f"http://127.0.0.1:{server.getsockname()[1]}", []
        error = _cancelled_run(
            cancel,
            (lambda: seen) if tokens else connected.is_set,
            lambda: llm.polish(
                "x", "en", model="m", url=url, on_token=seen.append, cancel=cancel, timeout=60
            ),
        )
        assert isinstance(error, llm.Cancelled)
        assert closed.wait(20)  # so Ollama stops as well


def test_cancel_while_connecting(monkeypatch):
    import threading

    cancel, connecting, let_go = (threading.Event() for _ in range(3))

    def handler(request):
        connecting.set()
        let_go.wait(20)
        return httpx.Response(200, content='{"done": true}')

    _mock(monkeypatch, handler)
    error = _cancelled_run(
        cancel, connecting.is_set, lambda: llm.polish("x", "en", model="m", cancel=cancel)
    )
    let_go.set()
    assert isinstance(error, llm.Cancelled)


@pytest.mark.parametrize("stubborn", [False, True])
@pytest.mark.parametrize("name", ["claude", "copilot"])
def test_cancel_a_hanging_cli_ends_it_and_its_children(tmp_path, monkeypatch, name, stubborn):
    import os
    import threading

    pids = tmp_path / "pids"
    # A launcher, as npm makes them: the work is done by a child that keeps stdout open.
    _fake_claude(
        tmp_path,
        monkeypatch,
        f"""
import os, signal, subprocess, sys, time
if {stubborn}: signal.signal(signal.SIGTERM, signal.SIG_IGN)
child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
open({str(pids)!r} + ".tmp", "w").write(f"{{os.getpid()}} {{child.pid}} {{os.getcwd()}}")
os.replace({str(pids)!r} + ".tmp", {str(pids)!r})
child.wait()
time.sleep(60)
""",
        name=name,
    )
    cancel = threading.Event()
    error = _cancelled_run(
        cancel, pids.exists, lambda: llm.polish("x", "en", backend=name, cancel=cancel)
    )
    assert isinstance(error, llm.Cancelled)
    parent, child, cwd = pids.read_text().split()
    with pytest.raises(ChildProcessError):  # reaped, not left as a zombie
        os.waitpid(int(parent), os.WNOHANG)
    _wait_until_gone(int(child))
    assert not os.path.exists(cwd)


def _wait_until_gone(pid):
    """The orphan is reaped by init, which some containers don't have: a zombie counts."""
    import time
    from pathlib import Path

    for _ in range(500):
        stat = Path(f"/proc/{pid}/stat")
        try:
            __import__("os").kill(pid, 0)
            if stat.exists() and stat.read_text().rsplit(")", 1)[1].split()[0] == "Z":
                return
        except (ProcessLookupError, FileNotFoundError):
            return
        time.sleep(0.02)
    pytest.fail(f"process {pid} still runs")


def test_a_run_that_is_already_cancelled_sends_nothing(monkeypatch):
    import threading

    _mock(monkeypatch, lambda r: pytest.fail("sent"))
    cancel = threading.Event()
    cancel.set()
    with pytest.raises(llm.Cancelled):
        llm.polish("x", "en", model="m", cancel=cancel)


@pytest.mark.parametrize("body", ["not json", "[1]", '{"message": "x"}'])
def test_unreadable_answer_is_an_llm_error(monkeypatch, body):
    _mock(monkeypatch, lambda r: httpx.Response(200, content=body))
    with pytest.raises(llm.LLMError, match="unreadable"):
        llm.polish("x", "en", model="m")


def test_check_something_that_is_not_ollama(monkeypatch):
    _mock(monkeypatch, lambda r: httpx.Response(200, content="<html>"))
    with pytest.raises(llm.LLMError, match="like Ollama"):
        llm.check("localhost", "m")
