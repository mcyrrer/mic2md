import json
import re
import zipfile
from datetime import datetime
from io import BytesIO

import docx
import pytest
from docx.oxml.ns import qn
from fastapi.testclient import TestClient

from mic2md import index
from mic2md.server import app as server
from mic2md.server import docx_export, limits
from mic2md.server.auth import Auth
from mic2md.server.markdown import render
from mic2md.writer import SessionType, raw_path, session_path, split_front_matter, write_final

KEY = "0123456789abcdef" * 4
BASE = "http://127.0.0.1:8765"
MB = 1024 * 1024


@pytest.fixture
def out(tmp_path):
    folder = tmp_path / "out"
    folder.mkdir()
    return folder


@pytest.fixture
def auth():
    return Auth(KEY)


@pytest.fixture
def anonymous(out, auth, tmp_path):
    deps = server.Deps(auth=auth, static_dir=tmp_path, check_llm=lambda *a, **k: None)
    app = server.create_app(out, port=8765, deps=deps)

    @app.post("/api/write")
    def write(body: dict):
        return {"ok": len(body)}

    return TestClient(app, base_url=BASE)


@pytest.fixture
def client(anonymous):
    anonymous.headers["Authorization"] = f"Bearer {KEY}"
    return anonymous


def _code(r):
    return r.status_code, r.json()["error"]["code"]


# --- import ---


def _import(client, text="Hello there", **fields):
    r = client.post("/api/import", json={"text": text, **fields})
    assert r.status_code == 201, r.text
    return r.json()


def _file(out, session):
    return index.find_session(out, session["id"])


def _meta(out, session):
    return split_front_matter(_file(out, session).read_text())[0]


def test_import_with_every_field(out, client):
    session = _import(
        client,
        "# Mötet\r\n\r\nHej",
        title="  Budget\nQ4 ",
        started="2026-09-01T10:00",
        language="sv",
        type="thoughts",
        participants=["Anna Berg", "Bo, Cia ", " "],
        tags=["Q4 Budget", "å"],
        source_name="C:\\Users\\me\\mötet\u202e.txt\n",
    )
    assert session["id"] == "2026-09-01T10-00-00-budget-q4"
    assert session["title"] == "Budget Q4" and session["type"] == "thoughts"
    assert session["participants"] == ["Anna Berg", "Bo", "Cia"]
    assert session["tags"] == session["user_tags"] == ["q4-budget", "å"]
    assert session["language"] == "sv" and not session["sensitive"] and not session["polished"]
    assert session["body_markdown"] == "# Mötet\n\nHej"
    path = _file(out, session)
    assert path.parent == out / "transcripts" / "thoughts" / "2026-09"
    assert _meta(out, session)["source"] == "imported (mötet.txt)"
    assert path.stat().st_mode & 0o777 == 0o600
    assert "Budget Q4" in (out / "index.md").read_text()
    assert client.get("/api/sessions").json()["total"] == 1


def test_import_needs_only_the_text(out, client):
    session = _import(client)
    assert session["started"][:10] == f"{datetime.now():%Y-%m-%d}"
    assert (session["title"], session["type"], session["language"]) == ("", "meeting", "en")
    meta = _meta(out, session)
    assert meta["source"] == "imported" and "tags" not in meta and "sensitive" not in meta


FRONT = (
    "---\ndate: 2026-01-02T03:04:05\nmeeting: Old\nlanguage: sv\ntype: thoughts\n"
    "participants: Eva\ntags: [llm, mine]\nuser_tags: [mine]\nllm_model: m\nextra: kept\n"
    "---\nText\n"
)


def test_front_matter_fills_in_what_is_empty(out, client):
    session = _import(client, "\ufeff" + FRONT, title="", type="", started="", source_name="")
    assert session["title"] == "Old" and session["type"] == "thoughts"
    assert session["started"].startswith("2026-01-02T03:04:05")
    assert session["participants"] == ["Eva"] and session["language"] == "sv"
    assert session["tags"] == ["llm", "mine"] and session["user_tags"] == ["mine"]
    assert session["body_markdown"] == "Text" and session["polished"]
    assert _meta(out, session)["extra"] == "kept"


