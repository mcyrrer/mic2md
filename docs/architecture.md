# mic2md — Logical Architecture

## Overview

`mic2md` is a single-user, local-first CLI for real-time dictation on macOS Apple
Silicon. It has no central server, no background process, and no concept of accounts: each
invocation is one operation (record, polish, summarize, tag, reindex) that reads and
writes plain Markdown files on disk. The three external systems it talks to are all
optional and independently substitutable: the microphone (via `sounddevice`), the
local speech recognizer (`whisper.cpp` via `pywhispercpp`), and a text-generation
backend (Ollama, or a `claude -p` / `copilot -p` subprocess). Everything else — voice
activity detection, segmentation, uncertainty scoring, front-matter parsing, index
generation — is pure, testable Python with no I/O side effects beyond explicit file
writes.

The system is built around one pipeline:

```
mic → frames → Segmenter (VAD) → utterance audio → Transcriber (whisper.cpp)
    → raw text appended to session .md → LLM polish pass → final .md
    → (optional) summarize / tag pass → index.md rebuild
```

Two threads record: the `sounddevice` callback thread (produces frames into a
`queue.Queue`, does no work) and the one that runs `RecordingEngine` (consumes the queue, drives
VAD and transcription, and is the only one to touch the Whisper model). In the CLI that is the main
thread, which also reads the keys; a server gives the engine a thread of its own. An LLM call (`llm._pump`) additionally reads in a short-lived
thread, so that the caller can be cancelled while it waits; `llm._run_cli` adds threads that feed
stdin and read stderr.

## Key Components

