# API

`mic2md web` serves a JSON API and the web UI on `http://127.0.0.1:8765` (`--port` changes the
port). Only programs on this computer can reach it. The exact schemas are in
`/api/openapi.json`; this page covers what exists today: reading, recording and running the LLM steps.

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

To get a new key, stop the server, delete the file and start again.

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
| `cloud_changed` | 409 | `cloud_shown` is not what is true now. Read `GET /api/status` again |
| `cloud_consent_required` | 409 | The session is sensitive and its text would leave the computer, or that can't be checked |
| `conflict` | 409 | The session is being recorded or processed, or the server is stopping |
| `method_not_allowed` | 405 | The address exists but doesn't support the method |
| `invalid` | 422 | A parameter is wrong; the message says which |
| `internal` | 500 | E.g. a session file that can't be read |

## Calls

Dates are ISO 8601. Times in a recording (`at`, `duration`) are whole seconds.

### `GET /api/status`

`version`, `output_dir`, `backend`, `model`, `cloud` (whether text leaves this computer), `llm_ok`,
`llm_message` (what to do when it isn't ok) and `recording`. The LLM check is reused for 10 seconds,
and the call answers within about 1.5 seconds even if the check takes longer.

### `GET /api/sessions`

Newest first: `{"total": 2, "items": [...]}`. `total` counts everything that matches the filters.

| Parameter | |
|---|---|
| `type` | `meeting` or `thoughts`; empty means all |
| `tag` | One tag, exact after normalizing (`Q4 Budget` finds `q4-budget`) |
| `limit`, `offset` | Default 50 and 0; `limit` is at most 500 |

Each item: `id`, `title`, `type`, `started`, `duration`, `language`, `participants`, `tags`,
`sensitive`, `polished`, `has_summary`, `failed_steps`, `open_actions` (always 0 so far) and `duplicate` (another file has the same id, so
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
| `notes` | Your typed notes, `[{at, text}]` |
| `user_tags` | The tags you chose yourself |
| `revision` | Changes whenever the session file does. It doesn't cover the `.raw.md` file behind `original` |
| `llm_model`, `summary_model`, `whisper_model` | `null` when unknown |
| `job` | The [job](#post-apisessionsidprocess) that runs on the session, or its last one if that failed or was cancelled. Else `null` |
| `actions`, `decisions` | Always empty so far |

The HTML contains no raw HTML or images from the file, and only `http`, `https`, `mailto` and
`#fragment` links. Aligned table cells have the class `ta-left`, `ta-center` or `ta-right`.

### `GET /api/tags`

`{"items": [{"tag": "q4-budget", "count": 3}]}`. With `q`, tags that contain it: those that start with
it first, then most used, then alphabetical with å, ä, ö last. `limit` is 8 by default and at most 100.

### `GET /api/devices`

`{"items": [{"id": "2:USB mic", "name": "USB mic", "default": false}]}`. Use an `id` as it is, in
`POST /api/recordings`. The list is read again on every call, except while something is recorded.

### `GET /api/calendar/current`

Meetings in progress or starting within five minutes, the one that starts last first:
`{"items": [{"title", "participants", "start", "end"}], "error": null}`. If the calendar can't be
read, `items` is empty and `error` says why. The first time, macOS asks for permission and the call
waits up to 35 seconds for the answer.

### `POST /api/recordings`

Starts recording and answers 201 with the recording. It belongs to the server: it goes on until it is
stopped, also when no browser is open. There is one at a time per computer, and a new one can't start
until the LLM steps of the last one are over.

| Field | |
|---|---|
| `cloud_shown` | Required. Whether you think that the text leaves the computer (`cloud` in `/api/status`). If that is wrong, nothing happens and the answer is `cloud_changed` |
| `title` | At most 200 characters |
| `participants` | At most 200 names of at most 200 characters |
| `type` | `meeting` (default) or `thoughts` |
| `language` | `en` (default) or `sv` |
| `device` | An `id` from `/api/devices`; `null` (default) is the system's default |
| `tags` | At most 8 |
| `sensitive` | Default false |
| `use_llm` | Default true: polish, tags and summary when the recording ends. False keeps the raw text |
| `allow_cloud` | Default false. True lets the text of a sensitive session go to the cloud service in use now |

Unknown fields are refused. The consent holds for the backend, model and address in use at the start.
If they have changed when the recording ends, or the text would leave the computer after all, nothing
is sent and the steps are listed as failed.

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
| `state` | `idle`, `loading` (the model), `recording`, `finishing` (the last words), `processing` (the LLM steps), `done` or `failed` |
| `session_id` | `null` until the microphone is open, and when nothing was said |
| `title`, `type`, `language`, `participants`, `tags`, `sensitive` | As saved |
| `elapsed` | Seconds |
| `lines` | `[{id, at, text, uncertain}]`: the sentences as they came. The session file is what counts afterwards |
| `notes`, `partial` | Your notes; the sentence being spoken |
| `steps` | `[{name, status, chars}]`; `status` is `waiting`, `running`, `done`, `failed`, `cancelled` or `skipped`. Empty without `use_llm` |
| `error` | `{code, message}` or `null`. `code`: `model`, `mic`, `transcription`, `disk`, `vad` or `internal`. Only the state `failed` means that the recording has ended because of it |

A failed LLM step doesn't make the recording `failed`: the session's `failed_steps` and `job` tell.

### `GET /api/recordings/current/events`

[Server-sent events](https://developer.mozilla.org/en-US/docs/Web/API/Server-sent_events). The first
one is `snapshot`, a whole recording. Then come `state` (`{state, session_id, elapsed, error}`), `line`,
`note`, `partial` (`{text}`), `level` (`{level, speaking}`), `step` and `problem` (`{code, message}`). A
client that reconnects with `Last-Event-ID` gets what it missed, or a new `snapshot` if that is too
much or another recording has started. A slow client gets only the latest `partial`, `level` and
progress of a running step. The stream stays open between recordings, and a comment every 15 quiet seconds keeps it so.

### `POST /api/recordings/current/notes`

`{"text": "…"}`, at most 2,000 characters. Answers 201 with `{at, text}`, where `at` is when the request
came. 409 `not_recording` also while the model loads.

### `POST /api/recordings/current/stop`

Answers 202 at once. What was said until then is still transcribed and saved.

### `POST /api/sessions/{id}/process`

`{"steps": ["polish", "tags", "summary"], "cloud_shown": false, "allow_cloud": false}` runs LLM steps on a
session, in the order given; `failed_steps` lists the ones to run again. Answers 202 with a job:
`{id, session_id, status, steps, error}`, where `status` is `running`, `done`, `failed` or `cancelled`.

### `GET /api/jobs/{id}`, `POST /api/jobs/{id}/cancel`

How a job is doing, and stopping it. Steps that are done stay done. Jobs are forgotten when the server
stops. The steps after a recording are also a job: find it in `job` of the session.

### `GET /api/settings`

`{"ui_language": null}` so far.

### `POST /api/login-code`

`{"code": "…"}` for `/login?code=…`, to sign in a browser from a program that has the key. It works
once, for `ttl` seconds (60 by default, at most 300). A browser's cookie isn't enough for this call.
