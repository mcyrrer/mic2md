import threading
from datetime import datetime

import httpx
import pytest
from typer.testing import CliRunner

from mic2md import cli, web
from mic2md.writer import SessionType, session_path, write_final


def _session(out, started, title, kind=SessionType.meeting, tags="", summary=None, raw="hello"):
    path = session_path(out, started, title, kind)
    path.parent.mkdir(parents=True, exist_ok=True)
    meta = {"date": started.isoformat(), "meeting": title, "type": kind.value}
    if tags:
        meta["tags"] = tags
    write_final(path, meta, raw, None, summary=summary)
    return path


@pytest.fixture
def out(tmp_path):
    _session(tmp_path, datetime(2026, 9, 1, 10, 0, 0), "Old plan", tags="release", summary="S1")
    _session(tmp_path, datetime(2026, 9, 2, 11, 0, 0), "Ideas", SessionType.thoughts, tags="misc")
    return tmp_path


def _serve(out):
    server = web.make_server(out, "127.0.0.1", 0)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


@pytest.fixture
def client(out):
    server = _serve(out)
    base = f"http://127.0.0.1:{server.server_address[1]}"
    with httpx.Client(base_url=base) as c:
        yield c, server
    server.shutdown()
    server.server_close()


def test_list_shows_sessions_newest_first(client):
    r = client[0].get("/")
    assert r.status_code == 200
    assert r.text.index("Ideas") < r.text.index("Old plan")
    assert "2026-09-02" in r.text and "11:00" in r.text and "release" in r.text
    assert "/s/transcripts/" in r.text


def test_list_empty_folder(tmp_path):
    assert "No transcripts yet." in web.render_list([])
    server = _serve(tmp_path)
    try:
        r = httpx.get(f"http://127.0.0.1:{server.server_address[1]}/")
        assert r.status_code == 200 and "No transcripts yet." in r.text
    finally:
        server.shutdown()
        server.server_close()


def test_filter_by_type(client):
    r = client[0].get("/?type=thoughts")
    assert "<td>Ideas</td>" in r.text and "<td>Old plan</td>" not in r.text


def test_filter_by_tag(client):
    r = client[0].get("/?tag=release")
    assert "<td>Old plan</td>" in r.text and "<td>Ideas</td>" not in r.text


def test_search_title_case_insensitive(client):
    r = client[0].get("/?q=PLAN")
    assert "<td>Old plan</td>" in r.text and "<td>Ideas</td>" not in r.text


def test_session_page_has_summary_notes_transcript(out, client):
    path = next(out.rglob("*old-plan.md"))
    path.write_text(path.read_text() + "\n[00:00:05] NOTE: remember this\n")
    r = client[0].get("/s/" + path.relative_to(out).as_posix())
    assert r.status_code == 200
    for h in ("<h2>Summary</h2>", "<h2>Notes</h2>", "<h2>Transcript</h2>"):
        assert h in r.text
    assert "remember this" in r.text and "S1" in r.text and "hello" in r.text


def test_session_page_without_summary(out, client):
    path = next(out.rglob("*ideas.md"))
    r = client[0].get("/s/" + path.relative_to(out).as_posix())
    assert r.status_code == 200 and "<h2>Summary</h2>" not in r.text


def test_html_in_file_is_escaped(tmp_path):
    p = _session(tmp_path, datetime(2026, 9, 3, 9, 0, 0), "T", raw="<script>alert(1)</script>")
    html = web.render_session(p)
    assert "<script>" not in html and "&lt;script&gt;" in html


def test_path_traversal_returns_404(out, client):
    (out / "index.md").write_text("# secret\n")
    for path in (
        "/s/../index.md",
        "/s/%2e%2e%2findex.md",
        "/s/..%2Findex.md",
        "/s//etc/passwd",
        "/s/transcripts/notes.txt",
    ):
        assert client[0].get(path).status_code == 404, path


def test_cli_web_missing_folder_exits_1(tmp_path):
    result = CliRunner().invoke(cli.app, ["web", "-o", str(tmp_path / "nope")])
    assert result.exit_code == 1
    assert "No such folder:" in result.output


def test_server_binds_localhost_and_is_read_only(out, client):
    c, server = client
    assert server.server_address[0] == "127.0.0.1"
    before = {p: p.stat().st_mtime_ns for p in out.rglob("*") if p.is_file()}
    c.get("/")
    assert c.post("/").status_code == 405
    assert c.get("/", headers={"Host": "evil.example"}).status_code == 403
    assert "default-src 'none'" in c.get("/").headers["content-security-policy"]
    assert before == {p: p.stat().st_mtime_ns for p in out.rglob("*") if p.is_file()}


def test_sensitive_title_is_only_on_the_session_page(tmp_path):
    from mic2md import index

    path = session_path(tmp_path, datetime(2026, 9, 3, 9, 0, 0))
    path.parent.mkdir(parents=True)
    write_final(path, {"meeting": "Layoffs", "tags": "[secret]", "sensitive": "true"}, "x", None)

    listing = web.render_list(index.collect(tmp_path))
    assert "Private session" in listing
    assert "Layoffs" not in listing and "secret" not in listing
    page = web.render_session(path)
    assert "<title>Private session</title>" in page and "<h1>Layoffs</h1>" in page
