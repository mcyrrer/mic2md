import json
import os
import random
import sqlite3
import stat
import threading
import time
from datetime import datetime, timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from typer.testing import CliRunner

from mic2md import cli, search, settings
from mic2md.search import FIELDS, MAX_HITS, SearchIndex
from mic2md.server import app as server
from mic2md.server.auth import Auth
from mic2md.server.sessions import SessionStore
from mic2md.writer import SessionType, raw_path, session_path, write_final

KEY = "0123456789abcdef" * 4
BASE = "http://127.0.0.1:8765"


def _session(out, started, title="", kind=SessionType.meeting, raw="hello", polished=None, **kw):
    summary, notes, original = (kw.pop(k, None) for k in ("summary", "notes", "original"))
    path = session_path(out, started, title, kind)
    path.parent.mkdir(parents=True, exist_ok=True)
    meta = {"date": started.isoformat(), "language": "sv", "type": kind.value, "meeting": title}
    if polished:
        meta["llm_model"] = "m"
    write_final(path, {**meta, **kw}, raw, polished, summary=summary, notes=notes)
    if original:
        raw_path(path).write_text(original)
    return path


@pytest.fixture(autouse=True)
def cache(tmp_path, monkeypatch):
    folder = tmp_path / "cache"
    monkeypatch.setenv("MIC2MD_CACHE_DIR", str(folder))
    return folder


@pytest.fixture
def out(tmp_path):
    folder = tmp_path / "out"
    folder.mkdir()
    return folder


@pytest.fixture
def client(out, tmp_path):
    deps = server.Deps(auth=Auth(KEY), static_dir=tmp_path, check_llm=lambda *a, **k: None)
    app = server.create_app(out, port=8765, deps=deps)
    return TestClient(app, base_url=BASE, headers={"Authorization": f"Bearer {KEY}"})


def _find(client, q="", **params):
    r = client.get("/api/search", params={"q": q, **params})
    assert r.status_code == 200, r.text
    return r.json()


def _titles(client, q="", **params):
    return [i["session"]["title"] for i in _find(client, q, **params)["items"]]


def _hits(client, q):
    (item,) = _find(client, q)["items"]
    return item["hits"]


def _db(out):
    return search.database_path(out)


# --- matching ---


def test_every_field_is_found_with_its_place(out, client):
    _session(
        out,
        datetime(2026, 9, 1, 10),
        "Titelord",
        participants="Deltagarord Berg, Bo",
        summary="## Beslut\n\n- **Summeringsord** gäller",
        notes=["[00:01:02] Anteckningsord här"],
        polished="# T\n\nInledningsord\n\n## Budget (00:09:20)\n\nText.\n\nSen **textord** sist.",
        original="[00:09:20] ja\n\n[00:09:31] ett originalord(?) till\n",
    )
    expected = {
        "titelord": ("title", None, "", "Titelord", ""),
        "deltagarord": ("participants", None, "", "Deltagarord", " Berg, Bo"),
        "summeringsord": ("summary", None, "", "Summeringsord", " gäller"),
        "anteckningsord": ("notes", 62, "", "Anteckningsord", " här"),
        "inledningsord": ("body", None, "", "Inledningsord", ""),
        "textord": ("body", 560, "Sen ", "textord", " sist."),
        "originalord": ("original", 571, "ett ", "originalord", " till"),
    }
    for word, (field, at, before, match, after) in expected.items():
        assert _hits(client, word) == [
            {"field": field, "at": at, "before": before, "match": match, "after": after}
        ]


def test_swedish_letters_are_letters_of_their_own(out, client):
    _session(out, datetime(2026, 9, 1), "A", raw="Vi pratade om hörn och ÅR")
    _session(out, datetime(2026, 9, 2), "B", raw="We heard a horn, ar")
    assert _titles(client, "hörn") == _titles(client, "HÖRN") == ["A"]
    assert _titles(client, "horn") == ["B"]
    assert _titles(client, "år") == ["A"] and _titles(client, "ar") == ["B"]
    # The same letter written as "o" and combining dots, as macOS often does.
    assert _titles(client, "ho\u0308rn") == ["A"]
    _session(out, datetime(2026, 9, 3), "C", raw="ett ho\u0308rn till")
    assert _titles(client, "hörn") == ["C", "A"]


