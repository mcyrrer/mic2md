# Testing

## Test types

The Python tests (`tests/`) take about four minutes, or two in three processes.
No microphone, downloaded Whisper model, or running Ollama instance is required.

- **`test_audio.py`** — `Segmenter` fed synthetic audio: numpy arrays of Gaussian noise
  generated with `np.random.default_rng` at chosen amplitudes (quiet frames vs. "speech"
  frames), used to test noise-floor calibration, utterance splitting on pauses, short-blip
  rejection, max-length forcing a split, and `flush()`.
- **`test_vad.py`** — same synthetic-frame approach against `SileroDetector`.
- **`test_transcriber.py`** — `clean_text()` hallucination stripping, vocabulary building,
  uncertain-word grouping from fake token/probability data; no real whisper.cpp model
  loaded.
- **`test_llm.py`** — Ollama calls (`polish`, `check`, `extract_tags`) are tested by
  monkeypatching `llm.httpx.stream`/`llm.httpx.get` to route through
  `httpx.MockTransport(handler)`, so responses (including streamed NDJSON chunks and HTTP
  error codes) are scripted in-process with no network or real Ollama server. The `claude`
  and `copilot` CLI backends are tested via a helper (`_fake_claude`) that writes a small
  Python script as an executable named `claude`/`copilot` into a `tmp_path` directory and
  prepends it to `PATH` via `monkeypatch.setenv`; the fake script echoes back
  `stream-json`/text output and logs what it was called with, so backend argument-building,
  streaming/parsing, and error handling are verified without invoking the real CLIs.
- **`test_cli.py`** — Typer app commands (`main`, `polish`, `summarize`, `tag`, `reindex`,
  `models`) exercised with fakes/monkeypatches for recording, transcription and LLM calls;
  largest file (429 lines), covers file naming, front matter, tagging, importing.
- **`test_engine.py`** — recordings with synthetic sound from a fake mic and a fake Whisper: stopping
  at every moment, Ctrl+C as a real signal, notes from several threads, and a mic, Whisper or disk
  that fails or comes back.
- **`test_pipeline.py`** — the whole LLM chain on real files with only `llm.chat` faked: failures,
  consent, cancelling, and files that are edited or deleted while the model works.
- **`test_longtext.py`** — texts longer than the model's window, against a fake Ollama that cuts off what
  doesn't fit like the real one, old and new versions.
- **`test_actions.py`**, **`test_server_actions.py`** — the list of actions: random edits as in Obsidian
  between re-runs, damaged blocks, hostile text, deadlines, and the API.
- **`test_locks.py`** — file locks between threads and between two real processes.
- **`test_writer.py`** — `SessionWriter` incremental append/finalize, `parse_document`,
  summary-block insertion/extraction, tag formatting/parsing — all against real temp files
  on disk (`tmp_path`), no external services.
- **`test_index.py`** — `index.md` generation from front matter across synthetic session
  files, `migrate_flat()` for legacy flat layouts.
- **`test_models.py`** — `models.REGISTRY`, and downloads from a fake server: cancelled, wrong checksum, already here.
- **`test_meetings.py`** — EventKit meeting lookup logic with fakes; no real Calendar access.
- **`test_web_static.py`** — the web UI's files: no inline code, nothing from the internet, and
  the tag cases in `tests/ui/normalize_cases.json` give what `llm.normalize_tag` returns.
- **`tests/ui/ui.test.js`** — not run by pytest. `node tests/ui/ui.test.js [name filter]` drives the
  web UI in Chromium with Playwright against `tests/ui/fake_server.py`, an in-memory stand-in for
  the API that uses the same security headers. `SHOTS=<folder>` saves screenshots.
- **`tests/ui/real.test.js`** — the same browser against the real server, engine and pipeline:
  `node tests/ui/real.test.js [name filter]`, `SHOTS=<folder>` saves a printed page as PDF. `tests/ui/real_server.py` starts them with the fakes in
  `tests/recording_fakes.py` (microphone, Whisper, an Ollama over HTTP) and takes orders on stdin, such as
  "say this sentence". Every test has a server of its own. `python tests/ui/real_server.py --demo` prints a
  sign-in link, to click around in a recording by hand.
- **`test_recordings.py`** — recording and jobs through a real server on a free port, with the same fakes:
  events, consent, failures, the job queue, a full disk, model downloads from a local server, and signals to a
  real process. **`test_server_parts.py`** — the event feed,
  consent and error texts on their own.
- **`test_search.py`** — the search index and `GET /api/search`: Swedish letters, hostile queries, hits,
  files changed by others, damaged, locked and unusable databases, building in the background, and
  what is left of deleted sessions. A fixture stops the threads.
- **`test_import_export.py`** — import, size limits and the three export formats. Word files are read back
  with python-docx, and their relationships and numbering are checked in the XML. Both files have
  time limits for hostile text of 2 MB; most of the time goes there.
