"""``GET /api/sessions/{id}/export``: one session as Markdown, Word or a page to print."""

from __future__ import annotations

import base64
import hashlib
import re
import unicodedata
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from html import escape
from typing import Literal, NamedTuple
from urllib.parse import quote

from fastapi import APIRouter, Request
from fastapi.responses import Response

from mic2md.actions import HEADINGS
from mic2md.index import PRIVATE_TITLE
from mic2md.server import markdown
from mic2md.server.auth import OWN_CSP
from mic2md.server.importing import one_line
from mic2md.server.schemas import Action, ErrorBody, Line, Note, Session
from mic2md.server.sessions import SessionStore
from mic2md.transcriber import split_uncertain
from mic2md.writer import NOTES_HEADINGS, format_duration

Format = Literal["md", "docx", "html"]
DOCX = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
_LABELS = {
    "en": {
        "date": "Date",
        "participants": "Participants",
        "summary": "Summary",
        **HEADINGS["en"],
        "due": "due",
        "body": "Full text",
        "notes": NOTES_HEADINGS["en"],
        "original": "Original transcript",
        "meeting": "Meeting",
        "thoughts": "Thoughts",
    },
    "sv": {
        "date": "Datum",
        "participants": "Deltagare",
        "summary": "Sammanfattning",
        **HEADINGS["sv"],
        "due": "senast",
        "body": "Hela texten",
        "notes": NOTES_HEADINGS["sv"],
        "original": "Ursprunglig text",
        "meeting": "Möte",
        "thoughts": "Tankar",
    },
}
_FIRST_HEADING = re.compile(r"\A\s*# +([^\n]+)(?:\n|\Z)")
# A line of what was said, right below another one: Markdown would join them.
_NEXT_LINE = re.compile(r"(?<!\n)\n(?=\[[0-9]{1,3}:[0-9]{2}:[0-9]{2}\] )")
_MARKER = re.compile(r"^[ \t]*<!-- /?(?:mic2md|voice2text):[a-z]+ -->[ \t]*\n?", re.M)

_CSS = """
:root { color-scheme: light; }
body { max-width: 46rem; margin: 2.5rem auto; padding: 0 1.25rem; color: #1a1a1a; background: #fff;
  font: 11pt/1.5 system-ui, -apple-system, "Segoe UI", sans-serif; overflow-wrap: anywhere; }
h1, h2, h3, h4 { line-height: 1.25; margin: 1.4em 0 .4em; break-after: avoid; }
h1 { font-size: 1.45rem; }
header h1 { font-size: 1.9rem; margin-top: 0; }
h2 { font-size: 1.15rem; }
h3, h4, h5, h6 { font-size: 1rem; }
dl { margin: 0; }
dl div { display: flex; gap: .5em; }
dt { font-weight: 600; }
dt::after { content: ":"; }
dd { margin: 0; }
table { border-collapse: collapse; width: 100%; margin: .8em 0; }
th, td { border: 1px solid #999; padding: .3em .5em; text-align: left; vertical-align: top;
  overflow-wrap: break-word; } /* "anywhere" lets a wide column squeeze the others to a letter */
tr { break-inside: avoid; }
thead { display: table-header-group; }
.ta-center { text-align: center; }
.ta-right { text-align: right; }
pre { white-space: pre-wrap; background: #f4f4f4; padding: .6em; }
code { font-family: ui-monospace, Menlo, Consolas, monospace; font-size: .92em; }
blockquote { margin: .8em 0; padding-left: 1em; border-left: 3px solid #bbb; }
.lines { list-style: none; padding: 0; }
.lines li { margin: .35em 0; }
time { font-variant-numeric: tabular-nums; color: #555; }
a { color: #0b57a4; }
@page { margin: 2cm; }
@media print {
  body { max-width: none; margin: 0; padding: 0; font-size: 10.5pt; }
  a { color: inherit; }
  p, li { orphans: 2; widows: 2; }
}
"""
# Only this style sheet: no script, no other style, nothing loaded, not shown inside other pages.
PAGE_CSP = (
    "default-src 'none'; style-src 'sha256-"
    + base64.b64encode(hashlib.sha256(_CSS.encode()).digest()).decode()
    + "'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'"
)