def test_all_words_and_the_beginning_of_the_last(out, client):
    _session(out, datetime(2026, 9, 1), "A", raw="budget för release", participants="Erik")
    assert _titles(client, "release budget") == ["A"]
    assert _titles(client, "budget rel") == ["A"]
    assert _titles(client, "bud release") == []
    assert _titles(client, "erik budget") == ["A"]  # in different fields
    assert _titles(client, "budget saknas") == []
    assert _titles(client, "r") == []  # one letter is a word, not a beginning


def test_changes_to_the_words_with_signs(out, client):
    _session(out, datetime(2026, 9, 1), "A", raw="Se Q4-budget och C++ samt foo_bar, kl 10:30")
    for q in ("q4-budget", "Q4-bud", '"q4 budget"', "10:30", "foo_bar", "C++", "budget -", "* q4"):
        assert _titles(client, q) == ["A"], q
    assert _titles(client, "budget-q4") == []


@pytest.mark.parametrize(
    "q",
    ['"', '""', '"budget', "budget*", "*", "-budget", "NEAR(a b)", "NEAR", "NOT budget", "OR"]
    + ["title:budget", "{title body}: x", "^budget", "(budget", ")", "a AND", "budget + x", "'"]
    + ["🎉", "🎉 budget", "budget\x00x", "\x00", "\x01\x02", "\\", ";DROP TABLE docs", "%", "ẞ"]
    + ["\u0301", "क्षि", "\ud7ff\ue000", " ", "", "a" * 200, '" ' * 100, "a " * 100, "日本語"],
)
def test_queries_are_never_syntax(out, client, q):
    _session(out, datetime(2026, 9, 1), "A", raw="budget x (budget) near")
    found = _find(client, q)
    assert found["total"] == len(found["items"]) <= 1
    assert _titles(client, "budget") == ["A"]


def test_random_queries_do_not_fail(out):
    _session(out, datetime(2026, 9, 1), "A", raw="budget x (budget) near")
    ix, rnd = SearchIndex(out), random.Random(3)
    paths = list(SessionStore(out).by_path())
    for _ in range(500):
        q = "".join(rnd.choice("\"'*-+^:(){} aäNEARORbudget\x00\x01\u0308🎉\\") for _ in range(20))
        ix.search(q, paths)
    assert _db(out).exists() and ix._memory is None


def test_long_query_is_refused_without_repeating_it(client):
    r = client.get("/api/search", params={"q": "hemligt" * 1500})
    assert r.status_code == 422 and r.json()["error"]["code"] == "invalid"
    assert "hemligt" not in r.text


# --- filters, order and pages ---


def test_filters(out, client):
    kw = {"raw": "budget"}
    _session(out, datetime(2026, 9, 1, 0, 5), "A", tags="[q4]", participants="Erik Lund, Bo", **kw)
    _session(out, datetime(2026, 9, 2, 23, 59), "B", SessionType.thoughts, **kw)
    _session(out, datetime(2026, 10, 1), "C", tags="[q4, x]", participants="Åsa Ek", **kw)
    find = lambda **p: sorted(_titles(client, "budget", **p))  # noqa: E731
    assert find() == find(type="", tag="", person="") == ["A", "B", "C"]
    assert client.get("/api/search?q=budget&from=&to=").json()["total"] == 3
    assert find(type="thoughts") == ["B"]
    assert find(tag="Q4") == ["A", "C"]
    assert find(person="erik") == ["A"] and find(person="åsa e") == ["C"]
    assert find(person="asa") == []
    assert find(**{"from": "2026-09-02"}) == ["B", "C"]
    assert find(to="2026-09-02") == ["A", "B"]
    assert find(**{"from": "2026-09-01", "to": "2026-09-01"}) == ["A"]
    assert _find(client, "budget", tag="x", limit=1)["total"] == 1


@pytest.mark.parametrize(
    "query",
    ["from=<b>", "to=2026-13-01", "limit=0", "limit=101", "offset=-1", "offset=9" + "9" * 40]
    + ["type=x", "person=" + "x" * 201],
)
def test_wrong_parameters(client, query):
    r = client.get("/api/search?q=a&" + query)
    assert r.status_code == 422 and "<b>" not in r.text