- **`cli.py`** — Typer app and orchestration layer. Defines all commands and shared
  options, owns the interactive prompts (`_ask`, `_meeting_meta`, `_import_external`), and shows
  the events of the engine (`RecordingScreen`, which also reads the keys for typed notes) and of
  the pipeline (`StepPrinter`/`LineStreamer`). No other module talks to Typer, rich
  `Console`, or `sys.stdin`/`stdout` directly — `cli.py` is the only place user I/O
  happens (aside from `models.py`'s download progress bar).
- **`audio.py`** — `MicStream` (context manager wrapping a `sounddevice.InputStream`,
  pushing fixed 30ms float32 frames to a queue) and `Segmenter` (a small state machine
  that buffers frames into an utterance while "speech" is detected, applies preroll and
  minimum-length/max-length rules, and emits a finished `np.ndarray` on trailing
  silence). Speech detection is pluggable: a `detector` callable (Silero) or, absent
  one, an energy threshold self-calibrated from the first 500ms of audio.
- **`vad.py`** — `SileroDetector`, a thin adapter from `pysilero-vad`'s raw callable to
  the `Segmenter`'s `detector` protocol. Buffers arbitrary-length frames into the
  512-sample chunks Silero requires and applies hysteresis (enter at 0.5 probability,
  exit at 0.35) so short dips in confidence don't fragment an utterance. Stateful and
  must see audio once, in order.
- **`transcriber.py`** — Wraps `pywhispercpp.Model`. `clean_text` strips bracketed
  annotations and a fixed hallucination list (English + Swedish). `decode_params`
  chooses greedy/`audio_ctx`-limited decoding for partials vs. beam-search/full-context
  for finished utterances. `uncertain_words`/`_text_tokens` read per-token log
  probabilities out of the whisper.cpp context to flag low-confidence words. Also owns
  `build_vocabulary` (meeting/participants/glossary → Whisper prompt prefix, capped at
  600 chars) and `read_glossary`.
- **`models.py`** — Static `REGISTRY` of `ModelSpec`s (English from ggerganov's repo,
  Swedish from KBLab), a `cache_dir()` resolver (`MIC2MD_CACHE_DIR` /
  `XDG_CACHE_HOME` / `~/.cache`), and `ensure_model`/`download` which fetch a `.bin`
  from Hugging Face with a resumable-looking `.part` file swapped in atomically.
- **`llm.py`** — Backend-agnostic chat interface (`chat()` dispatches to
  `_ollama_chat`/`_claude_chat`/`_copilot_chat`) plus the three prompt templates
  (`SYSTEM_PROMPT` for polish, `SUMMARY_PROMPT`, `TAGS_PROMPT`) and post-processing
  (`strip_wrapping`, `drop_title_time`, `parse_tags`). `check()`
  validates a backend is reachable/installed before a recording starts, so failures
  surface early with an actionable message. CLI backends run via `_run_cli` from an
  empty temp directory specifically to avoid loading the *target* project's own
  CLAUDE.md/AGENTS.md into the polishing model's context.
- **`engine.py`** — `RecordingEngine`, the state machine that ties together audio, VAD,
  transcription and the writer: `loading → recording → finishing → done | failed`. Used through
  `run()` or `start()`, `stop()`, `add_note()` and a callback for events (state, partial, line, note,
  level, busy, error). `stop()` can be called from any thread at any time; the sentence in progress is
  always finished, and nothing said after it is kept. `recording_lock()` allows one recording per computer.
- **`longtext.py`** — Estimates tokens, cuts a transcript between lines and joins the polished parts.
  `llm.Calls` uses it when a text and its answer don't fit in the model's window.
- **`actions.py`**, **`deadlines.py`** — The task list of actions and decisions in the session file: reading,
  editing, merging new suggestions with your changes, and the LLM call for them.
- **`pipeline.py`** — The LLM steps (`polish`, `tags`, `actions`, `summary`) on a session file, for the CLI and
  the web server. `process_session` checks that the model is there, reads the file, checks consent, runs the steps in order, saves each
  result at once and rebuilds the index. Progress goes to a callback as `Event`; the outcome is a
  `Result`. Knows nothing about terminals. `cancel` (a `threading.Event`) stops it from another
  thread.
- **`locks.py`** — `file_lock(path, kind)`, held against other threads and, with `flock` on a small
  file in the config folder, against other processes. Two kinds: `run` (one LLM run per file) and
  `write` (read, change, write back), so an edit never waits for a model.
- **`meetings.py`** — Isolated EventKit integration (macOS Calendar). Finds the
  meeting "in progress" (with a 5-minute grace window before start) and its
  attendees, exposed as a single `current_meetings()` call the CLI treats as
  best-effort (any exception is caught and just produces an interactive prompt or
  empty metadata instead of blocking a recording).
- **`index.py`** — Rebuilds `index.md` by scanning every session file's front matter
  under `transcripts/`; never edited incrementally, always fully regenerated
  (`update()`) via `.tmp` + `replace`. Also `migrate_flat()` for moving pre-existing
  flat-layout files into `transcripts/YYYY-MM/`.
- **`writer.py`** — All Markdown file-format logic: front-matter
  serialization/parsing, session filename/path derivation, the append-as-you-go
  `SessionWriter`, atomic final rewrite (`write_final`), summary-block
  insertion/extraction, tag normalizing, merging and formatting, and external-file import
  (`import_document`). This is the module that encodes the on-disk data format and is
  the single source of truth for it — `cli.py` and `index.py` both depend on its
  parsing functions rather than re-implementing front-matter handling.
- **`ui.py`** — Pure rendering: the rich `LiveView` (status bar, level meter,
  uncertain-word underlining) with no side effects beyond producing `rich` renderables;
  `cli.py` is responsible for actually printing it via `Live`.

- **`server/`** — `mic2md web`: a FastAPI app on `127.0.0.1` with a JSON API for the sessions and the
  static web UI. `auth.py` checks every request in one middleware, `sessions.py` reads the files (the
  list is cached per file by time and size), `markdown.py` makes harmless HTML. `recordings.py` owns the
  one recording: the engine's events go through `feed.py` to any number of browsers, and `jobs.py` runs
  the LLM steps from a queue, one job at a time, after `cloud.py` has checked where the text goes.
  `downloads.py` fetches speech recognition models. A recording ends when its file is complete; its LLM
  steps are then an ordinary job, so the next meeting can start at once. State is only kept in
  memory: Markdown files stay the source of truth. Imported only by that command.
- **`search.py`** — Full-text search in the sessions (SQLite FTS5). The database is a cache outside
  the output folder, compared with the files before every search, so a new recording or a finished step
  is found at once. A thread builds it in small batches from when the server starts; searches answer
  from what is there.
- **`settings.py`** — The user's config folder and the API key in it, and where the search index is.
- **`preferences.py`** — `settings.json`: every setting with its default and check, a reading that never
  fails, and one way to change it. The CLI gets it as Click's `default_map`, the server reads it at every use.
- **`templates.py`** — Your own instructions for the summary, one file per session type.

## Key Use Cases

1. **Record** (`mic2md`, default command) — Loads/downloads the Whisper model,
   takes the recording lock, optionally looks up the calendar meeting (or asks interactively on a TTY),
   opens the mic, and loops: segment → transcribe finished utterances → append to
   the session file live, while also re-transcribing the in-progress utterance as a
   fast "partial" purely for on-screen preview (never persisted). Ctrl+C stops the
   loop without interrupting anything; `RecordingEngine._finish` transcribes the sound still in the
   queue and the segmenter's tail buffer so nothing spoken is lost, also if Ctrl+C is pressed
   again (once more, 3 seconds after the message about it, gives up on them, for a Whisper that hangs). Then runs one polish pass and
   (if not `--no-llm`) one tagging pass, writes the final file, and rebuilds the
   index. With no subcommand this is actually implemented as `summarize` under the
   hood (record → polish → tag → list actions → summarize in one pass).
2. **Polish** (`mic2md polish FILE` / `p`) — Re-runs just the LLM cleanup pass on an
   existing session file's raw transcript (or imports an external file first). Used to
   retry a failed/skipped polish, or to re-polish with a different backend/model.
   Carries over an existing summary block untouched.
3. **Summarize** (`mic2md summarize [FILE]` / `s`) — Adds an executive summary,
   decisions, and action items block to the top of a session file. Without a FILE
   argument it records a brand-new meeting first (record → polish → summarize,
   tagging deferred to just once at the end). Re-running replaces the previous
   summary block in place.
4. **Tag** (`mic2md tag [FILES...] [--all]`) — Backfills/refreshes the `tags:` front
   matter on existing session files (e.g. ones made before tagging existed, or
   `--all` for every session without LLM tags), reusing `index.known_tags` so the
   model prefers existing tags over near-duplicate new ones.
5. **Reindex** (`mic2md reindex`) — Migrates any session files sitting flat in the
   output directory (older layout) into `transcripts/YYYY-MM/`, then rebuilds
   `index.md` from scratch. Also the module invoked implicitly after every
   record/polish/summarize/tag operation.
6. **Import** (implicit, from `polish`/`summarize` on a file outside `--output-dir`)
   — `_import_external` asks for date/language/meeting/participants (defaulting
   silently on a non-TTY) and copies the file into `transcripts/YYYY-MM/` under a
   free session-name slot; the original file is never modified or deleted.
7. **Models** (`mic2md models`) — Lists the Whisper model registry and cache status;
   pure read, no recording/LLM involved.
8. **Web** (`mic2md web` / `w`) — Serves the UI and the API until Ctrl+C: reads
   sessions, records, and runs LLM steps. Ctrl+C during a recording saves it first.

## Domain Rules & Invariants

- **Never lose transcript text.** Raw lines are appended to disk immediately as
  they're transcribed (`SessionWriter.append`), before any LLM call. If polish fails
  or is skipped (`--no-llm`, Ollama unreachable, LLM error, Ctrl+C during polish), the
  raw transcript is kept as the file's body and a warning is printed — the code path
  never crashes or discards it (`pipeline.process_session` turns every failure of a step into an
  entry in its `Result`, and into `failed:` in the front matter).
- **A failure costs one sentence, not the recording.** If Whisper fails twice on a sentence, a line
  `[t] (not transcribed, N s)` takes its place and its sound is kept in memory for another try at the
  end. Three in a row end the recording. A lost microphone is opened again for about 10 seconds, and
  the gap is marked too. These lines stay in the polished text (`writer.keep_gaps`).
- **An edit made during the recording is kept**, a `sensitive: true` above all. `finalize` then only
  adds the duration and lines that aren't in the file yet. If recorded lines are gone from it (an editor
  saved an older version), all of them are kept in `<name>.raw.md`, or put back if no text was left.
