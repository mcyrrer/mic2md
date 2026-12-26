# Web UI and local API: backlog

Ordered plan for turning the read-only `mic2md web` page into a full local workspace with an
API. Work from the top: each item only depends on items above it, and each is one commit in the same
pull request. Interfaces are fixed in `docs/superpowers/plans/2026-12-25-web-ui.md`.

**Scope:** one person on one computer. No SSO, roles, sharing, central server or integration
with a specific other program. The API is general.

**Size:** S = one module, M = a few modules, L = touches the core or a whole view.

## Decisions this plan builds on

- **Markdown stays the source of truth.** Anything else (SQLite, `index.md`) can be deleted and
  rebuilt from the files.
- **The CLI keeps working without the server.** CLI and API call the same core code.
- **FastAPI, plain HTML and JavaScript.** No Node build step, so `uv tool install` still works.
  Live updates use server-sent events (SSE).
- **Loopback only, always with a key.** `127.0.0.1`, plus checks of `Host` and `Origin`.
- **A session's id is its file name without `.md`.** Editing a title never renames the file.
- **Not in this plan:** saving audio, speaker identification, starting the server at login.

## Rules for every item

- Existing files must open unchanged. Never lose transcript text.
- Tests run without a mic, model or LLM. `pytest` and `ruff` pass.
- `CLAUDE.md`, `README.md` and the affected file in `docs/` are updated in the same commit.

## Overview

| # | Item | Size | Depends on |
|---|---|---|---|
| **A** | **Protect the data** | | |
| 1 | Run tests and lint in CI | S | |
| 2 | Keep the original transcript | M | 1 |
| 3 | Your own tags | S | 1 |
| 4 | Sensitive sessions | S | 1 |
| **B** | **Separate the core from the terminal** | | |
| 5 | LLM pipeline without terminal code | M | 2, 3 |
| 6 | Recording engine without terminal code | L | 5 |
| **C** | **First usable version** | | |
| 7 | API: server, key and reading | M | 2, 3, 4 |
| 8 | API: recording and live text | L | 6, 7 |
| 9 | UI: shell and overview | M | 7 |
| 10 | UI: new recording with tag autocomplete | M | 8, 9 |
| 11 | UI: session page | M | 9 |
| **D** | **Work with the content** | | |
| 12 | Edit, delete and re-run | M | 5, 11 |
| 13 | Full-text search | M | 9 |
| 14 | Structured decisions and actions | L | 5, 12 |
| 15 | UI: actions view and timeline | M | 14 |
| 16 | Import and export | M | 12 |
| 17 | Glossary, templates and settings | M | 10, 12 |
| **E** | **Finish** | | |
| 18 | Hardening and release | M | all |

---

## A. Protect the data

### 1. Run tests and lint in CI (S)

Today only `uv.lock` is checked. The refactoring in B needs a safety net.

- [x] Workflow that runs `pytest`, `ruff check` and `ruff format --check` on every PR.

**Done when:** a failing test makes the PR check fail.

### 2. Keep the original transcript (M)

A successful polish replaces the raw text, so what the LLM changed can't be checked. This comes
early because every recording until then loses its original.

- [x] Before the polished text is written, save the raw lines as `<name>.raw.md` beside the
  session, with times and `word(?)` marks. `index._SESSION_NAME` already ignores that name.
- [x] `polish` reads the `.raw.md` file when there is one, so a re-run starts from the original.
- [x] `reindex` moves both files together.
- [x] Setting to turn it off (`--no-keep-raw`).

**Done when:** the original is byte-for-byte the same after polishing twice, and a failure
between the two writes loses nothing.

### 3. Your own tags (S)

- [x] `--tags "a, b"` when recording, written to the front matter at the start.
- [x] One merge rule: your tags first, then the LLM's, no duplicates, at most `MAX_TAGS`. Today
  `polish`, `summarize` and `tag` overwrite the whole list.
- [x] Remember which tags are yours (`user_tags:`), so a re-run only replaces the LLM's.
- [x] `index.tag_counts()` returns tags with counts, most used first. `known_tags` uses it.

**Done when:** a tag set at the start is still there after polish, summarize and `tag`.

### 4. Sensitive sessions (S)

- [x] `--sensitive`, saved as `sensitive: true`.
- [x] The file name gets no title slug, and `index.md` shows a neutral title.
- [x] A sensitive session is not sent to a cloud backend unless you confirm it for that session.