def test_order_is_relevance_then_date(out, client):
    filler = "ord " * 200
    _session(out, datetime(2026, 9, 1), "Budget", raw=filler)
    _session(out, datetime(2026, 9, 2), "Same", raw=f"budget {filler}")
    _session(out, datetime(2026, 9, 3), "Same", raw=f"budget {filler}")
    found = _find(client, "budget")
    assert [i["session"]["started"][:10] for i in found["items"]] == [
        "2026-09-01",
        "2026-09-03",
        "2026-09-02",
    ]
    pages = [_find(client, "budget", limit=1, offset=n) for n in range(4)]
    assert [p["total"] for p in pages] == [3] * 4
    assert [i for p in pages for i in p["items"]] == found["items"]


# --- hits ---


def test_hits_are_few_and_short(out, client):
    lines = "\n\n".join(f"{'före ' * 100}budget {'efter ' * 100}" for _ in range(50))
    _session(out, datetime(2026, 9, 1), "Budget", polished=lines + "\n\n" + "budgetx" * 5000)
    hits = _hits(client, "budget")
    assert 1 < len(hits) <= MAX_HITS
    for h in hits:
        assert len(h["before"]) <= search.BEFORE + 1 and len(h["after"]) <= search.AFTER + 1
        assert len(h["match"]) <= search.MATCH
    assert hits[1]["before"].startswith("…") and hits[1]["after"].endswith("…")


def test_hits_prefer_places_with_every_word(out, client):
    raw = "[00:00:01] budget\n\n[00:00:02] release\n\n[00:00:03] en budget för nästa release"
    _session(out, datetime(2026, 9, 1), "A", raw=raw)
    first = _hits(client, "release budget")[0]
    assert first["at"] == 3 and first["match"] == "budget" and first["after"].endswith("release")
    raw = "\n\n".join(["budget"] * 9 + ["release"])
    path = _session(out, datetime(2026, 9, 1), "A", raw=raw)
    assert {h["match"] for h in _hits(client, "release budget")} == {"release", "budget"}
    path.unlink()
    _session(out, datetime(2026, 9, 1), "A", raw="x login bug y")
    assert _hits(client, "login bug")[0]["match"] == "login bug"


def test_polished_and_original_of_the_same_place_is_one_hit(out, client):
    path = _session(
        out,
        datetime(2026, 9, 1),
        "A",
        polished="# T\n\n## Ett (00:00:00)\n\nbudget\n\n## Två (00:05:00)\n\nannat",
        original="[00:00:02] budget\n\n[00:05:10] budget igen\n",
    )
    assert [(h["field"], h["at"]) for h in _hits(client, "budget")] == [
        ("body", 0),
        ("original", 310),  # that section doesn't say it
    ]
    text = path.read_text()
    path.write_text(text.replace(" (00:00:00)", "").replace(" (00:05:00)", ""))
    assert [(h["field"], h["at"]) for h in _hits(client, "budget")] == [("body", None)]


def test_never_polished_text_is_only_the_original(out, client):
    _session(out, datetime(2026, 9, 1), "A", raw="[00:00:07] budget")
    assert [(h["field"], h["at"]) for h in _hits(client, "budget")] == [("original", 7)]


def test_hits_are_plain_text(out, client):
    body = (
        "- [ ] **Köp** `budget` av [Bo](http://x.example/)\n\n"
        "| Vad | Vem |\n|---|:-:|\n| budget | <script>x</script> |\n\n1. a \\* budget"
    )
    _session(out, datetime(2026, 9, 1), "A", polished=body)
    hits = [h["before"] + h["match"] + h["after"] for h in _hits(client, "budget")]
    assert hits == ["Köp budget av Bo", "budget · <script>x</script>", "a * budget"]


def test_marks_in_the_text_do_not_move_the_match(out, client):
    _session(out, datetime(2026, 9, 1), "A", raw="a\x01b\x02c budget \x02 d\x00")
    (hit,) = _hits(client, "budget")
    assert (hit["before"], hit["match"]) == ("a b c ", "budget")


