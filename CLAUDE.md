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
node tests/ui/real.test.js            # the same UI against the real server, with fake mic, Whisper, Ollama
python tests/ui/fake_server.py --demo # click around in the web UI with a simulated recording
uv tool install --reinstall .         # install/update the global `mic2md` command
```

## Layout

```
src/mic2md/
  cli.py          Typer app. `main` (record + summarize, via `ctx.invoke(summarize)`),
                  `polish FILE` (alias `p`), `summarize [FILE]` (alias `s`), `notes` (alias
                  `n`), `tag`, `reindex`, `models`. RecordingScreen shows a
                  recording, StepPrinter the LLM steps.
  engine.py       RecordingEngine: mic → sentences → file, with events. No typer or rich.
                  recording_lock(): one recording per computer
  audio.py        MicStream (sounddevice → queue of 30 ms float32 frames) + Segmenter (utterances;
                  speech decided by a detector, or an energy threshold without one)
  vad.py          SileroDetector (pysilero-vad): 30 ms frames → 512-sample chunks, hysteresis
  transcriber.py  pywhispercpp wrapper; clean_text() strips [BLANK_AUDIO] & known hallucinations
  models.py       REGISTRY of ggml models per language, cache dir, httpx downloader, checksums
  llm.py          chat() → Ollama /api/chat, `claude -p` (stream-json) or `copilot -p`
                  (text; all CLIs via _run_cli from an empty temp dir), SYSTEM_PROMPT
                  (polish), SUMMARY_PROMPT (summarize), check(), strip_wrapping(). Every call
                  takes a `cancel` event
  longtext.py     Token estimate, cutting a text in parts and joining polished parts (no model calls)
  actions.py      The list of decisions and actions: read(), edit(), merge() (re-run), suggest() (LLM)
  deadlines.py    resolve(): "on Friday" / "8 januari" → a date, or None if it isn't certain
  pipeline.py     process_session(): the LLM steps polish, tags, actions, summary on a session file,
                  with events and a Result. No typer, rich or printing
  edit.py         changes to parts of a session file; the rest stays byte for byte
  trash.py        delete(), restore() and clean() of `.mic2md-trash` in the output folder
  locks.py        file_lock() (threads + processes), try_flock()
  meetings.py     EventKit lookup of the meetings in progress (title + attendees) for front
                  matter; several at once → `cli._choose_meeting` asks which one
  index.py        index.md builder (scans transcripts/**/ front matter), migrate_flat()
  writer.py       SessionWriter (incremental append), write_final(), parse_document()
  keys.py         KeyReader (stdin cbreak, non-blocking) + parse_keys, for typed notes
  search.py       SearchIndex: SQLite FTS5 over all sessions, for `GET /api/search`
  yaml_values.py  read_values(): front matter by other programs, for imports
  content.py      decode() and original_text(): tolerant reading, shared by server and search
  settings.py     config_dir() (`MIC2MD_CONFIG_DIR`, else XDG, else ~/.config/mic2md), api_key(),
                  rotate_key()
  preferences.py  settings.json: SETTINGS (every key, its default and check), load(), change()
  templates.py    Your own summary instructions per session type, in <config_dir>/templates
  server/         `mic2md web` (alias `w`): FastAPI on 127.0.0.1, see docs/api.md
    app.py        create_app(output_dir, port=, deps=), Deps, LlmStatus, bind(), make_server()
    auth.py       AccessMiddleware (Host, Origin, key or cookie, headers), Auth, /login
    lifecycle.py  Lifecycle: hooks and streams when the server stops; Server (uvicorn subclass)
    running.py    login_code(): sign in at a server that already runs on the port
    preferences.py  LiveSettings (what applies now) and /api/settings
    texts.py      /api/glossary and /api/templates
    readiness.py  `problems` in the status: what is missing, as codes
    sessions.py   SessionStore (list with cache, one session) and its router
    recordings.py RecordingManager (one recording; its LLM steps become a job) and its router
    feed.py       Feed: events from the recording thread to SSE listeners, with ids and replay
    jobs.py       JobManager: a queue of LLM steps, one job at a time, and its router
    downloads.py  Downloads: speech recognition models, one download per model, and its router
    cloud.py      CloudGuard: agree() when the user asks, verify() before every send
    inputs.py     microphones and calendar for the form
    search.py     GET /api/search
    limits.py     BodyLimitMiddleware: 1 MB per request body, 2 MB for an import
    importing.py  POST /api/import, through writer.import_document
    export.py     GET …/export: build() → Document → Markdown or HTML; docx_export.py for Word
    editing.py    Editor: PATCH, DELETE and restore of a session, late notes
    schemas.py, errors.py, markdown.py; static/ is the UI
  server/static/  The web UI: index.html, app.css, fonts/ and ES modules in js/. No build step or
                  libraries. `app.js` has the routes, `shell.js` the menu and polling, `notes.js`
                  typed notes until the server has them, `dom.js` builds elements (`h`; `serverHtml`
                  for `*_html` fields only), `i18n.js` and `i18n/*.js` all texts in Swedish and
                  English, `views/*.js` one file per page. Changing things: `session-tools.js` (what
                  you can do on the session page), `editor.js` (`saveOver` and a text field with both
                  versions on a conflict), `actions.js` ticking and editing actions, `drafts.js`,
                  `deleted.js`, `export.js`. Finding things: `search.js` the question, `place.js`
                  scrolling to a hit, `timeline.js`. `app.css` is shared; `work.css` has search,
                  actions and the timeline, `manage.css` editing, settings and print
  ui.py           rich LiveView: fullscreen Layout (header, transcript panel, session sidebar
                  ≥100 cols, mic history footer) or inline partial line + status bar
