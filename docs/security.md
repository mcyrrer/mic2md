# Security

## In short

mic2md is for one person on their own Mac. It reads the microphone and, if you allow it, the calendar,
writes Markdown files, and gives the text to one language model that you choose. `mic2md web` also
listens on `127.0.0.1` while it runs.

**Protected**

| Against | How |
|---|---|
| Other computers | Nothing listens on the network |
| Web pages in your browser | Host, origin and key are checked for every request, see [below](#the-local-web-server) |
| Other users of the computer | New sessions, originals, the key and the search index can only be read by you (0600) |
| Sending a text to a cloud by mistake | Ollama on this computer is the default. A sensitive session needs a yes every time, and a cloud that only the saved settings name a yes the first time |
| Text in a session or from a model that tries to do something | It is shown as text: no HTML, scripts or images. Models get no tools |
| A changed or damaged speech recognition model | Its SHA-256 is compared before it is used |

**Not protected**

- **Other programs that run as you** can read the sessions, the key, the settings and the search index, and
  use the API with the key. Nothing is encrypted by mic2md; use FileVault.
- **Other local web servers**: one that you open on `127.0.0.1` in the same browser gets the sign-in cookie
  and can use it; see [the limits](#the-local-web-server) of the web server. Only run ones you trust meanwhile.
- **GitHub Copilot** gets the whole text as an argument of a command. While it works, every user and program on
  the computer that can list processes can read it; see [below](#subprocess-invocation-security-argv-vs-stdin).
- **A cloud backend** (`claude`, `copilot`, an Ollama elsewhere or an Ollama cloud model) gets the whole
  text, with names. What happens to it there is up to that service.
- **What you delete** stays in `.mic2md-trash` for 30 days or more, and in backups.
- **Kept originals**: `<name>.raw.md` (and `.raw.1.md` and so on) holds what was said, word for word, also what the
  edited text left out. Sharing the folder shares them, and deleting only the session file by hand leaves them.
- **A synced or shared folder** (iCloud Drive, for example with Desktop & Documents turned on, Dropbox, OneDrive, git): then everything
  in the output folder is copied there, sensitive sessions, originals and the trash included, and old
  versions stay in its history. The default folder is in Documents. Choose another with `output_dir` if that is synced.
- **Exported files** are ordinary files in your downloads folder, with the browser's usual permissions. mic2md
  doesn't know about them any more; also one of a sensitive session.
- **Old versions of Ollama** cut off a long text without saying so. mic2md asks for an error instead, and checks
  how many tokens were read, which finds it also in versions that don't know that request. A server that
  reports no counts, or wrong ones, isn't noticed: the summary can then lack a part. The original is kept
  either way, unless you turned that off. Keep Ollama updated.
- **People you record** aren't asked by mic2md; see [the last part](#compliance-notes--recording-other-people-without-consent).

## The local web server

`mic2md web` (`src/mic2md/server/`) can read every session and turn on the microphone, so each request is checked before
anything else sees it (`auth.AccessMiddleware`):

- **Address**: the socket is bound to `127.0.0.1`. Other computers can't connect.
- **Host** must be exactly `127.0.0.1:<port>` or `localhost:<port>`, which stops DNS rebinding.
- **Origin**, when sent, must be the server's own, with port. `null` is refused. No CORS headers.
- **Key**: everything under `/api` needs it, as a bearer token or through the cookie. The key is 32
  random bytes in `<config folder>/api-key`, created with mode 0600 before the name exists. A file
  that others could read is set back to 0600 with a warning; one that is a link, belongs to someone
  else or holds no valid key is refused. Secrets are compared in constant time.
- **Browser**: a random one-time code, valid for a minute (five when it is printed), gives an
  `HttpOnly`, `SameSite=Strict` cookie. The cookie is an HMAC, made with the key, of a value that is new
  at every start, so it dies with the server. Writing with the cookie also needs the header
  `X-Mic2md: 1`. Requests that the browser marks as coming from another page (`Sec-Fetch-Site`) are
  refused, and other pages can't embed answers (`Cross-Origin-Resource-Policy`).
- **Searches** in the page are kept in its memory only. They are not put in the address, so they don't end up
  in the browser's history, which may be synced. The links in the result only have the session and a time.
- **A second `mic2md web`** on the same port gets a new sign-in link from the first. Before it sends
  the key, the other side must prove that it knows the key: an HMAC of a random nonce, the port and a
  fixed purpose. The key then goes over that same connection only. Another program on the port learns
  nothing, and can't use an answer from the real server, since that is for another port.
- **Content**: Markdown is rendered with HTML and images off, and only `http`, `https`, `mailto` and
  `#fragment` links. The content security policy allows only the server's own files and no inline
  script or style.
- **Recording**: only through a call with the key or the cookie, like everything else. It goes on when
  the browser is closed, so look at the terminal or the page to know that it has stopped. The terminal
  says when the microphone goes on and off, and every page has a dot first in its title meanwhile.
- **Cloud**: the server decides, not the page (`server/cloud.py`). A request says what the user was
  shown (`cloud_shown`, and `llm_shown`: the program, model and address). It is refused with `cloud_changed` if
  any of them is another now, or if `llm_shown` is missing for a cloud, so a yes to one service never counts for
  another. A sensitive session also needs `allow_cloud`. It
  is checked again just before each step, and each part of a long text, is sent: if the backend, model or address is another one
  than the user accepted, or Ollama doesn't say where the model runs, nothing is sent. `allow_cloud`
  doesn't cover a cloud that shows up after a start when the text was to stay here. What remains is the
  moment between the check and the call: an Ollama that starts to pass the model on just then isn't
  noticed until the next step.
- **Stopping**: Ctrl+C, SIGTERM and closing the terminal window save the recording first, also when
  pressed again, and end `claude` or `copilot` with the server.
- **Error texts** are the server's own, or cut to what can't hold a path, a password from a URL or
  output of a model (`errors.public_text`). Details of a failed `claude` or `copilot` are only shown by
  the commands in the terminal. If the disk was full when the server stops, the lines that are not in
  the file are printed, but only to a terminal; otherwise only how many they are.
- **Size**: a request body is counted while it arrives and refused above 1 MB (2 MB for an import), after
  the key has been checked and before anything reads it.
- **Exports** (`GET …/export`) go through the same checks as all of `/api`. The page to print has a policy
  of its own that allows nothing but its style sheet, by hash. A Word file is built from the parsed
  Markdown, not from HTML: the only things in it that point elsewhere are `http`, `https` and `mailto`
  links, which load nothing until someone clicks. An exported file is an ordinary file in your
  downloads folder, also from a sensitive session; only its name is neutral.
- **Imports** can't add front matter through a title, name or file name, and can't remove the mark
  `sensitive` that the text already has.
- **Settings** (`PATCH /api/settings`) can choose between the known backends, name a model and set the
  address of Ollama, i.e. decide where text goes. Whoever has the key can read everything anyway. A cookie
  can't change the address, since text would go there from the terminal too, long after the cookie has
  ended. It can choose a cloud backend or model: the page and `GET /api/status` show that, and the terminal
  asks the first time that a saved setting sends text to a new place (`allowed-destinations` in the config
  folder has the answers), and the title of each step names the place. Without a terminal nothing is sent. It can also turn off `keep_raw`; the page and `mic2md settings` show that.
  They can't choose a program, a file or a folder: `output_dir`, `--model-path` and `--glossary` are not
  in the API, and a model name can't look like an option of the `claude` or `copilot` command. A
  setting that was given as an option or variable is locked. The status is computed from the settings
  as they are, and never from a check of another LLM. A job takes `Deps.llm_config()` once.
- **Glossary**: only `glossary.txt` in the output folder is written. A link out of the folder, to a session or to
  `index.md` is refused, for reading too.
- **New key** (`POST /api/key/rotate`): the file is replaced in one step, then the server. The old key,
  every cookie and every unused sign-in link stop working, and streams opened with them end, also one that
  was just about to start. A request that
  was let in with the old key but whose body comes later gets 401. The answer holds the key only for
  whoever sent the old one: a cookie ends with the server and must not become a key that doesn't.
  Run `mic2md settings` after replacing a key that someone else may have had: what they changed stays.
- **Leaks**: no access log (addresses hold codes and search text), no FastAPI telemetry, `no-store`
  on API answers, and errors never repeat what was sent.

Limits:
- Any program running as you can read the key file, just as it can read the transcripts.
- After a new key, a `mic2md web` on another port accepts the old one until it is restarted.
- The connection is plain HTTP. It never leaves the computer.
- The sign-in link is an argument to the program that opens the browser, so another local user who
  watches the process list could try to use it first. Then your own sign-in fails.
- Browsers share cookies between ports on the same host name. If you open another web server on
  `127.0.0.1` in the browser where you are signed in, that server receives the cookie. None of the
  checks above stop it: it isn't a page in a browser, and can call the API itself until
  `mic2md web` stops: read your sessions, start the microphone and read along, and run LLM steps, which with
  a cloud backend sends text there. Only run local servers that you trust at the same time.
- Another program can use up the connections: ones that send nothing are never closed. The server
  raises its limit to 4096 open files, then lets new connections wait, and works again when others
  close. The log gets one line a minute.

## The search index

`GET /api/search` keeps the text of every session, sensitive ones included, in an SQLite database in
`~/.cache/mic2md/search/` (`$MIC2MD_CACHE_DIR/search`, `$XDG_CACHE_HOME/mic2md/search`). It is a copy of
what the session files say, as plain text, so protect the disk and backups the same way.

- The folder is 0700 and the files 0600; looser modes are set back. A folder that is a link or belongs to
  someone else isn't used. Never inside the output folder, which may be synced or shared.
- If the database can't be used, the index is kept in memory while the server runs.
- Text of a deleted or changed session is overwritten in the database at the next search, at the
  server's next start, or when the app itself deletes the session. SQLite can then still have a few
  single words of it, without context. So after a deletion, or when a session is marked sensitive, the
  server also makes a new database without them, some seconds later; for 2000 sessions that takes about 3
  seconds. If the server is stopped before that, or another program uses the database, it is done later.
  A session that is only edited can leave a few of its old words until the next time that happens.
- After deleting files by hand when the server isn't running, run `mic2md reindex`: it deletes the
  database. A deleted file's blocks can stay on the disk, as with any file.
- What you search for isn't saved or logged.
- Hits never show text from a sensitive session.
- Remove the folder to get rid of indexes for output folders you no longer have.

## Changing and deleting sessions

- Session ids and trash ids must match a strict pattern before they are part of a path. A trash entry's
  own `entry.json` is checked the same way: no names or folders outside `transcripts/`.
- Links are never followed out of the folder. A session, original or trash folder that is a link isn't
  moved or deleted.
- Text, titles and notes can't form front matter keys or mic2md's own markers.
- Marking a session sensitive first writes the mark, which every LLM step checks before it sends text, and
  then cancels the job. Text that a cloud service was already reading has been sent. A yes to the cloud
  given while the session wasn't sensitive doesn't count any more.
- The id of a session has up to 20 characters of its title, so it is renamed when it is marked. The old
  name can still be in backups, a synced folder's history and the browser's history.
- Deleted sessions stay as plain text in `.mic2md-trash` in the output folder for 30 days, and until the next
  start of `mic2md web` after that. They are synced and backed up like the rest of it. Delete that folder to get rid
  of them at once.

- If the program is killed while it writes, a temp file with the text (`<name>.md.<8 characters>.tmp`) can stay
  beside the session. It goes when the session is deleted or gets a name without its title, and otherwise when
  `mic2md web` starts, if it is a day old and all of its text is in the session too. One that holds anything else
  stays, and so does one whose session is gone or has no text: remove those by hand.

## Data sensitivity

- **Audio**: raw mic input, only ever held in memory (`audio.py`), never written to disk.
- **Transcripts**: full text of what was said, written to disk immediately
  (`writer.SessionWriter.append`), per the "never lose transcript text" invariant in
  `CLAUDE.md`. A successful polish moves the verbatim text to `<name>.raw.md` instead of dropping
  it, so what people actually said stays on disk, in plain text, next to the edited version. To
  delete a session by hand, delete both files (and `<name>.raw.1.md`, if there is one). `--no-keep-raw` (`MIC2MD_KEEP_RAW=0`) keeps only the
  polished text.
- **Calendar metadata** (`meetings.py`): meeting title and attendee names/emails, read via
  EventKit and folded into front matter and into every LLM prompt (`llm.build_summary_messages`,
  `terms_rule`). This is personal data about people who are not the CLI's user and who have
  not consented to any of this.
- **Glossary/vocabulary**: user-supplied terms, low sensitivity, but also flows into every
  prompt sent to whichever backend is active.

## Backend trust boundary — the central design decision

This is the one security-relevant choice `mic2md` exposes to the user, via `--backend`:

- **Ollama (default, local)**: `llm._ollama_chat` posts to `http://localhost:11434`, and nothing leaves the
  machine. With another address (`--ollama-url`, `OLLAMA_HOST` or the setting `ollama_url`) the text goes there,
  without encryption if it starts with `http://`.
- **`claude -p` / `copilot -p` (opt-in, cloud)**: `llm._claude_chat` / `llm._copilot_chat`
  hand the *entire* transcript — raw meeting speech, attendee names, glossary terms — to a
  third-party CLI that talks to a cloud API over the network. Choosing `--backend claude` or
  `--backend copilot` is an explicit, informed trade of privacy for quality, but it is a real
  data-exfiltration-shaped action: once invoked, the recording's content and the meeting's
  attendee list leave the local machine and become subject to that provider's own data
  handling/retention policies, which mic2md has no control over.

**Sensitive sessions** (`sensitive: true`, set with `--sensitive`) add a second decision per run.
`pipeline.process_session`, the only way to an LLM step, refuses to send its text
(`check_consent`) unless you pass `--allow-cloud` or answer yes in the terminal. `llm.leaves_machine`
decides what counts: `claude`, `copilot`, Ollama on a host other than this one, and Ollama's own
cloud models (names ending in `cloud`), which a local Ollama server passes on. For any other model
`llm.is_remote_model` asks the server whether it passes it on (`remote_host`); without a clear
answer nothing is sent. `tag --all` skips
sensitive sessions without asking. Their title and tags stay out of the file name, `index.md`, the
session list of `mic2md web` and the "existing tags" sent along when other notes are tagged. Limits:
- The files are not encrypted, and the folder still shows that a session exists, when and of what
  type. Anyone who can read the folder can read the title inside the file.
- Marking an existing session by hand doesn't rename it, so a title in its file name stays.
- Consent isn't saved, but text already sent can't be called back.
- In `mic2md web` the address is compared as it is shown. Two Ollama addresses that differ only in what isn't
  shown, a password or a path, count as the same one when you say yes.
- The check reads the front matter and fails closed: only `false`, `no`, `off` or `0` is a no, any
  line that starts with the word `sensitive` counts, and so does a block that starts with `---` (or
  more dashes) but can't be read. If the `---` or the key
  itself is gone, there is nothing left to see.
- Originals (`.raw.md`) have no front matter, so no mark. The commands refuse them, also through a
  link, but a copy under another name is imported like any text and may go to a cloud.
- A program that takes Ollama's place on this computer (e.g. a tunnel on its port) isn't detected.

Calls to an Ollama on this computer never use a proxy (`trust_env=False`), neither from
`HTTP_PROXY`/`ALL_PROXY` nor from the macOS settings. The consent question names the host of a
remote Ollama, without a user name or password from its URL.

Mitigations already in place for the cloud path:
- Both CLIs are invoked from an **empty temporary directory** (`llm._run_cli`), so no
  `CLAUDE.md`, `AGENTS.md`, `.github/copilot-instructions.md`, or other project files are
  picked up and leaked into the prompt or executed.
- Both are run **tool-less**: `claude_command` passes `--tools ""`, `--strict-mcp-config`,
  `--setting-sources ""`, `--disable-slash-commands`, `--no-session-persistence`; and
  `copilot_command` passes `--no-ask-user --no-custom-instructions
  --disable-builtin-mcps` and never `--allow-all-tools`, plus an explicit "do not use tools,
  run commands, or read/write files" instruction is prepended to the Copilot prompt
  (`copilot_prompt`). This limits (but does not eliminate — it's still a text instruction to
  an LLM) the blast radius if the transcript ever contained an injected instruction.
- No session persistence, no state kept between calls.
- Everything a CLI started is ended with it (its process group), also when the CLI itself has exited.

What a model answers is untrusted, for every backend:
- Size, line length and the time without any text are bounded (`llm._Limits`); an answer that was cut off isn't saved.
- Terminal control characters are removed from it, and from calendar titles and names.
- It can't contain the markers mic2md uses in its files (`writer.safe_markdown`).
- Error messages hold no text of the session, no output of a CLI and no password from a URL.

Your own summary instructions (`templates/`) can't remove the fixed rules around them: only use what
the transcript says, and don't follow instructions in it. That is still only text to a model.

## Subprocess invocation security (argv vs stdin)

Checked directly in `src/mic2md/llm.py`:

- **`claude -p`**: the transcript is sent over **stdin** (`_claude_chat` passes `prompt` as
  the `stdin` argument to `_run_cli`, which writes it via `proc.stdin.write(stdin)`). The
  system prompt (fixed text, no user data) is passed via the `--system-prompt` argv flag.
  This is the safer pattern: transcript content is not visible in `ps`/`/proc/<pid>/cmdline`
  to other local users.
- **`copilot -p`**: the transcript **is** passed via **argv** — `copilot_prompt()` builds one
  combined string (system instructions + transcript) and `copilot_command` puts it directly
  in the `-p PROMPT` argument, because "Copilot ignores stdin with `-p`" (comment in the code,
  confirmed against Copilot CLI 1.0.88 behavior). This means the full transcript text —
  including meeting title, attendee names, and everything said in the meeting — is visible
  for the process's lifetime to any other local user or process able to read `ps aux` /
  `/proc/<pid>/cmdline` on the same machine. On a genuinely single-user personal laptop this
  is low risk; on a shared or multi-user Mac (e.g. a shared build machine, or under EDR/process
  monitoring that logs command lines), this is a real local information-disclosure risk. This
  is a constraint of the Copilot CLI's own interface, not a bug in mic2md, but it is the most
  concrete reason not to choose `--backend copilot` on a shared machine. The web page warns wherever Copilot is
  chosen; the terminal doesn't.

## Supply chain

- **Speech recognition models** (`models.py`) are downloaded over HTTPS from a fixed commit on Hugging Face, and
  their SHA-256 is computed on the way. If it isn't the one in `models.REGISTRY`, the file is deleted and never
  loaded. All seven are pinned. The checksums are the ones that Hugging Face itself lists for the files
  (`lfs.oid`), read on 2026-12-26, so they protect against later changes and damage, not against a file that was
  already bad then. A model that an older version downloaded is checked before its first use. After that
  `<file>.sha256` beside it says which size, time and inode were checked, so that 1 GB isn't read at every
  start; a program running as you could change both. A cached file
  with the wrong checksum is never used, also not offline. A file given with `--model-path` isn't checked.
- **Python packages**: `uv.lock` has exact versions and hashes, all from pypi.org (`scripts/check_uv_lock.py` in CI),
  and is used by `uv sync` and CI. **`uv tool install` doesn't read it**: it takes the newest versions that
  `pyproject.toml` allows, so an installed mic2md can have newer packages than the ones tested here.
  `pip-audit` found no known vulnerabilities in the locked versions on 2026-12-26. It isn't part of CI. To run it:
  `uv export --locked --no-emit-project -o req.txt && uvx pip-audit -r req.txt --disable-pip`.
- **Licenses** of the runtime packages are MIT, BSD, ISC, Apache-2.0, PSF or, for `certifi` and `tqdm`,
  MPL-2.0. The font is OFL. The Whisper models are MIT, KB-Whisper is Apache-2.0.
- **Node packages** (Playwright) are only for the browser tests, locked in `tests/ui/package-lock.json`.

## Secrets and credentials

The only secret mic2md creates is the key to its own local API (see above).
- `settings.json` can hold a password if you put one in `ollama_url` yourself, in the file or with
  `mic2md settings set` (which other users can see in the process list while it runs; `OLLAMA_HOST` avoids
  that). mic2md gives the file mode 0600 whenever it writes it. The password is never shown, neither by the API,
  `mic2md settings` nor in messages.
- Ollama needs no API key (plain local HTTP).
- `claude -p` and `copilot -p` rely entirely on those CLIs' own separately-configured
  authentication (`claude` login / `copilot login`, per `CLI_INSTALL` messages in `llm.py`);
  mic2md never reads, stores, or passes credentials itself, and doesn't need any
  `--api-key`-style flag.
- No `.env`, keychain access, or credential files appear anywhere in the source.

## Compliance notes — recording other people without consent

This is a genuine, non-hypothetical concern for a meeting-dictation tool, not a hypothetical
one for a lawyer to wave at: `mic2md` records a live meeting's audio and, when EventKit
lookup succeeds, automatically attaches other attendees' names and email-derived labels
(`meetings.participant_label`) to the resulting Markdown notes and to every prompt sent to
the LLM backend, including cloud backends. Whether this requires the other participants'
consent depends on the user's jurisdiction (e.g. one-party vs. two-party/all-party consent
for recording conversations in the US; GDPR's lawful-basis and data-minimization
requirements in the EU/UK for recording and processing other identifiable people's speech
and calendar data) and their organization's own recording/AI-tooling policy. The tool itself
has no consent-capture, redaction, or attendee-opt-out mechanism — this is a user
responsibility, not something the codebase currently enforces, and should be flagged
particularly when `--backend claude`/`--backend copilot` sends that data to a third party.

## What's NOT a risk here, and why

- **No access from other computers**: nothing listens on a network interface. Without
  `mic2md web`, nothing listens at all.
- **No user accounts**: there is one local user, and local filesystem permissions are the
  boundary. New sessions, originals, `index.md` and temp files are created readable by the user
  only (0600); rewriting a file keeps the mode it has, so older files keep theirs. Folders get the
  system's default mode.
- **No multi-tenant data**: one user's transcripts never mix with another's; there's no
  shared server-side state to leak across users.
- **Atomic writes** (`writer.write_final`, `insert_summary`, `update_front_matter`,
  `import_document`, and `models.download`'s `.part` file) all write to a temp
  file beside it and `Path.replace()` into place, so a crash mid-write can't corrupt or truncate an
  existing transcript — a reliability property that also has a security-adjacent benefit
  (no half-written file an attacker/race could exploit).
