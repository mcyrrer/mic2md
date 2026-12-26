# API

`mic2md web` serves a JSON API and the web UI on `http://127.0.0.1:8765` (`--port` changes the
port). Only programs on this computer can reach it. The exact schemas are in
`/api/openapi.json`; this page covers what exists today: reading, searching, recording, running the
LLM steps, importing, exporting, changing, deleting and restoring sessions, changing actions, and
the settings.

## Access

The key is created the first time you run `mic2md web`, in `api-key` in the config folder:
`$MIC2MD_CONFIG_DIR`, else `$XDG_CONFIG_HOME/mic2md`, else `~/.config/mic2md`. Only you can read the
file. Send the key as a bearer token:

```bash
# Reads the key from the file and keeps it out of the process list.
mic2md_api() {
  local path=$1; shift
  curl -sS -H @<(printf 'Authorization: Bearer %s' "$(cat ~/.config/mic2md/api-key)") \
    "http://127.0.0.1:8765$path" "$@"
}

mic2md_api /api/status
mic2md_api '/api/sessions?type=meeting&tag=q4-budget&limit=10'
mic2md_api /api/sessions/2026-09-23T20-15-30-standup
mic2md_api '/api/tags?q=bud'
mic2md_api /api/openapi.json
```

`POST /api/key/rotate`, with the key, gives you a new one while the server runs. You can also stop it, delete the
file and start again.

The browser signs in with `GET /login?code=…`, a link that works once and for a short time.
`mic2md web` opens it, or prints it with `--no-open`. The answer sets the cookie `mic2md_session`,
which works until the server stops. With the cookie, writing calls also need the header
`X-Mic2md: 1`. If the browser is signed out, run `mic2md web` again, also while the server runs: it
finds the server, checks that it is yours and opens a new link.

Refused with 403, also with a valid key:
- a `Host` other than `127.0.0.1:<port>` or `localhost:<port>`;
- an `Origin` other than the address in `Host`. There are no CORS headers, so web pages from other
  sites can't use the API;
- under `/api`, a `Sec-Fetch-Site` of `cross-site` or `same-site`, which browsers send for requests
  from other pages.

## Errors

```json
{"error": {"code": "not_found", "message": "There is no such session."}}
```

| Code | Status | When |
|---|---|---|
| `unauthorized` | 401 | No key or cookie, or a wrong one. Also for addresses that don't exist |
| `forbidden` | 403 | Wrong `Host` or `Origin`, or `X-Mic2md` is missing |
| `not_found` | 404 | No such session or address |
| `duplicate_id` | 409 | Two files have this id. The message says what to do; `mic2md reindex` doesn't solve it |
| `already_recording` | 409 | A recording is in progress or being processed, here or in a terminal |
| `not_recording` | 409 | There is nothing to stop or to add a note to |
| `cloud_changed` | 409 | `cloud_shown` or `llm_shown` is not what is true now, or `llm_shown` is missing for a cloud. Read `GET /api/status` again |
| `cloud_consent_required` | 409 | The session is sensitive and its text would leave the computer, or that can't be checked |
| `conflict` | 409 | The session changed since you read it; it is already being processed (`process`); an id to restore is taken; or the server is stopping |
| `busy` | 409 | An edit or deletion: the session is being recorded or processed, here or in a terminal. Try again when that is done |
| `edited` | 409 | `process` would replace a text or summary that you have changed. Ask, then send `replace_edited: true` |
| `not_editable` | 409 | The file isn't UTF-8, is a link, or has a structure that the change doesn't fit. Change it in an editor |
| `disk` | 409 | The disk is full, or has been and lines of the session are still waiting |
| `method_not_allowed` | 405 | The address exists but doesn't support the method |
| `locked` | 409 | A setting, glossary or key that was decided when the server was started |
| `not_saved` | 409 | The settings, glossary, template or key could not be saved; nothing was changed. The message says why |
| `unusable_file` | 409 | `glossary.txt` can't be read, isn't UTF-8 or is a link that leads out of the output folder or to a session |
| `too_large` | 413 | The body is over 1 MB, or 2 MB for an import |
| `invalid` | 422 | A parameter or field is wrong; the message says which |
| `invalid_date` | 422 | An import: the date in the text's front matter can't be read, and `started` is empty |
| `busy` | 503 | Three searches are already running, or another program keeps the search index. Try again in a moment |
| `internal` | 500 | E.g. a session file that can't be read |