tests/            pytest; pure-logic tests with synthetic audio and httpx.MockTransport
lauche.sh         Legacy record-then-transcribe script (predecessor, kept for reference)
```

## Data flow

1. `MicStream` callback puts frames on a `queue.Queue` (audio thread; do no work there).
2. `RecordingEngine.run` (main thread in the CLI; `start()` gives it a thread of its own) loads
   the model, opens the mic, makes the session file, then drains the queue and calls
   `Segmenter.feed`. A returned array is a finished utterance, which goes to `_commit()`:
   transcribe (twice if it fails), `writer.append`, `Line` event.
3. While in speech, `_maybe_partial()` re-transcribes the in-progress buffer with
   `partial=True` (small `audio_ctx`, greedy best_of 1, no temperature fallback) and shows it
   through a `Partial` event. The next partial waits max(0.3 s, 2 × the last one's duration).
   Partials are never saved. Finished utterances use the full context and beam search
   (`--beam-size`, default 5; ~8% slower than greedy, measured). `decode_params` returns the
   strategy as "greedy"/"beam" and `Transcriber` maps it to the whisper.cpp enum, which is
   settable per call.
4. `stop()` only sets flags: `mic.muted` drops all later sound, and a helper thread closes the mic,
   also while Whisper works. In `run()` Ctrl+C does the same, through a signal handler, so it never
   interrupts Whisper. `_finish()` retries `pending` (an utterance whose transcription failed or
   was interrupted), drains the leftover frames, flushes the segmenter and tries failed sentences again.
5. `_save()` completes the raw file (`writer.finalize(ended)`). `cli._process` then runs
   `pipeline.process_session` on it: `llm.check`, `llm.polish`, save, and so on per step.
   Polish first saves the raw transcript as `<name>.raw.md`, then replaces the text.
   `cli.StepPrinter` shows the events (spinner and streamed text on stderr, or the fullscreen view).

## How agents work here

- **A review covers one commit.** Any later change in `src/` needs a new independent review before it is
  merged, also a fix for something a review found. Reading your own diff is not an independent review.
- **Before you say "done" or merge**, name the last commit that was independently reviewed and list what has
  come after it. If the list isn't empty, ask the user first.
- **Say how you know.** For each claim: you ran it yourself, an agent reported it, or it isn't checked. Don't
  write "never", "all" or "only" unless a test shows it.
- **Ask before you change** the API contract, a default, or what is saved or deleted. List other decisions
  you made yourself under "Own decisions" in the pull request.
- **When a test is removed**, name the test that covers the behaviour now, or say that nothing does.
- **Tests and scripts write only to temporary folders**, never to the user's home or `~/Documents`.

## Conventions and invariants

- **UI goes to stderr** (`Console(stderr=True)`). stdout only gets the final document, and
  only when it isn't a TTY (`_emit_stdout`). Don't print anything else to stdout.
- **Never lose transcript text.** Raw lines are appended to disk immediately. The final
  rewrite goes through `writer.atomic_write` (temp file + `replace`; removes the temp file on
  failure, new files are 0600, rewrites keep the mode). Use it for every whole-file write. If Ollama fails for any reason, keep
  the raw transcript and warn; don't crash. Raw text is only removed once a polish succeeded.
- **LLM steps only go through `pipeline.process_session`**, for the CLI and the server alike. It
  - raises `ConsentRequired` before sending a sensitive session to a cloud (`check_consent`; the CLI's
    `_may_send` asks first and then passes `allow_cloud=True`);
  - saves every finished step at once, and re-reads the file first: if it was edited while the model
    worked, tags, actions and summary go into the new text. Polish carries over front matter, notes,
    summary and actions as they are by then, but fails if the text itself changed, and summary fails
    if the old summary did, since they would replace the edit;
  - keeps the steps that didn't finish in `failed:` (front matter), also those never run because an
    earlier one failed, until they succeed. Only `tags` and `actions` may fail without stopping it;
  - runs `llm.check` first and reads the file after it: nothing slow between the consent check and the
    sending. `before_send` is called last of all, before every step and every part of a long text; if it raises, nothing more is sent;
  - returns a `Result`; it never raises for a failed step. A callback that raises is ignored.
- **Recording** (`engine.py`): one thread loads, uses and closes the model. The mic callback only
  enqueues. Every line is on disk before its event is sent. A callback that raises is ignored, and
  must not be able to block for long. A `Problem` event alone doesn't end the recording; the state
  `failed` does, with everything kept. A sentence Whisper fails on twice becomes a gap line, its sound
  is kept in memory (`MAX_KEPT_S`, never on disk) for `_retry_missed`, and only `MAX_FAILED_IN_ROW` of
  them end it (`engine.missing` counts what is left). A mic that is gone or silent (counted in empty
  reads, not by the clock: Ctrl+Z) is opened again for ~10 s (`_reopen_mic`, `MicStream.again`: same
  device only). A full disk doesn't end it; `SessionWriter.unsaved` is written with the next line. `done`/`failed`
  is sent last, when the file is complete and the lock is free.
- **Gap lines**: `[t] (not transcribed, N s)` and `[t] (no sound from the microphone, N s)`
  (`writer.gap_line`). Not speech: `drop_gaps` before tags, "is there any text" (`has_speech`) and
  Whisper's context. A file with nothing but a silent microphone isn't kept. `keep_gaps` puts back those a polish dropped.
- **The file may be edited while recording**: `finalize` then keeps the front matter and body as they
  are, and adds only `duration`, unsaved lines and lost notes, line by line (`_set_line`): never rewrite front matter someone edited. Lost lines (a stale save) go to `.raw.md`
  (`keep_raw`), or back into a file without text; `SessionWriter.recovered` → `Problem("edited")`. A sensitive mark never gets lost there.
- **Ending signals** (`cli._saves_when_ended`): SIGTERM and SIGHUP stop and save the recording, or cancel
  the LLM step; no further step starts (`_exit_if_ended`, exit code 128 + signal). `_whole_run` covers all
  of a recording's run; nested uses only change what the signal does. A second SIGTERM ≥3 s later gives up. `cli._CtrlCWatch`:
  a Ctrl+C ≥3 s after the message about it ends the program while saving, from a thread, since Whisper
  may hang in C. Opening and closing a mic can hang too, so both have threads (`_wait_for`, 5 s).
- **One recording per computer**: `flock` on `<config_dir>/recording.lock` (`AlreadyRecording`),
  released by the system after a crash. Where files can't be locked it holds within the process.
- **Cancelling**: a `threading.Event` stops the whole run, also before the first token
  (`llm._pump` reads in a thread; the Ollama socket is shut down, a CLI's process group is ended and
  reaped). Ctrl+C stops the step it hits.
- **Model output is untrusted**: `llm.chat` strips control characters (`writer.strip_control`),
  `writer.safe_markdown` breaks up our own markers in `write_final`/`insert_summary`, and `llm._Limits`
  bounds the size and the time without text for every backend. An answer that was cut off is an error, never saved.
- **LLM errors** are one line of at most ~300 characters (`llm.short_reason`), and never hold a URL's
  password (`_shown`, `_http_reason`), a CLI's stdout (`_known_problem`) or text of the session.
- **Locks** (`locks.file_lock`): `run` = one LLM run per file, `write` = read, change, write back.
  Editors don't know them, so writes in `pipeline` also give `atomic_write(before=)` what was read:
  `FileChanged` if it isn't that any more, just before the replacing (`_Run._write` tries again). Take `write` around any change to a session file. Lock files are in `<config_dir>/locks`, never
  beside the notes.
- **Edits** go through `edit.py`, which reads its own result again and raises `EditError` if anything
  else changed. A changed polished text or summary gets `body_edited`/`summary_edited`, which the step
  that replaces it removes. `process_session` refuses such a step without `replace_edited`: `EditedText`
  at once, and before every step again. Edits in an editor are found by `body_hash`/`summary_hash`, which
  `write_final` and `insert_summary` compute from the finished file with the same readers as `edit.is_edited`
  (line endings, spaces at line ends and extra empty lines don't count). So whatever we change in a file must
  leave `readable_body` and `extract_summary` as they are. No hash (older files): no question, but a copy. The CLI asks (`_may_replace`), the server answers 409 `edited`.
  What is replaced is kept as `<name>.raw.<n>.md`. `SessionStore.changing` is held
  from the check for jobs until the file is written or the job queued. Marking a session sensitive
  through the API also renames it (`index.hide_title`; `finish_renames` cleans up an interrupted one, and
  only ever removes a file whose bytes are in one that stays).
- **Leftover temp files** of a killed `atomic_write` (`writer.cut_off_writes`, a strict pattern) go under the
  `write` lock with a deletion and before `hide_title` renames, unless the session file has no text (`writer.has_text`); at the server's
  start (`index.remove_leftovers`) only if a day old and all their lines are in the session or its originals.
- **Trash**: `<output_dir>/.mic2md-trash/<trash_id>/`. Copy, sync, then remove, the session file first;
  `clean` only removes what `entry.json` lists. Nothing else may read that folder.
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
- **Actions block** (`actions.py`): between `<!-- mic2md:actions -->` markers after the summary block, a
  task list with `(owner: X?; due: YYYY-MM-DD; at: HH:MM:SS)`; `?` = not confirmed by the user. It is
  the only store: Obsidian and `PATCH /api/sessions/{id}/actions/{n}` edit the same lines. The comment
  `mic2md:suggested` holds hashes of what the LLM wrote. A line that still matches is the LLM's and
  `merge()` may replace it; any other line is the user's and is never changed, dropped or doubled, and
  what the user edited (also by indenting) or removed isn't suggested again. `writer.find_actions` also
  finds a block that has lost a marker. A block or task lines that the user moved into the summary go
  back to the block before the summary is replaced (`writer._rescue_actions`), so `insert_summary` makes
  the model's own checkboxes plain list items. `parse_document` strips the block, so it never reaches a
  model. Text from outside goes through `clean_text`/`clean_owner`. The model gives deadlines as they
  were said: words that aren't in what it read are dropped, and only `deadlines.resolve` makes dates. A summary of a session that has been through this step
  (`actions_model:`) gets a prompt without decisions and actions (`llm.summary_prompt`).
- **Typed notes**: `n` while recording opens an editor (`RecordingScreen.handle_keys`, keys from
  `keys.KeyReader`, which uses cbreak so Ctrl+C still works) and saves with
  `RecordingEngine.add_note` (any thread). `SessionWriter.append_note` writes
  `[HH:MM:SS] NOTE: text` to disk immediately but keeps notes out of `lines`/`raw_text`, so
  polish and tags never see them. `write_final(notes=)` puts them between
  `<!-- mic2md:notes -->` markers as `## Notes` at the end. `parse_document` strips both forms;
  `extract_notes` reads either, and in the block also other lines, typed in an editor. `polish` keeps the block's
  contents as they are (`carried_notes`), but for marks of ours in it; `summarize` sends them as `<notes>`
  (`llm.notes_block`). A note still open at Ctrl+C is saved when the
  state becomes `finishing`.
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
  tags or participants, and their actions and decisions no text or owner, and no deadline that
  isn't a date. Decide that from the bytes you read, not from an item listed earlier. Every `StreamingResponse` goes through `app.state.lifecycle.stream(...)`, or
  Ctrl+C hangs; work before stopping goes in `lifecycle.on_stop(...)`. Never send the key to a
  server that hasn't proved that it knows it (`running.login_code`). FastAPI's docs pages (CDN), telemetry and uvicorn's access log stay off. A new part of the
  API is a module with `create_router(...)`, included in `create_app`.
