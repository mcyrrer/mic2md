"""Stand-in for the real API, for developing and testing the web UI. Standard library only.

    python tests/ui/fake_server.py --demo      # click around with a simulated recording

It serves the UI's static files and the calls in docs/superpowers/plans/2026-12-25-web-ui.md that
the UI uses, with that plan's headers. Everything is kept in memory. ``ui.test.js`` steers it
through ``POST /__test/<command>``: see ``Fake.command``.
"""

from __future__ import annotations

import argparse
import copy
import json
import queue
import re
import sys
import threading
import time
from datetime import datetime
from html import escape
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, quote, unquote, urlsplit

STATIC = Path(__file__).resolve().parents[2] / "src" / "mic2md" / "server" / "static"
TYPES = {
    ".html": "text/html; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".js": "text/javascript; charset=utf-8",
    ".svg": "image/svg+xml",
    ".woff2": "font/woff2",
    ".txt": "text/plain; charset=utf-8",
}
CSP = (
    "default-src 'none'; script-src 'self'; style-src 'self'; font-src 'self'; "
    "img-src 'self' data:; connect-src 'self'; base-uri 'none'; form-action 'self'; "
    "frame-ancestors 'none'"
)
SETTABLE = {
    "signed_in",
    "sessions",
    "tags",
    "status",
    "calendar",
    "devices",
    "recording",
    "models",
    "settings",
    "glossary",
    "templates",
    "indexing",
}
ACTIVE = {"loading", "recording", "finishing"}
BUSY = {"waiting", "running"}
BUILTIN = "Executive summary\n   Max 3 bullet points.\n\n2. Open questions"
HOSTILE = '<img src=x onerror="window.pwned=1"><script>window.pwned=1</script>'


def session(id: str, title: str, **changes: Any) -> dict[str, Any]:
    item = {
        "id": id,
        "title": title,
        "type": "meeting",
        "started": id[:10] + "T" + id[11:19].replace("-", ":"),
        "duration": 2520,
        "language": "sv",
        "participants": ["Anna Berg", "Erik Lund", "Sara Holm"],
        "tags": [],
        "sensitive": False,
        "polished": True,
        "has_summary": True,
        "failed_steps": [],
        "open_actions": 0,
        "duplicate": False,
        "user_tags": [],
        "revision": "r1",
        "summary": "",
        "summary_html": None,
        "body_html": "",
        "body_markdown": "",
        "original": None,
        "notes": [],
        "actions": [],
        "decisions": [],
        "llm_model": "qwen3.5:9b",
        "summary_model": "qwen3.5:9b",
        "whisper_model": "large",
        "summary_edited": False,
        "body_edited": False,
        "name_shows_title": False,
        "missing": 0,
        "unsaved": [],
        "job": None,
    }
    return item | changes


def line(at: int | None, text: str, *uncertain: str) -> dict[str, Any]:
    return {"at": at, "text": text, "uncertain": list(uncertain)}


def action(n: int, text: str, owner: str = "", **changes: Any) -> dict[str, Any]:
    item = {"n": n, "text": text, "done": False, "owner": owner, "owner_confirmed": bool(owner)}
    return item | {"due": "", "at": None} | changes