- **An edit made while a model works is never overwritten.** Before saving, the file is read again.
  Tags and a summary are added to what is there now. Polish replaces the text, so if the file changed
  it fails and says why.
- **Raw text is replaced only after a successful polish, and kept.** The original goes to
  `<name>.raw.md` first (`writer.keep_raw`, never overwritten; `--no-keep-raw` skips it), and a
  re-run of `polish` starts from it. `write_final` only replaces the raw body with the polished text when `polished` is truthy;
  otherwise the raw text (with a synthesized `# Transcript …` heading) becomes the
  final content.
- **Atomic rewrites everywhere a file is finalized or rebuilt.** Every place that
  replaces a whole file's content (`writer.write_final`, `insert_summary`,
  `update_front_matter`, `import_document`, `index.update`, `models.download`) writes
  to a temp file beside it and calls `Path.replace()`, so a crash mid-write can never
  leave a half-written file in place of a good one.
- **Session filenames are the identity key.** `writer.session_filename`:
  `%Y-%m-%dT%H-%M-%S.md`, ISO 8601 with `-` instead of `:`, plus an optional
  `-<slug>` suffix (`slugify_title`: lowercase, non-alphanumerics collapsed to `-`,
  max 20 chars). `index._SESSION_NAME` and `migrate_flat` must accept both the bare
  and suffixed forms — this regex is effectively a schema contract shared across
  `writer.py` and `index.py`.