- **Saved settings** (`preferences.py`): flag, variable, `settings.json`, default. `cli.SettingsGroup` gives
  the file to Click as `default_map`, for each command only the options that have an envvar, so
  `polish --lang` never gets a default that overrides the file's language. Values that depend on another
  one are looked up afterwards: `Saved.whisper_models()` per language and `Saved.llm_model(backend)`, so
  `-b ollama` never gets the name of a Claude model. Don't call `llm.default_model` in a command. Reading never
  raises, writes or creates the folder; `change()` refuses to replace a damaged file. A new setting is a
  `Setting` in `_ALL`, a field in `schemas.SettingsChange` and a line in `tests/test_preferences.py`
  `MATRIX`; `api=False` for anything that names a file, folder or program.
- **Settings in the server**: always through `deps.llm_config()` / `LiveSettings.value(...)`, at the moment they are
  used; never copy them at the start. Work that sends text takes one `LlmConfig`, compares it with what
  the user was shown and sends nothing if they differ. Show an Ollama address only with `llm.shown_url` or
  `preferences.shown_url`.
- **Saved places**: before text goes where only `settings.json` says so, a command asks once
  (`cli._may_go_there`, remembered in `<config_dir>/allowed-destinations`), after `_may_send`. A new command
  that sends text calls both, and gives `_process` `place_is_saved=`: it checks again just before the
  sending, since Ollama may not have answered. Flags, variables, `--allow-cloud` and `mic2md settings set` count as a yes.
  `ollama_url` can't be changed with a cookie (`server/preferences._KEY_ONLY`).