def sample_sessions() -> list[dict[str, Any]]:
    return [
        session(
            "2026-12-22T10-00-00-releaseplanering-2-4",
            "Releaseplanering 2.4",
            tags=["release-2-4", "inloggning", "dokumentation"],
            summary="## Det viktigaste\n\n- Version 2.4 släpps den 14 januari.",
            body_markdown="# Releaseplanering 2.4\n\nIdag ska vi prata om releasen av 2.4.",
            summary_html="<h2>Det viktigaste</h2>\n<ul>\n<li>Version 2.4 släpps den 14 januari, en "
            "vecka senare än planerat.</li>\n<li>Inloggningsfelet måste vara löst innan "
            "testperioden börjar.</li>\n</ul>\n<h2>Öppna frågor</h2>\n<table>\n<thead><tr>"
            "<th>#</th><th>Fråga</th><th>Sammanhang</th></tr></thead>\n<tbody><tr><td>1</td>"
            "<td>Ska pilotkunderna få versionen tidigare?</td><td>Togs upp av Anna (00:16:20)</td>"
            "</tr></tbody>\n</table>\n",
            body_html="<h1>Releaseplanering 2.4</h1>\n"
            "<p>Idag ska vi prata om releasen av 2.4.</p>\n"
            "<h2>Inloggningen (00:03:15)</h2>\n<p>Supporten har fått in många ärenden om "
            "inloggningen den här veckan. Erik tar inloggningsfelet. Det måste vara klart före "
            "testperioden.</p>\n<h2>Nytt datum (00:16:20)</h2>\n<p>Då flyttar vi releasen till den "
            "14 januari.</p>\n",
            original=[
                line(12, "Eh då kör vi, idag ska vi prata om, om releasen av två punkt fyra."),
                line(
                    190, "Supporten har fått in rätt många ärenden om inloggningen den här veckan."
                ),
                line(
                    560,
                    "Erik du tar inloggningsfelet va, klart innan testperioden.",
                    "testperioden",
                ),
                line(980, "Då säger vi så, vi flyttar till fjortonde januari."),
                line(1420, "Installationsguiden är ju helt gammal, Sara kan du ta den?", "sara"),
            ],
            notes=[{"at": 190, "text": "Kolla med supporten hur många som har drabbats"}],
            actions=[
                action(1, "Rätta inloggningsfelet", "Erik Lund", due="2027-01-08", at=560),
                action(2, "Boka testperiod med pilotkunderna", "Anna Berg", owner_confirmed=False),
            ],
            decisions=[{"n": 1, "text": "Releasen flyttas till den 14 januari", "at": 980}],
        ),
        session(
            "2026-12-21T16-20-00",
            "Tankar om sökfunktionen",
            type="thoughts",
            duration=540,
            participants=[],
            tags=["sök", "idéer"],
            summary_html="<ul>\n<li>Sökningen bör gå igenom hela texten.</li>\n</ul>\n",
            body_html="<p>Det är svårt att hitta något.</p>\n",
        ),
        session(
            "2026-12-18T13-00-00",
            "Lönesamtal med Erik",
            sensitive=True,
            participants=["Erik Lund"],
            tags=["lön"],
            actions=[action(1, "Höj Eriks lön", "Maria Ek", owner_confirmed=False, at=60)],
            decisions=[{"n": 1, "text": "Lönen höjs", "at": 60}],
            summary_html="<p>Genomgång av året.</p>\n",
            body_html="<p>Vi tittar på målen igen i mars.</p>\n",
        ),
        session(
            "2026-12-17T09-00-00-budgetavstamning-q1",
            "Budgetavstämning Q1",
            duration=3720,
            participants=["Anna Berg", "Maria Ek"],
            tags=["budget", "q1"],
            polished=False,
            has_summary=False,
            failed_steps=["polish", "tags", "actions", "summary"],
            body_html="<p>[00:00:20] Okej budgeten för första kvartalet</p>\n",
            body_markdown="[00:00:20] Okej budgeten för första kvartalet(?), vi ligger lite över.",
            original=[
                line(20, "Okej budgeten för första kvartalet, vi ligger lite över.", "kvartalet")
            ],
        ),
        session(
            "2026-12-16T09-00-00-hostile",
            f'{HOSTILE} & "titel"',
            participants=[HOSTILE],
            tags=["<b>x</b>"],
            # What markdown-it gives with HTML and unsafe links turned off.
            summary_html="<p>&lt;script&gt;window.pwned=1&lt;/script&gt; "
            "[x](javascript:alert(1))</p>\n",
            body_html="<p>&lt;img src=x onerror=window.pwned=1&gt; "
            '<a href="https://example.com/">ut</a> <a href="annan-fil.md">in</a></p>\n',
            original=[line(5, HOSTILE, "script")],
            notes=[{"at": None, "text": HOSTILE}, {"at": 5, "text": HOSTILE}],
            actions=[action(1, HOSTILE, HOSTILE, owner_confirmed=False, due="<b>nu</b>", at=5)],
            decisions=[{"n": 1, "text": HOSTILE, "at": 5}],
        ),
    ]


def idle() -> dict[str, Any]:
    return {
        "state": "idle",
        "session_id": None,
        "title": "",
        "type": "meeting",
        "language": "sv",
        "participants": [],
        "tags": [],
        "sensitive": False,
        "elapsed": 0,
        "lines": [],
        "notes": [],
        "partial": "",
        "missing": 0,
        "use_llm": False,
        "download": None,
        "error": None,
    }


class Problem(Exception):
    def __init__(self, status: int, code: str, message: str) -> None:
        super().__init__(message)
        self.status, self.code, self.message = status, code, message


