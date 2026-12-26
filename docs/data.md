# mic2md — Data Architecture

## Overview

`mic2md` has no server-side state, and its only database is a search cache. It is a single-user CLI where every
invocation is one operation that reads and/or writes plain files on the local filesystem
(and, for the LLM passes, sends text over HTTP to a local Ollama server or spawns a
`claude -p` / `copilot -p` subprocess). The filesystem *is* the persistence layer: a
Markdown file per recording session, plus a derived, fully-regenerated `index.md`.

## 1. Data objects

| Object | Type / shape | Produced by | Consumed by |
|---|---|---|---|
| **Audio frame** | `np.ndarray`, float32 mono, 30 ms (480 samples @ 16 kHz) | `MicStream` callback (`audio.py`) | `Segmenter.feed` |
| **Utterance audio** | `np.ndarray`, float32, variable length (concatenated frames, incl. preroll) | `Segmenter._finish` / `.flush()` | `Transcriber.transcribe` |
| **Transcript text (line)** | `str`, cleaned (`clean_text`), optionally with `word(?)` uncertainty markers | `Transcriber.transcribe` + `mark_uncertain` | `SessionWriter.append`, terminal echo (`--transcript`) |
| **Token confidence** | `list[tuple[bytes, float]]` (token bytes, probability) | `Transcriber._text_tokens` | `uncertain_words` → `Transcriber.last_uncertain` |
| **Session Markdown file** | `<output_dir>/transcripts/<type>/YYYY-MM/<ISO-timestamp>[-slug].md` (`<type>` = `meeting` or `thoughts`, also the `type:` front matter): flat `key: value` front matter, then either raw `[HH:MM:SS] text` lines (mid-recording / no-LLM) or a polished body, plus an optional `<!-- mic2md:summary -->…<!-- /mic2md:summary -->` block | `SessionWriter` (raw), `write_final`/`insert_summary` (final) | `parse_document`, `index.collect`, re-`polish`/`summarize` |
| **Original transcript** | `<name>.raw.md` beside the session file: the raw `[HH:MM:SS] text` lines with `word(?)` marks; no front matter, no typed notes. Not listed in `index.md`. Off with `--no-keep-raw` | `writer.keep_raw`, just before the first polished rewrite; never overwritten. One that no longer matches an unpolished session is renamed to `<name>.raw.1.md` (`writer.set_aside_raw`). A text or summary that you changed on the web page and then let a new run replace is kept under the same kind of name (`writer.keep_replaced`) | `writer.polish_source` (re-`polish`), humans |
| **Front matter** | `dict[str, str]`: `date`, `language`, `whisper_model`, `llm_model`/`summary_model`/`tags_model`/`actions_model` (which LLM did each pass), `meeting`, `participants`, `tags`, `user_tags`, `sensitive`, `duration`, `source` (imports), `body_edited`/`summary_edited` (`true` when you changed that through the API; the step that replaces it removes the mark), `body_hash`/`summary_hash` (a hash of what the LLM wrote, without line endings and spaces at line ends, to notice changes made in an editor), `failed` (LLM steps that didn't finish, e.g. `polish, tags`; removed when they succeed) | `SessionWriter.__init__`, `_meeting_meta`, `_import_external` | `render_front_matter`/`split_front_matter`, `index.py` |
| **Trash entry** | `<output_dir>/.mic2md-trash/<trash_id>/`, 0700: a deleted session and its originals under their own names, and `entry.json` (their folder, hashes and modes), 0600 | `trash.delete` (`DELETE /api/sessions/{id}`) | `trash.restore`; `trash.clean` removes it after 30 days, when `mic2md web` starts |
| **Tags** | `list[str]`, lowercase-hyphenated, max 8, front matter as one-line YAML flow list `[a, b-c]` | `--tags` (yours, also saved in `user_tags:`) and `llm.extract_tags`, joined by `writer.merge_tags`: yours first, and only the LLM's are replaced by a re-run | `writer.format_tags`/`parse_tags`, `index.tag_counts`/`known_tags`, `index.render` (Tags section) |
| **Summary block** | Markdown (exec summary, open questions, risks; also decisions and an action-item table if the actions step failed) wrapped in HTML comment markers | `llm.summarize` | `writer.insert_summary`/`extract_summary` |
| **Actions block** | Task list of actions and list of decisions between `<!-- mic2md:actions -->` markers, after the summary block. `(owner: X?; due: date; at: time)` after the text. Ends with a comment of hashes of what the LLM suggested, to tell its lines from yours | `actions.suggest` + `actions.merge`, Obsidian, `PATCH …/actions/{n}` | `actions.read`; carried over by `polish`, taken out of the summary if you moved it there, never sent to a model |
| **index.md** | `<output_dir>/index.md`: one table per `YYYY-MM` (date, time, type, title, tags) + a `## Tags` section + footer. Sensitive sessions are listed as "Private session" without tags | `index.render` from `index.collect` (scans front matter) | Humans / Obsidian; `index.tag_counts` counts tags from the same scan, not from this file |
| **glossary.txt** | Plain text, one term per line, `#` comments/blank lines skipped | User-authored, at `--glossary` or `<output_dir>/glossary.txt`; `PUT /api/glossary` | `transcriber.read_glossary` → `build_vocabulary` (Whisper prompt) and `llm.terms_rule` (LLM prompt) |
| **settings.json** | One JSON object in the config folder, mode 0600: only what you have changed. Unknown keys are kept, and named by `mic2md settings`; a value that can't be used is ignored with a warning | `mic2md settings set`, `PATCH /api/settings`, by hand | `preferences.load`: Click's `default_map` in the CLI, `server.preferences.LiveSettings` in the server |
| **templates/`<type>`.md** | Your own instructions for the summary in the config folder, at most 4,000 characters. No file: the built-in ones | `PUT /api/templates/{type}`, by hand | `templates.own` → `llm.summary_prompt` |
| **allowed-destinations** | One place per line that you have said yes to sending text to, when a saved setting points there (`claude`, `copilot`, `ollama-cloud` or an address) | A yes in the terminal, `mic2md settings set` | `cli._may_go_there` |
| **api-key** | 64 hex characters in the config folder (`MIC2MD_CONFIG_DIR`, `$XDG_CONFIG_HOME/mic2md` or `~/.config/mic2md`), mode 0600 | `settings.api_key`, first `mic2md web`; `settings.rotate_key` | `server.auth`, other programs that call the API |
| **Search index** | SQLite FTS5 database per output folder in `~/.cache/mic2md/search/` (`settings.search_dir`), mode 0600: the text of every session, and times, size and inode of its files | `search.SearchIndex`, in the background from when `mic2md web` starts; only changed files are read again. Deleted by `mic2md reindex` | `GET /api/search` |
| **ggml model file** | Binary `.bin` (quantized whisper.cpp weights), cached under `~/.cache/mic2md/models/` (or `MIC2MD_CACHE_DIR`/`XDG_CACHE_HOME`) | Downloaded from Hugging Face by `models.ensure_model`/`download` | `Transcriber.__init__` (via `pywhispercpp.Model`) |
| **Meeting metadata** | `Meeting(title: str, participants: list[str])` | `meetings.current_meetings` (EventKit) or interactive `_ask` prompts | Front matter, `build_vocabulary`, `build_summary_messages` |
| **LLM chat messages** | `list[dict[str, str]]` (`role`, `content`) | `llm.build_messages`/`build_summary_messages`/`build_tags_messages` | `llm.chat` → Ollama `/api/chat`, `claude -p` stdin, or `copilot -p` argv |

## 2. Data access patterns

- **No database to lose.** The filesystem under `--output-dir` (default `~/Documents/mic2md`) is
  the only persistent store. The search index is a cache, rebuilt from the files when it is missing,
  damaged or from another version (`search.SCHEMA`).
- **Append-only writes during recording.** `SessionWriter.append` opens the session file
  and writes one `[HH:MM:SS] text` line per finished utterance immediately
  after transcription — before any LLM call — so a crash never loses spoken text. Partial
  (in-progress) transcriptions are never written, only shown in `LiveView`.
- **Atomic rewrite-on-finalize.** Every place that replaces a whole file's contents
  (`writer.write_final`, `insert_summary`, `update_front_matter`, `import_document`,
  `index.update`, `models.download`) writes to a temp file beside it first and then calls
  `Path.replace()`, so a crash mid-write can never leave a half-written file live.
  All but `models.download` share `writer.atomic_write`: temp files and new files are 0600, a
  rewrite keeps the file's mode, and a failed write removes its temp file.
- **Read again before writing back.** An LLM step takes minutes, so the file may have been edited in
  the meantime. Under `file_lock(path)` the pipeline reads it again: tags, actions and a summary go into
  the text as it is now. A polish does so too, with title, tags, notes and actions, but is given up if the text
  itself changed, and a summary if someone changed the old one. `SessionWriter` takes the same
  lock for every line, so a command that rewrites the file during a recording can't drop one.
- **Edits replace only what they change.** `edit.py` finds the parts of the file in the way that the parser
  does, puts in the new text and reads the result again. If anything else would read differently, nothing
  is written. Line endings, unknown front matter and its order stay. An edit holds `file_lock(path)`,
  compares the file with the `revision` that the user saw, and looks once more just before it writes.
  A program that doesn't know the locks can still save in the instant between that look and the write.
- **Deleting is copying first.** The files are copied to the trash and synced, then the session is removed,
  then its originals; restoring does the same the other way. If that is cut off, the text is in at least
  one of the places, and the next start removes originals that were left behind. The trash is never listed,
  indexed, searched or served. Only files named in an `entry.json` that mic2md wrote are ever removed.
  To restore by hand, move the files back to `transcripts/<type>/YYYY-MM/`.
- **A new name for a sensitive session** (`index.hide_title`): only the date and time, on the next free second.
  The original is copied first and the old one removed last, as in a move. If that is cut off,
  `index.finish_renames` removes what is left at the next start, or when the session is marked again or
  deleted: only files with the same bytes as one that stays. The start also rebuilds `index.md`.
- **A line that can't be written is kept** in memory (`SessionWriter.unsaved`) and written together
  with the next one. Half a line on a full disk is cut off again first.
- **Edited while recording.** If the file isn't what `SessionWriter` wrote, `finalize` keeps it and only
  adds `duration` and unsaved lines. A file that was deleted or moved is written again.
- **Gap lines** stand for sound that is missing: `[HH:MM:SS] (not transcribed, 4 s)` and
  `[HH:MM:SS] (no sound from the microphone, 12 s)`. The sound itself is never saved.
- **Model output can't pass for our own blocks**: `writer.safe_markdown` breaks up `<!--`, the old raw
  section and `NOTE:` lines in it, and control characters are removed.
- **Lock files** are in `<config_dir>/locks` and are deleted when released. `recording.lock` in the
  config folder stays; it is empty, and only the lock on it means that something is recording.
- **One value, one line.** `writer.render_front_matter` turns line breaks in a value into spaces
  and `<!--` into `<! --`, so a title from the calendar, an option or a pasted text can't add
  front matter keys or document markers.
- **Reading is more forgiving than writing.** `writer.split_front_matter` accepts a byte order
  mark and other invisible characters, blank lines before the block, spaces after `---` and YAML block lists. The next rewrite
  saves the plain form. Text that starts with `---` but can't be read is kept whole as body and
  treated as sensitive. `writer.read_front_matter` reads a file only up to the closing `---`.
- **Session ids are unique across types.** The id is the file name, so
  `writer.free_session_path` takes the next free second if any type folder uses the name.
- **Original first, then polished.** `writer.keep_raw` writes `<name>.raw.md` (atomically, and
  synced to disk) before the session file is rewritten. If the run stops in between, the session file
  still has its raw lines and the next `polish` starts from the same original. `migrate_flat` copies
  the original, moves the session and then removes the first original, so a stopped run leaves a
  complete pair and the next run finishes the job. Nothing moves to a place where an unrelated
  original already has the name.
- **Read-scan for index rebuild.** `index.collect` walks `transcripts/**/*.md` with
  `rglob`, reads only the front matter of each file via
  `writer.read_front_matter`, and rebuilds the whole `index.md` in memory (`render`) before the
  atomic replace in `index.update`. It is never edited incrementally and is always fully
  disposable/regeneratable (also via `mic2md reindex`).
- **In-memory-only data:** audio frames (queue, never persisted), partial transcripts
  (`LiveView.partial`), per-utterance token confidences (recomputed each call, not
  serialized) — all transient, discarded once a decision (append vs. discard) is made.
- **External reads, no writes:** the ggml model file (downloaded once, then read-only by
  `pywhispercpp`), the glossary (read-only input), EventKit calendar data (read-only
  lookup, never mutated).
- **Import is copy-only.** `polish`/`summarize` on a file outside `--output-dir` copies it
  into `transcripts/<type>/YYYY-MM/` (`writer.import_document`); the original source file is never
  modified or deleted. `POST /api/import` saves a text the same way.
- **Exports aren't stored.** `server/export.py` builds them for each request.

## 3. Input / output data per unit

`mic2md` is one deployable unit (a single CLI binary/package). Its subcommands are best
read as logical components, each owning a slice of the data flow:

| Subcommand | Input | Output |
|---|---|---|
| `mic2md` (record, default) | Microphone audio, glossary.txt, calendar meeting metadata | New session `.md` (polished + tagged), updated `index.md` |
| `mic2md polish FILE` (`p`) | Existing session `.md` (or external file, imported first) | Same `.md` rewritten in place with polished body + tags; `<name>.raw.md` if there was none; updated `index.md`; stdout gets the polished text if piped |
| `mic2md summarize [FILE]` (`s`) | Existing `.md`, or (no FILE) records first like the default command | `.md` with a summary block and an actions block inserted at the top + tags; updated `index.md` |
| `mic2md tag [FILES...] \| --all` | Existing session `.md` file(s) | Same file(s) with `tags:` front matter updated; updated `index.md` |
| `mic2md reindex` | All files under `transcripts/` (and any flat or pre-type `transcripts/YYYY-MM/` legacy files, moved to `transcripts/meeting/`) | Migrated file layout + regenerated `index.md`; the search index is deleted |
| `mic2md models` | Local model cache + static registry | Table printed to stderr (read-only, no file output) |

Logical entities per component: **RecordingEngine** manages audio frames in flight and the
committed/pending text of the current session; **SessionWriter** owns the one Markdown
file being built (append during recording, atomic overwrite at finalize); **index.py**
owns `index.md` as a derived read-scan artifact; **llm.py** is a pure text-in/text-out
transform (transcript → polished Markdown / summary / tags) with no persistence of its
own; **models.py** owns the ggml binary cache; **meetings.py** is a read-only external
data source (EventKit) with no local persistence.

## 4. Data flow diagram

```mermaid
flowchart TD
    Mic[["Microphone\n(hardware)"]] -->|float32 samples| MicStream["MicStream\n(sounddevice callback)"]
    MicStream -->|30ms frames on queue.Queue| Segmenter["Segmenter\n(VAD: Silero or energy)"]
    Glossary["glossary.txt\n(terms, one per line)"] -.->|read_glossary| Vocabulary
    Meeting["EventKit\n(meeting title + attendees)"] -.->|current_meetings| Vocabulary["build_vocabulary()\nWhisper prompt prefix"]
    Vocabulary -.->|initial_prompt| Transcriber
    Segmenter -->|finished utterance\nnp.ndarray audio| Transcriber["Transcriber\n(whisper.cpp / pywhispercpp)"]
    Segmenter -->|in-progress buffer| PartialT["Transcriber (partial mode)\ngreedy, small audio_ctx"]
    PartialT -->|throwaway text| LiveView["LiveView\n(stderr, never saved)"]
    Transcriber -->|text + uncertain words| Commit["RecordingEngine._commit()"]
    Commit -->|mark_uncertain text, at=timestamp| Append["SessionWriter.append()\n(append-only, immediate)"]
    Append -->|writes| RawMd[("session .md\nfront matter + [HH:MM:SS] lines")]

    CtrlC{{"Ctrl+C\nor stop()"}} --> Finish["RecordingEngine._finish()\nqueued frames + flush"]
    Finish --> Append

    RawMd -->|"pipeline.process_session()"| Polish["llm.polish()\nOllama / claude -p / copilot -p"]
    Vocabulary -.->|terms_rule| Polish
    Polish -->|polished Markdown| Finalize["writer.write_final()\n.tmp + os.replace atomic rewrite"]
    RawMd -->|raw_text| Tag["llm.extract_tags()"]
    Tag -->|tags list| Finalize
    Finalize -->|first| Original[("session .raw.md\nraw lines, never overwritten")]
    Original -.->|re-polish| Polish
    Finalize -->|overwrites| FinalMd[("session .md\nfront matter + polished body\n+ optional summary block")]

    FinalMd -->|transcript| Summarize["llm.summarize()"]
    Summarize -->|summary block| InsertSummary["writer.insert_summary()\n.tmp + replace"]
    InsertSummary --> FinalMd

    subgraph IndexBuild["index rebuild (after every command)"]
        Scan["index.collect()\nread-scan transcripts/**/*.md\n(front matter only)"] --> Render["index.render()"]
        Render --> IndexMd[("index.md\n.tmp + replace")]
    end
    FinalMd -.->|front matter scanned| Scan
```

A static rendering of this diagram is in `docs/data-flow.svg` (from before the `.raw.md` file).