def test_sensitive_session_is_found_but_shows_nothing(out, client):
    path = _session(
        out,
        datetime(2026, 9, 1),
        "Uppsägning",
        raw="hemlig budget",
        participants="Erik",
        tags="[hr]",
        sensitive="true",
    )
    for q in ("uppsägning", "budget", "erik"):
        found = _find(client, q)
        (item,) = found["items"]
        assert item["hits"] == [] and item["session"]["title"] == ""
        assert item["session"]["tags"] == item["session"]["participants"] == []
        assert "Uppsägning" not in json.dumps(found, ensure_ascii=False)
    assert _titles(client, "budget", tag="hr") == _titles(client, "budget", person="erik") == []
    # The mark is also in the index, so a list read just before it was set shows no text.
    _, (found,) = SearchIndex(out).search("budget", [str(path)])
    assert found.hits == []


def test_same_id_twice_finds_both(out, client):
    _session(out, datetime(2026, 9, 1), raw="budget")
    _session(out, datetime(2026, 9, 1), kind=SessionType.thoughts, raw="budget")
    found = _find(client, "budget")
    assert found["total"] == 2 and all(i["session"]["duplicate"] for i in found["items"])


# --- following the files ---


def test_changes_by_other_programs_show_at_once(out, client):
    path = _session(out, datetime(2026, 9, 1), "A", polished="gammal", original="först")
    assert _titles(client, "gammal") == _titles(client, "först") == ["A"]
    info = path.stat()
    path.write_text(path.read_text().replace("gammal", "nyttig"))
    os.utime(path, ns=(info.st_atime_ns, info.st_mtime_ns))  # same time, same size
    assert _titles(client, "gammal") == [] and _titles(client, "nyttig") == ["A"]
    raw_path(path).write_text("sedan")
    assert _titles(client, "först") == [] and _titles(client, "sedan") == ["A"]
    moved = path.with_name("2026-09-05T10-00-00.md")
    path.rename(moved)
    assert _titles(client, "nyttig") == ["A"] and _titles(client, "sedan") == []
    moved.unlink()
    assert _titles(client, "nyttig") == []


def test_unchanged_files_are_not_read_again(out, client, monkeypatch):
    _session(out, datetime(2026, 9, 1), "A", raw="budget")
    assert _titles(client, "budget") == ["A"]
    monkeypatch.setattr(search, "_document", lambda *a: pytest.fail("read again"))
    assert _titles(client, "budget") == ["A"]


def test_links_out_of_the_folder_are_not_indexed(out, client, tmp_path):
    secret = tmp_path / "secret.md"
    secret.write_text("hemligt")
    path = _session(out, datetime(2026, 9, 1), "A", polished="x")
    raw_path(path).symlink_to(secret)
    path.with_name("2026-09-02T10-00-00.md").symlink_to(secret)
    assert _titles(client, "hemligt") == []


@pytest.mark.parametrize(
    "content",
    [b"", b"\xff\xfe\x00budget", b"---\nbroken", b"[" * 50_000, b"[a](" * 20_000, b"|" * 50_000]
    + [b"\\" * 50_000, b"*" * 50_000, b"---\nllm_model: x\n---\n" + b"# a (" * 20_000],
)
def test_odd_files_do_not_stop_the_search(out, client, content):
    path = _session(out, datetime(2026, 9, 1), "A")
    path.write_bytes(content)
    _session(out, datetime(2026, 9, 2), "B", raw="hittas")
    started = time.monotonic()
    assert _titles(client, "hittas") == ["B"]
    assert time.monotonic() - started < 5


def test_a_file_that_can_not_be_parsed_is_skipped(out, client, monkeypatch, caplog):
    _session(out, datetime(2026, 9, 1), "A")
    monkeypatch.setattr(search, "_document", lambda *a: 1 / 0)
    assert _titles(client, "hello") == []
    assert "ZeroDivisionError" in caplog.text


# --- the database ---


def _mode(path):
    return stat.S_IMODE(path.stat().st_mode)


def test_database_is_private_and_outside_the_output_folder(out, client, cache):
    old = os.umask(0)
    try:
        _session(out, datetime(2026, 9, 1), "A", raw="budget")
        _find(client, "budget")
    finally:
        os.umask(old)
    db = _db(out)
    assert db.parent == cache / "search" and _mode(db.parent) == 0o700
    assert {_mode(p) for p in db.parent.iterdir()} == {0o600}
    assert not [p for p in out.rglob("*") if "sqlite" in p.name]
    db.chmod(0o644)
    db.parent.chmod(0o755)
    _find(client, "budget")
    assert _mode(db) == 0o600 and _mode(db.parent) == 0o700