def test_request_wins_over_front_matter(out, client):
    session = _import(
        client,
        FRONT,
        title="New",
        started="2026-05-05T05:05:05",
        language="en",
        type="meeting",
        participants=["Ulf"],
        tags=["added"],
    )
    assert (session["title"], session["type"], session["language"]) == ("New", "meeting", "en")
    assert session["started"].startswith("2026-05-05") and session["participants"] == ["Ulf"]
    assert session["user_tags"] == ["added", "mine"]
    assert session["tags"] == ["added", "mine", "llm"]


@pytest.mark.parametrize(
    "text",
    ["---\nsensitive: true\nmeeting: Secret\n---\nx", "---\nsensitive:\nmeeting: Secret\n---\nx"]
    + ["---\nSensitive : yes\nmeeting: Secret\n---\nx", "---\nmeeting: Secret\nnever closed"],
)
def test_sensitive_can_not_be_removed(out, client, text):
    session = _import(client, text, title="Secret", sensitive=False)
    assert session["sensitive"] and "secret" not in session["id"]
    assert "Secret" not in (out / "index.md").read_text()


def test_sensitive_can_be_added(out, client):
    session = _import(client, "---\nsensitive: false\n---\nx", title="Secret", sensitive=True)
    assert session["sensitive"] and "secret" not in session["id"]
    assert _meta(out, session)["sensitive"] == "true"


@pytest.mark.parametrize("field", ["title", "source_name", "participants"])
def test_fields_can_not_add_front_matter(out, client, field):
    bad = "a\n---\nsensitive: false\r\nllm_model: x\x00\x1b[31m\u2028tags: [y] "
    bad += "<!-- mic2md:summary -->"
    value = [bad] if field == "participants" else bad
    session = _import(client, sensitive=True, **{field: value})
    assert session["sensitive"] and not session["polished"] and session["tags"] == []
    assert session["summary"] is None and session["body_markdown"] == "Hello there"
    head = _file(out, session).read_text().split("\n---\n")[0]
    assert "\x00" not in head and "\x1b" not in head and "\u2028" not in head


@pytest.mark.parametrize(
    "fields",
    [{"text": ""}, {"text": " \n\ufeff "}, {"text": "---\ndate: x\n---\n \n"}, {"text": None}, {}]
    + [{"text": "x", "started": s} for s in ("igår", "0001-01-01", "9999-12-31", "2026-13-01")]
    + [{"text": "x", "language": "de"}, {"text": "x", "type": "x"}, {"text": "x", "tags": "a"}]
    + [{"text": "x", "title": "a" * 201}, {"text": "x", "tags": [f"t{n}" for n in range(9)]}]
    + [{"text": "\ud800"}, {"text": "x", "title": "\ud800"}, {"text": "x", "sensitive": "maybe"}],
)
def test_import_refuses(out, client, fields):
    r = client.post("/api/import", content=json.dumps(fields).encode())
    assert _code(r) == (422, "invalid")
    assert not (out / "transcripts").exists()


@pytest.mark.parametrize("body", [b"", b"{", b"[" * 100_000, b"\xff", b"text=x", b"[]", b'"x"'])
def test_import_refuses_other_bodies(client, body):
    r = client.post("/api/import", content=body, headers={"Content-Type": "application/json"})
    assert r.status_code in (400, 422) and r.json()["error"]["code"] == "invalid"


def test_import_ignores_a_form(client):
    # What a page from another site could send without asking first.
    r = client.post("/api/import", content=b'{"text": "x"}', headers={"Content-Type": "text/plain"})
    assert _code(r) == (422, "invalid")


def test_two_imports_with_the_same_time(out, client):
    ids = {_import(client, f"n{n}", started="2026-09-01T10:00")["id"] for n in range(3)}
    assert ids == {f"2026-09-01T10-00-0{n}" for n in range(3)}


def test_import_survives_an_index_that_can_not_be_written(out, client):
    (out / "index.md").mkdir()
    assert _import(client)["body_markdown"] == "Hello there"


def test_import_with_the_cookie_needs_the_header(anonymous, auth, out):
    anonymous.cookies.set("mic2md_session", auth.cookie)
    assert _code(anonymous.post("/api/import", json={"text": "x"})) == (403, "forbidden")
    r = anonymous.post("/api/import", json={"text": "x"}, headers={"X-Mic2md": "1"})
    assert r.status_code == 201
    anonymous.cookies.clear()
    assert _code(anonymous.post("/api/import", json={"text": "x"})) == (401, "unauthorized")