- **A new API key**: `Auth.rotate` sets `revoked`, which ends every `lifecycle.stream(...)` of a request
  that came with the old key or cookie (`lifecycle.REVOKED`), and `limits.py` refuses one whose body comes
  after that. A cookie never gets the key itself.
- **Summary templates**: `llm.summary_template(type)` is the part you can replace, `llm.summary_prompt(...,
  template=)` puts yours between the fixed first lines and rules. Decisions and actions are never in it. Without
  a template the prompt is exactly the built-in one.
- **Recording in the server**: `RecordingManager` changes its state and publishes the event under one
  `feed.lock`, so that a snapshot and the events after it fit together; nothing slow may run under it.
  `state` only goes forward. The engine's `done`/`failed` isn't shown: `_follow` sets the last
  state when the session is listed and its LLM steps are in the queue, so the next recording can start.
  `partial`, `level` and `download` go through `publish_latest`. Lines that a full disk refused stay in
  `_unsaved` and are written by `save_unsaved` (every 10 s, next start or end, `process`, shutdown); what is left is handed
  to `rescue`, which shows text only in a real terminal.
- **Errors from the LLM** reach the browser only as `errors.llm_problem`: a code (translated as `error_<code>` in
  `i18n.js`) and a message from a list of harmless ones. A new message in `llm.py` needs a row there.
  Error texts to the browser or the log are fixed ones or go through `errors.public_text`.
  PortAudio is restarted to find new devices (`list_input_devices(refresh=True)`) only when nothing
  records, under `_sound`.