def test_search_dir(monkeypatch, tmp_path):
    monkeypatch.delenv("MIC2MD_CACHE_DIR")
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path))
    assert settings.search_dir() == tmp_path / "mic2md" / "search"
    monkeypatch.delenv("XDG_CACHE_HOME")
    assert settings.search_dir() == Path.home() / ".cache" / "mic2md" / "search"


def test_cache_inside_the_output_folder_is_not_used(out, client, monkeypatch):
    monkeypatch.setenv("MIC2MD_CACHE_DIR", str(out / "cache"))
    _session(out, datetime(2026, 9, 1), "A", raw="budget")
    assert _titles(client, "budget") == ["A"]
    assert not (out / "cache").exists()


@pytest.mark.parametrize("secure_delete", [True, False])
def test_deleted_text_leaves_the_database_file(out, monkeypatch, secure_delete):
    if not secure_delete:  # an older SQLite
        monkeypatch.setattr(search, "_FTS_SECURE_DELETE", False)
    _session(out, datetime(2026, 9, 1), "A", raw="annat")
    text = " ".join(f"zqhemlighet{n}" for n in range(3000))
    path = _session(out, datetime(2026, 9, 2), "Zqtitel", raw=f"[00:00:01] {text}")
    ix = SearchIndex(out)
    ix.refresh()
    assert b"zqhemlighet" in _db(out).read_bytes() and b"Zqtitel" in _db(out).read_bytes()
    path.unlink()
    ix.refresh()
    left = b"".join(p.read_bytes() for p in _db(out).parent.iterdir())
    for part in (b"zqhem", b"Zqtitel", b"zqtitel", path.name.encode()):
        assert part not in left
    assert ix.search("annat", [str(p) for p in out.rglob("*.md")])[0] == 1


