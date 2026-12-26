# mic2md

**Talk. Get a clean Markdown doc.** mic2md turns live speech into polished, structured notes —
entirely on your Mac, entirely local by default.

Speak, and the words appear on screen as you talk, live. Stop, and a local LLM straightens out
the grammar, adds headings and turns your rambling into a document you'd actually want to read
— titled, tagged, and dropped into a dated folder with an always-up-to-date index. No cloud
required, no typing required.

```
$ mic2md --transcript
Meeting: Release planning
Saving to ~/Documents/mic2md/transcripts/meeting/2026-09/2026-09-23T20-15-30.md
───────────────────────────── ● Listening ─────────────────────────────
Um so today I want to talk about the the new release.
First we need to fix the login bug. Second, ah, we should update the documentation.
so the next thing is…                                     ← live partial, updates while you talk
 ● REC  00:00:21  en · large-v3-turbo  mic ▅▃▁     Ctrl+C to stop
^C
──────────────────────── Polishing with qwen3.5:9b ────────────────────
# New Release Update

Today, I want to talk about the new release (00:00:00). There are two main tasks:

- Fix the login bug.
- Update the documentation.
Done in 9s (142 characters).
Tags: release, login-bug, documentation
Index updated: ~/Documents/mic2md/index.md
───────────────────────────────────────────────────────────────────────
✔ Saved ~/Documents/mic2md/transcripts/meeting/2026-09/2026-09-23T20-15-30.md
```

## Why mic2md