- **`test_preferences.py`**, **`test_server_settings.py`** — saved settings: option, variable, file and default for every
  one, damaged files, changes at the same time, what is locked; templates, glossary, a new key and what is missing.
- **`test_server.py`**, **`test_server_process.py`**, **`test_settings.py`** — the web server through FastAPI's `TestClient`
  (access rules, hostile files and Markdown), the key file, and one test that starts the real command
  and talks to it over a socket.

Style: plain `pytest` functions (no test classes), `monkeypatch` and `tmp_path` fixtures,
small local helper functions (`_mock`, `_fake_claude`, `frames`, `run`) rather than shared
fixtures. `conftest.py` only points `MIC2MD_CONFIG_DIR` to a temporary folder.

## Test runner

[pytest](https://docs.pytest.org/), configured in `pyproject.toml`:

```toml
[dependency-groups]
dev = ["pytest>=8", "ruff>=0.6"]

[tool.pytest.ini_options]
testpaths = ["tests"]
```

Run with:

```bash
uv run pytest        # all tests
make test             # same, via Makefile
```

Not needed to run the suite: a microphone/audio device, a downloaded whisper.cpp/ggml
model, a running Ollama server, or the real `claude`/`copilot` CLIs — everything is faked
or synthesized in-process, so `pytest` also works headless and offline.

## Linting / static analysis

[Ruff](https://docs.ruff.rs/) does both linting and formatting; no separate formatter
(e.g. Black) is used. Config in `pyproject.toml`:

```toml
[tool.ruff]
line-length = 100
target-version = "py311"

[tool.ruff.lint]
select = ["E", "F", "I", "B", "UP", "SIM"]
```

Rule groups: `E` (pycodestyle errors), `F` (Pyflakes), `I` (isort import ordering), `B`
(flake8-bugbear), `UP` (pyupgrade), `SIM` (flake8-simplify).

Run with:

```bash
uv run ruff check .              # lint
uv run ruff format .             # auto-format
make lint                        # ruff check . && ruff format --check .
make format                      # ruff format . && ruff check --fix .
```

## Type checking

No type checker (mypy, pyright, pyrefly, etc.) is configured anywhere in the repo — not in
`pyproject.toml`, the `dev` dependency group, the Makefile, or as a pre-commit hook. The
codebase uses type hints throughout (per CLAUDE.md conventions, with
`from __future__ import annotations`), but nothing currently enforces them statically.

## CI

`.github/workflows/tests.yml` runs on every pull request and on `main`:

- **check**: ruff and pytest on Python 3.11 and 3.13.
- **ui**: `ui.test.js` and `real.test.js`, each in a job of its own, in the Chromium that belongs to the Playwright in
  `tests/ui/package-lock.json`. To change the version, edit `tests/ui/package.json` and run
  `npm install --package-lock-only` in `tests/ui`. For the same setup on your computer: `npm ci` and
  `npx playwright install chromium` there. Nothing is uploaded: no traces, videos or screenshots.

`uv-lock.yml` checks that `uv.lock` only points at pypi.org.

pytest shows one warning, about `httpx` in Starlette's `TestClient`. It wants the package `httpx2`, which
nothing else here needs and isn't in `uv.lock`. The warning is harmless until Starlette drops `httpx`; then add
`httpx2` to the `dev` group.

In a script, don't start pytest with `&` or `nohup`: it then ignores SIGINT or SIGHUP, and the tests that press
Ctrl+C or close the terminal fail or hang.

## Manual / end-to-end testing notes

There's no automated e2e test harness (no audio hardware, model, or Ollama server in CI),
but CLAUDE.md's Gotchas section documents manual recipes for exercising the real pipeline:

- **Generate synthetic speech and feed it through the real pipeline**:
  ```bash
  say -o x.aiff "…"
  sox x.aiff -r 16000 -c 1 -b 16 x.wav
  ```
  then feed the resulting WAV's frames to a `RecordingEngine` through a fake `mic_factory` —
  this exercises the real `Segmenter`/`Transcriber`/`SessionWriter` path without a live
  microphone or a human talking.
- **Quick manual smoke run** with a small model and no LLM pass, to sanity-check recording
  and transcription without waiting on Ollama:
  ```bash
  uv run mic2md --no-llm -m base.en
  ```
  (also available as `make run-quick`).
- **Ctrl+C handling**: when testing interrupt behavior from a non-interactive shell,
  background processes inherit `SIGINT` as ignored, so restore default handling first, e.g.:
  ```bash
  perl -e '$SIG{INT}="DEFAULT"; exec @ARGV' mic2md …
  ```
- Full manual runs (`uv run mic2md`, `make run`) exercise the real mic, whisper.cpp model,
  and Ollama end-to-end but are inherently interactive/non-reproducible, which is why they
  aren't part of the automated suite.