def _break(db, how):
    if how == "missing":
        db.unlink()
    elif how == "garbage":
        db.write_bytes(b"not a database" * 1000)
    elif how == "truncated":
        os.truncate(db, db.stat().st_size // 2)
    elif how == "zeroed":
        data = bytearray(db.read_bytes())
        data[4096:] = bytes(len(data) - 4096)
        db.write_bytes(data)
    elif how in ("version", "tables"):
        with sqlite3.connect(db) as c:
            c.execute("PRAGMA user_version=99" if how == "version" else "DROP TABLE docs")


@pytest.mark.parametrize(
    "how", ["missing", "garbage", "truncated", "zeroed", "version", "tables", "empty"]
)
def test_broken_database_is_rebuilt(out, client, how):
    for day in range(1, 9):
        _session(out, datetime(2026, 9, day), "A", raw="budget " * 500)
    assert _find(client, "budget")["total"] == 8
    if how == "empty":
        _db(out).write_bytes(b"")
    _break(_db(out), how)
    assert _find(client, "budget")["total"] == 8
    with sqlite3.connect(_db(out)) as c:  # on disk again, not only in memory
        assert c.execute("SELECT count(*) FROM files").fetchone()[0] == 8
        assert c.execute("PRAGMA user_version").fetchone()[0] == search.SCHEMA


def test_locked_database_falls_back_to_memory(out, client, monkeypatch, caplog):
    _session(out, datetime(2026, 9, 1), "A", raw="budget")
    _find(client, "budget")
    _session(out, datetime(2026, 9, 2), "B", raw="budget")
    other = sqlite3.connect(_db(out), isolation_level=None)
    other.execute("BEGIN EXCLUSIVE")
    assert _titles(client, "budget") == ["B", "A"]
    assert "using memory" in caplog.text
    _session(out, datetime(2026, 9, 3), "C", raw="budget")
    started = time.monotonic()
    assert _titles(client, "budget") == ["C", "B", "A"]  # memory follows the files too
    assert time.monotonic() - started < 0.9  # and doesn't wait for the lock again
    other.execute("ROLLBACK")
    later = time.monotonic() + 100
    monkeypatch.setattr(search.time, "monotonic", lambda: later)
    assert _titles(client, "budget") == ["C", "B", "A"]
    assert other.execute("SELECT count(*) FROM files").fetchone()[0] == 3


def test_another_process_that_keeps_the_index(out, client, monkeypatch):
    monkeypatch.setattr(search, "_LOCK_WAIT_S", 0.05)
    _session(out, datetime(2026, 9, 1), "A", raw="budget")
    search._private_folder(out)
    with search._locked(_db(out)):
        assert _titles(client, "budget") == ["A"]
        _db(out).write_bytes(b"")
        with pytest.raises(OSError):
            search.clear(out)


@pytest.mark.parametrize("how", ["file", "link", "read-only"])
def test_unusable_cache_folder(out, client, cache, tmp_path, monkeypatch, how):
    _session(out, datetime(2026, 9, 1), "A", raw="budget")
    if how == "file":
        cache.write_text("")
    elif how == "link":
        cache.mkdir()
        (tmp_path / "elsewhere").mkdir()
        (cache / "search").symlink_to(tmp_path / "elsewhere")
    else:
        real = search._open

        def read_only(db):
            real(db).close()
            return sqlite3.connect(f"file:{db}?mode=ro", uri=True, isolation_level=None)

        monkeypatch.setattr(search, "_open", read_only)
    assert _titles(client, "budget") == ["A"]
    assert not list((tmp_path / "elsewhere").glob("*"))


def test_threads_and_two_servers(out):
    for day in range(1, 20):
        _session(out, datetime(2026, 9, day), "A", raw="budget " * 100)
    servers, failed = [SearchIndex(out), SearchIndex(out)], []
    paths = list(SessionStore(out).by_path())

    def look(n):
        try:
            for i in range(10):
                if n == 0:
                    _session(out, datetime(2026, 9, 1), "A", raw=f"budget {i}")
                assert servers[n % 2].search("budget", paths)[0] >= 18
        except BaseException as e:
            failed.append(e)

    threads = [threading.Thread(target=look, args=(n,)) for n in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert not failed and all(s._memory is None for s in servers)


def test_folders_have_their_own_index(out, tmp_path):
    other = tmp_path / "other"
    a, b = _session(out, datetime(2026, 9, 1), raw="ett"), _session(other, datetime(2026, 9, 1))
    assert SearchIndex(out).search("ett", [str(a)])[0] == 1
    assert SearchIndex(other).search("ett", [str(b)])[0] == 0
    assert _db(out) != _db(other)


def test_reindex_clears_the_index(out, client):
    _session(out, datetime(2026, 9, 1), "A", raw="budget")
    result = CliRunner().invoke(cli.app, ["reindex", "-o", str(out)])
    assert result.exit_code == 0 and "search index" not in result.output
    assert not _db(out).parent.exists()
    _find(client, "budget")
    result = CliRunner().invoke(cli.app, ["reindex", "-o", str(out)])
    assert result.exit_code == 0 and "search index" in result.output
    assert not _db(out).exists()
    assert _titles(client, "budget") == ["A"]


def test_searching_writes_nothing_in_the_output_folder(out, client):
    _session(out, datetime(2026, 9, 1), "A", raw="budget")
    before = {p: p.stat().st_mtime_ns for p in out.rglob("*")}
    _find(client, "budget")
    assert {p: p.stat().st_mtime_ns for p in out.rglob("*")} == before


def test_search_needs_the_key(client):
    r = client.get("/api/search?q=a", headers={"Authorization": "Bearer x"})
    assert r.status_code == 401


def test_many_sessions_are_fast(out):
    for n in range(300):
        _session(out, datetime(2026, 1, 1) + timedelta(hours=n), raw="budget " * 50)
    ix, paths = SearchIndex(out), list(SessionStore(out).by_path())
    ix.search("budget", paths)
    started = time.perf_counter()
    assert ix.search("saknas", paths)[0] == 0
    assert time.perf_counter() - started < 0.5  # generous, for a slow test machine


def test_fields_match_the_api():
    from typing import get_args

    from mic2md.server.schemas import SearchHit

    assert get_args(SearchHit.model_fields["field"].annotation) == tuple(FIELDS)