- **Nothing leaves your machine, by default.** Speech recognition
  ([whisper.cpp](https://github.com/ggml-org/whisper.cpp), GPU-accelerated with Metal on Apple
  Silicon) and editing ([Ollama](https://ollama.com)) both run locally. Opt in to `--backend
  claude` or `--backend copilot` only if you want cloud editing — even then, only the text is
  sent, never the audio.
- **You never lose what you said.** Every finished sentence is written to disk the instant you
  say it, so a crash or a closed terminal can't cost you the recording. The original transcript
  is kept beside the polished document.
- **It reads like someone took real notes.** Not a wall of transcript — a title, headings,
  bullet points, and (with `summarize`) an executive summary, a task list of action items with
  owners, decisions, and open questions.
- **It knows what meeting you're in.** On macOS, mic2md checks your calendar and stamps the
  meeting name and attendees into the file automatically — and feeds them to Whisper so names
  are spelled right while you talk.
- **It gets smarter about your vocabulary.** A glossary of names and jargon primes both the
  speech model and the LLM, so it stops mangling the product names and people you say every day.
- **It organizes itself.** Sessions land in dated folders with topic tags and a standing
  `index.md` — browsable straight in Obsidian or any Markdown viewer, no extra tooling.
- **English and Swedish**, out of the box.

## Get started on a Mac

For a Mac with Apple Silicon. You need [Homebrew](https://brew.sh) and about 8 GB of free disk space.
[INSTALL.md](INSTALL.md) has the details, other ways to install, and Linux.

**1. Install.** The model for editing and summaries is about 6.6 GB.

```bash
brew install uv ollama
brew services start ollama
ollama pull qwen3.5:9b
uv tool install git+https://github.com/mcyrrer/mic2md
```

If the terminal then says `command not found: mic2md`, run `uv tool update-shell` and open a new window.

**2. Start.**

```bash
mic2md web
```

Your browser opens, signed in. Leave the terminal window open: mic2md runs there, and Ctrl+C stops it.

**3. Record.** Click **Record**, choose the language, and click **Start recording**.

- macOS asks whether your *terminal* may use the calendar (to fill in the meeting) and the microphone.
  mic2md works without the calendar, but not without the microphone. It may also ask about the Documents
  folder, where your recordings are saved.
- The first recording in a language downloads its speech recognition: about 570 MB for English and 1.1 GB for
  Swedish. Wait until the page says that it is listening.

**4. Stop.** Click **Stop and summarize**. When the steps are done, the page shows the summary, with the
actions and decisions, and the edited text.

Prefer the terminal? `mic2md` records there and makes the same summary; Ctrl+C stops the recording.

### Where your data is

| Folder | What |
|---|---|
| `~/Documents/mic2md` | Your recordings as Markdown files, and `index.md`. Deleted ones are in `.mic2md-trash` for 30 days |
| `~/.config/mic2md` | Settings, summary templates and the key to the API |
| `~/.cache/mic2md` | Speech recognition models, and the search index with the text of your recordings |

The sound is never saved. [docs/security.md](docs/security.md) says what is protected and what isn't.

### Update

Stop mic2md first, then:

```bash
uv tool install --reinstall git+https://github.com/mcyrrer/mic2md
```

### Uninstall

```bash
uv tool uninstall mic2md
rm -rf ~/.cache/mic2md ~/.config/mic2md
ollama rm qwen3.5:9b          # if nothing else uses it
```

Your recordings stay in `~/Documents/mic2md`. Delete that folder too if you don't want them.

### If something doesn't work

| Problem | What to do |
|---|---|
| No page opens | Run `mic2md web --no-open` in another terminal window, and open the link it prints |
| "You are not signed in" | Run `mic2md web` again, also while it runs. The browser is signed out when mic2md restarts |
| "Can't listen on port 8765" | Another program uses it: `mic2md web --port 8766` |
| No text while you talk | Allow the terminal in System Settings → Privacy & Security → Microphone, then quit and reopen the terminal. `mic2md --list-devices` shows the microphones |
| The meeting isn't filled in | Allow the terminal under Calendars in the same place |
| Ollama is not reachable | `brew services start ollama`. The recording is saved anyway; click **Try again**, or run `mic2md summarize FILE` |
| The model download fails | Try again. mic2md compares the checksum and never uses a damaged file, also not one that is already on the computer. `--model-path FILE` uses a file unchecked |

## Features

- **Live transcription.** A grey partial line updates several times a second while you speak
  (a fast Whisper pass that only encodes the audio so far).
  Each sentence is committed as soon as you pause. Pass `--transcript`/`-t` to also print each
  finished sentence to the terminal as it's saved.
- **Local web page and API.** `mic2md web` opens a page on `127.0.0.1` where you record a meeting with
  live text and notes, and read every session: summary, text, original, notes and a timeline. Search in all
  sessions, and tick off, edit and confirm the actions from all of them. You can also correct, delete (with
  undo) and process a session again, import a text, export to Markdown, Word or PDF, and change the settings,
  the glossary and the summary templates. A recording goes on if you close the page. Other programs on this
  computer can do the same with a key; see [docs/api.md](docs/api.md).
- **Neural speech detection.** [Silero VAD](https://github.com/snakers4/silero-vad) decides
  when you're speaking, so fans, typing and room noise don't start or cut off sentences.
  `--vad energy` switches to a simple loudness threshold instead.
- **Fullscreen recording view.** While recording, the terminal shows the live transcript with
  timestamps and the in-progress sentence, a session sidebar (meeting, people, model, word
  count, file) on wide terminals, and a scrolling mic level history. After Ctrl+C the view
  stays up while the LLM polishes, tags and (with `summarize`) summarizes: the output streams
  into the transcript panel and the sidebar lists each step. When it's done, the output and
  messages are left in the scrollback. `--no-fullscreen` keeps the compact one-line status
  bar. Press `m` to toggle a Matrix-style rain behind the transcript.
- **Your own notes.** Press `n` while recording to type a note (something you don't want to
  say out loud). Enter saves it with the time you pressed `n`, Esc cancels. Notes are saved to
  disk right away and end up verbatim under `## Notes` at the end of the document; polishing
  never rewrites them, nor what you type among them in an editor afterwards, and `summarize` uses them as context (e.g. an owner or a deadline).
- **Timestamps.** Every line in the raw transcript starts with the time into the recording,
  e.g. `[00:12:31]`. Polishing keeps one per section (`## Budget (00:12:31)`) and `summarize`
  notes when decisions and action items were discussed, so you can find them in a long meeting.
- **Uncertain words flagged.** Words Whisper wasn't sure of are underlined in yellow as you
  talk and marked `word(?)` in the raw transcript. The LLM uses the marker to fix exactly those
  words (e.g. a misheard name from the glossary) and removes it.
- **Crash-safe saving.** Every committed sentence is appended to the session file right
  away, so a crash or closed terminal doesn't lose what you said.
- **Meeting detection.** When recording starts, mic2md checks the macOS Calendar for a
  meeting that is in progress or starts within 5 minutes, and saves its title and attendees
  as `meeting:` and `participants:` in the front matter. If several meetings overlap, you pick
  one from a numbered list (Enter takes the one that started last, `0` none of them; without a
  terminal the one that started last is used). If there is no meeting, you're asked
  for a name and participants (only in an interactive terminal; press Enter to skip). The first
  run asks for Calendar access. Turn this off with `--no-calendar`.
- **Meetings or thoughts.** Every recording has a type. `meeting` is the default and works as
  described here. `mic2md --type thoughts` (`-T thoughts`) is for thinking out loud on your
  own: no calendar lookup, and the summary lists key ideas, open questions and next steps
  instead of decisions and action items. Each type gets its own folder under `transcripts/`.
- **Glossary for names and jargon.** The meeting title, the participants and the terms in
  `glossary.txt` in the output folder (one per line, `#` for comments; or `--glossary FILE`)
  are given to Whisper as a prompt, so names and product terms are spelled correctly while you
  talk. The LLM gets the same list and uses that spelling when polishing and summarizing.
- **LLM polish at the end.** Fixes spelling, grammar and punctuation, removes filler words,
  adds a title, headings and lists, and keeps the original language. Once polishing succeeds,
  the file holds only the polished text, and the original transcript is kept beside it as
  `<name>.raw.md` (turn that off with `--no-keep-raw`). `polish FILE` starts from the original
  again and replaces the polished text. If you have edited that, on the web page or in an editor such as Obsidian,
  it asks first and keeps your version as `<name>.raw.1.md`. Runs on local Ollama by default, or on Claude
  (`claude -p`) or GitHub Copilot CLI (`copilot -p`) with `--backend`.
- **Meeting notes on demand.** `mic2md summarize` records a meeting, polishes it and then
  adds meeting notes in one go; `mic2md summarize FILE` does the same for an existing file.
  The LLM is asked for an executive summary, a detailed summary, open questions and risks, which go
  at the top of the file. Running it again replaces the old summary, and `polish` keeps it.
- **Actions and decisions you can tick off.** `mic2md` and `summarize` also list the action items (owner,
  deadline) and decisions, in a list of their own below the summary, as tasks that work in
  Obsidian: `- [ ] Fix the login bug (owner: Erik Lund?; due: 2026-01-08; at: 00:09:20)`. The `?`
  means that the LLM guessed the owner; remove it to confirm. Only a deadline that is certainly
  one date becomes `due:`; "next week" or "before Friday" stays in the text. Tick off, edit, add or remove lines as you
  like: running it again keeps yours and only replaces suggestions you haven't touched. If the
  list can't be made, the summary has sections for decisions and actions instead.
- **Import from elsewhere.** `polish` and `summarize` also take a file from outside the
  output folder (e.g. notes or a transcript from another tool). It is imported first: you're
  asked for the date, language, type and (for meetings) meeting name and participants, it's
  copied into `transcripts/<type>/YYYY-MM/` with that front matter plus `source:` (the original path), and the
  original is left untouched. The LLM then works on the copy, which shows up in `index.md`.
- **Paste a transcript.** `mic2md notes` (`mic2md n`) saves text you paste, e.g. a Teams
  transcript: paste it, press Ctrl+D on an empty line, answer the same questions as for an
  import, and it is stored as is (`source: pasted`) in `transcripts/<type>/YYYY-MM/` and
  listed in `index.md`. No LLM is involved; run `polish`, `summarize` or `tag` on it later if
  you want. Piping works too: `pbpaste | mic2md n -T meeting`.
- **Topic tags.** After polishing (and in `polish` / `summarize`) the LLM adds up to 8 topic
  tags to the front matter, e.g. `tags: [q4-budget, hiring]`. It is shown the tags your other
  notes already use and reuses them when they fit, so related meetings share tags. They also
  work as tags in Obsidian. `mic2md tag --all` tags older notes.
- **Your own tags.** `--tags "q4 budget, hiring"` sets them when the recording starts. They come
  first in `tags:` and are also saved in `user_tags:`, so `polish`, `summarize` and `tag` only
  replace the LLM's tags. It works for imports and `notes` too. For an existing session, edit
  those two lines instead. To drop one of your own later, remove it from both lines.
- **Sensitive sessions.** `--sensitive` keeps the title out of the file name, and `index.md` and
  the web list show "Private session" without tags. The text only goes to a cloud LLM (`claude`,
  `copilot`, Ollama on another computer or an Ollama cloud model) if you say yes in the terminal
  or pass `--allow-cloud`; otherwise you keep the raw transcript. With a local model, Ollama is
  first asked whether it really runs here. To mark an existing session, add
  `sensitive: true` to its front matter and run `mic2md reindex` (its file name doesn't change).
  If front matter can't be read, the session is treated as sensitive. The files themselves are not
  encrypted.
- **Organized by type and month with an index.** Sessions go into
  `transcripts/<type>/YYYY-MM/` (e.g. `transcripts/meeting/2026-09/`) inside the output folder.
  `index.md` in the output folder has one table per month (date, time, type, title, tags), newest first, and a Tags section listing every tag with links to its notes.
  It's rebuilt from the files' front matter after each recording, `polish`, `summarize` and
  `tag`, so don't edit it by hand. Run `mic2md reindex` to rebuild it yourself (this also moves
  sessions saved by older versions into the month folders).
- **ISO 8601 file names**, e.g. `2026-09-23T20-15-30.md`, so files sort chronologically.
  Colons are replaced with `-` because they aren't valid in filenames on all systems. When a
  meeting title is known, it's added as a short slug, e.g. `2026-09-23T20-15-30-release-planning.md`.
- **English and Swedish.** English uses OpenAI Whisper `large-v3-turbo`. Swedish uses
  [KB-Whisper](https://huggingface.co/KBLab) from the National Library of Sweden.
- **Models download automatically** on first use, and their checksums are compared.
- **Pipe-friendly.** The UI is written to stderr and the final document to stdout, so
  `mic2md | pbcopy` works.

## Usage

```bash
mic2md                                  # record in English, polish with qwen3.5:9b
mic2md -l sv                            # record in Swedish (KB-Whisper large)
mic2md -m small.en                      # faster, smaller English model
mic2md --no-llm                         # raw transcript only, no LLM pass
mic2md --no-calendar                    # don't look up or ask for the meeting
mic2md --meeting "Standup" --participants "Ana, Erik" summarize   # known meeting, no prompts
mic2md --tags "q4 budget, hiring"        # your own tags, kept next to the LLM's
mic2md --sensitive                      # neutral title in the index, no cloud LLM without a yes
mic2md --session-file ~/tmp/mic2md-session.txt   # write the session file's path there, for tailing
mic2md -T thoughts                      # general thoughts: no calendar, ideas + next steps
mic2md --backend claude                 # polish with Claude (`claude -p`) instead of Ollama
mic2md summarize                        # record a meeting, polish it, then add meeting notes
mic2md s                                # same, short name (`p` = polish)
mic2md -m small.en --no-calendar summarize   # recording options go before the command
mic2md summarize FILE -b claude --llm opus   # meeting notes from Claude Opus
mic2md summarize FILE -b copilot        # meeting notes via GitHub Copilot CLI
mic2md n                                # paste a transcript (e.g. Teams), save it as is
mic2md --llm gemma4:latest              # use a different Ollama model
mic2md -o ~/notes/dictation             # save somewhere else
mic2md --list-devices                   # show microphones
mic2md -d 3                             # record from device 3 (or -d "USB audio")
mic2md | pbcopy                         # also copy the final text to the clipboard
mic2md --model-path ~/models/my.bin     # use your own ggml model file
mic2md --version

mic2md polish ~/Documents/mic2md/transcripts/meeting/2026-09/2026-09-23T20-15-30.md   # re-run the LLM pass
mic2md summarize ~/Documents/mic2md/transcripts/meeting/2026-09/2026-09-23T20-15-30.md  # add meeting notes on top
mic2md summarize ~/Downloads/teams-transcript.md   # import a file from elsewhere, then summarize
mic2md tag FILE...                      # (re-)tag specific notes
mic2md tag --all                        # add tags to every note the LLM hasn't tagged
mic2md reindex                          # rebuild index.md
mic2md web                              # record and read in a local web page, with an API
mic2md models                           # list models and which are downloaded
```

`--backend`, `--llm`, `--lang`, `--ollama-url`, `--output-dir`, `--glossary` and `--allow-cloud`
also work with the commands, before or after the command name: `mic2md -b claude summarize FILE` and
`mic2md summarize FILE -b claude` do the same thing. Recording-only options (`-m`,
`--model-path`, `-d`, `--silence-ms`, `--threshold`, `--no-calendar`, `--meeting`,
`--participants`, `--tags`, `--session-file`) go before the command,
e.g. `mic2md -d 3 summarize`.

In a script there is nobody to answer a question, so such a session is left as it is and the exit code is
1. Add `--allow-cloud` if a sensitive session, or one that goes to a cloud service that only your saved
settings name, may be sent, and `--replace-edited` if a text or summary that you have changed may be replaced.
A copy of that is kept beside the session as `<name>.raw.1.md` (`.2` and so on), unless you use
`--no-keep-raw`.

### Commands

Without a command, `mic2md` records, polishes and summarizes. `p` and `s` are short for
`polish` and `summarize`.

| Command | Description |
|---|---|
| `polish FILE` (`p`) | Re-run the LLM polish on a session file (keeps an existing summary); imports files from outside the output folder first |
| `summarize [FILE]` (`s`) | Add meeting notes to the top of a session file; imports files from outside the output folder first. Without FILE: record a new meeting, polish it, then summarize it |
| `notes` (`n`) | Paste a transcript (end with Ctrl+D, or pipe it in) and save it as a session without any LLM pass; asks for date, language, type and meeting |
| `tag [FILE...] [--all]` | Add topic tags. Named files are always re-tagged; `--all` picks every session without LLM tags. Your own tags are kept |
| `reindex` | Rebuild `index.md`, move sessions saved by older versions into `transcripts/meeting/YYYY-MM/` and clear the search index |
| `web` (`w`) | Record and read your sessions in a web page, with an [API](docs/api.md), on `127.0.0.1` (`--port/-p`, default 8765). Makes the default output folder if it is missing. Opens the browser signed in; `--no-open` prints the sign-in link instead. Run it again to sign in once more while it runs. Ctrl+C stops it, and saves a recording in progress first. Recordings use `-m`, `--model-path`, `--vad`, `--threshold`, `--silence-ms` and `--beam-size` from before the command. macOS asks whether your terminal may use the microphone and the calendar |
| `settings` | Show your settings and where each comes from. `settings set NAME VALUE` saves one, `settings unset NAME` goes back to the default |
| `models` | List Whisper models and which are downloaded |

### Options

| Option | Env var | Default | Description |
|---|---|---|---|
| `-l, --lang` | `MIC2MD_LANG` | `en` | Spoken language: `en` or `sv` |
| `-m, --model-size` | `MIC2MD_MODEL_SIZE` | `large-v3-turbo` (en), `large` (sv) | Whisper model size, see below |
| `--model-path` | `MIC2MD_MODEL_PATH` | | Use a local ggml model file instead of downloading one |
| `-b, --backend` | `MIC2MD_BACKEND` | `ollama` | `ollama` (local), `claude` (runs `claude -p`) or `copilot` (runs GitHub Copilot CLI `copilot -p`). The last two send the text to the cloud |
| `--llm` | `MIC2MD_LLM` | `qwen3.5:9b` / `sonnet` / Copilot's default | Model for polishing, summaries and tags. With `claude`: `sonnet`, `opus`, `fable`, `haiku` or a full model ID. With `copilot`: e.g. `gpt-5.4` |
| `--no-llm` | | off | Skip the LLM pass (polish and tags) and save the raw transcript |
| `--keep-raw / --no-keep-raw` | `MIC2MD_KEEP_RAW` | on | Keep the original transcript as `<name>.raw.md` when the polished text replaces it. Also on `polish` |
| `--glossary` | `MIC2MD_GLOSSARY` | `glossary.txt` in the output folder, if present | Names and terms, one per line, for Whisper and the LLM |
| `-T, --type` | `MIC2MD_TYPE` | `meeting` | `meeting` or `thoughts`: picks the folder under `transcripts/`, the summary style, and (thoughts) skips the calendar. Also on `polish`/`summarize` for imports |
| `--no-calendar` | `MIC2MD_NO_CALENDAR` | off | Skip the meeting lookup (Calendar, then a prompt if none is found) |
| `--meeting` | `MIC2MD_MEETING` | | Meeting title for the session. Skips the calendar and the prompts; also used for the file name, Whisper's vocabulary and the glossary. Meetings only (ignored with `-T thoughts`) |
| `--participants` | `MIC2MD_PARTICIPANTS` | | Comma-separated names, used with `--meeting` (or alone; then the title stays empty). Ignored with `-T thoughts` |
| `--tags` | `MIC2MD_TAGS` | | Your own tags, comma-separated, at most 8. Kept when the LLM's tags are replaced. Also on `polish`/`summarize` for imports, and on `notes` |
| `--sensitive` | | off | Mark a new recording or import as sensitive (see Features). Also on `polish`/`summarize` for imports, and on `notes` |
| `--allow-cloud` | | off | Let this run send sensitive sessions to a cloud LLM without asking. Also on `polish`, `summarize` and `tag` |
| `--replace-edited` | | off | On `polish` and `summarize`: replace a text or summary that you have changed, on the web page or in an editor, without asking |
| `--session-file` | | | Write the absolute path of the session file to this file as soon as it's created, so another program can follow the transcript |
| `--fullscreen / --no-fullscreen` | `MIC2MD_FULLSCREEN` | on | Use the whole terminal while recording; `--no-fullscreen` shows a one-line status bar instead |
| `-t, --transcript` | | off | Also print the transcript to the terminal (in fullscreen: when recording stops, so it stays in the scrollback) |
| `--ollama-url` | `OLLAMA_HOST` | `http://localhost:11434` | Ollama server |
| `-o, --output-dir` | `MIC2MD_OUTPUT_DIR` | `~/Documents/mic2md` | Holds `index.md` and `transcripts/<type>/YYYY-MM/` |
| `-d, --device` | `MIC2MD_DEVICE` | system default | Microphone ID or name |
| `--vad` | `MIC2MD_VAD` | `silero` | Speech detection: `silero` (neural) or `energy` (loudness threshold) |
| `--beam-size` | `MIC2MD_BEAM_SIZE` | `5` | Beam search width for finished sentences; `1` = greedy (a bit faster) |
| `--silence-ms` | | `700` | Pause length that ends a sentence |
| `--threshold` | | auto | Fixed speech RMS threshold; implies `--vad energy` |
| `--list-devices` | | | List microphones and exit |
| `--version` | | | Show the version and exit |

### Saved settings

```bash
mic2md settings set language sv
mic2md settings set llm_model_ollama qwen3.5:27b
mic2md settings                                  # all of them, and where each comes from
```

They are saved in `~/.config/mic2md/settings.json` (or in `$XDG_CONFIG_HOME/mic2md/`, or
`$MIC2MD_CONFIG_DIR`) and used by every command and by `mic2md web`. An option goes before an environment variable, which goes before
a saved setting. A variable in your shell profile, such as `export MIC2MD_LANG=sv`, therefore still works, but
can't be changed in the web page.

If a saved `backend`, model or `ollama_url` sends text out of the computer, and you chose it in the web page or
by editing the file, the first command that would use it asks you. The web page can't change `ollama_url`.

| Setting | Same as | Values |
|---|---|---|
| `language` | `--lang` | `en`, `sv`. For recordings |
| `type` | `--type` | `meeting`, `thoughts`. An imported file that names its type keeps it |
| `whisper_model_en`, `whisper_model_sv` | `--model-size` | See Models |
| `device` | `--device` | A name is safer than an ID, which can change |
| `vad`, `threshold` | `--vad`, `--threshold` | A `threshold` implies `energy`, unless you give `--vad` |
| `silence_ms`, `beam_size` | the same | 100–10000, 1–20 |
| `calendar` | `--no-calendar` | `true`, `false` |
| `backend` | `--backend` | `ollama`, `claude`, `copilot` |
| `llm_model_ollama`, `llm_model_claude`, `llm_model_copilot` | `--llm` | The model to use with that backend |
| `ollama_url` | `--ollama-url` | |
| `keep_raw` | `--keep-raw` | `true`, `false` |
| `output_dir` | `--output-dir` | A whole path, from `/` or `~` |
| `ui_language` | | `sv`, `en`: the language of the web page |

### Your own summary

Write which sections you want in `templates/meeting.md` or `templates/thoughts.md` in the same folder. The
file replaces the built-in sections. Decisions and actions are always listed separately, and the rules
(the language, nothing invented) stay. Delete the file to get the built-in ones back.

### Models

| Language | Size | Download | Notes |
|---|---|---|---|
| en | `base.en` | ~60 MB | Very fast, lower accuracy |
| en | `small.en` | ~190 MB | Good balance on older machines |
| en | `medium.en` | ~540 MB | |
| en | `large-v3-turbo` *(default)* | ~570 MB | Best accuracy, fast with Metal |
| sv | `small` | ~175 MB | KB-Whisper |
| sv | `medium` | ~540 MB | KB-Whisper |
| sv | `large` *(default)* | ~1.1 GB | KB-Whisper, best Swedish accuracy |

Models are cached in `~/.cache/mic2md/models/` (or `$XDG_CACHE_HOME/mic2md/models/` if
`XDG_CACHE_HOME` is set). You can change this with `MIC2MD_CACHE_DIR`. The search index of `mic2md web` is in
`~/.cache/mic2md/search/` (or `$MIC2MD_CACHE_DIR/search/`). It holds the text of your sessions.

## Output file

```markdown
---
date: 2026-09-23T20:15:30+02:00
language: en
whisper_model: large-v3-turbo
meeting: Release planning
participants: Anna Berg, Erik Lund
tags: [release, login-bug, documentation]
tags_model: qwen3.5:9b
duration: 00:00:21
llm_model: qwen3.5:9b
---

# New Release Update

Today, I want to talk about the new release (00:00:00). There are two main tasks:

- Fix the login bug.
- Update the documentation.
```

If the LLM isn't reachable, or you pass `--no-llm`, the file contains the front matter, a
`# Transcript YYYY-MM-DD HH:MM` heading and the raw transcript, one timestamped line per
sentence (`[00:00:03] First we need to fix the login bug.`) and `(?)` after uncertain words. You can polish it later with
`mic2md polish FILE`.

After a successful polish those raw lines are in `<name>.raw.md` in the same folder, without front
matter or your typed notes. mic2md never changes that text once it exists. If a session that isn't
polished yet has a newer text than its original (you edited it, say), `polish` uses the session's
text and renames the old original to `<name>.raw.1.md`. Files polished before
this was added have no original.

`mic2md summarize` adds `summary_model:` to the front matter and puts the meeting notes
between `<!-- mic2md:summary -->` and `<!-- /mic2md:summary -->` right after it, followed by
a `---` line, the actions and decisions between `<!-- mic2md:actions -->` and
`<!-- /mic2md:actions -->`, another `---` and the transcript. The comment `mic2md:suggested` in that
list remembers what the LLM suggested; without it, a new run treats every line as yours. Imported files also get `source:` with the original path.

## How it works

```
Calendar ─▶ meeting + participants (front matter)
mic ─▶ 30 ms frames ─▶ Silero VAD ─┬─▶ in speech: fast pass on the buffer (~0.2 s) ─▶ grey partial line
                                   └─▶ pause ≥ 700 ms ─▶ final transcription ─▶ printed + appended to .md
Ctrl+C ─▶ flush last words ─▶ LLM polish (streamed) ─▶ LLM tags ─▶ polished .md (raw kept as .raw.md) ─▶ index.md
```

1. **Capture.** `sounddevice` records 16 kHz mono audio in 30 ms frames.
2. **Segmentation.** Silero VAD (through `pysilero-vad`, model included) gives a speech
   probability for every 32 ms, and a pause ends an utterance. Utterances longer than 25 s are
   split. With `--vad energy` the first half second calibrates the background noise level
   instead, and frames louder than about 3× that level count as speech.
3. **Transcription.** whisper.cpp (through `pywhispercpp`) transcribes each utterance. The
   meeting title, participants, glossary and previous sentence are passed as a prompt to keep
   names, terminology and punctuation consistent. The live partial line uses a quick pass that
   only encodes the audio so far (`audio_ctx`) instead of Whisper's full 30 s window; finished
   sentences get the full window and beam search (5 beams, `--beam-size`).
   Known Whisper hallucinations on silence, like "Thanks for watching", are filtered out.
4. **Polish.** The full transcript goes to the LLM once (Ollama `/api/chat`, `claude -p` or
   `copilot -p`), with instructions to fix errors and structure the text without adding,
   removing or translating content.
5. **Tags and index.** A second, quiet LLM call picks up to 8 topic tags, reusing the tags
   already in your notes where they fit. Then `index.md` is regenerated from every session's
   front matter.

## Limitations

- Partial text can change as more audio comes in. Only committed lines are saved.
- A long session (from 20 to 30 minutes with a local model) doesn't fit in the model at once. It is
  polished in parts that are joined, and summarized from notes of each part. That takes more calls,
  and a detail can get lost in the summary, but nothing is cut off. With 24 GB of memory or more the
  parts are twice as long, which uses a few GB extra while the model works.
- The LLM can occasionally rephrase more than you want. Compare with the original in
  `<name>.raw.md`.
- The calendar lookup only works on macOS. Elsewhere it's skipped with a warning and you're
  asked for the meeting instead.

## Stopping and problems while recording

Press **Ctrl+C** to stop recording. Press Ctrl+C again during polishing to skip it and keep
the raw transcript. Pressed again while the last words are transcribed, it only says how to give up
on them, for when Whisper hangs: Ctrl+C once more, at least 3 seconds later. What is on disk stays.
Closing the terminal or logging out while recording saves the text, without the LLM steps.

If Whisper fails on a sentence, the recording goes on and the text says
`[00:01:05] (not transcribed, 4 s)`; it is tried again at the end. A microphone that is unplugged is
opened again for about 10 seconds, and the time without sound is marked the same way. Only one mic2md can record at a time on a computer.

## Development

Source: <https://github.com/mcyrrer/mic2md>. See [CLAUDE.md](CLAUDE.md) for architecture
and conventions, and [docs/](docs/) for the tech stack, architecture, deployment, data flow,
testing and security write-ups. Run `make` to list shortcuts (`make check`, `make install`, …).

```bash
uv sync
uv run mic2md
uv run pytest
uv run ruff check . && uv run ruff format .
```

## License

[MIT](LICENSE). The font Figtree in the web UI has its own license, the
[SIL Open Font License](src/mic2md/server/static/fonts/OFL.txt).