- **Stopping the server**: `lifecycle.on_stop(hook, essential=True)` is waited for however often Ctrl+C
  is pressed; saving a recording and ending the LLM steps is such a hook. SIGTERM and SIGHUP do the same.
  Every `StreamingResponse` goes through `lifecycle.stream`.
- **Cloud in the server**: `CloudGuard.agree` compares `cloud_shown` and `llm_shown` (backend, model, address;
  `process.asShown` in the UI) with the truth and returns a `Consent` for that one LLM. `JobManager` calls `verify` before every run; it raises `Refused` when
  the destination changed or can't be checked. Run LLM steps in the server only through `JobManager`.
- **Cloud consent**: `pipeline.check_consent` decides, inside `process_session`; the commands
  ask `cli._may_send` first, so that you can say yes. For a sensitive session whose text would leave the computer (`llm.leaves_machine`: claude, copilot,
  Ollama on another host or an Ollama `*cloud` model; else `llm.is_remote_model` asks the server
  whether it passes the model on, and no answer means nothing is sent) it needs `--allow-cloud` or a yes in the
  terminal, for that run only (`_may_send` returns True only then; a local model is no consent).
  Otherwise there is no LLM pass and the text stays as it is.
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
- **Imports** never replace a file: `writer.atomic_write(new=True)`. Their front matter goes through `yaml_values.read_values` (quotes, comments), in the CLI and
  the API.
