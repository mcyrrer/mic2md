# CLAUDE.md

Guidance for Claude Code (and humans) working in this repository.

## What this is

`mic2md` is a Python CLI for real-time local dictation. It records from the mic, shows
text live with whisper.cpp, appends each finished sentence to an ISO-datetime-named Markdown
file, and then runs one Ollama pass to fix spelling and grammar and format the text as
Markdown. It supports English (default) and Swedish (KB-Whisper). Primary platform: macOS
Apple Silicon (Metal).

## Commands

`make` lists shortcuts for all of these (`make check`, `make install`, …).

```bash
uv sync                               # create .venv with runtime + dev deps
uv run mic2md                         # run from source (Ctrl+C to stop)
uv run mic2md --no-llm -m base.en     # quick run: small model, no Ollama
uv run pytest                         # unit tests (no mic, model or Ollama needed)
uv run ruff check . && uv run ruff format .
node tests/ui/ui.test.js              # web UI in Chromium against a fake API (needs Playwright)
python tests/ui/fake_server.py --demo # click around in the web UI with a simulated recording
uv tool install --reinstall .         # install/update the global `mic2md` command
```

## Layout

```
src/mic2md/
  cli.py          Typer app. `main` (record + summarize, via `ctx.invoke(summarize)`),
                  `polish FILE` (alias `p`), `summarize [FILE]` (alias `s`), `notes` (alias
                  `n`), `tag`, `reindex`, `models`. Recorder class = main loop.
  audio.py        MicStream (sounddevice → queue of 30 ms float32 frames) + Segmenter (utterances;
                  speech decided by a detector, or an energy threshold without one)
  vad.py          SileroDetector (pysilero-vad): 30 ms frames → 512-sample chunks, hysteresis
  transcriber.py  pywhispercpp wrapper; clean_text() strips [BLANK_AUDIO] & known hallucinations
  models.py       REGISTRY of ggml models per language, cache dir, httpx downloader
  llm.py          chat() → Ollama /api/chat, `claude -p` (stream-json) or `copilot -p`
                  (text; all CLIs via _run_cli from an empty temp dir), SYSTEM_PROMPT
                  (polish), SUMMARY_PROMPT (summarize), check(), strip_wrapping()
  meetings.py     EventKit lookup of the meetings in progress (title + attendees) for front
                  matter; several at once → `cli._choose_meeting` asks which one
  index.py        index.md builder (scans transcripts/**/ front matter), migrate_flat()
  writer.py       SessionWriter (incremental append), write_final(), parse_document()
  keys.py         KeyReader (stdin cbreak, non-blocking) + parse_keys, for typed notes
  search.py       SearchIndex: SQLite FTS5 over all sessions, for `GET /api/search`
  yaml_values.py  read_values(): front matter by other programs, for imports
  content.py      decode() and original_text(): tolerant reading, shared by server and search
  settings.py     config_dir() (`MIC2MD_CONFIG_DIR`, else XDG, else ~/.config/mic2md) and api_key()
  server/         `mic2md web` (alias `w`): FastAPI on 127.0.0.1, see docs/api.md
    app.py        create_app(output_dir, port=, deps=), Deps, LlmStatus, bind(), make_server()
    auth.py       AccessMiddleware (Host, Origin, key or cookie, headers), Auth, /login
    lifecycle.py  Lifecycle: hooks and streams when the server stops; Server (uvicorn subclass)
    running.py    login_code(): sign in at a server that already runs on the port
    sessions.py   SessionStore (list with cache, one session) and its router
    search.py     GET /api/search
    limits.py     BodyLimitMiddleware: 1 MB per request body, 2 MB for an import
    importing.py  POST /api/import, through writer.import_document
    export.py     GET …/export: build() → Document → Markdown or HTML; docx_export.py for Word
    schemas.py, errors.py, markdown.py; static/ is the UI
  server/static/  The web UI: index.html, app.css, fonts/ and ES modules in js/. No build step or
                  libraries. `app.js` has the routes, `shell.js` the menu and polling, `notes.js`
                  typed notes until the server has them, `dom.js` builds elements (`h`; `serverHtml`
                  for `*_html` fields only), `i18n.js` all texts in Swedish and English, `views/*.js`
                  one file per page
  ui.py           rich LiveView: fullscreen Layout (header, transcript panel, session sidebar
                  ≥100 cols, mic history footer) or inline partial line + status bar
tests/            pytest; pure-logic tests with synthetic audio and httpx.MockTransport
lauche.sh         Legacy record-then-transcribe script (predecessor, kept for reference)
```

## Data flow

1. `MicStream` callback puts frames on a `queue.Queue` (audio thread; do no work there).
2. `Recorder.run` (main thread) drains the queue and calls `Segmenter.feed`. A returned array
   is a finished utterance, which goes to `commit()`: transcribe, print, `writer.append`.
3. While in speech, `maybe_partial()` re-transcribes the in-progress buffer with
   `partial=True` (small `audio_ctx`, greedy best_of 1, no temperature fallback) and shows it
   in `LiveView.partial`. The next partial waits max(0.3 s, 2 × the last one's duration).
   Partials are never saved. Finished utterances use the full context and beam search
   (`--beam-size`, default 5; ~8% slower than greedy, measured). `decode_params` returns the
   strategy as "greedy"/"beam" and `Transcriber` maps it to the whisper.cpp enum, which is
   settable per call.
4. Ctrl+C raises `KeyboardInterrupt` in `run()`. `finish()` re-commits `pending` (an
   utterance interrupted mid-transcription), drains the leftover frames and flushes the
   segmenter.
5. `_run_polish` calls `llm.check`, then `llm.polish` (streamed to stderr). `writer.finalize`
   first saves the raw transcript as `<name>.raw.md`, then atomically rewrites the file with the
   polished text only.

## Conventions and invariants

- **UI goes to stderr** (`Console(stderr=True)`). stdout only gets the final document, and
  only when it isn't a TTY (`_emit_stdout`). Don't print anything else to stdout.
- **Never lose transcript text.** Raw lines are appended to disk immediately. The final
  rewrite goes through `writer.atomic_write` (temp file + `replace`; removes the temp file on
  failure, new files are 0600, rewrites keep the mode). Use it for every whole-file write. If Ollama fails for any reason, keep
  the raw transcript and warn; don't crash. Raw text is only removed once a polish succeeded.
- **Kept original**: `<name>.raw.md` beside the session (`writer.raw_path`/`read_raw`/`keep_raw`):
  the raw lines, no front matter, no typed notes. Written (and fsynced) before the polished file
  and never overwritten, unless it is empty. `polish` starts from it (`writer.polish_source`, which
  also decides whether the text at hand *is* the original: a body with `llm_model` in the front
  matter isn't, so old polished files get none). A session *without* `llm_model` whose text differs
  from its original has the newer text: that is polished, and the old original is set aside as
  `<name>.raw.1.md` (`set_aside_raw`). `index._SESSION_NAME` doesn't match the name, so it is never listed or served;
  `migrate_flat` copies originals first and removes them last, and doesn't move a session to a
  place where another original already has its name. Commands refuse originals as input, wherever
  they are and through links (`cli._refuse_original`), but a copy with another name is any file. `--no-keep-raw` (`MIC2MD_KEEP_RAW=0`) turns it off.
- **Output layout**: `<output_dir>/transcripts/<type>/YYYY-MM/<name>.md` (`writer.session_path`) and
  `<output_dir>/index.md`, which is always regenerated from all session files' front matter
  (never edited incrementally) after each recording and by `mic2md reindex`. It has a
  table per month (with tags), a `## Tags` section (tag → notes) and a footer linking
  `REPO_URL` (`mic2md/__init__.py`).
- **Session types**: `writer.SessionType` (`meeting`, the default, and `thoughts`); the value is
  both the `type:` front matter and the folder under `transcripts/`. `writer.session_type(meta)`
  reads it; a missing or unknown value means `meeting` (files from before types). Chosen with
  `--type/-T` (`MIC2MD_TYPE`, shared option) on `main`, `polish` and `summarize`; on `polish` it
  only matters for imports. Thoughts skip the calendar (`cli._session_meta`) and get
  `llm.THOUGHTS_SUMMARY_PROMPT` (`llm.SUMMARY_PROMPTS`, keyed by type). The index has a Type
  column. `mic2md reindex` (`index.migrate_flat`) moves the pre-types `transcripts/YYYY-MM/`
  folders (and root-level files) into `transcripts/meeting/`. Adding a type: a `SessionType`
  value plus, if it should summarize differently, a `SUMMARY_PROMPTS` entry.
- **Bare `mic2md` always summarizes**: `main` sets `ctx.obj[RECORD_KEY]` then
  `ctx.invoke(summarize, ctx, ...)` with no `file`, so plain recording and `summarize` (no
  FILE) are the same code path. `summarize` without FILE records first: `_record_for_summary`
  → `_record` (record/polish/save, with `tag=False` so tagging happens once, in summarize).
  Recording options come from the top-level callback via `ctx.obj[RECORD_KEY]`
  (`RecordOptions`). A failed polish skips the summary; `--no-llm` is rejected. There is no
  record-only path left in the CLI other than `--no-llm` on `polish`/import flows.
- **Summary block**: `summarize` writes its output between `<!-- mic2md:summary -->` and
  `<!-- /mic2md:summary -->` right after the front matter, followed by `---`. The parser also
  accepts the older `voice2text:summary` markers from before the rename.
  `parse_document` strips that block so it is never fed back to the LLM as transcript;
  `insert_summary` replaces it in place; `polish` carries it over via `extract_summary`.
- **Typed notes**: `n` while recording opens an editor (`Recorder.handle_keys`, keys from
  `keys.KeyReader`, which uses cbreak so Ctrl+C still raises). `SessionWriter.append_note` writes
  `[HH:MM:SS] NOTE: text` to disk immediately but keeps notes out of `lines`/`raw_text`, so
  polish and tags never see them. `write_final(notes=)` puts them between
  `<!-- mic2md:notes -->` markers as `## Notes` at the end. `parse_document` strips both forms;
  `extract_notes` reads either; `polish` carries them over; `summarize` sends them as `<notes>`
  (`llm.notes_block`). A note still open at Ctrl+C is saved in `finish()`.
- **Tags**: `tags: [a, b-c]` (one-line YAML flow list, so the front matter stays flat and
  Obsidian reads it). Written by `writer.format_tags`, read by `writer.parse_tags`. Produced by
  a separate quiet LLM call (`llm.extract_tags`, `TAGS_PROMPT`) after polish, in `polish`,
  `summarize` and `tag`; `index.known_tags` feeds existing tags back so the model reuses
  them (`index.tag_counts`, most used first). Tags are normalized to lowercase-hyphenated
  (`normalize_tag`, defined in writer.py and re-exported by llm.py), max 8. A tagging failure only
  warns and leaves `tags:` as it was.
- **Your own tags**: `--tags` (`MIC2MD_TAGS`, on recording and `notes`) writes `tags:` and
  `user_tags:` when the file is created. `user_tags` is the subset an LLM pass may not replace;
  `_run_tags` returns `writer.merge_tags(user, llm)`, yours first, so every caller merges the same
  way. On imports it is merged with tags in the file; on an existing session the option is refused
  (`cli._refuse_own_tags`), but `MIC2MD_TAGS` is ignored there. A finished tag pass writes
  `tags_model:`. `tag --all` picks sessions without it that have no tags beyond `user_tags`
  (`index._needs_tags`).
- **Sensitive sessions**: `--sensitive` (recordings, imports and `notes`) writes `sensitive: true`;
  read it only with `writer.is_sensitive`, which fails closed: any value but false/no/off/0 is a
  yes, also an empty one, and `split_front_matter` sets the mark for front matter that starts but
  can't be read. The file name gets no slug, and `index.collect` hands out
  `PRIVATE_TITLE` and no tags, so `index.md`, the web list, `tag_counts` and other notes' prompts
  never see the real ones. The real title belongs only in the session's own files.
- **Local API**: the contract is `docs/superpowers/plans/2026-12-25-web-ui.md`; `docs/api.md`
  documents what exists. Access is checked in `AccessMiddleware`, never per route, and
  everything under `/api` needs the key. Raise `errors.ApiError(status, code, message)`; never put
  request input or paths in a message. Turn an id into a path only with `index.find_session`.
  HTML comes only from `server.markdown.render`. List items of sensitive sessions have no title,
  tags or participants. Every `StreamingResponse` goes through `app.state.lifecycle.stream(...)`, or
  Ctrl+C hangs; work before stopping goes in `lifecycle.on_stop(...)`. Never send the key to a
  server that hasn't proved that it knows it (`running.login_code`). FastAPI's docs pages (CDN), telemetry and uvicorn's access log stay off. A new part of the
  API is a module with `create_router(...)`, included in `create_app`.
- **Cloud consent**: every command that calls the LLM must first ask `cli._may_send`. For a
  sensitive session whose text would leave the computer (`llm.leaves_machine`: claude, copilot,
  Ollama on another host or an Ollama `*cloud` model; else `llm.is_remote_model` asks the server
  whether it passes the model on, and no answer means nothing is sent) it needs `--allow-cloud` or a yes in the
  terminal, for that run only. Otherwise there is no LLM pass and the text stays as it is.
  Recording asks before it starts; `tag --all` skips such sessions without asking.
- **Session id** = file name without `.md`. `index.find_session` is the only lookup by id; it
  accepts nothing but names in the session format, only files under `transcripts/`, and no id that
  two files share. `writer.free_session_path` keeps ids unique across the type folders.
- **Local calls skip proxies**: httpx calls to an Ollama on this machine use `trust_env=False`, or
  `HTTP_PROXY` and the macOS system proxy would get the text.
- **Search index** (`search.py`): a cache in `settings.search_dir()`, never in the output folder; it
  holds private text (0600, `secure_delete`). `_changes` compares times, size and inode of session and
  original. A search (`_take_in`) reads a few changed files itself; the thread (`start`/`stop`, hooks of
  `Lifecycle`) does the rest in committed batches, newest first, and nothing is parsed while the file
  lock is held. A big file is noted in `trying` before it is read, so one that ends the program is given
  up. In use by another program → try later (`Busy`, 503); unusable → in memory. Deletions put `purge`
  in `todo`: the thread copies the rest to a new file, since FTS5 leaves single words. Raise
  `search.SCHEMA` when tables or indexed text change. Queries are always quoted (`_terms`), never FTS5
  syntax; `_spans` finds the places, not `highlight()` (quadratic). Code that deletes a session calls
  `SearchIndex.refresh()`; `mic2md reindex` calls `search.clear`. Sensitive sessions never get hits.
  Tests set `MIC2MD_CACHE_DIR`.
- **Hostile text**: imports may be 2 MB of anything, so regexes on session text must be linear, and
  Markdown is parsed only through `server.markdown` (`parse` raises `TooComplex` after `MAX_STEPS`).
- **Imported front matter** goes through `yaml_values.read_values` (quotes, comments), in the CLI and
  the API.
- **Glossary**: `--glossary` / `<output_dir>/glossary.txt` (`cli._glossary_terms`,
  `transcriber.read_glossary`). `transcriber.build_vocabulary` joins meeting, participants and
  terms (≤600 chars) into `Transcriber.vocabulary`, which leads every Whisper prompt. The LLM
  gets participants + terms via `llm.terms_rule` (polish and summarize).
- **pywhispercpp keeps params between calls** (`Model.transcribe(**params)` sets them on a
  shared struct). Set every param a call relies on each time, e.g. `initial_prompt=""`.
- **Timestamps**: `Segmenter.last_start_s` (sample count incl. preroll) → `Recorder.commit(audio,
  start)` → `SessionWriter.append(text, at=)` writes `[HH:MM:SS] text`. Only the file gets the
  prefix; the terminal line and Whisper's prompt stay plain. `SYSTEM_PROMPT` turns them into
  `## Heading (HH:MM:SS)`; `llm.drop_title_time` removes the one models put on the `# ` title.
- **Uncertain words**: after a non-partial decode, `Transcriber._text_tokens` reads token bytes +
  probabilities from `model._ctx` (ids ≥ `whisper_token_eot` are special, skipped);
  `uncertain_words` groups them into words (min p of word-bearing tokens, < `UNCERTAIN_P` 0.4)
  → `Transcriber.last_uncertain`. `Recorder.commit` underlines them (`ui.highlight_uncertain`)
  and writes `word(?)` (`mark_uncertain`); `SYSTEM_PROMPT` tells the LLM to fix and drop it.
- **Exporting**: Word files are built from `markdown.parse` tokens. External relationships are only
  added in `docx_export._Writer._link`, after `safe_url`. An answer that needs another content security
  policy sets `request.scope[auth.OWN_CSP]`. `Document.outer_title` is the title for file names and
  `<title>` (neutral when sensitive).
- **Importing**: `polish` or `summarize` on a file outside `--output-dir` calls `_import_external` (asks
  for date/language/type, and meeting/participants for meetings, on a TTY, defaults
  otherwise) and `writer.import_document`, which copies it into `transcripts/<type>/YYYY-MM/`
  under a free
  session name. The source file is never modified. `notes` does the same for text read from
  stdin (paste + Ctrl+D, or a pipe) with `source: pasted`, and never calls the LLM. Both
  ask through `_ask_front_matter` (`_interactive()` = stdin is a TTY; on a TTY, stdin can
  still be read after the Ctrl+D that ended the paste).
- **File names** come from `writer.session_filename`: `%Y-%m-%dT%H-%M-%S.md`, ISO 8601 with
  `-` instead of `:`, plus a `-<slug>` suffix (`slugify_title`, lowercase-hyphenated, max 20
  chars) when a meeting title is known. `index._SESSION_NAME` and `migrate_flat` must accept
  both the bare and suffixed forms. Front matter is flat `key: value` lines (`render_front_matter`
  turns line breaks in a value into spaces and breaks up `<!--`, so a title can't add keys or
  markers; `split_front_matter` folds YAML block lists, as Obsidian writes tags, into `[a, b]`). `parse_document`
  depends on
  that format. It still reads the `<summary>Raw transcript</summary>` section that older
  polished files have; newer files contain only the polished body.
- **Models**: add new ones only through `models.REGISTRY`. KBLab repos all use the remote
  name `ggml-model-q5_0.bin`, so `local_file` must be unique per size.
- **Languages**: adding one means a `Lang` enum value (cli.py), a `REGISTRY` and
  `DEFAULT_SIZE` entry (models.py), a `LANGUAGE_NAMES` entry (llm.py), and ideally
  hallucination phrases (transcriber.py).
- **claude backend** (`--backend claude`) runs `claude -p` with no tools, MCP servers,
  settings, skills or session persistence, from an empty temp dir (so no CLAUDE.md is
  loaded). System prompt via `--system-prompt`, transcript on stdin, text deltas parsed
  from `--output-format stream-json --include-partial-messages`. Tests use a fake `claude`
  script on PATH; never call the real CLI from tests.
- **copilot backend** (`--backend copilot`) runs `copilot -p PROMPT -s --no-ask-user
  --no-custom-instructions --disable-builtin-mcps --no-color`. It has no system-prompt flag
  and ignores stdin with -p, so instructions + transcript go in the -p argument. Never pass
  `--allow-all-tools`: without it, tool calls are refused in -p mode (verified on 1.0.88).
  No `--model` unless `--llm` is given, so Copilot picks its default.
- **Ollama calls** set `think: false`, so reasoning models like qwen3.5 answer directly.
  `strip_wrapping` still removes `<think>` blocks and code fences as a fallback.
- **Fullscreen view** (default; `--no-fullscreen`, or stderr not a TTY, gives the inline
  status line): `cli.Screen` (KeyReader + `Live(screen=True)`) on the alternate screen.
  `_record` puts it on the caller's `ExitStack`, so it stays up from recording through
  `finish()`, polish, tags and, in `summarize` without FILE, the summary. While it is up
  (module global `cli._screen`) nothing may print: use `_say` (logged in the sidebar and
  replayed after close) or `_later` (replay only); `_stream_llm` hands off to
  `Screen.run_llm`, which streams into `LiveView.output` and adds an `LlmProgress` step.
  `LiveView.stop()` freezes the clock when recording ends. `--transcript` prints
  `view.lines` after it closes.
  `ui.BottomAligned` renders the tail of the transcript that fits the panel height.
  `m` (outside the note editor) toggles `LiveView.matrix`, a `ui.MatrixRain` that
  `BottomAligned` paints into blank cells (`_overlay`), never directly beside text. Purely
  visual: it advances on wall-clock time in the render thread and is never saved.
- **Web UI**: the page's CSP blocks inline scripts, `<style>` and `style=""` (setting `el.style` from
  JS is fine), and nothing may come from another host. User text goes in through `h(...)`, never
  `innerHTML`. A view registers timers, listeners and event sources on its `ctx` (`router.js`), so
  they stop when the user leaves. `js/tags.js` `normalizeTag` must match `llm.normalize_tag`:
  `tests/ui/normalize_cases.json` is checked against both.
- **Heavy imports** (`pywhispercpp`, `sounddevice`, `fastapi`/`uvicorn` for `web`, `docx` for an export) are
  imported lazily, so `--help`,
  `models` and the tests stay fast and work without audio hardware.
- Style: ruff (line length 100, rules E/F/I/B/UP/SIM), type hints, `from __future__ import
  annotations`. Python 3.11–3.13 (`pywhispercpp` has no 3.14 wheels yet).

## Gotchas

- `Transcriber.close()` frees the model with fd 2 muted. Without it, whisper.cpp prints
  `ggml_metal_free: deallocating` at exit.
- Without a `detector`, the Segmenter calibrates the noise floor from the first 500 ms. Tests
  must feed quiet frames first, or pass `threshold=` or `detector=`.
- Silero is stateful: each `SileroDetector` must see the audio once and in order. `--vad`
  defaults to silero; `cli._detector` falls back to the energy threshold (with a warning) if
  it can't load, and `--threshold` implies energy.
- pywhispercpp 1.5.1's own `whisper_vad_*` bindings are broken ("Unregistered type:
  whisper_vad_context_wrapper"), which is why Silero comes from pysilero-vad.
- whisper.cpp pads input to 30 s internally, so a full pass costs ~1 s for large models on an
  M-series chip regardless of length. Partials limit the encoder with `audio_ctx`
  (`transcriber.audio_ctx_for`), ~0.15 s for a few seconds of audio. Only multiples of 256
  work: other sizes (128, 192, 320, 384, 448, 640) give garbage like "of" or repeated words.
- When testing Ctrl+C from a non-interactive shell, background processes inherit SIGINT as
  ignored. Restore it first, e.g. `perl -e '$SIG{INT}="DEFAULT"; exec @ARGV' mic2md …`.
- Manual end-to-end test without talking: generate speech with
  `say -o x.aiff "…"; sox x.aiff -r 16000 -c 1 -b 16 x.wav` and feed the frames to
  `Recorder.process` through a fake mic queue.
- **Debugging resource usage of a running session**: find the pid with
  `ps aux | grep -E "mic2md|ollama"`, then `ps -o pid,%cpu,%mem,rss,vsz,etime,command -p <pid>`
  for CPU/RSS (VSZ is inflated by Metal's address-space reservation — ignore it). Ollama
  only shows load during the one-shot polish/tag calls after Ctrl+C; idle 0% CPU / low RSS is
  normal while recording. For live Metal GPU load, `sudo powermetrics --samplers gpu_power -n 1`
  needs a real TTY for the password; without one, read
  `ioreg -l | grep PerformanceStatistics` for `Device Utilization %` and in-use GPU memory
  instead — no sudo required. High (~80-90%) GPU utilization while dictating is expected:
  `maybe_partial()` re-runs the Metal encoder every ≥0.3 s during speech.