**Done when:** the real title is only found inside the session's own files.

## B. Separate the core from the terminal

### 5. LLM pipeline without terminal code (M)

Polish, tags and summary live in `cli.py`, mixed with spinners and `typer.Exit`.

- [x] `pipeline.py` with polish, tag and summarize steps that report events (started, text,
  done, failed) and return results.
- [x] A step can be cancelled without Ctrl+C.
- [x] The CLI shows those events. Its output stays the same.

**Done when:** the whole chain runs in a test with a fake LLM and no console.

### 6. Recording engine without terminal code (L)

`Recorder` is stopped by `KeyboardInterrupt` and draws in `LiveView`. The riskiest item.

- [x] `engine.py`: `start(options)`, `stop()`, `add_note(text)` and events for partial text,
  finished line, level and state.
- [x] `stop()` finishes the sentence in progress, as Ctrl+C does today.
- [x] A lock so the CLI and the server can't record at the same time.
- [x] The CLI uses the engine. Fullscreen view, `n` for notes and Ctrl+C work as before.

**Done when:** a test records synthetic audio from a thread and stops it without losing the last
sentence, and a manual recording on macOS works from the terminal.

*Still to do by hand: the recording on macOS. Tried so far on Linux in a pseudo-terminal, with a fake
mic and a fake Whisper.*

## C. First usable version

### 7. API: server, key and reading (M)

- [x] FastAPI app, started by `mic2md web`. Imported lazily so `--help` stays fast.
- [x] Key in a file only the user can read. Other programs send it as a bearer token; the browser
  swaps a one-time code for an `HttpOnly`, `SameSite=Strict` cookie.
- [x] Reject wrong `Host` and foreign `Origin`.
- [x] `GET /api/sessions`, `GET /api/sessions/{id}`, `GET /api/tags?q=`, `GET /api/status`.

**Done when:** calls without a key, from another origin or with `../` in the id are refused in
tests, and the API is documented in `docs/api.md` and
`/api/openapi.json`.

### 8. API: recording and live text (L)

- [x] `POST /api/recordings` with title, participants, type, language, mic, tags and sensitive.
  A second start gives 409.
- [x] `GET /api/recordings/current`, `.../events` (SSE), `POST .../notes`, `POST .../stop`.
- [x] `GET /api/calendar/current` and `GET /api/devices` for the form.
- [x] After stop, the pipeline runs as a job whose state survives a page reload. Jobs wait in a queue, so
  the next recording can start at once.
- [x] The speech recognition model can be downloaded from the form, with progress and cancel.
- [x] Stopping the server during a recording saves the text first.

**Done when:** a script can start, follow, annotate and stop a recording, and a client that
reconnects gets the lines it missed.

*Still to do by hand: a recording on a Mac. Tried so far on Linux, with a fake mic, Whisper and Ollama:
the microphone and calendar permissions, the list of microphones when one is plugged in, and whether live
text keeps up with the server in the same process.*

### 9. UI: shell and overview (M)

- [x] Menu, light and dark theme (auto by default, or chosen under Settings), and a clear sign of whether text stays local or goes to a cloud.
- [x] Recent sessions, including failed LLM runs.
- [x] Styles and fonts are served from the package. Nothing is loaded from the internet.
- [x] Strict content security policy.

**Done when:** it covers what today's `web.py` shows, which is then removed.

### 10. UI: new recording with tag autocomplete (M)

- [x] Form filled in from the calendar, with a choice when several meetings overlap.
- [x] Tag field: suggests used tags with counts, most used first and prefix matches on top.
  Arrow keys, Enter, comma, Escape and Backspace work. New tags can be created. At most eight.
- [x] Tags are normalized exactly as in `llm.normalize_tag`.
- [x] Live view with text, level, your own notes, stop, and the progress of each step.

**Done when:** a meeting can be recorded and summarized without a terminal other than the one
running the server.

### 11. UI: session page (M)

- [x] Summary and polished text as formatted Markdown, with HTML from the files made harmless.
- [x] Tabs for polished text, original and notes. Uncertain words are marked in the original.
- [x] Section times in the polished text link to that place in the original.

**Done when:** a file containing `<script>` or a `javascript:` link runs nothing.

*First usable version. Use it for real meetings before going on, and reorder D from that.*

## D. Work with the content

### 12. Edit, delete and re-run (M)