- **Glossary**: `--glossary` / `<output_dir>/glossary.txt` (`cli._glossary_terms`,
  `transcriber.read_glossary`). `transcriber.build_vocabulary` joins meeting, participants and
  terms (≤600 chars) into `Transcriber.vocabulary`, which leads every Whisper prompt. The LLM
  gets participants + terms via `llm.terms_rule` (polish and summarize).
- **pywhispercpp keeps params between calls** (`Model.transcribe(**params)` sets them on a
  shared struct). Set every param a call relies on each time, e.g. `initial_prompt=""`.
- **Timestamps**: `Segmenter.last_start_s` (sample count incl. preroll) → `RecordingEngine._commit(audio,
  start)` → `SessionWriter.append(text, at=)` writes `[HH:MM:SS] text`. Only the file gets the
  prefix; the terminal line and Whisper's prompt stay plain. `SYSTEM_PROMPT` turns them into
  `## Heading (HH:MM:SS)`; `llm.drop_title_time` removes the one models put on the `# ` title.
- **Uncertain words**: after a non-partial decode, `Transcriber._text_tokens` reads token bytes +
  probabilities from `model._ctx` (ids ≥ `whisper_token_eot` are special, skipped);
  `uncertain_words` groups them into words (min p of word-bearing tokens, < `UNCERTAIN_P` 0.4)
  → `Transcriber.last_uncertain`. `RecordingEngine._commit` writes `word(?)`
  (`mark_uncertain`) and the terminal underlines them (`ui.highlight_uncertain`); `SYSTEM_PROMPT` tells the LLM to fix and drop it.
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
- **Models**: add new ones only through `models.REGISTRY`, with the commit and the SHA-256 that Hugging Face
  lists (`lfs.oid` in `/api/models/<repo>/tree/<commit>`); never make one up. `ensure_model` is the only
  way to a model: it checks the sum and leaves `<file>.sha256` as a mark (`is_checked`, or `is_wrong`: never used,
  `CachedModelWrong` if it can't be downloaded again). KBLab repos all use the remote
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
- **Long texts are never cut off** (`llm.Calls`). Every step estimates its tokens
  (`longtext.estimate_tokens`, rather too many; checked against Qwen's tokenizers) and splits a text
  that doesn't fit: polish in parts with some preceding text in `<before>`, joined by
  `longtext.join`; summary from detailed notes of each part (`DIGEST_PROMPT`); tags per part,
  combined. A text that fits gets the same prompt as ever. Ollama gets `num_ctx` 16,384, or 32,768
  if the text needs it, the model has it (`/api/show`) and the computer has ~24 GB of memory. It drops
  what doesn't fit without a word, so we send `truncate: false, shift: false`, and check the token
  counts of its last message for versions that don't know those. `TooLong` makes the step start again
  with shorter parts, at most twice. One failed part fails the step. `Calls.chat` calls `before_part`
  (consent, `before_send`) before every call of a step but its first, also after starting over. A new step must go through `Calls` too.
- **Fullscreen view** (default; `--no-fullscreen`, or stderr not a TTY, gives the inline
  status line): `cli.Screen` (KeyReader + `Live(screen=True)`) on the alternate screen.
  `_record` puts it on the caller's `ExitStack`, so it stays up from recording through
  the last words, polish, tags and, in `summarize` without FILE, the summary. While it is up
  (module global `cli._screen`) nothing may print: use `_say` (logged in the sidebar and
  replayed after close) or `_later` (replay only); `StepPrinter` hands off to
  `Screen.start_step`/`step_text`/`end_step`, which stream into `LiveView.output` and add an
  `LlmProgress` step.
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
- **Editing in the web UI** never loses what the user typed. Save through `editor.saveOver`: it reads the
  file again on `conflict`, and saves on top of a change to something else, but a change to the same
  field is shown for the user to choose. Unsaved text is a draft (`drafts.keepDraft`, an object with
  `dirty()`) that survives a redrawn page and a new sign-in; `ctx.mayLeave` asks before the user leaves it.
  An action being edited is the draft `action:<session>:<n>`, on the session page and the actions page alike.
  A view whose tabs drop drafts says so with `redraws(params)`. Every way to close an editor goes through
  `mayDrop`; what can still fail afterwards (a deletion) asks with `mayLose` and drops the drafts when it is done.
  After a save, compare the draft with what was sent: a redrawn page has a new field with the same draft.
  A session that is gone shows its drafts to copy (`editor.lostTexts`; `text` or `words()` of a draft).
- **Numbers in fields** are shown with `format.numberText` and read with `parseNumber`, never `number()`, which
  rounds and groups.
  A session can get a new id (marked sensitive): `session-tools.newId`, and `mic2md:moved`. Text of a
  setting's outcome stands beside its label, since a new line would move what the user is clicking.
- **Light and dark**: `js/theme.js` puts the choice (kept in the browser) in `data-theme` on `<html>`; auto has
  none. A plain script in the head, so the page never flashes. The dark colours stand twice in `app.css`:
  change both.
- **Printing**: `export.js` puts the server's HTML export, cleaned by `dom.printable`, in `#print`, the
  only thing that `@media print` shows. The CSP blocks the export's own `<style>`, so `manage.css` has
  the same rules; change both.
- **Changing a session from the UI**: send the `revision` it was made from. After a 409, only repeat
  the change if the thing itself is as it was (`js/actions.js`); else say so and keep what was typed.
  A typed note can be shown (event stream) before the call that sent it has its answer: `notes.js` has
  one id and one busy state per note, and sends them one at a time, in order.
  What is searched for stays in memory (`js/search.js`): never in the address, the title or storage.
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
  defaults to silero; `RecordingEngine._segmenter` falls back to the energy threshold (with a warning) if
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
  a `RecordingEngine` through a fake `mic_factory`.
- **Debugging resource usage of a running session**: find the pid with
  `ps aux | grep -E "mic2md|ollama"`, then `ps -o pid,%cpu,%mem,rss,vsz,etime,command -p <pid>`
  for CPU/RSS (VSZ is inflated by Metal's address-space reservation — ignore it). Ollama
  only shows load during the one-shot polish/tag calls after Ctrl+C; idle 0% CPU / low RSS is
  normal while recording. For live Metal GPU load, `sudo powermetrics --samplers gpu_power -n 1`
  needs a real TTY for the password; without one, read
  `ioreg -l | grep PerformanceStatistics` for `Device Utilization %` and in-use GPU memory
  instead — no sudo required. High (~80-90%) GPU utilization while dictating is expected:
  `_maybe_partial()` re-runs the Metal encoder every ≥0.3 s during speech.