class TextLine(NamedTuple):
    """Plain text, not Markdown."""

    at: int | None
    text: str
    done: bool | None = None  # None: not something to do

    @property
    def box(self) -> str:
        return "" if self.done is None else "☑ " if self.done else "☐ "


@dataclass(frozen=True)
class Section:
    heading: str
    markdown: str = ""
    lines: list[TextLine] = field(default_factory=list)


@dataclass(frozen=True)
class Document:
    title: str
    facts: list[tuple[str, str]]  # e.g. ("Date", "2026-09-23 20:15")
    sections: list[Section]
    language: str
    # The title that may leave the document: in its file name and window title.
    outer_title: str


def _plain(text: str) -> str:
    """A heading's Markdown as plain text."""
    try:
        tokens = markdown.parse(text)
    except markdown.TooComplex:
        return text
    return "".join(
        c.content or " " * (c.type in ("softbreak", "hardbreak"))
        for t in tokens
        for c in t.children or []
    )


def _lines(items: list[Line] | list[Note]) -> list[TextLine]:
    return [TextLine(item.at, item.text) for item in items]


def _to_do(action: Action, due: str) -> TextLine:
    owner = action.owner + "?" * bool(action.owner and not action.owner_confirmed)  # as in the file
    details = ", ".join(d for d in (owner, action.due and f"{due} {action.due}") if d)
    return TextLine(None, action.text + (f" ({details})" if details else ""), action.done)


def build(session: Session, *, notes: bool = False, original: bool = False) -> Document:
    """What to export, in order. The typed notes and the original only when asked for."""
    language = session.language if session.language in _LABELS else "en"
    label = _LABELS[language]
    body = _MARKER.sub("", session.body_markdown).strip()
    if not session.polished:
        body = _NEXT_LINE.sub("\n\n", split_uncertain(body)[0])
    own_title = ""
    if m := _FIRST_HEADING.match(body):
        own_title, body = _plain(m[1].rstrip(" \t#") or m[1][0]), body[m.end() :].strip()
    title = one_line(session.title) or own_title or label[session.type.value]
    sections = []
    if session.summary:
        sections.append(Section(label["summary"], _MARKER.sub("", session.summary).strip()))
    if session.actions:
        to_do = [_to_do(a, label["due"]) for a in session.actions]
        sections.append(Section(label["action"], lines=to_do))
    if session.decisions:
        decided = [TextLine(None, d.text) for d in session.decisions]
        sections.append(Section(label["decision"], lines=decided))
    if body:
        # The polished text's own title says more than "Full text", unless it is the same.
        repeated = own_title.casefold() in ("", title.casefold())
        sections.append(Section(label["body"] if repeated else own_title, body))
    if notes and session.notes:
        sections.append(Section(label["notes"], lines=_lines(session.notes)))
    if original and session.original and session.polished:  # else it is the text above
        sections.append(Section(label["original"], lines=_lines(session.original)))
    started = datetime.fromisoformat(session.started)
    facts = [(label["date"], f"{started:%Y-%m-%d %H:%M}")]
    if session.participants:
        facts.append((label["participants"], ", ".join(map(one_line, session.participants))))
    outer = PRIVATE_TITLE if session.sensitive else title
    return Document(title, facts, sections, language, outer)


def clock(seconds: int) -> str:
    return format_duration(timedelta(seconds=seconds))


# Signs that mean something in Markdown: anywhere, first in a word, as "&lt;", or first in a line.
_SIGNS = re.compile(
    r"[\\`*_\[\]<>~]|(?<!\S)#|&(?=#?[0-9A-Za-z]{1,32};)|(?<![^\n])[-+=|]"
    r"|(?<![^\n])[0-9]{1,9}(?=[.)](?:\s|\Z))"
)


def _escape_markdown(text: str) -> str:
    return _SIGNS.sub(lambda m: m[0] + "\\" if m[0].isdigit() else "\\" + m[0], text)