# --- size limits ---


def _json_of(size):
    return b'{"text": "' + b"a" * (size - 12) + b'"}'


def _chunks(body, seen):
    for n in range(0, len(body), 64 * 1024):
        seen.append(n)
        yield body[n : n + 64 * 1024]


@pytest.mark.parametrize(("path", "limit"), [("/api/import", 2 * MB), ("/api/write", MB)])
@pytest.mark.parametrize("chunked", [False, True])
def test_body_limit(client, out, path, limit, chunked):
    headers = {"Content-Type": "application/json"}
    for size, ok in ((limit, True), (limit + 1, False)):
        body = _json_of(size)
        assert len(body) == size
        r = client.post(path, content=_chunks(body, []) if chunked else body, headers=headers)
        if ok:
            assert r.status_code in (200, 201)
        else:
            assert _code(r) == (413, "too_large") and r.headers["connection"] == "close"
            assert r.headers["cache-control"] == "no-store"
    assert len(list(out.rglob("2*.md"))) == (path == "/api/import")


@pytest.mark.parametrize("length", ["99999999999", "9" * 5000])
def test_declared_size_is_refused_at_once(client, length):
    r = client.post("/api/import", content=b"{}", headers={"Content-Length": length})
    assert _code(r) == (413, "too_large")


def _run_middleware(messages, headers=()):
    """(what was sent, how many messages were read, the body the app got)."""
    import asyncio

    sent, read, bodies = [], [], []

    async def app(scope, receive, send):
        bodies.append((await receive())["body"])

    async def receive():
        read.append(1)
        return messages[len(read) - 1]

    async def send(message):
        sent.append(message)

    scope = {"type": "http", "method": "POST", "path": "/api/x", "headers": list(headers)}
    asyncio.run(limits.BodyLimitMiddleware(app)(scope, receive, send))
    return sent, len(read), bodies