- [x] `PATCH /api/sessions/{id}` for title, participants, tags, summary and text. Reuses the tag
  field from item 10. On a conflict the page shows both versions and lets you choose.
- [x] `POST .../process` with the steps to run, as jobs, with retry after a failure.
- [x] `DELETE` moves the session and its original to a trash folder, with undo for as long as the
  page is open. After that the files are only in the folder.
- [x] A revision check, so an edit never overwrites a change made in Obsidian or by a job.
- [x] Warn before a re-run replaces a summary you have edited. Edits made in Obsidian are not noticed.

**Done when:** a stale edit gives 409 and leaves the file untouched.

### 13. Full-text search (M)

- [x] SQLite FTS5 index over title, summary, notes, polished text and original, kept in the cache
  folder and rebuilt when missing or damaged.
- [x] Notices files changed outside the app.
- [x] `GET /api/search` with filters for type, tag, person and date. Hits link to the place.
- [x] Sensitive sessions are found, but listed with the neutral title.

**Done when:** deleting the index only costs a rebuild, and Swedish letters match correctly.

### 14. Structured decisions and actions (L)

Today they are free text in the summary. The status you set must live in the Markdown file.

- [x] An LLM call that returns decisions and actions as JSON (text, owner, deadline, time), with
  validation. A bad answer only warns.
- [x] Stored in the session as an Obsidian-friendly task list between `mic2md:actions` markers.
- [x] Owners suggested by the LLM are marked as unconfirmed.
- [x] A re-run keeps what you ticked off, confirmed or edited.
- [x] `GET /api/actions` and `PATCH /api/sessions/{id}/actions/{n}`. Ticking in the web UI is in item 15.

**Done when:** an action ticked in Obsidian shows as done in the app, and the reverse.

### 15. UI: actions view and timeline (M)

- [x] Lists beside the summary on the session page, also without a summary.
- [x] All open actions, owners to confirm, done and decisions, across sessions.
- [x] Open actions on the overview.
- [x] The timeline on the session page, with decisions, actions, notes and sections as stations. Older
  sessions without this data show only notes and sections; without any times there is no timeline.

**Done when:** a long meeting with 20 stations is still readable on a narrow window.

### 16. Import and export (M)

- [x] Paste text or choose a file, with the same questions as `mic2md notes`, tags included.
- [x] Export to Markdown, Word and PDF (the browser's print dialog), and copy to the clipboard.
- [x] Choose what to include. Notes and original are off by default.

**Done when:** an exported Word file opens with headings and tables intact.

### 17. Glossary, templates and settings (M)

- [x] Edit `glossary.txt` and a summary template per session type. Built-in ones can be restored.
- [x] Settings file for language, model, mic, LLM and privacy. Order: flag, environment variable,
  settings file, default. Also `mic2md settings`.
- [x] Status for Ollama, models and microphone, with what to do when something is missing.
- [x] Create a new API key.
- [x] The settings page.
- [x] Recordings and jobs from the web (item 8) use `LiveSettings`, not values copied at the start.

**Done when:** the CLI and the UI use the same settings.

## E. Finish

### 18. Hardening and release (M)

- [x] Browser tests of the main flows with a fake engine, also in CI.
- [ ] Accessibility check against WCAG 2.1 AA.
- [x] UI text in Swedish and English.
- [x] Checksums for downloaded models.
- [x] Copilot: the transcript is passed as a command argument and can be seen by other processes.
  Warn in the UI, or remove the choice there until the CLI offers another way. (The settings
  page, the recording form, the import and "Process again" warn as long as Copilot is chosen.)
- [x] `docs/security.md` rewritten: it said there was no network listener.
- [x] README from installation to the first summary in the browser.
- [ ] Follow the README on a clean Mac.
- [x] Choose a license for the repository: MIT.

**Done when:** a clean Mac can go from install to a finished summary using only the README.

## Risks to check early

| Risk | Where | What to do |
|---|---|---|
| macOS grants mic and calendar access to the program that starts the server | 8 | Start from the terminal at first. Try it on a Mac before building item 10 |
| Whisper and the server share one process | 6, 8 | Run the engine in its own thread and measure that live text keeps up |
| Polished text has times per section, not per line | 11, 15 | Timeline stations link to the original, which has a time per line |
| Files are changed in Obsidian while the app is open | 12, 13 | Revision check on write, change check on read |
