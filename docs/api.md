# API

`mic2md web` serves a JSON API and the web UI on `http://127.0.0.1:8765` (`--port` changes the
port). Only programs on this computer can reach it. The exact schemas are in
`/api/openapi.json`; this page covers what exists today, which is reading, and changing actions.

## Access

The key is created the first time you run `mic2md web`, in `api-key` in the config folder:
`$MIC2MD_CONFIG_DIR`, else `$XDG_CONFIG_HOME/mic2md`, else `~/.config/mic2md`. Only you can read the
file. Send the key as a bearer token:

```bash
# Reads the key from the file and keeps it out of the process list.
mic2md_api() {
  curl -sS -H @<(printf 'Authorization: Bearer %s' "$(cat ~/.config/mic2md/api-key)") \
    "http://127.0.0.1:8765$1"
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
| `conflict` | 409 | The session changed since you read it, is being written, or isn't UTF-8 |
| `duplicate_id` | 409 | Two files have this id. The message says what to do; `mic2md reindex` doesn't solve it |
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
| `notes` | Your typed notes, `[{at, text}]` |
| `user_tags` | The tags you chose yourself |
| `revision` | Changes whenever the session file does. It doesn't cover the `.raw.md` file behind `original` |
| `llm_model`, `summary_model`, `whisper_model` | `null` when unknown |
| `actions` | `[{n, text, done, owner, owner_confirmed, due, at}]`. `n` counts from 1. `owner` and `due` can be empty; `due` is a date like `2026-01-08`, unless somebody typed something else in the file |
| `decisions` | `[{n, text, at}]` |
| `job` | Always empty so far |

The HTML contains no raw HTML or images from the file, and only `http`, `https`, `mailto` and
`#fragment` links. Aligned table cells have the class `ta-left`, `ta-center` or `ta-right`.

### `GET /api/actions`

Actions of every session, newest session first:
`{"counts": {"open", "done", "unconfirmed", "decisions"}, "items": [{"session", "revision", "action"}]}`.
`status` is `all` (default), `open`, `done` or `unconfirmed` (open, with an owner that only the LLM has
suggested). `counts` is always for everything. `session` is an item as in `GET /api/sessions`.

Actions of **sensitive sessions** have an empty `text` and `owner` here; `GET /api/sessions/{id}` has them.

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

### `POST /api/login-code`

`{"code": "…"}` for `/login?code=…`, to sign in a browser from a program that has the key. It works
once, for `ttl` seconds (60 by default, at most 300). A browser's cookie isn't enough for this call.