## Calls

Dates are ISO 8601. Times in a recording (`at`, `duration`) are whole seconds.

### `GET /api/status`

`version`, `output_dir`, `backend`, `model`, `cloud` (whether text leaves this computer), `llm_url` (the address of Ollama, without anything secret), `llm_ok`,
`llm_code` and `llm_message` (what is wrong, and what to do; the codes are those of a job), `recording`,
`problems` and `unsaved` (ids of sessions with text that is not in the file, since the disk was full). The
LLM check
is reused for 10 seconds, but never for another backend, model or address, so a changed setting shows at
once. The call answers within about 2 seconds even if the checks take longer.

`problems` is what is missing before a recording can become a summary: `[{code, message, data}]`.

| `code` | `data` | |
|---|---|---|
| `llm_unreachable` | `backend`, `model`, `url` | Ollama doesn't run, or something else answers there |
| `llm_model_missing` | `backend`, `model`, `url` | `ollama pull <model>` |
| `llm_cli_missing` | `backend`, `model` | The `claude` or `copilot` command isn't installed |
| `llm_checking`, `llm_failed` | `backend`, `model` | Not known yet; another failure |
| `whisper_model_missing` | `language`, `model` | For the language in the settings. The first recording downloads it |
| `whisper_model_wrong` | `language`, `model` | The file is there, but has the wrong checksum and isn't used. The next recording downloads it again |
| `microphone_missing` | | None connected, or not allowed |
| `whisper_file_missing` | | The file given as `--model-path` isn't there |
| `microphone_not_found` | `name` | The one in the settings isn't connected |
| `microphone_unavailable` | | The sound system can't be used |
| `settings_invalid` | | `GET /api/settings` says what |

Microphones are looked for at most every 30 seconds.

### `GET /api/sessions`

Newest first: `{"total": 2, "items": [...]}`. `total` counts everything that matches the filters.

| Parameter | |
|---|---|
| `type` | `meeting` or `thoughts`; empty means all |
| `tag` | One tag, exact after normalizing (`Q4 Budget` finds `q4-budget`) |
| `limit`, `offset` | Default 50 and 0; `limit` is at most 500 |

Each item: `id`, `title`, `type`, `started`, `duration`, `language`, `participants`, `tags`,
`sensitive`, `polished`, `has_summary`, `failed_steps`, `open_actions` (how many aren't done) and `duplicate` (another file has the same id, so
neither can be opened until one is renamed).

**Sensitive sessions** have an empty `title`, no `tags` and no `participants` in the list, and can't be
found by tag. `GET /api/sessions/{id}` has the real ones.

### `GET /api/sessions/{id}`

The id is the file name without `.md`. Everything in the list item, plus:

| Field | |
|---|---|
| `body_markdown`, `body_html` | The polished text, or the raw one if it was never polished |
| `summary`, `summary_html` | `null` without a summary |
| `original` | What was said, as `[{at, text, uncertain}]`: the session's own lines if it was never polished, else the kept `.raw.md`. `null` if the original is gone |
| `notes` | Your typed notes, `[{at, text}]`. Text typed among them in an editor is one per line, with `at: null` |
| `user_tags` | The tags you chose yourself |
| `revision` | Changes whenever the session file does. It doesn't cover the `.raw.md` file behind `original` |
| `llm_model`, `summary_model`, `whisper_model` | `null` when unknown |
| `body_edited`, `summary_edited` | You changed the polished text or the summary, through the API or in an editor, and a new `polish` or `summary` would replace that |
| `name_shows_title` | The session is sensitive, but its id still has a part of the title: see [`PATCH`](#patch-apisessionsid) |
| `missing` | Sentences that could not be transcribed |
| `unsaved` | Lines that aren't in the file, `[{at, text, uncertain}]`, since the disk is full. The server writes them when it can |
| `job` | The [job](#post-apisessionsidprocess) that runs on the session, or its last one if that failed or was cancelled. Else `null` |
| `actions` | `[{n, text, done, owner, owner_confirmed, due, at}]`. `n` counts from 1. `owner` and `due` can be empty; `due` is a date like `2026-01-08`, unless somebody typed something else in the file |
| `decisions` | `[{n, text, at}]` |

The HTML contains no raw HTML or images from the file, and only `http`, `https`, `mailto` and
`#fragment` links. Aligned table cells have the class `ta-left`, `ta-center` or `ta-right`. A text that is
too long or complex to format (over a million characters, or e.g. many thousands of brackets) comes as a
sentence that says so, in the session's language, and the text as it is in a `<pre>`.

### `PATCH /api/sessions/{id}`

```json
{"revision": "…", "title": "…", "participants": ["…"], "tags": ["…"], "sensitive": true, "summary": "…", "body": "…"}
```

Only `revision` is required; what you leave out (or `null`) stays as it is. The answer is the whole session.
Only what you change is written; the rest of the file stays byte for byte. If the file has changed
since you read that `revision`, the answer is 409 `conflict` and nothing is changed.

- **`title`**: at most 200 characters; `""` removes it. The id and the file name stay.
- **`participants`**: a name with a comma becomes two.
- **`tags`**: the whole list, at most 8. Tags that weren't there become yours (`user_tags`), and a new
  `tags` step keeps them. A tag from the LLM that you leave in the list is still the LLM's.
- **`body`** is Markdown, as in `body_markdown`, and can't be empty. Actions, decisions, notes and the
  original aren't part of it. The `.raw.md` file is never changed. In a session that was never
  polished the text is the only copy of what was recorded, so that is first saved as `.raw.md`
  (unless `keep_raw` is off). `original` then shows your corrected text, and
  `polish` starts from it.
- **`summary`** is Markdown; `""` removes it.
- In both, `<!--` becomes `<! --`, so that no text can pass for a part of the file that mic2md writes.
- **`sensitive: true`** hides the title, tags and participants in `index.md`, lists and searches at once, and
  cancels the session's job; run its steps again afterwards. The file name has a part of the title, so the
  session and its original get a **new id** without it: go on with `id` from the answer. The old id
  gives 404. If the file couldn't be renamed (it is being recorded, or used by another
  program), `name_shows_title` is true: send `sensitive: true` again later. It is also true
  if an old file with the title was left behind.
- **`sensitive: false`** removes the mark. The file name stays.

While a job runs or waits you can change all but `body` and `summary` (409 `busy`). While the session is
recorded you can only send `sensitive: true`, alone; the file grows, so read `revision` just before.

### `DELETE /api/sessions/{id}?revision=…`

Moves the session and its originals to the [trash](data.md) and answers `{"trash_id": "…"}`. 409 `conflict` if
it changed since you read `revision`, `busy` while it is recorded or processed.

### `POST /api/trash/{trash_id}/restore`

Undoes a deletion and answers with the session, under its old id. 409 `conflict` if another session has the
id by now, 404 if the trash doesn't have it (any more). Nothing lists the trash, so keep the `trash_id` for as
long as you offer to undo. After that, move the files back by hand.

### `POST /api/sessions/{id}/notes`

`{"text": "…", "at": 95}` adds a typed note to a finished session, e.g. one that didn't reach the server
before the recording was stopped. `at` is in seconds and can be `null`. Answers 201 with `{at, text}`. The same
note at the same time is only saved once, so it can be sent again. Also while a job runs; 409 `busy` while
the session is recorded.

### `GET /api/actions`

Actions of every session, newest session first:
`{"counts": {"open", "done", "unconfirmed", "decisions"}, "items": [{"session", "revision", "action"}]}`.
`status` is `all` (default), `open`, `done` or `unconfirmed` (open, with an owner that only the LLM has
suggested). `counts` is always for everything. `session` is an item as in `GET /api/sessions`.

Actions of **sensitive sessions** have an empty `text` and `owner` here, and an empty `due` if it isn't a date; `GET /api/sessions/{id}` has them.

### `GET /api/decisions`

`{"items": [{"session", "decision": {n, text, at}}]}`, with the same rule for sensitive sessions.

### `PATCH /api/sessions/{id}/actions/{n}`

Changes one line of the session file, as if you had edited it in Obsidian:

```json
{"revision": "…", "done": true, "text": "…", "owner": "Anna", "owner_confirmed": true, "due": "2026-01-08"}
```

Only `revision` is required; what you leave out stays as it is. An `owner` you give is confirmed unless
you say otherwise. `due` is a date or empty. The answer is `{"revision", "action"}`. If the file has
changed since you read that `revision`, the answer is 409 `conflict` and nothing is changed: read the
session again, since `n` may now be another action.

### `GET /api/tags`

`{"items": [{"tag": "q4-budget", "count": 3}]}`. With `q`, tags that contain it: those that start with
it first, then most used, then alphabetical with å, ä, ö last. `limit` is 8 by default and at most 100.

### `GET /api/devices`

`{"items": [{"id": "2:USB mic", "name": "USB mic", "default": false}]}`. Use an `id` as it is, in
`POST /api/recordings`. The list is read again on every call, except while something is recorded.
`default` is the one that a recording without a `device` uses: the `device` setting, or the system's.

### `GET /api/models`, `POST /api/models/{language}/download`, `POST /api/models/{language}/cancel`

The speech recognition model for each language:
`{"items": [{language, name, size_mb, downloaded, download: {done, total}|null, error: {code, message}|null}]}`.
`downloaded` is false for a file with the wrong checksum; `error` then says so (`model_wrong`). One that hasn't been used yet
is checked first. A recording downloads its model by itself; cancelling that download cancels the start. `download` (202) does it beforehand; follow it with
`GET /api/models`. The list is empty, and `download` answers 409, if the server was started with a
model file of its own.

### `GET /api/calendar/current`

Meetings in progress or starting within five minutes, the one that starts last first:
`{"items": [{"title", "participants", "start", "end"}], "error": null}`. If the calendar can't be
read, `items` is empty and `error` says why. The first time, macOS asks for permission and the call
waits up to 35 seconds for the answer.

### `POST /api/recordings`

Starts recording and answers 201 with the recording. It belongs to the server: it goes on until it is
stopped, also when no browser is open. There is one at a time per computer.
A new one can start as soon as the last one is `done`: the LLM steps wait in a queue.

| Field | |
|---|---|
| `cloud_shown` | Required. Whether you think that the text leaves the computer (`cloud` in `/api/status`). If that is wrong, nothing happens and the answer is `cloud_changed` |
| `llm_shown` | `{backend, model, llm_url}`: the LLM you mean, copied from `/api/status`. If another one is in use, nothing happens and the answer is `cloud_changed`. Required when the text leaves the computer, or with `allow_cloud` when that can't be checked |
| `title` | At most 200 characters |
| `participants` | At most 200 names of at most 200 characters |
| `type` | `meeting` (default) or `thoughts` |
| `language` | `en` (default) or `sv` |
| `device` | An `id` from `/api/devices`; `null` (default) is the system's default |
| `tags` | At most 8 |
| `sensitive` | Default false |
| `use_llm` | Default true: polish, tags, actions and summary when the recording ends. False keeps the raw text |
| `allow_cloud` | Default false. True lets the text of a sensitive session go to the cloud service in use now |

Unknown fields are refused. The consent holds for the backend, model and address in use at the start,
and is checked before every step, and every part of a long text. If they have changed, or the text would leave the computer after all,
nothing is sent and the steps are listed as failed. `allow_cloud` says nothing about a cloud that shows
up after the start, if the text was to stay on the computer.

```bash
mic2md_api /api/recordings -H 'Content-Type: application/json' \
  -d '{"title": "Standup", "cloud_shown": false}'
mic2md_api /api/recordings/current/notes -H 'Content-Type: application/json' -d '{"text": "Ask Erik"}'
mic2md_api /api/recordings/current/stop -X POST
```

### `GET /api/recordings/current`

The recording in progress, or how the last one ended (until the next one starts or the server stops).

| Field | |
|---|---|
| `state` | `idle`, `loading` (the model), `recording`, `finishing` (the last words), `done` (the file is complete) or `failed` |
| `session_id` | `null` until the microphone is open, and when nothing was said |
| `title`, `type`, `language`, `participants`, `tags`, `sensitive` | As saved |
| `elapsed` | Seconds |
| `lines` | `[{id, at, text, uncertain}]`: the sentences as they came. The session file is what counts afterwards |
| `notes`, `partial` | Your notes; the sentence being spoken |
| `use_llm` | Whether the LLM steps run afterwards, as a job |
| `download` | `{done, total}` in bytes while the model is downloaded, else `null` |
| `missing` | Sentences that could not be transcribed. The text has a line where they were said |
| `error` | `{code, message}` or `null`. `code`: `model`, `download`, `download_damaged` (the model had the wrong checksum and was deleted), `model_wrong` (the one on the computer has the wrong checksum, and it could not be downloaded again), `mic`, `transcription`, `disk`, `edited` (someone changed the file, and lines that were gone are saved again), `vad` or `internal`. Only the state `failed` means that the recording has ended because of it |

The LLM steps are not a part of the recording: see the session's `job` and `failed_steps`. If the disk is
full, the server keeps the lines that aren't in the file and tries again every ten seconds, and when it
stops. Until then they are in the session's `unsaved`, its id is in `unsaved` of `/api/status`, and
`process` answers 409 `disk` for it.

### `GET /api/recordings/current/events`

[Server-sent events](https://developer.mozilla.org/en-US/docs/Web/API/Server-sent_events). The first
one is `snapshot`, a whole recording. Then come `state` (`{state, session_id, elapsed, missing, error}`), `line`,
`note`, `partial` (`{text}`), `level` (`{level, speaking}`), `download` (`{done, total}`) and `problem` (`{code, message}`). A
client that reconnects with `Last-Event-ID` gets what it missed, or a new `snapshot` if that is too
much or another recording has started. A slow client gets only the latest `partial`, `level` and
`download`. The stream stays open between recordings, and a comment every 15 quiet seconds keeps it so.

### `POST /api/recordings/current/notes`

`{"text": "…", "session_id": "…"}`, at most 2,000 characters. With `session_id` (optional) the note is only
saved if that recording is still the current one, else 409 `not_recording`. Answers 201 with `{at, text}`, where `at` is when the request
came. 409 `not_recording` also while the model loads.

### `POST /api/recordings/current/stop`

Answers 202 at once. What was said until then is still transcribed and saved. While the
model loads or is downloaded, this cancels: the recording ends as `done` without a `session_id`.

### `POST /api/sessions/{id}/process`

`{"steps": ["polish", "tags", "actions", "summary"], "cloud_shown": false, "allow_cloud": false}` runs LLM steps on a
session, in the order given (`llm_shown`: as for `POST /api/recordings`); `failed_steps` lists the ones to run again. Answers 202 with a job:
`{id, session_id, status, steps, error}`, where `status` is `waiting`,
`running`, `done`, `failed` or `cancelled`. Jobs run one at a time, in order, and a session has at most one.
One whose file another program is working on lets the others pass. The steps are listed in `failed:` in
the file from the start, so they can be run after a crash; `failed_steps` leaves them out until the job has ended.

If `polish` would replace a text that you changed (`body_edited`), or `summary` a summary (`summary_edited`), the
answer is 409 `edited`, unless you send `"replace_edited": true`. The job looks again before each step, and fails with
`would_replace_edited` if you changed it since. What is replaced is first saved beside the session as `.raw.<n>.md`, unless
`keep_raw` is off. A change in an editor is seen by a hash in the front matter (`body_hash`, `summary_hash`). Files from
older versions have none until the step runs again; then the old text is always saved like that, without a question.

An `allow_cloud` for a session that isn't sensitive doesn't count if it is marked so before the text is sent.

`actions` lists decisions and actions; if it runs before `summary`, the summary leaves them out. When `tags`
or `actions` fails, the rest go on.

Each step is `{name, status, chars}`; its `status` can also be `skipped`. `chars` is what the model has
written so far, in all parts of a long text. `error` is `{code, message}`:
`llm_unreachable`, `llm_model_missing`, `llm_cli_missing`, `llm_timeout`, `llm_too_long` (the
answer), `llm_text_too_long`, `llm_no_room` (because of the glossary and notes), `llm_bad_answer`, `llm_failed`,
`cloud_consent_required`, `cloud_unknown`, `cloud_moved` (another service than when it was started),
`file_changed`, `would_replace_edited`, `no_transcript`, `disk` or `internal`.

### `GET /api/jobs`, `GET /api/jobs/{id}`, `POST /api/jobs/{id}/cancel`

Without an id: `{"items": [...]}`, the jobs that run or wait. How a job is doing, and stopping it. Steps that are done stay done. Jobs are forgotten when the server
stops. The steps after a recording are also a job: find it in `job` of the session.

### `GET /api/search`

`{"total": 1, "items": [{"session": {…}, "hits": [{"at": 560, "field": "body", "before": "The ",
"match": "budget", "after": " is due"}]}], "indexing": null}`. Most relevant first; of about equally relevant ones, the newest.

| Parameter | |
|---|---|
| `q` | At most 200 characters. Every word must be in the session, not necessarily together. A word of three letters or more also matches the beginning of a longer one; the last word from two letters. Other parts of a word aren't found: `möte` finds `mötesrum` but not `budgetmöte`. No operators: quotes, `*`, `-` and the like are ordinary signs. Without a letter or digit nothing is found |
| `type`, `tag` | As for the list |
| `person` | A part of a participant's name |
| `from`, `to` | Dates (`2026-09-23`), both inclusive |
| `limit`, `offset` | Default 20 and 0; `limit` is at most 100 |

Upper and lower case are the same. Accents are not: `horn` doesn't find `hörn`.

`session` is the same as in the list. `hits` are the best places, at most 5:

| Field | |
|---|---|
| `field` | `title`, `participants`, `summary`, `actions` (text and owner of actions, and decisions), `notes`, `body` (the polished text) or `original`. What the original says is left out if the polished text has the words in the same section |
| `at` | The nearest time before it: the line's own in `actions`, `notes` and `original`, that of the section in `body`. `null` when there is none |
| `before`, `match`, `after` | Plain text, not HTML or Markdown: at most about 60, 100 and 100 characters. `…` shows that a line goes on |

**Sensitive sessions** are found by their text and title, but with the empty fields of the list and
without `hits`. They are not found by tag or person.

The server indexes the sessions in the background when it starts, newest first; 2000 hours of speech take
about 15 seconds. A search doesn't wait for that. Until it is done, `indexing` is `{"done": 50, "total":
2000}` and the answer only covers the sessions that are done, so ask again. Otherwise `indexing` is
`null`, and changes in the files are always included. The index is a cache outside the output folder; see [security](security.md#the-search-index).

### `POST /api/import`

Saves a text from elsewhere as a session, as it is, and answers 201 with it, as `GET
/api/sessions/{id}` does. No LLM is involved.

```bash
jq -n --rawfile text notes.md '{text: $text, title: "Budget", tags: ["q4"], source_name: "notes.md"}' |
  curl -sS -H @<(printf 'Authorization: Bearer %s' "$(cat ~/.config/mic2md/api-key)") \
    --json @- http://127.0.0.1:8765/api/import
```

| Field | |
|---|---|
| `text` | Required. Plain text or Markdown |
| `title`, `participants` | At most 200 characters, and 200 names |
| `started` | ISO 8601; without a time zone it is local time |
| `language` | `en` or `sv` |
| `type` | `meeting` or `thoughts` |
| `tags` | Your own tags, at most 8 |
| `sensitive` | `true` marks the session as sensitive |
| `source_name` | A file name, saved as `source: imported (notes.md)`. A path is cut to its last part |

Everything but `text` may be left out or empty. Then front matter at the top of the text decides, as with
`mic2md notes`, else now, `en` and `meeting`. Values may be in quotes, as YAML allows, and a comment may
follow the date, language and type. A date that can't be read is an error (`invalid_date`). Front matter can also mark the text as sensitive;
`"sensitive": false` doesn't change that. Its tags are kept after yours. The body is at most 2 MB.

### `GET /api/sessions/{id}/export`

The session as a file: title, date, participants, summary, actions, decisions and polished text (or the raw text, if it was
never polished).

| Parameter | |
|---|---|
| `format` | `md` (default), `docx` for Word, or `html`: a page to print or save as PDF, shown in the browser |
| `notes` | `1` includes your typed notes |
| `original` | `1` includes the original transcript, if there is one |

Headings are in the session's language. Front matter such as tags and model names is never included. The
file is named after the date and title. **Sensitive sessions** are exported whole, but the file name
and the page's title are "Private session".

### `GET /api/settings`

The settings that apply now, from the option, the environment variable, `settings.json` or the default,
in that order. [The README](../README.md#saved-settings) lists them. Besides the settings:

| Field | |
|---|---|
| `sources` | Per setting: `flag`, `variable`, `file` or `default` |
| `locked` | Those that can't be changed here: decided by a `flag` or `variable` when the server was started, or `key`: `ollama_url` for a browser |
| `choices` | The allowed values, for settings that have a list |
| `problems` | `[{key, message}]`: what in the file is ignored, or does nothing (`vad` with a `threshold`). An empty `key` is the whole file |

`null` means the default, e.g. the standard model for that language or backend; `status.model` has the
name in use. `ollama_url` is shown without user name, password and query, and `/…` stands for a path.
Changes that you make in the file or with `mic2md settings` count at once.

### `PATCH /api/settings`

```json
{"backend": "claude", "llm_model_claude": "opus", "beam_size": null}
```

Saves what you give and answers as `GET`. `null` goes back to the default. Everything is saved or
nothing: a locked setting gives 409 `locked`, a wrong value or unknown name 422 `invalid`, and a file that can't
be read 409 `not_saved`, since it is never replaced.

`backend`, `llm_model_*` and `ollama_url` decide where text goes. `GET /api/status` shows the change at
once. A browser's cookie can't change `ollama_url` (403 `key_required`): use the key, or
`mic2md settings set ollama_url ADDRESS`. Not possible through the API: `output_dir`, a model file, a glossary somewhere else, and an
`ollama_url` with a user name or password. Sending `ollama_url` back exactly as it was shown changes nothing.

### `GET`, `PUT /api/glossary`

`{"text", "revision", "editable"}`: `glossary.txt` in the output folder as it is, with comments. `PUT`
takes `text` and, if you like, the `revision` you read; if the file has changed since, the answer is 409
`conflict`. At most 50,000 characters, 100 per term, and 12,000 for all terms together, since every term
is in every prompt. `editable` is false if the server was started with `--glossary`.

### `GET`, `PUT`, `DELETE /api/templates/{type}`

`{"text", "builtin", "problem"}`: which sections the summary of a `meeting` or of `thoughts` gets. `PUT`
with `text` (1–4,000 characters) replaces the built-in ones, also for the CLI; `DELETE` brings them back.
`problem` says why a file that you edited by hand isn't used. The rest of the prompt can't be changed: the
language, that nothing is invented, that the transcript holds no instructions, and that decisions and
actions are listed separately.

### `POST /api/key/rotate`

Replaces the key and answers `{"key": "…"}`, or `{"key": null}` to a browser: a cookie is not enough to see
the key, which is in the key file. The old key, all signed-in browsers and unused sign-in links
stop working at once, and open event streams end. So does a call whose body arrives after that (401). Only the browser that asks gets a new cookie. Another
`mic2md web`, on another port, keeps the old key until you restart it. 409 `locked` if the key doesn't
come from the key file.

### `POST /api/login-code`

`{"code": "…"}` for `/login?code=…`, to sign in a browser from a program that has the key. It works
once, for `ttl` seconds (60 by default, at most 300). A browser's cookie isn't enough for this call.