def to_markdown(doc: Document) -> str:
    parts = [f"# {_escape_markdown(doc.title)}"]
    # Two spaces at the end: a line break.
    parts.append("  \n".join(f"**{name}:** {_escape_markdown(value)}" for name, value in doc.facts))
    for section in doc.sections:
        parts.append(f"# {_escape_markdown(section.heading)}")
        if section.markdown:
            parts.append(section.markdown)
        if section.lines:
            parts.append(
                "\n".join(
                    "- "
                    + ("" if done is None else "[x] " if done else "[ ] ")
                    + (f"**{clock(at)}** " if at is not None else "")
                    + _escape_markdown(text)
                    for at, text, done in section.lines
                )
            )
    return "\n\n".join(parts) + "\n"


def to_html(doc: Document) -> str:
    """A page of its own, for the browser's print dialog. Contains no script."""

    def item(line: TextLine) -> str:
        stamp = f"<time>{clock(line.at)}</time> " if line.at is not None else ""
        return f"<li>{line.box}{stamp}{escape(line.text)}</li>\n"

    facts = "".join(f"<div><dt>{escape(n)}</dt><dd>{escape(v)}</dd></div>\n" for n, v in doc.facts)
    sections = "".join(
        f"<section>\n<h1>{escape(s.heading)}</h1>\n"
        + (markdown.render(s.markdown, doc.language) if s.markdown else "")
        + (f'<ul class="lines">\n{"".join(map(item, s.lines))}</ul>\n' if s.lines else "")
        + "</section>\n"
        for s in doc.sections
    )
    return (
        f'<!doctype html>\n<html lang="{doc.language}">\n<head>\n<meta charset="utf-8">\n'
        '<meta name="viewport" content="width=device-width, initial-scale=1">\n'
        f"<title>{escape(doc.outer_title)}</title>\n<style>{_CSS}</style>\n</head>\n<body>\n"
        f"<main>\n<header>\n<h1>{escape(doc.title)}</h1>\n<dl>\n{facts}</dl>\n</header>\n"
        f"{sections}</main>\n</body>\n</html>\n"
    )


def file_name(doc: Document, started: str, suffix: str) -> str:
    """``2026-09-23 Budget.docx``: safe on macOS, Windows and Linux."""
    title = re.sub(r'[/\\:*?"<>|]+', " ", one_line(unicodedata.normalize("NFC", doc.outer_title)))
    title = " ".join(title.split())[:80].strip(" .")
    return f"{started[:10]} {title}".strip() + f".{suffix}"


def content_disposition(kind: Literal["inline", "attachment"], name: str) -> str:
    """The name for old programs in ASCII, and as it is (RFC 5987)."""
    ascii_name = unicodedata.normalize("NFKD", name).encode("ascii", "ignore").decode()
    ascii_name = re.sub(r'["\\%/:]', "_", ascii_name)  # "／" becomes "/" above
    return f"{kind}; filename=\"{ascii_name}\"; filename*=UTF-8''{quote(name, safe='')}"


def create_router(store: SessionStore) -> APIRouter:
    router = APIRouter(prefix="/api")

    @router.get(
        "/sessions/{session_id}/export",
        response_class=Response,
        responses={
            200: {
                "description": "The file.",
                "content": {"text/markdown": {}, "text/html": {}, DOCX: {}},
            },
            404: {"model": ErrorBody},
            409: {"model": ErrorBody},
        },
    )
    def export_session(
        request: Request,
        session_id: str,
        format: Format = "md",
        notes: bool = False,
        original: bool = False,
    ) -> Response:
        """Title, date, participants, summary, actions, decisions and text. Your typed notes and
        the original transcript only with `notes=1` and `original=1`. `html` is a page to print,
        shown in the browser."""
        session = store.get(session_id)
        doc = build(session, notes=notes, original=original)
        kind = "attachment"
        if format == "docx":
            from mic2md.server.docx_export import to_docx

            content, media_type = to_docx(doc), DOCX
        elif format == "html":
            content, media_type = to_html(doc), "text/html; charset=utf-8"
            kind = "inline"
            request.scope[OWN_CSP] = PAGE_CSP
        else:
            content, media_type = to_markdown(doc), "text/markdown; charset=utf-8"
        name = file_name(doc, session.started, format)
        headers = {"Content-Disposition": content_disposition(kind, name)}
        return Response(content, media_type=media_type, headers=headers)

    return router