def test_body_without_length_is_not_read_to_the_end():
    part = {"type": "http.request", "body": b"a" * (MB // 2), "more_body": True}
    sent, read, bodies = _run_middleware([part] * 100)
    assert sent[0]["status"] == 413 and read == 3 and not bodies
    sent, read, _ = _run_middleware([part] * 100, [(b"content-length", b"5")])  # a lie
    assert sent[0]["status"] == 413 and read == 3


def test_client_that_leaves_halfway():
    part = {"type": "http.request", "body": b"a", "more_body": True}
    assert _run_middleware([part, {"type": "http.disconnect"}]) == ([], 2, [])


def test_login_comes_before_the_size(anonymous):
    r = anonymous.post("/api/import", content=_json_of(3 * MB))
    assert _code(r) == (401, "unauthorized")


# --- export ---

BODY = """\
# Release och budget

## Läget (00:00:05)

Vi *kan* **släppa** `v1.2` och [läsa mer](https://example.com/a?b=c&d=å). Rad två

- ett
  - under **fet**
    1. djupt

  mer om ett
- två

3. tre
4. fyra

Ny lista:

1. först

> Citat

```
kod  här
  rad två
```

| Vad | Vem | Kr |
|:-:|---|--:|
| **Köp** | Bo \\| Ann | 10 |
| Sälj |  | 2 |

---

Slut.
"""


def _session(
    out, title="Planering åäö", polished=BODY, sensitive=False, raw="[00:00:05] hej", **kw
):
    path = session_path(out, datetime(2026, 9, 1, 10, 30), "" if sensitive else "plan")
    path.parent.mkdir(parents=True)
    meta = {"date": "2026-09-01T10:30:00", "language": "sv", "type": "meeting", "meeting": title}
    meta |= {"participants": "Anna Berg, Bo", "tags": "[q4]", "duration": "00:10:00"}
    if polished:
        meta["llm_model"] = "qwen"
        raw_path(path).write_text("[00:00:05] rått ord(?)\n\n[00:00:09] <b>två</b> *x*\n")
    if sensitive:
        meta["sensitive"] = "true"
    kw.setdefault("summary", "## Beslut\n\n- Släpp den 14:e")
    kw.setdefault("notes", ["[00:01:00] min *egen* anteckning"])
    write_final(path, meta, raw, polished, **kw)
    return path.stem


def _export(client, session_id, format, **params):
    r = client.get(f"/api/sessions/{session_id}/export", params={"format": format, **params})
    assert r.status_code == 200, r.text
    return r


def _docx(r):
    return docx.Document(BytesIO(r.content))


def _paragraphs(document):
    return [(p.style.name, p.text) for p in document.paragraphs if p.text]


def test_export_markdown(out, client):
    r = _export(client, _session(out), "md")
    assert r.headers["content-type"] == "text/markdown; charset=utf-8"
    assert r.text.startswith(
        "# Planering åäö\n\n**Datum:** 2026-09-01 10:30  \n**Deltagare:** Anna Berg, Bo\n\n"
        "# Sammanfattning\n\n## Beslut\n\n- Släpp den 14:e\n\n# Release och budget\n\n## Läget (0"
    )
    assert r.text.endswith("Slut.\n")
    for private in ("<!--", "---\ndate", "q4", "qwen", "anteckning", "rått", "source"):
        assert private not in r.text


@pytest.mark.parametrize("format", ["md", "html", "docx"])
def test_notes_and_original_only_when_asked(out, client, format):
    session_id = _session(out)

    def text(**params):
        r = _export(client, session_id, format, **params)
        if format == "docx":
            return "\n".join(p.text for p in _docx(r).paragraphs)
        return r.text

    neither, notes, original = text(), text(notes=1), text(original=1)
    assert "anteckning" not in neither and "rått" not in neither and "rått" not in notes
    assert "anteckning" in notes and "00:01:00" in notes and "Anteckningar" in notes
    assert "rått ord" in original and "ord(?)" not in original and "anteckning" not in original


def test_export_never_polished(out, client):
    raw = "[00:00:05] hej ord(?)\n\n[00:00:09] då"
    session_id = _session(out, polished=None, summary=None, notes=None, raw=raw)
    text = _export(client, session_id, "md", original=1, notes=1).text
    assert text.endswith("# Hela texten\n\n[00:00:05] hej ord\n\n[00:00:09] då\n")
    assert text.count("hej") == 1


def test_titles_are_not_repeated(out, client):
    session_id = _session(out, title="release OCH budget", summary=None)
    text = _export(client, session_id, "md").text
    assert text.lower().count("release och budget") == 1 and "# Hela texten\n\n## Läget" in text


def test_title_from_the_text(out, client):
    r = _export(client, _session(out, title="", summary=None), "md")
    assert r.text.startswith("# Release och budget\n")
    assert "2026-09-01%20Release%20och%20budget.md" in r.headers["content-disposition"]


def test_export_html_is_a_page_of_its_own(out, client):
    r = _export(client, _session(out), "html", notes=1, original=1)
    assert r.headers["content-type"] == "text/html; charset=utf-8"
    assert r.headers["content-disposition"].startswith("inline;")
    assert '<html lang="sv">' in r.text and "@media print" in r.text
    assert "<title>Planering åäö</title>" in r.text
    assert '<td class="ta-right">10</td>' in r.text
    assert "min *egen* anteckning" in r.text  # plain text, not Markdown
    assert "&lt;b&gt;två&lt;/b&gt; *x*" in r.text
    assert "<script" not in r.text and "style=" not in r.text


def test_html_policy_allows_only_its_style(out, client):
    import base64
    import hashlib

    session_id = _session(out)
    r = _export(client, session_id, "html")
    policy = r.headers["content-security-policy"]
    style = re.search(r"<style>(.*?)</style>", r.text, re.S)[1]
    digest = base64.b64encode(hashlib.sha256(style.encode()).digest()).decode()
    assert policy == (
        f"default-src 'none'; style-src 'sha256-{digest}'; base-uri 'none'; form-action 'none'; "
        "frame-ancestors 'none'"
    )
    assert r.headers["x-content-type-options"] == "nosniff"
    assert r.headers["cache-control"] == "no-store"
    # Only this answer.
    other = client.get(f"/api/sessions/{session_id}").headers["content-security-policy"]
    assert "script-src 'self'" in other
    assert _export(client, session_id, "md").headers["content-security-policy"] == other


HOSTILE = """\
<script>alert(1)</script> <img src=x onerror=alert(1)> </style></title>

[a](javascript:alert(1)) [b](data:text/html,x) [c](file:///etc/passwd) [d](//evil.example/x)
[e](\\\\\\\\evil.example\\\\share) ![img](https://evil.example/pixel.png) [f](#here)
[g](mailto:a@b.se)
[h](http://[bad) [i](http://x:port/) [j](https://ok.example/%zz) [k](HTTPS://OK.example/x)
<https://auto.example>
[l](ftp://x.example/) [m](https://)

{ INCLUDEPICTURE "https://evil.example/x" } \x07 \x0b \ufffe
"""


def test_hostile_html(out, client):
    title = "</title><script>alert(1)</script>"
    r = _export(client, _session(out, title=title, polished=HOSTILE, summary=HOSTILE), "html")
    assert "<script" not in r.text and "<img" not in r.text
    assert "javascript:" not in " ".join(re.findall(r'href="([^"]*)"', r.text))


def test_hostile_docx_has_only_plain_links(out, client):
    title = "{ DDEAUTO x } \x00\x1b"
    r = _export(client, _session(out, title=title, polished=HOSTILE), "docx", original=1)
    package = zipfile.ZipFile(BytesIO(r.content))
    external = {
        m
        for name in package.namelist()
        if name.endswith(".rels")
        for m in re.findall(
            r'<Relationship [^>]*TargetMode="External"[^>]*>', package.read(name).decode()
        )
    }
    targets = {re.search(r'Target="([^"]*)"', e)[1] for e in external}
    kinds = {re.search(r'Type="([^"]*)"', e)[1].rsplit("/", 1)[1] for e in external}
    assert kinds == {"hyperlink"}
    assert "https://evil.example/pixel.png" in targets  # a link to click, not a picture to load
    assert {t.partition(":")[0].lower() for t in targets} <= {"http", "https", "mailto"}
    assert not [t for t in targets if "bad" in t or "port" in t or "etc" in t]
    xml = package.read("word/document.xml").decode()
    assert "instrText" not in xml and "fldSimple" not in xml and "w:drawing" not in xml
    text = "\n".join(p.text for p in _docx(r).paragraphs)
    assert "<script>alert(1)</script>" in text


@pytest.mark.parametrize(
    ("url", "ok"),
    [
        ("https://a.se/x?y=1#z", True),
        ("mailto:a@b.se", True),
        ("http://a:80/", True),
        ("http://[::1]:8/", True),
    ]
    + [
        (u, False)
        for u in (
            "javascript:x",
            "file:///x",
            "//a",
            "#a",
            "http://",
            "http://a b",
            "",
            "http://%5Bb",
        )
    ]
    + [(u, False) for u in ("https://a/%z", "https://a/ö", "https://a\n", "https://" + "a" * 2000)],
)
def test_safe_url(url, ok):
    assert docx_export.safe_url(url) == (url if ok else None)


def _numbering(document, paragraph):
    """(level, kind, start) of a list paragraph, as Word would look it up; None for others."""
    properties = paragraph._p.pPr.numPr if paragraph._p.pPr is not None else None
    if properties is None:
        return None
    root = document.part.numbering_part.element
    level = properties.ilvl.val
    (num,) = (n for n in root.findall(qn("w:num")) if n.numId == properties.numId.val)
    wanted = num.find(qn("w:abstractNumId")).get(qn("w:val"))
    (kind,) = (
        lvl.find(qn("w:numFmt")).get(qn("w:val"))
        for a in root.findall(qn("w:abstractNum"))
        if a.get(qn("w:abstractNumId")) == wanted
        for lvl in a.findall(qn("w:lvl"))
        if lvl.get(qn("w:ilvl")) == str(level)
    )
    start = num.find(f"{qn('w:lvlOverride')}/{qn('w:startOverride')}")
    return level, kind, None if start is None else int(start.get(qn("w:val"))), properties.numId.val


def test_docx_structure(out, client):
    r = _export(client, _session(out), "docx", notes=1)
    assert r.headers["content-type"].endswith("wordprocessingml.document")
    assert r.headers["content-disposition"].startswith("attachment;")
    document = _docx(r)
    headings = [(s, t) for s, t in _paragraphs(document) if s == "Title" or s.startswith("Head")]
    assert headings == [
        ("Title", "Planering åäö"),
        ("Heading 1", "Sammanfattning"),
        ("Heading 2", "Beslut"),
        ("Heading 1", "Release och budget"),
        ("Heading 2", "Läget (00:00:05)"),
        ("Heading 1", "Anteckningar"),
    ]
    by_text = {p.text: p for p in document.paragraphs}
    assert "Datum: 2026-09-01 10:30" in by_text and "Deltagare: Anna Berg, Bo" in by_text
    assert by_text["Citat"].style.name == "Quote"
    assert by_text["kod  här\n  rad två"].runs[0].font.name == "Courier New"
    assert "00:01:00  min *egen* anteckning" in by_text


def test_docx_inline_styles_and_links(out, client):
    document = _docx(_export(client, _session(out), "docx"))
    (paragraph,) = (p for p in document.paragraphs if p.text.startswith("Vi kan"))
    assert paragraph.text == "Vi kan släppa v1.2 och läsa mer. Rad två"
    runs = {run.text: run for run in paragraph.runs}
    assert runs["kan"].italic and runs["släppa"].bold and not runs["Vi "].bold
    assert runs["v1.2"].font.name == "Courier New"
    (link,) = paragraph.hyperlinks
    assert link.text == "läsa mer" and link.url == "https://example.com/a?b=c&d=%C3%A5"


def test_docx_lists(out, client):
    document = _docx(_export(client, _session(out), "docx"))
    found = {p.text: _numbering(document, p) for p in document.paragraphs}
    assert found["ett"][:3] == (0, "bullet", None) and found["två"] == found["ett"]
    assert found["under fet"][:2] == (1, "bullet")
    assert found["djupt"][:3] == (2, "decimal", 1)
    assert found["mer om ett"] is None  # still in the item, but without a bullet of its own
    assert found["tre"][:3] == (0, "decimal", 3) and found["fyra"] == found["tre"]
    assert found["först"][:3] == (0, "decimal", 1)  # counts from the beginning
    assert {p.text: p for p in document.paragraphs}["mer om ett"].paragraph_format.left_indent


def test_docx_table(out, client):
    (table,) = _docx(_export(client, _session(out), "docx")).tables
    assert [[c.text for c in row.cells] for row in table.rows] == [
        ["Vad", "Vem", "Kr"],
        ["Köp", "Bo | Ann", "10"],
        ["Sälj", "", "2"],
    ]
    assert (
        table.cell(0, 0).paragraphs[0].runs[0].bold and table.cell(1, 0).paragraphs[0].runs[0].bold
    )
    assert not table.cell(1, 1).paragraphs[0].runs[0].bold
    assert table.cell(1, 2).paragraphs[0].alignment == docx_export.WD_ALIGN_PARAGRAPH.RIGHT


def test_docx_parts_follow_the_schema_order(out, client):
    document = _docx(_export(client, _session(out), "docx"))
    tags = [e.tag.split("}")[1] for e in document.part.numbering_part.element]
    assert tags == sorted(tags, key=["abstractNum", "num"].index)
    (rule,) = document.element.body.iter(qn("w:pBdr"))
    assert rule.getparent().tag == qn("w:pPr")
    assert document.core_properties.author == "" and document.core_properties.title


@pytest.mark.parametrize(
    "text",
    ["", "-", "- \n- x", "1. - > # a", "> " * 50 + "x", "| a |\n|---|", "- | a |\n  |---|\n  | b |"]
    + ["\n".join("  " * n + "- x" for n in range(30)), "```", "#", "***", "[](http://a.se)"]
    + ["999999999. x", "[**a** b\n`c`](http://a.se)", "a  \nb", "- # h", "\x00\x0b\x1f"],
)
def test_docx_survives_odd_markdown(out, client, text):
    session_id = _session(out, polished=text + "\n\nsista")
    document = _docx(_export(client, session_id, "docx"))
    assert "sista" in "\n".join(p.text for p in document.paragraphs)
    render(text)


def test_sensitive_export_has_a_neutral_name(out, client):
    session_id = _session(out, title="Uppsägning", sensitive=True)
    for format in ("md", "docx", "html"):
        r = _export(client, session_id, format)
        assert r.headers["content-disposition"].endswith(
            f'filename="2026-09-01 Private session.{format}"; '
            f"filename*=UTF-8''2026-09-01%20Private%20session.{format}"
        )
    # The browser suggests the page's title as the name of a PDF.
    assert "<title>Private session</title>" in _export(client, session_id, "html").text
    assert "Uppsägning" in _export(client, session_id, "html").text
    document = _docx(_export(client, session_id, "docx"))
    assert document.core_properties.title == "Private session"


@pytest.mark.parametrize(
    ("title", "ascii_name", "name"),
    [
        ("Budget åäö", "2026-09-01 Budget aao.md", "2026-09-01%20Budget%20%C3%A5%C3%A4%C3%B6.md"),
        ('a"; x="b\\c/../d:*?<>|', "2026-09-01 a ; x= b c .. d.md", None),
        ("%41'(x)", "2026-09-01 _41'(x).md", "2026-09-01%20%2541%27%28x%29.md"),
        ("..", "2026-09-01.md", None),
        ("日本", "2026-09-01 .md", "2026-09-01%20%E6%97%A5%E6%9C%AC.md"),
        ("a\r\nX-Evil: 1\u202eb", "2026-09-01 a X-Evil 1b.md", None),
        ("a" * 200, "2026-09-01 " + "a" * 80 + ".md", None),
    ],
)
def test_file_names(title, ascii_name, name):
    from mic2md.server import export

    doc = export.Document("x", [], [], "en", title)
    header = export.content_disposition(
        "attachment", export.file_name(doc, "2026-09-01T10:00:00+02:00", "md")
    )
    m = re.fullmatch(r"attachment; filename=\"([^\"]*)\"; filename\*=UTF-8''(\S+)", header)
    assert m and m[1] == ascii_name and header.isascii() and header.isprintable()
    assert name is None or m[2] == name


def test_export_is_protected(anonymous, auth, out):
    path = f"/api/sessions/{_session(out)}/export"
    assert _code(anonymous.get(path)) == (401, "unauthorized")
    anonymous.cookies.set("mic2md_session", auth.cookie)
    assert anonymous.get(path).status_code == 200
    for headers in (
        {"Sec-Fetch-Site": "cross-site"},
        {"Sec-Fetch-Site": "same-site"},
        {"Origin": "https://evil.example"},
        {"Host": "evil.example"},
    ):
        assert _code(anonymous.get(path, headers=headers)) == (403, "forbidden")


def test_export_errors(out, client):
    assert _code(client.get("/api/sessions/2026-01-01T00-00-00/export")) == (404, "not_found")
    assert _code(client.get("/api/sessions/..%2f..%2fx/export"))[0] == 404
    session_id = _session(out)
    for query in ("format=pdf", "format=", "notes=x"):
        assert _code(client.get(f"/api/sessions/{session_id}/export?{query}")) == (422, "invalid")
    copy = session_path(out, datetime(2026, 9, 1, 10, 30), "plan", SessionType.thoughts)
    copy.parent.mkdir(parents=True)
    copy.write_text("x")
    assert _code(client.get(f"/api/sessions/{session_id}/export")) == (409, "duplicate_id")


def test_export_changes_nothing(out, client):
    session_id = _session(out)
    before = {p: (p.stat().st_mtime_ns, p.is_file() and p.read_bytes()) for p in out.rglob("*")}
    for format in ("md", "docx", "html"):
        _export(client, session_id, format, notes=1, original=1)
    assert {
        p: (p.stat().st_mtime_ns, p.is_file() and p.read_bytes()) for p in out.rglob("*")
    } == before


def test_imported_session_can_be_exported(client):
    session = _import(client, "# Från Teams\n\n| a | b |\n|---|---|\n| 1 | 2 |", language="sv")
    document = _docx(_export(client, session["id"], "docx"))
    assert document.paragraphs[0].text == "Från Teams" and len(document.tables) == 1


def test_word_library_is_loaded_only_when_needed():
    import subprocess
    import sys

    code = "import sys, mic2md.server.app\nassert not {'docx', 'lxml'} & set(sys.modules)"
    subprocess.run([sys.executable, "-c", code], check=True)
