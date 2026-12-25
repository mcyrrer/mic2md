# API

`mic2md web` serves a JSON API and the web UI on `http://127.0.0.1:8765` (`--port` changes the
port). Only programs on this computer can reach it. The exact schemas are in
`/api/openapi.json`; this page covers what exists today: reading, searching, importing, exporting,
changing actions and the settings.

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

`POST /api/key/rotate` gives you a new key while the server runs. You can also stop it, delete the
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
| `conflict` | 409 | The session changed since you read it, is being written, or isn't UTF-8 |
| `duplicate_id` | 409 | Two files have this id. The message says what to do; `mic2md reindex` doesn't solve it |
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

`version`, `output_dir`, `backend`, `model`, `cloud` (whether text leaves this computer), `llm_ok`,
`llm_code` and `llm_message` (what is wrong, and what to do), `recording` and `problems`. The LLM check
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
| `microphone_missing` | | None connected, or not allowed |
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
| `notes` | Your typed notes, `[{at, text}]` |
| `user_tags` | The tags you chose yourself |
| `revision` | Changes whenever the session file does. It doesn't cover the `.raw.md` file behind `original` |
| `llm_model`, `summary_model`, `whisper_model` | `null` when unknown |
| `actions` | `[{n, text, done, owner, owner_confirmed, due, at}]`. `n` counts from 1. `owner` and `due` can be empty; `due` is a date like `2026-01-08`, unless somebody typed something else in the file |
| `decisions` | `[{n, text, at}]` |
| `job` | Always empty so far |

The HTML contains no raw HTML or images from the file, and only `http`, `https`, `mailto` and
`#fragment` links. Aligned table cells have the class `ta-left`, `ta-center` or `ta-right`. A text that is
too long or complex to format (over a million characters, or e.g. many thousands of brackets) comes as a
sentence that says so, in the session's language, and the text as it is in a `<pre>`.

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
| `locked` | Those decided by a `flag` or `variable` when the server was started. They can't be changed here |
| `choices` | The allowed values, for settings that have a list |
| `problems` | `[{key, message}]`: what in the file is ignored. An empty `key` is the whole file |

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
once. Not possible through the API: `output_dir`, a model file, a glossary somewhere else, and an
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

Replaces the key and answers `{"key": "…"}`. The old key, all signed-in browsers and unused sign-in links
stop working at once, and open event streams end. Only the browser that asks gets a new cookie. Another
`mic2md web`, on another port, keeps the old key until you restart it. 409 `locked` if the key doesn't
come from the key file.

### `POST /api/login-code`

`{"code": "…"}` for `/login?code=…`, to sign in a browser from a program that has the key. It works
once, for `ttl` seconds (60 by default, at most 300). A browser's cookie isn't enough for this call.