class Fake:
    """The API's state. All access is under ``lock``."""

    def __init__(self, demo: bool = False) -> None:
        self.lock = threading.RLock()
        self.demo = demo
        self.streams: list[queue.Queue] = []
        self.reset()

    def reset(self) -> None:
        self.signed_in = True
        self.sessions = sample_sessions()
        self.tags = [
            ["budget", 9], ["release-2-4", 7], ["inloggning", 5], ["dokumentation", 4],
            ["budget-2027", 2], ["kund", 2], ["q1", 2], ["sök", 1], ["idéer", 1],
        ]  # fmt: skip
        self.status = {
            "version": "0.1.0",
            "output_dir": "/tmp/mic2md",
            "backend": "ollama",
            "model": "qwen3.5:9b",
            "cloud": False,
            "llm_url": "http://localhost:11434",
            "llm_ok": True,
            "llm_code": "",
            "llm_message": "",
            "problems": [],
            "unsaved": [],
        }
        self.settings: dict[str, Any] = {
            "language": "en", "type": "meeting", "whisper_model_en": None, "whisper_model_sv": None,
            "device": None, "vad": "silero", "threshold": None, "silence_ms": 700, "beam_size": 5,
            "calendar": True, "backend": "ollama", "llm_model_ollama": None,
            "llm_model_claude": None, "llm_model_copilot": None,
            "ollama_url": "http://localhost:11434", "keep_raw": True, "ui_language": None,
            "sources": {"language": "default"}, "locked": {"ollama_url": "key"}, "problems": [],
            "choices": {
                "language": ["en", "sv"], "type": ["meeting", "thoughts"],
                "whisper_model_en": ["base.en", "large-v3-turbo"],
                "whisper_model_sv": ["small", "large"], "vad": ["silero", "energy"],
                "backend": ["ollama", "claude", "copilot"], "ui_language": ["sv", "en"],
            },
        }  # fmt: skip
        self.glossary: dict[str, Any] = {
            "text": "# Produkter\nmic2md\nKB-Whisper\n", "revision": "g1", "editable": True,
        }  # fmt: skip
        self.templates = {
            kind: {"text": BUILTIN, "builtin": True, "problem": None}
            for kind in ("meeting", "thoughts")
        }
        self.trash: dict[str, dict[str, Any]] = {}
        self.models = [
            {"language": "en", "name": "large-v3-turbo", "size_mb": 570, "downloaded": True},
            {"language": "sv", "name": "large", "size_mb": 1080, "downloaded": True},
        ]
        self.models = [m | {"download": None, "error": None} for m in self.models]
        self.calendar: dict[str, Any] = {
            "items": [
                {
                    "title": "Planering av release 2.4",
                    "participants": ["Anna Berg", "Lund, Erik"],
                    "start": "2026-12-25T10:00:00",
                    "end": "2026-12-25T11:00:00",
                }
            ],
            "error": None,
        }
        self.devices = [
            {"id": "1:MacBook Pro-mikrofon", "name": "MacBook Pro-mikrofon", "default": True},
            {"id": "3:USB-mikrofon", "name": "USB-mikrofon", "default": False},
        ]
        self.failures: dict[str, dict[str, Any]] = {}  # "GET /api/tags" -> status, code, times…
        self.jobs: dict[str, dict[str, Any]] = {}
        self.indexing: dict[str, int] | None = None
        self.recording = idle()
        self.started = 0.0
        self.next_id: str | None = None
        self.events: list[tuple[int, str, Any]] = []
        self.requests: list[dict[str, Any]] = []
        self.drop()

    # -- steering ---------------------------------------------------------------------------

    def command(self, name: str, data: dict[str, Any]) -> Any:
        """What ``POST /__test/<name>`` does."""
        if name == "reset":
            self.reset()
        elif name == "set":  # {"status": {...}, "calendar": {...}, "sessions": [...]} etc.
            for key, value in data.items():
                if key not in SETTABLE:
                    raise Problem(422, "invalid", f"Can't set {key}.")
                old = getattr(self, key)
                setattr(self, key, old | value if isinstance(old, dict) and value else value)
        elif name == "fail":  # {"GET /api/tags": {"status": 500, "delay": 0.2, "times": 1}}
            self.failures = data
        elif name == "emit":  # {"name": "line", "data": {...}}
            self.emit(data["name"], data["data"])
        elif name == "state":
            self.set_state(**data)
        elif name == "drop":  # break the event streams
            self.drop()
        elif name == "streams":
            return len(self.streams)
        elif name == "finish":  # the recording ends, and its LLM steps are a job
            self.finish()
        elif name == "job":  # end the last job: {"status": "done"}; or {"step": {...}}
            if "step" in data:
                self.set_step(data["step"])
            else:
                self.finish_job(data["status"], data.get("error"))
        elif name == "jobs":
            return len(self.jobs)
        elif name == "edit":  # somebody changes the file: {"id": …, "title": …}
            self.find(data["id"]).update(data)
        elif name == "requests":
            return self.requests
        return {}

    def drop(self) -> None:
        for stream in self.streams:
            stream.put(None)
        self.streams = []

    # -- recording --------------------------------------------------------------------------

    def snapshot(self) -> dict[str, Any]:
        if self.recording["state"] == "recording":
            self.recording["elapsed"] = int(time.monotonic() - self.started)
        return copy.deepcopy(self.recording)

    def emit(self, name: str, data: Any) -> None:
        rec = self.recording
        if name == "line":
            rec["lines"].append(data)
            rec["partial"] = ""
        elif name == "note":
            rec["notes"].append(data)
        elif name == "partial":
            rec["partial"] = data["text"]
        elif name == "download":
            rec["download"] = data
        elif name == "problem":
            rec["error"] = data
        self.events.append((len(self.events) + 1, name, data))
        for stream in self.streams:
            stream.put(self.events[-1])

    def set_state(self, state: str, **changes: Any) -> None:
        self.snapshot()
        if state == "recording":
            self.started = time.monotonic() - self.recording["elapsed"]
            self.recording["session_id"] = self.next_id
        self.recording |= {"state": state} | changes
        self.emit(
            "state",
            {k: self.recording[k] for k in ("state", "session_id", "elapsed", "missing", "error")},
        )

    def start(self, body: dict[str, Any]) -> dict[str, Any]:
        if self.recording["state"] in ACTIVE:
            raise Problem(409, "already_recording", "A recording is in progress.")
        self.check_cloud(body["sensitive"] and body["use_llm"], body)
        self.events = []
        id = datetime.now().strftime("%Y-%m-%dT%H-%M-%S")
        keys = ("title", "type", "language", "participants", "tags", "sensitive", "use_llm")
        self.recording = idle() | {k: body[k] for k in keys}
        self.next_id = id  # the recording has none until the microphone opens
        self.set_state("loading")
        if self.demo:
            threading.Thread(target=self.play, daemon=True).start()
        else:
            self.set_state("recording")
        return self.snapshot()

    def check_cloud(self, sensitive: bool, body: dict[str, Any]) -> None:
        seen = {name: self.status[name] for name in ("backend", "model", "llm_url")}
        if body["cloud_shown"] != self.status["cloud"] or body.get("llm_shown", seen) != seen:
            raise Problem(409, "cloud_changed", "Where the text goes has changed.")
        if sensitive and self.status["cloud"] and not body["allow_cloud"]:
            raise Problem(409, "cloud_consent_required", "The text would be sent to a cloud.")

    def stop(self) -> dict[str, Any]:
        if self.recording["state"] not in {"loading", "recording"}:
            raise Problem(409, "not_recording", "Nothing is being recorded.")
        self.set_state("finishing")
        return self.snapshot()

    def add_note(self, text: str, session_id: str | None = None) -> dict[str, Any]:
        meant = session_id in (None, self.recording["session_id"])
        if self.recording["state"] != "recording" or not meant:
            raise Problem(409, "not_recording", "Nothing is being recorded.")
        note = {"at": self.snapshot()["elapsed"], "text": text}
        self.emit("note", note)
        return note

    def finish(self) -> None:
        """Save the recording as a session, and put its LLM steps in the queue."""
        rec = self.recording
        text = " ".join(entry["text"] for entry in rec["lines"])
        self.sessions.insert(
            0,
            session(
                rec["session_id"],
                rec["title"],
                duration=rec["elapsed"],
                **{k: rec[k] for k in ("type", "language", "participants", "tags", "sensitive")},
                polished=False,
                has_summary=False,
                summary_html=None,
                body_html=f"<p>{text}</p>\n",
                original=[
                    {k: entry[k] for k in ("at", "text", "uncertain")} for entry in rec["lines"]
                ],
                notes=rec["notes"],
            ),
        )
        if rec["use_llm"] and text:
            self.new_job(rec["session_id"], ["polish", "tags", "actions", "summary"])
        self.set_state("done")

    def play(self) -> None:
        """A simulated recording, for ``--demo``."""
        say = [
            "Då kan vi börja. Första punkten är tidplanen för releasen.",
            "Erik är klar med rättningen och den är testad.",
            "Bra, då kan vi skicka ut versionen till pilotkunderna på måndag.",
        ]
        time.sleep(1)
        with self.lock:
            self.set_state("recording")
        n = 0
        while self.recording["state"] == "recording":
            time.sleep(0.1)
            n += 1
            words = say[(n // 40) % len(say)].split()
            with self.lock:
                level = 0.02 + 0.3 * abs((n * 37 % 100) / 100 - 0.5)
                self.emit("level", {"level": level, "speaking": n % 40 > 5})
                if n % 5 == 0:
                    self.emit("partial", {"text": " ".join(words[: n % 40 // 4])})
                if n % 40 == 0:
                    at = self.snapshot()["elapsed"]
                    entry = {"id": n // 40, "at": at, "text": say[(n // 40 - 1) % len(say)]}
                    self.emit("line", entry | {"uncertain": ["erik"]})
        time.sleep(1)
        with self.lock:
            self.finish()

    # -- jobs -------------------------------------------------------------------------------

    def process(self, id: str, body: dict[str, Any]) -> dict[str, Any]:
        found = self.find(id)
        self.check_cloud(found["sensitive"], body)
        edited = {"polish": found["body_edited"], "summary": found["summary_edited"]}
        if not body.get("replace_edited") and any(edited.get(step) for step in body["steps"]):
            raise Problem(409, "edited", "You have changed what this would replace.")
        return self.new_job(id, body["steps"])

    def new_job(self, id: str, names: list[str]) -> dict[str, Any]:
        steps = [{"name": s, "status": "waiting", "chars": 0} for s in names]
        number = str(len(self.jobs) + 1)
        job = {"id": number, "session_id": id, "status": "running", "steps": steps, "error": None}
        self.jobs[number] = self.find(id)["job"] = job
        if self.demo:
            threading.Thread(target=self.work, args=(job,), daemon=True).start()
        return job

    def work(self, job: dict[str, Any]) -> None:
        """The steps of a job, for ``--demo``."""
        for step in [s["name"] for s in job["steps"]]:
            for status, chars in (("running", 0), ("running", 900), ("done", 1800)):
                time.sleep(0.6)
                with self.lock:
                    if job["status"] != "running":
                        return
                    self.set_step({"name": step, "status": status, "chars": chars}, job)
        with self.lock:
            self.finish_job("done", None, job)

    def set_step(self, step: dict[str, Any], job: dict[str, Any] | None = None) -> None:
        job = job or list(self.jobs.values())[-1]
        job["steps"] = [s | step if s["name"] == step["name"] else s for s in job["steps"]]

    def cancel_job(self, number: str) -> dict[str, Any]:
        job = self.jobs[number]
        if job["status"] in BUSY:
            self.finish_job("cancelled", None, job)
            self.find(job["session_id"])["failed_steps"] = [s["name"] for s in job["steps"]]
        return job

    def download(self, language: str, progress: dict[str, Any] | None) -> dict[str, Any]:
        model = next(m for m in self.models if m["language"] == language)
        model["download"] = progress
        return model

    def finish_job(self, status: str, error: Any = None, job: dict[str, Any] | None = None) -> None:
        job = job or list(self.jobs.values())[-1]
        job |= {"status": status, "error": error}
        found = self.find(job["session_id"])
        if status == "done":
            found |= {
                "failed_steps": [],
                "polished": True,
                "has_summary": True,
                "summary_html": "<p>Budgeten ligger något över plan.</p>\n",
                "body_html": "<p>Budgeten för första kvartalet ligger lite över.</p>\n",
            }

    # -- changing ---------------------------------------------------------------------------

    def change(self, id: str, body: dict[str, Any]) -> dict[str, Any]:
        found = self.find(id)
        changes = {k: v for k, v in body.items() if k != "revision" and v is not None}
        if found["job"] and found["job"]["status"] in BUSY and changes.keys() & {"body", "summary"}:
            raise Problem(409, "busy", "The session is being processed.")
        if body["revision"] != revision(found):
            raise Problem(409, "conflict", "The session was changed.")
        for name, value in changes.items():
            if name == "body":
                if not value.strip():
                    raise Problem(422, "invalid", "body: There is no text.")
                found |= {"body_markdown": value.strip(), "body_html": html(value)}
                found["body_edited"] = found["polished"]
                if not found["polished"]:
                    found["original"] = [line(None, text) for text in value.splitlines() if text]
            elif name == "summary":
                found |= {"summary": value.strip() or None, "has_summary": bool(value.strip())}
                found["summary_html"] = html(value) if value.strip() else None
                found["summary_edited"] = bool(value.strip())
            else:
                found[name] = value
        if changes.get("sensitive"):
            if found["job"] and found["job"]["status"] in BUSY:
                self.cancel_job(found["job"]["id"])
            if not found["name_shows_title"]:  # the test says that the file is in use
                found["id"] = id[:19]
        return found

    def delete(self, id: str, shown: str) -> dict[str, Any]:
        found = self.find(id)
        if shown != revision(found):
            raise Problem(409, "conflict", "The session was changed.")
        self.sessions.remove(found)
        trash_id = f"t{len(self.trash) + 1}"
        self.trash[trash_id] = found
        return {"trash_id": trash_id}

    def restore(self, trash_id: str) -> dict[str, Any]:
        if trash_id not in self.trash:
            raise Problem(404, "not_found", "The trash doesn't have it.")
        if any(s["id"] == self.trash[trash_id]["id"] for s in self.sessions):
            raise Problem(409, "conflict", "Another session has this id.")
        found = self.trash.pop(trash_id)
        self.sessions.append(found)
        self.sessions.sort(key=lambda s: s["id"], reverse=True)
        return found

    def import_text(self, body: dict[str, Any]) -> dict[str, Any]:
        if re.search(r"^date: *(?!\d{4})\S", body["text"], re.M) and not body["started"]:
            raise Problem(422, "invalid_date", "The date can't be read.")
        id = datetime.now().strftime("%Y-%m-%dT%H-%M-%S")
        keys = ("title", "participants", "tags", "sensitive")
        new = session(
            id,
            polished=False,
            has_summary=False,
            duration=None,
            type=body["type"] or "meeting",
            language=body["language"] or "en",
            body_markdown=body["text"],
            body_html=html(body["text"]),
            original=[line(None, text) for text in body["text"].splitlines() if text.strip()],
            **{k: body[k] for k in keys},
        )
        self.sessions.insert(0, new)
        return new

    def set_settings(self, changes: dict[str, Any]) -> dict[str, Any]:
        for name in changes:
            if name in self.settings["locked"]:
                raise Problem(409, "locked", "Decided when the server was started.")
        if isinstance(changes.get("beam_size"), int) and not 1 <= changes["beam_size"] <= 20:
            raise Problem(422, "invalid", "beam_size: use a whole number from 1 to 20.")
        self.settings |= changes
        backend = self.settings["backend"]
        model = self.settings[f"llm_model_{backend}"]
        usual = {"ollama": "qwen3.5:9b", "claude": "sonnet", "copilot": ""}[backend]
        cloud = backend != "ollama" or bool(model and model.endswith("cloud"))
        self.status |= {"backend": backend, "model": model or usual, "cloud": cloud}
        return self.settings

    def set_glossary(self, body: dict[str, Any]) -> dict[str, Any]:
        if body["revision"] != self.glossary["revision"]:
            raise Problem(409, "conflict", "The glossary was changed.")
        if any(len(term) > 100 for term in body["text"].splitlines()):
            raise Problem(422, "invalid", "text: a term is too long.")
        self.glossary |= {"text": body["text"], "revision": f"g{len(self.requests)}"}
        return self.glossary

    def set_template(self, kind: str, text: str) -> dict[str, Any]:
        if not text.strip() or len(text) > 4000:
            raise Problem(422, "invalid", "text: The instructions are empty or too long.")
        self.templates[kind] = {"text": text.strip(), "builtin": text == BUILTIN, "problem": None}
        return self.templates[kind]

    def change_action(self, id: str, n: int, body: dict[str, Any]) -> dict[str, Any]:
        found = self.find(id)
        if body["revision"] != revision(found):
            raise Problem(409, "conflict", "The session was changed in the meantime.")
        item = next((a for a in found["actions"] if a["n"] == n), None)
        if item is None:
            raise Problem(404, "not_found", "There is no such action.")
        if body.get("text") == "":
            raise Problem(422, "invalid", "text: can't be empty")
        if body.get("owner") is not None:
            item["owner_confirmed"] = bool(body["owner"])
        item |= {k: v for k, v in body.items() if k != "revision" and v is not None}
        return {"revision": revision(found), "action": item}

    def find(self, id: str) -> dict[str, Any]:
        found = [s for s in self.sessions if s["id"] == id]
        if len(found) > 1:
            raise Problem(409, "duplicate_id", "Two files have this name.")
        if found:
            return found[0]
        raise Problem(404, "not_found", "No such session.")


def revision(full: dict[str, Any]) -> str:
    text = json.dumps({k: v for k, v in full.items() if k != "job"}, sort_keys=True)
    return str(hash(text))


def html(text: str) -> str:
    """Not Markdown, but as harmless as what the server gives."""
    return "".join(f"<p>{escape(part)}</p>\n" for part in text.split("\n\n") if part.strip())


ITEM_KEYS = [
    "id",
    "title",
    "type",
    "started",
    "duration",
    "language",
    "participants",
    "tags",
    "sensitive",
    "polished",
    "has_summary",
    "failed_steps",
    "open_actions",
    "duplicate",
]


def listed(fake: Fake, name: str) -> list[tuple[dict[str, Any], dict[str, Any]]]:
    """(session, its action or decision) for all, without the text of sensitive ones."""
    hidden = {"text": ""} | ({"owner": ""} if name == "actions" else {})
    return [(s, i | hidden if s["sensitive"] else i) for s in fake.sessions for i in s[name]]


def list_actions(fake: Fake, status: str) -> dict[str, Any]:
    every = listed(fake, "actions")
    real = [a for s in fake.sessions for a in s["actions"]]  # with the owners
    chosen = {
        "all": every,
        "open": [e for e in every if not e[1]["done"]],
        "done": [e for e in every if e[1]["done"]],
        "unconfirmed": [
            e
            for e, a in zip(every, real, strict=True)
            if a["owner"] and not a["owner_confirmed"] and not a["done"]
        ],
    }
    counts = {name: len(chosen[name]) for name in ("open", "done", "unconfirmed")}
    return {
        "counts": counts | {"decisions": len(listed(fake, "decisions"))},
        "items": [
            {"session": list_item(s), "revision": revision(s), "action": a}
            for s, a in chosen[status]
        ],
    }


def search(fake: Fake, query: dict[str, str]) -> dict[str, Any]:
    """A plain substring search with the real answer's shape."""
    words = query.get("q", "").lower()
    items = []
    for s in fake.sessions:
        fields = [("title", None, s["title"]), ("body", 0, re.sub("<[^>]+>", "", s["body_html"]))]
        fields += [("notes", n["at"], n["text"]) for n in s["notes"]]
        fields += [("actions", a["at"], a["text"]) for a in s["actions"] + s["decisions"]]
        fields += [("original", o["at"], o["text"]) for o in s["original"] or []]
        hits = []
        for field, at, text in fields:
            if (i := text.lower().find(words)) >= 0:
                parts = text[max(0, i - 60) : i], text[i : i + len(words)], text[i + len(words) :]
                before, match, after = parts
                hit = {"at": at, "field": field, "before": before, "match": match}
                hits.append(hit | {"after": after[:100]})
        item = list_item(s)
        wanted = (
            query.get("type", s["type"]) == s["type"]
            and query.get("tag", "") in ["", *item["tags"]]
            and query.get("person", "").lower() in " ".join(item["participants"]).lower()
            and query.get("from", "") <= s["started"][:10] <= query.get("to", "9999")
        )
        if hits and wanted:
            items.append({"session": item, "hits": [] if s["sensitive"] else hits[:5]})
    page = items[: int(query.get("limit", 20))]
    return {"total": len(items), "items": page, "indexing": fake.indexing}


def list_item(full: dict[str, Any]) -> dict[str, Any]:
    item = {key: full[key] for key in ITEM_KEYS}
    item["open_actions"] = sum(not a["done"] for a in full["actions"])
    return item | {"title": "", "tags": [], "participants": []} if full["sensitive"] else item


def answer(fake: Fake, method: str, path: str, query: dict[str, str], body: Any) -> tuple[int, Any]:
    """The API calls, except the event stream."""
    if (method, path) == ("GET", "/api/status"):
        return 200, fake.status | {"recording": fake.recording["state"] in ACTIVE}
    if (method, path) == ("GET", "/api/sessions"):
        kind, tag = query.get("type"), query.get("tag")
        items = [list_item(s) for s in fake.sessions if not kind or s["type"] == kind]
        items = [item for item in items if not tag or tag in item["tags"]]
        offset = int(query.get("offset", 0))
        page = items[offset : offset + int(query.get("limit", 50))]
        return 200, {"total": len(items), "items": page}
    if m := re.fullmatch(r"/api/sessions/([^/]+)", path):
        if method == "DELETE":
            return 200, fake.delete(m[1], query["revision"])
        found = fake.change(m[1], body) if method == "PATCH" else fake.find(m[1])
        return 200, found | {"revision": revision(found)}
    if (m := re.fullmatch(r"/api/trash/([^/]+)/restore", path)) and method == "POST":
        return 200, fake.restore(m[1])
    if (method, path) == ("POST", "/api/import"):
        found = fake.import_text(body)
        return 201, found | {"revision": revision(found)}
    if (m := re.fullmatch(r"/api/sessions/([^/]+)/actions/(\d+)", path)) and method == "PATCH":
        return 200, fake.change_action(m[1], int(m[2]), body)
    if (method, path) == ("GET", "/api/actions"):
        return 200, list_actions(fake, query.get("status", "all"))
    if (method, path) == ("GET", "/api/decisions"):
        items = [{"session": list_item(s), "decision": d} for s, d in listed(fake, "decisions")]
        return 200, {"items": items}
    if (method, path) == ("GET", "/api/search"):
        return 200, search(fake, query)
    if (m := re.fullmatch(r"/api/sessions/([^/]+)/process", path)) and method == "POST":
        return 202, fake.process(m[1], body)
    if (m := re.fullmatch(r"/api/sessions/([^/]+)/notes", path)) and method == "POST":
        note = {"at": body["at"], "text": body["text"]}
        fake.find(m[1])["notes"].append(note)
        return 201, note
    if path == "/api/jobs":
        return 200, {"items": [j for j in fake.jobs.values() if j["status"] in BUSY]}
    if (m := re.fullmatch(r"/api/jobs/([^/]+)/cancel", path)) and method == "POST":
        return 200, fake.cancel_job(m[1])
    if path == "/api/models":
        return 200, {"items": fake.models}
    if (m := re.fullmatch(r"/api/models/(en|sv)/(download|cancel)", path)) and method == "POST":
        begin = m[2] == "download"
        return 202, fake.download(m[1], {"done": 0, "total": 1080000000} if begin else None)
    if m := re.fullmatch(r"/api/jobs/([^/]+)", path):
        if m[1] not in fake.jobs:
            raise Problem(404, "not_found", "No such job.")
        return 200, fake.jobs[m[1]]
    if (method, path) == ("GET", "/api/tags"):
        q = query.get("q", "")
        hits = sorted((t for t in fake.tags if q in t[0]), key=lambda t: not t[0].startswith(q))
        items = [{"tag": tag, "count": count} for tag, count in hits[: int(query.get("limit", 8))]]
        return 200, {"items": items}
    if (method, path) == ("GET", "/api/devices"):
        return 200, {"items": fake.devices}
    if (method, path) == ("GET", "/api/calendar/current"):
        return 200, fake.calendar
    if (method, path) == ("GET", "/api/recordings/current"):
        return 200, fake.snapshot()
    if (method, path) == ("POST", "/api/recordings"):
        return 201, fake.start(body)
    if (method, path) == ("POST", "/api/recordings/current/notes"):
        return 201, fake.add_note(body["text"], body.get("session_id"))
    if (method, path) == ("POST", "/api/recordings/current/stop"):
        return 202, fake.stop()
    if path == "/api/settings":
        return 200, fake.set_settings(body) if method == "PATCH" else fake.settings
    if path == "/api/glossary":
        return 200, fake.set_glossary(body) if method == "PUT" else fake.glossary
    if m := re.fullmatch(r"/api/templates/(meeting|thoughts)", path):
        if method == "GET":
            return 200, fake.templates[m[1]]
        return 200, fake.set_template(m[1], BUILTIN if method == "DELETE" else body["text"])
    if (method, path) == ("POST", "/api/key/rotate"):
        return 200, {"key": None}
    raise Problem(404, "not_found", "No such call.")


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    fake: Fake

    def log_message(self, format: str, *args: Any) -> None:
        pass

    def send(self, status: int, content: bytes, kind: str, **headers: str) -> None:
        self.send_response(status)
        self.common_headers(kind)
        for name, value in headers.items():
            self.send_header(name.replace("_", "-"), value)
        self.send_header("Content-Length", str(len(content)))
        self.end_headers()
        self.wfile.write(content)

    def common_headers(self, kind: str) -> None:
        self.send_header("Content-Type", kind)
        self.send_header("Content-Security-Policy", CSP)
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")

    def send_json(self, status: int, data: Any) -> None:
        content = json.dumps(data).encode()
        self.send(status, content, "application/json", Cache_Control="no-store")

    def do_GET(self) -> None:
        self.handle_call("GET", None)

    def do_POST(self) -> None:
        raw = self.rfile.read(int(self.headers.get("Content-Length", 0)))
        self.handle_call(self.command, json.loads(raw or b"{}"))

    do_PATCH = do_PUT = do_DELETE = do_POST

    def handle_call(self, method: str, body: Any) -> None:
        url = urlsplit(self.path)
        path = unquote(url.path)
        query = {key: values[-1] for key, values in parse_qs(url.query).items()}
        fake = self.fake
        own = {f"{host}:{self.server.server_port}" for host in ("127.0.0.1", "localhost")}
        origin = self.headers.get("Origin", "")
        if self.headers.get("Host") not in own or (origin and origin[7:] not in own):
            return self.send(403, b"forbidden", "text/plain")
        if path.startswith("/__test/"):
            try:
                with fake.lock:
                    return self.send_json(200, fake.command(path[8:], body))
            except Problem as problem:
                return self.send(problem.status, problem.message.encode(), "text/plain")
        if not path.startswith("/api/"):
            return self.send_static(path)
        try:
            with fake.lock:
                call = {"method": method, "path": path, "query": query, "body": body}
                fake.requests.append(call)
                failure = fake.failures.get(f"{method} {path}", {})
                if failure.get("times", 1) <= 0:
                    failure = {}
                elif "times" in failure:
                    failure["times"] -= 1
            # Slow answers only for one question: {"delay": 0.3, "q": "b"}
            if "q" not in failure or failure["q"] == query.get("q", ""):
                time.sleep(failure.get("delay", 0))
            if "status" in failure:
                raise Problem(
                    failure["status"], failure.get("code", "unknown"), failure.get("message", "")
                )
            if not fake.signed_in:
                raise Problem(401, "unauthorized", "Open the page with mic2md web.")
            if method != "GET" and self.headers.get("X-Mic2md") != "1":
                raise Problem(403, "forbidden", "The X-Mic2md header is missing.")
            if path == "/api/recordings/current/events":
                return self.stream()
            if m := re.fullmatch(r"/api/sessions/([^/]+)/export", path):
                with fake.lock:
                    return self.send_export(fake.find(m[1]), query)
            with fake.lock:
                status, data = answer(fake, method, path, query, body)
                data = copy.deepcopy(data)
            self.send_json(status, data)
        except Problem as problem:
            error = {"code": problem.code, "message": problem.message}
            self.send_json(problem.status, {"error": error})

    def send_export(self, found: dict[str, Any], query: dict[str, str]) -> None:
        """The real export is made by server/export.py; this one has the same shape."""
        title = "Private session" if found["sensitive"] else found["title"]
        name = re.sub(r'[/\\:*?"<>|]+', " ", f"{found['started'][:10]} {title}")
        kind = query["format"]
        text = f"# {found['title']}\n\n{found['summary']}\n"
        if "notes" in query:
            text += "\n".join(note["text"] for note in found["notes"])
        if kind == "html":
            text = (
                f'<!doctype html><html lang="sv"><head><title>{escape(title)}</title>'
                f"<style>x</style></head><body><main><header><h1>{escape(found['title'])}</h1>"
                f"</header><section><h1>Sammanfattning</h1>{found['summary_html']}</section></main>"
                "</body></html>"
            )
        disposition = f"attachment; filename*=UTF-8''{quote(f'{name}.{kind}')}"
        types = {"html": "text/html; charset=utf-8", "docx": "application/octet-stream"}
        self.send(200, text.encode(), types.get(kind, "text/markdown; charset=utf-8"),
                  Content_Disposition=disposition)  # fmt: skip

    def send_static(self, path: str) -> None:
        file = (STATIC / (path.lstrip("/") or "index.html")).resolve()
        if not file.is_relative_to(STATIC) or not file.is_file():
            return self.send(404, b"not found", "text/plain")
        self.send(200, file.read_bytes(), TYPES[file.suffix], Cache_Control="no-cache")

    def stream(self) -> None:
        self.send_response(200)
        self.common_headers("text/event-stream")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Connection", "close")
        self.end_headers()
        self.close_connection = True
        fake = self.fake
        events: queue.Queue = queue.Queue()
        last = self.headers.get("Last-Event-ID")
        with fake.lock:
            if last is None:
                events.put((len(fake.events), "snapshot", fake.snapshot()))
            else:
                missed = [e for e in fake.events if e[0] > int(last)]
                for event in missed:
                    if event[1] not in {"level", "partial"}:
                        events.put(event)
            fake.streams.append(events)
        try:
            self.wfile.write(b"retry: 300\n\n")
            while True:
                try:
                    event = events.get(timeout=0.1)
                except queue.Empty:
                    self.wfile.write(b":\n\n")  # fails if the page has gone away
                    continue
                if event is None:
                    break
                number, name, data = event
                text = f"id: {number}\nevent: {name}\ndata: {json.dumps(data)}\n\n"
                self.wfile.write(text.encode())
                self.wfile.flush()
        except OSError:
            pass
        finally:
            with fake.lock:
                if events in fake.streams:
                    fake.streams.remove(events)


class Server(ThreadingHTTPServer):
    daemon_threads = True

    def handle_error(self, request: Any, client_address: Any) -> None:
        if not isinstance(sys.exception(), ConnectionError):  # the page stopped waiting
            super().handle_error(request, client_address)


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--port", type=int, default=0)
    parser.add_argument("--demo", action="store_true", help="simulate speech when recording")
    args = parser.parse_args()
    Handler.fake = Fake(demo=args.demo)
    server = Server(("127.0.0.1", args.port), Handler)
    print(f"http://127.0.0.1:{server.server_port}", flush=True)
    server.serve_forever()


if __name__ == "__main__":
    main()