- **Front matter is deliberately flat `key: value` lines**, not real YAML — chosen so
  `render_front_matter`/`split_front_matter` can be simple, and so Obsidian still
  reads it correctly. `tags:` is the one field that's an inline flow list
  (`[a, b-c]`) rather than a nested block, for the same reason. `parse_document`
  depends exactly on this format plus fixed markers for the (optional) raw-transcript
  `<details>` section and the `<!-- mic2md:summary -->`/`<!-- /mic2md:summary -->`
  block (also accepting the pre-rename `voice2text:summary` marker for backward
  compatibility) — the summary block is always stripped before transcript text is
  fed back into any LLM prompt.
- **Sensitive text needs consent to leave the computer.** `pipeline.process_session` raises
  `ConsentRequired` for a session marked `sensitive: true` before anything is sent, so no caller can
  forget it (`cli._may_send` runs the same check first, to be able to ask), and `index.collect` replaces such a session's
  title and tags before anything else sees them.
- **`index.md` is a derived, disposable artifact.** It is fully regenerated from
  session front matter on every mutating command and by `reindex`; the code never
  edits it incrementally, and its own footer tells the reader edits will be
  overwritten.
- **Partial (in-progress) transcriptions are never persisted** — they exist only in
  `LiveView.partial` for on-screen preview and are recomputed with fast, low-context,
  greedy decoding; only `RecordingEngine._commit` (finished utterances) writes to the
  `SessionWriter`.
- **pywhispercpp param statefulness.** `Model.transcribe(**params)` mutates a shared
  struct that persists between calls, so `Transcriber.transcribe` must set every
  param it depends on (including e.g. `initial_prompt=""`) on every call rather than
  relying on defaults from a previous call.
- **Uncertain-word marking is a one-way pipeline**: whisper.cpp token probabilities →
  `uncertain_words` (per-word min probability < 0.4) → `mark_uncertain` appends
  `word(?)` in the file the LLM will see → the polish `SYSTEM_PROMPT` is explicitly
  instructed to resolve `(?)` markers using context/glossary and always remove them;
  they must never survive into a polished document.
- **CLI LLM backends are sandboxed from project context.** `claude -p`/`copilot -p`
  always run from an empty temp directory with no tools, MCP servers, or settings, so
  that polishing a transcript can never pick up and be influenced by an unrelated
  project's CLAUDE.md/AGENTS.md sitting in the working directory.
- **A tagging failure only warns**, never blocks saving a file — tags are best-effort
  metadata, unlike the polish pass which the raw-text-preservation rule protects more
  strictly.
- **Model registry uniqueness constraint**: KBLab publishes every Swedish model size
  under the identical remote filename `ggml-model-q5_0.bin`, so `ModelSpec.local_file`
  must be given a unique name per size to avoid cache collisions — enforced only by
  convention in `models._kb`, not by a runtime check.

## User Roles

Single-user, local CLI — apart from the key to `mic2md web` there is no authentication, multi-tenancy, or shared state.
The only "role" distinction in the code is environmental, not a user role: whether
stdout is a TTY (interactive prompts + rich UI) vs. piped (`_emit_stdout` writes only
the final document, so `mic2md | pbcopy` works), and whether a run is attended
(calendar/front-matter prompts) or unattended/non-interactive (silent defaults used
instead, e.g. in `_import_external` and `_meeting_meta`). All commands operate on the
invoking user's own filesystem and calendar; there's no concept of another user's
data.
