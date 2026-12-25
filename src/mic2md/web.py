"""Read-only local web page that lists saved sessions and shows one of them."""

from __future__ import annotations

from html import escape
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, quote, unquote, urlsplit

from mic2md import index
from mic2md.writer import (
    TRANSCRIPTS_DIR,
    extract_notes,
    extract_summary,
    is_sensitive,
    parse_document,
    split_front_matter,
)

CSP = "default-src 'none'; style-src 'unsafe-inline'"
ALLOWED_HOSTS = {"127.0.0.1", "localhost"}
STYLE = """
body{font-family:-apple-system,BlinkMacSystemFont,"Segoe UI",sans-serif;margin:2rem auto;
max-width:60rem;padding:0 1rem;color:#222;background:#fafafa}
table{border-collapse:collapse;width:100%}
th,td{text-align:left;padding:.4rem .6rem;border-bottom:1px solid #ddd}
pre{white-space:pre-wrap;word-wrap:break-word;background:#fff;border:1px solid #ddd;
padding:.8rem;border-radius:4px;font-family:inherit}
form{margin-bottom:1rem}input,select,button{margin-right:.4rem;padding:.3rem}
.tag{background:#e8eef5;border-radius:3px;padding:0 .3rem;margin-right:.2rem}
@media(max-width:600px){.hide-small{display:none}}
"""


def _page(title: str, body: str) -> str:
    return (
        '<!doctype html><html lang="en"><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width, initial-scale=1">'
        f"<title>{escape(title)}</title><style>{STYLE}</style></head>"
        f"<body>{body}</body></html>"
    )


def render_list(entries: list[index.Entry], type: str = "", tag: str = "", q: str = "") -> str:
    """The list page. ``type``, ``tag`` and ``q`` (title text) filter the entries."""
    types = sorted({str(e.session_type) for e in entries})
    tags = sorted({t for e in entries for t in e.tags})
    shown = [
        e
        for e in entries
        if (not type or str(e.session_type) == type)
        and (not tag or tag in e.tags)
        and (not q or q.lower() in e.meeting.lower())
    ]

    def option(value: str, current: str) -> str:
        sel = " selected" if value == current else ""
        return f'<option value="{escape(value)}"{sel}>{escape(value)}</option>'

    body = ["<h1>Transcripts</h1>"]
    body.append(
        '<form method="get" action="/">'
        '<select name="type"><option value="">All types</option>'
        + "".join(option(t, type) for t in types)
        + '</select><select name="tag"><option value="">All tags</option>'
        + "".join(option(t, tag) for t in tags)
        + f'</select><input name="q" placeholder="Search title" value="{escape(q, quote=True)}">'
        "<button>Filter</button></form>"
    )
    if not shown:
        body.append("<p>No transcripts yet.</p>" if not entries else "<p>No matching sessions.</p>")
    else:
        rows = []
        for e in shown:
            href = "/s/" + quote(e.path.as_posix())
            tag_html = " ".join(f'<span class="tag">{escape(t)}</span>' for t in e.tags)
            rows.append(
                f'<tr><td><a href="{href}">{e.started:%Y-%m-%d}</a></td>'
                f'<td class="hide-small">{e.started:%H:%M}</td>'
                f"<td>{escape(str(e.session_type))}</td>"
                f"<td>{escape(e.meeting)}</td><td>{tag_html}</td></tr>"
            )
        body.append(
            '<table><tr><th>Date</th><th class="hide-small">Time</th><th>Type</th>'
            "<th>Title</th><th>Tags</th></tr>" + "".join(rows) + "</table>"
        )
    return _page("Transcripts", "".join(body))


def render_session(path: Path) -> str:
    """The page of one session file. The summary section shows only if the file has one."""
    text = path.read_text(encoding="utf-8")
    meta, _ = split_front_matter(text)
    _, transcript = parse_document(text)
    summary = extract_summary(text)
    notes = extract_notes(text)
    title = meta.get("meeting") or path.stem
    body = ['<p><a href="/">&larr; All sessions</a></p>', f"<h1>{escape(title)}</h1>"]
    if meta:
        body.append(
            "<ul>"
            + "".join(f"<li><b>{escape(k)}:</b> {escape(v)}</li>" for k, v in meta.items())
            + "</ul>"
        )
    if summary:
        body.append(f"<h2>Summary</h2><pre>{escape(summary)}</pre>")
    if notes:
        body.append("<h2>Notes</h2><pre>" + escape("\n".join(notes)) + "</pre>")
    body.append(f"<h2>Transcript</h2><pre>{escape(transcript)}</pre>")
    # The page title ends up in the browser's history, so it stays neutral too.
    return _page(index.PRIVATE_TITLE if is_sensitive(meta) else title, "".join(body))


def resolve_session(output_dir: Path, relpath: str) -> Path | None:
    """The session file for ``relpath`` (relative to ``output_dir``), or None if not allowed."""
    if not relpath or "\x00" in relpath:
        return None
    root = (output_dir / TRANSCRIPTS_DIR).resolve()
    try:
        path = (output_dir / relpath).resolve()
    except (OSError, ValueError):
        return None
    if not path.is_relative_to(root) or not path.is_file():
        return None
    if not index._SESSION_NAME.match(path.name):
        return None
    return path


def _host_ok(host: str) -> bool:
    name = host if host.endswith("]") else host.rsplit(":", 1)[0]
    return name in ALLOWED_HOSTS


def make_server(output_dir: Path, host: str, port: int) -> ThreadingHTTPServer:
    class Handler(BaseHTTPRequestHandler):
        def _send(self, status: int, html: str) -> None:
            data = html.encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Content-Security-Policy", CSP)
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self) -> None:
            if not _host_ok(self.headers.get("Host", "")):
                self._send(403, _page("Forbidden", "<p>Forbidden.</p>"))
                return
            parts = urlsplit(self.path)
            try:
                if parts.path == "/":
                    qs = parse_qs(parts.query)

                    def first(key: str) -> str:
                        return qs.get(key, [""])[0]

                    entries = index.collect(output_dir)
                    self._send(200, render_list(entries, first("type"), first("tag"), first("q")))
                    return
                if parts.path.startswith("/s/"):
                    path = resolve_session(output_dir, unquote(parts.path[3:]))
                    if path is not None:
                        self._send(200, render_session(path))
                        return
                self._send(404, _page("Not found", "<p>Not found.</p>"))
            except (OSError, UnicodeDecodeError):
                self._send(500, _page("Error", "<p>Could not read the file.</p>"))

        def _method_not_allowed(self) -> None:
            self.send_response(405)
            self.send_header("Allow", "GET")
            self.send_header("Content-Length", "0")
            self.end_headers()

        do_POST = do_PUT = do_DELETE = do_PATCH = _method_not_allowed

        def log_message(self, format: str, *args) -> None:  # noqa: A002
            pass

    return ThreadingHTTPServer((host, port), Handler)
