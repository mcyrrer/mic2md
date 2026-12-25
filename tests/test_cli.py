import pytest
from conftest import save_polished

from mic2md.cli import _normalize_participants


def test_normalize_participants():
    assert _normalize_participants(" Ada ,Bob,, Carl ") == "Ada, Bob, Carl"
    assert _normalize_participants("") == ""


def _sessions(out):
    """Session files under transcripts/, without the kept originals (`.raw.md`)."""
    return [p for p in (out / "transcripts").rglob("*.md") if not p.name.endswith(".raw.md")]


def test_line_streamer_prints_whole_lines_and_counts_characters(monkeypatch):
    from mic2md import cli

    printed = []
    monkeypatch.setattr(cli.console, "print", lambda line, **kw: printed.append(line))
    stream = cli.LineStreamer()
    for token in ["## Ti", "tle\n", "\nBo", "dy"]:
        stream(token)
    assert printed == ["## Title", ""]
    stream.flush()
    assert printed == ["## Title", "", "Body"]


def _fake_llm(monkeypatch, text, tags=("shipping", "release-planning")):
    """Stand-in for the model: ``text`` for polish and summary, ``tags`` for tagging; None fails.

    Returns the calls: (step, transcript, the other arguments)."""
    from mic2md import actions, llm

    calls = []

    def answer(step, value):
        def fake(transcript, **kwargs):
            calls.append((step, transcript, kwargs))
            if value is None:
                raise llm.LLMError("no answer")
            return value

        return fake

    monkeypatch.setattr(llm, "check", lambda *a, **k: None)
    monkeypatch.setattr(llm, "polish", answer("polish", text))
    monkeypatch.setattr(llm, "summarize", answer("summary", text))
    monkeypatch.setattr(llm, "extract_tags", answer("tags", tags and list(tags)))
    monkeypatch.setattr(actions, "suggest", lambda *a, **k: [])
    return calls


def test_summarize_imports_external_file(tmp_path, monkeypatch):
    from typer.testing import CliRunner

    from mic2md import cli

    ext = tmp_path / "elsewhere" / "notes.md"
    ext.parent.mkdir()
    ext.write_text("---\nmeeting: From file\n---\n\nWe agreed to ship on Friday.\n")
    out = tmp_path / "out"
    _fake_llm(monkeypatch, "## Executive summary\n\nShip Friday.")

    result = CliRunner().invoke(cli.app, ["summarize", str(ext), "-o", str(out)], input="")

    assert result.exit_code == 0, result.output
    (imported,) = (out / "transcripts").rglob("*.md")
    text = imported.read_text()
    assert "meeting: From file" in text
    assert f"source: {ext.resolve()}" in text
    assert text.index("Ship Friday.") < text.index("We agreed to ship on Friday.")
    assert ext.read_text().startswith("---\nmeeting: From file")  # original untouched
    assert "tags: [shipping, release-planning]" in text
    index_text = (out / "index.md").read_text()
    assert "From file" in index_text and "`release-planning`" in index_text


def test_summarize_shows_the_actions_after_the_summary(tmp_path, monkeypatch):
    from typer.testing import CliRunner

    from mic2md import actions, cli

    f = tmp_path / "transcripts" / "meeting" / "2026-09" / "2026-09-23T10-00-00.md"
    f.parent.mkdir(parents=True)
    f.write_text("---\nlanguage: en\n---\n\n# T\n\nBody.\n")
    calls = _fake_llm(monkeypatch, "## S")
    monkeypatch.setattr(actions, "suggest", lambda *a, **k: [actions.Item("action", "Do it", " ")])
    result = CliRunner().invoke(cli.app, ["summarize", str(f), "-o", str(tmp_path)], input="")
    assert result.exit_code == 0, result.output
    assert result.stdout == "## S\n\n## Actions\n\n- [ ] Do it\n"
    assert "Actions: 1 · Decisions: 0" in result.stderr
    assert [step for step, *_ in calls] == ["tags", "summary"]
    assert calls[-1][2]["actions_listed"]


def test_summarize_does_not_import_files_already_in_output_dir(tmp_path, monkeypatch):
    from typer.testing import CliRunner

    from mic2md import cli

    f = tmp_path / "transcripts" / "2026-09" / "2026-09-23T10-00-00.md"
    f.parent.mkdir(parents=True)
    f.write_text("---\nlanguage: en\n---\n\n# T\n\nBody.\n")
    _fake_llm(monkeypatch, "## S")

    result = CliRunner().invoke(cli.app, ["summarize", str(f), "-o", str(tmp_path)], input="")

    assert result.exit_code == 0, result.output
    assert list((tmp_path / "transcripts").rglob("*.md")) == [f]
    assert "## S" in f.read_text()


def test_polish_imports_external_file(tmp_path, monkeypatch):
    from typer.testing import CliRunner

    from mic2md import cli

    ext = tmp_path / "elsewhere" / "notes.md"
    ext.parent.mkdir()
    ext.write_text("---\nmeeting: From file\n---\n\num we ship friday\n")
    out = tmp_path / "out"
    _fake_llm(monkeypatch, "# Shipping\n\nWe ship on Friday.")

    result = CliRunner().invoke(cli.app, ["polish", str(ext), "-o", str(out)], input="")

    assert result.exit_code == 0, result.output
    (imported,) = _sessions(out)
    text = imported.read_text()
    assert "meeting: From file" in text
    assert f"source: {ext.resolve()}" in text
    assert "We ship on Friday." in text and "um we ship friday" not in text
    assert "tags: [shipping, release-planning]" in text
    assert ext.read_text() == "---\nmeeting: From file\n---\n\num we ship friday\n"
    assert "From file" in (out / "index.md").read_text()


def test_polish_does_not_import_files_already_in_output_dir(tmp_path, monkeypatch):
    from typer.testing import CliRunner

    from mic2md import cli

    f = tmp_path / "transcripts" / "2026-09" / "2026-09-23T10-00-00.md"
    f.parent.mkdir(parents=True)
    f.write_text("---\nlanguage: en\n---\n\n# Transcript 2026-09-23 10:00\n\nbody\n")
    _fake_llm(monkeypatch, "# T\n\nBody.")

    result = CliRunner().invoke(cli.app, ["polish", str(f), "-o", str(tmp_path)], input="")

    assert result.exit_code == 0, result.output
    assert _sessions(tmp_path) == [f]
    assert "Body." in f.read_text()


def test_summarize_without_file_records_polishes_then_summarizes(tmp_path, monkeypatch):
    from datetime import datetime

    from typer.testing import CliRunner

    from mic2md import cli

    seen = {}

    def fake_record(
        opts, backend, llm_model, ollama_url, output_dir, terms=None, tag=True, stack=None
    ):
        seen.update(opts=opts, tag=tag, output_dir=output_dir, terms=terms)
        writer = cli.SessionWriter(output_dir, datetime(2026, 9, 23, 10), opts.lang.value, "m")
        writer.append("um we ship friday")
        save_polished(writer, "# Shipping\n\nWe ship on Friday.", "qwen", datetime(2026, 9, 23, 11))
        return writer, "# Shipping\n\nWe ship on Friday."

    monkeypatch.setattr(cli, "_record", fake_record)
    _fake_llm(monkeypatch, "## Executive summary\n\nShip Friday.")
    args = ["-m", "small", "--no-calendar", "summarize", "-l", "sv", "-o", str(tmp_path)]
    monkeypatch.delenv("MIC2MD_BEAM_SIZE", raising=False)

    result = CliRunner().invoke(cli.app, args, input="")

    assert result.exit_code == 0, result.output
    assert seen["tag"] is False  # tags come from the summarize pass
    assert seen["terms"] == []  # no glossary.txt in the output folder
    assert seen["opts"].model_size == "small" and seen["opts"].no_calendar
    assert seen["opts"].lang == cli.Lang.sv
    assert seen["opts"].beam_size == 5 and seen["opts"].vad == cli.Vad.silero
    (session,) = _sessions(tmp_path)
    text = session.read_text()
    assert text.index("Ship Friday.") < text.index("We ship on Friday.")
    assert "tags: [shipping, release-planning]" in text


def test_summarize_without_file_rejects_no_llm(tmp_path, monkeypatch):
    from typer.testing import CliRunner

    from mic2md import cli

    monkeypatch.setattr(cli, "_record", lambda *a, **k: pytest.fail("should not record"))
    result = CliRunner().invoke(cli.app, ["--no-llm", "summarize", "-o", str(tmp_path)])
    assert result.exit_code == 2


def test_short_names_run_polish_and_summarize(tmp_path, monkeypatch):
    from typer.testing import CliRunner

    from mic2md import cli

    f = tmp_path / "transcripts" / "2026-09" / "2026-09-23T10-00-00.md"
    f.parent.mkdir(parents=True)
    f.write_text("---\nlanguage: en\n---\n\n# Transcript 2026-09-23 10:00\n\nbody\n")
    _fake_llm(monkeypatch, "# T\n\nPolished.")
    assert CliRunner().invoke(cli.app, ["p", str(f), "-o", str(tmp_path)]).exit_code == 0
    assert "Polished." in f.read_text()

    _fake_llm(monkeypatch, "## Summary here")
    assert CliRunner().invoke(cli.app, ["s", str(f), "-o", str(tmp_path)]).exit_code == 0
    assert "## Summary here" in f.read_text()


def _capture_summarize(tmp_path, monkeypatch):
    """Session file in tmp_path plus a fake model that records its backend and name."""
    from mic2md import cli

    f = tmp_path / "transcripts" / "2026-09" / "2026-09-23T10-00-00.md"
    f.parent.mkdir(parents=True)
    f.write_text("---\nlanguage: en\n---\n\n# T\n\nBody.\n")
    calls = _fake_llm(monkeypatch, "## S", ["q4-budget"])
    return cli, f, lambda: (calls[-2][2]["backend"], calls[-2][2]["model"])


def test_options_before_subcommand_are_used(tmp_path, monkeypatch):
    from typer.testing import CliRunner

    cli, f, seen = _capture_summarize(tmp_path, monkeypatch)
    args = ["--backend", "claude", "--llm", "opus", "-o", str(tmp_path), "summarize", str(f)]
    result = CliRunner().invoke(cli.app, args, input="")
    assert result.exit_code == 0, result.output
    assert seen() == ("claude", "opus")
    assert "summary_model: opus (claude -p)" in f.read_text()


def test_option_after_subcommand_wins_and_env_loses_to_command_line(tmp_path, monkeypatch):
    from typer.testing import CliRunner

    cli, f, seen = _capture_summarize(tmp_path, monkeypatch)
    monkeypatch.setenv("MIC2MD_BACKEND", "copilot")
    args = ["-b", "claude", "summarize", str(f), "-o", str(tmp_path)]
    assert CliRunner().invoke(cli.app, args, input="").exit_code == 0
    assert seen()[0] == "claude"

    args = ["-b", "claude", "summarize", str(f), "-o", str(tmp_path), "-b", "ollama"]
    assert CliRunner().invoke(cli.app, args, input="").exit_code == 0
    assert seen()[0] == "ollama"

    args = ["summarize", str(f), "-o", str(tmp_path)]
    assert CliRunner().invoke(cli.app, args, input="").exit_code == 0
    assert seen()[0] == "copilot"


def test_tag_command_tags_untagged_sessions_and_keeps_body(tmp_path, monkeypatch):
    from typer.testing import CliRunner

    from mic2md import cli

    month = tmp_path / "transcripts" / "2026-09"
    month.mkdir(parents=True)
    untagged = month / "2026-09-23T10-00-00.md"
    body = "<!-- mic2md:summary -->\n## S\n<!-- /mic2md:summary -->\n\n---\n\n# T\n\nBody.\n"
    untagged.write_text("---\nlanguage: en\nmeeting: M\n---\n\n" + body)
    tagged = month / "2026-09-24T10-00-00.md"
    tagged.write_text("---\nlanguage: en\ntags: [old]\n---\n\n# X\n")
    calls = _fake_llm(monkeypatch, None, ["q4-budget", "hiring"])
    result = CliRunner().invoke(cli.app, ["tag", "--all", "-o", str(tmp_path)])

    assert result.exit_code == 0, result.output
    assert [c[0] for c in calls] == ["tags"]  # the already-tagged file is skipped
    assert untagged.read_text() == (
        "---\nlanguage: en\nmeeting: M\ntags: [q4-budget, hiring]\ntags_model: qwen3.5:9b\n---\n\n"
        + body
    )
    assert "tags: [old]" in tagged.read_text()
    assert "`q4-budget` `hiring`" in (tmp_path / "index.md").read_text()


def test_glossary_file_in_output_dir_reaches_polish_prompt(tmp_path, monkeypatch):
    from typer.testing import CliRunner

    from mic2md import cli

    (tmp_path / "glossary.txt").write_text("# products\nKBLab\n\nmic2md\nKBLab\n")
    f = tmp_path / "transcripts" / "2026-09" / "2026-09-23T10-00-00.md"
    f.parent.mkdir(parents=True)
    f.write_text("---\nlanguage: en\nparticipants: Ada Lovelace\n---\n\n# Transcript x\n\nbody\n")
    prompts = []
    monkeypatch.setattr(cli.llm, "check", lambda *a, **k: None)
    monkeypatch.setattr(cli.llm, "chat", lambda messages, *a: prompts.append(messages) or "# T")
    result = CliRunner().invoke(cli.app, ["polish", str(f), "-o", str(tmp_path)])

    assert result.exit_code == 0, result.output
    system = prompts[0][0]["content"]
    assert (
        "exactly like this when they occur (the speech recognizer may have misheard them): "
        "Ada Lovelace, KBLab, mic2md." in system
    )


def test_glossary_option_overrides_default_file(tmp_path):
    from mic2md import cli

    (tmp_path / "glossary.txt").write_text("Default\n")
    other = tmp_path / "other.txt"
    other.write_text("Other\n")
    assert cli._glossary_terms(None, tmp_path) == ["Default"]
    assert cli._glossary_terms(other, tmp_path) == ["Other"]
    assert cli._glossary_terms(None, tmp_path / "missing") == []


def _recording_screen(tmp_path, *, tty=False, **options):
    """A RecordingScreen whose recording has begun, without a mic or a model. Events go to
    ``on_event`` by hand."""
    from datetime import datetime

    from mic2md import cli

    opts = cli.RecordOptions(fullscreen=tty, **options)
    config = cli.RecordingConfig(model_name="m")
    screen = cli.RecordingScreen(opts, config, tmp_path, stack=cli.ExitStack())
    screen.engine.writer = cli.SessionWriter(tmp_path, datetime(2026, 10, 1, 10), "en", "m")
    screen.engine._open = True
    screen.view = cli.LiveView("en", "m", fullscreen=tty)
    return screen


def test_a_sentence_reaches_the_view_with_uncertain_words_underlined(tmp_path, monkeypatch):
    from mic2md import cli, engine

    printed = []
    monkeypatch.setattr(cli.console, "print", lambda obj, **k: printed.append(obj))
    for show in (True, False):
        printed.clear()
        screen = _recording_screen(tmp_path, show_transcript=show)
        screen.on_event(engine.Partial("We touch"))
        assert screen.view.partial == "We touch"
        screen.on_event(engine.Line(1, 1.0, "We touch Okta.", ("Okta",)))
        screen.on_event(engine.Partial(""))
        ((at, line, _),) = screen.view.lines
        assert (at, line.plain, screen.view.unsure) == (1.0, "We touch Okta.", 1)
        assert any("underline" in str(span.style) for span in line.spans)
        assert printed == ([line] if show else [])  # only with --transcript


def test_level_and_busy_reach_the_view(tmp_path):
    from mic2md import engine

    screen = _recording_screen(tmp_path)
    screen.on_event(engine.Level(0.5, True, calibrated=True))
    screen.on_event(engine.Busy(True))
    assert (screen.view.level, screen.view.speaking) == (0.5, True)
    assert screen.view.calibrated and screen.view.busy


def test_polish_prompt_explains_uncertain_marker():
    from mic2md import llm

    assert "`(?)` right after a word" in llm.build_messages("x", "en")[0]["content"]


def _frames(seconds, amplitude):
    import numpy as np

    from mic2md.audio import FRAME_SAMPLES

    count = round(seconds * 1000 / 30)
    rng = np.random.default_rng(0)
    return [rng.normal(0, amplitude, FRAME_SAMPLES).astype(np.float32) for _ in range(count)]


def _fake_recording(tmp_path, monkeypatch, *, frames=None, when_heard=None, text="We ship."):
    """Everything real but the mic, Whisper and the calendar. ``when_heard`` (default: Ctrl+C) runs
    while the first sentence is transcribed. Returns the fake transcriber."""
    import os
    import queue
    import signal

    from mic2md import cli, meetings
    from mic2md import transcriber as transcriber_module

    class FakeTranscriber:
        last_uncertain: set[str] = set()
        vocabulary = ""
        closed = False
        calls = 0

        def __init__(self, *args, **kwargs):
            seen.append(self)

        def transcribe(self, audio, prompt=None, partial=False):
            if partial:
                return "We"
            self.calls += 1
            if self.calls == 1:
                (when_heard or (lambda: os.kill(os.getpid(), signal.SIGINT)))()
            return text

        def close(self):
            self.closed = True

    class FakeMic:
        def __init__(self, device=None):
            self.frames = queue.Queue()

        def __enter__(self):
            quiet, loud = _frames(0.9, 0.0001), _frames(1.0, 0.1)
            for frame in frames if frames is not None else [*loud, *quiet, *loud]:
                self.frames.put(frame)
            return self

        def __exit__(self, *exc):
            pass

    seen = []
    monkeypatch.setattr(transcriber_module, "Transcriber", FakeTranscriber)
    monkeypatch.setattr(cli, "MicStream", FakeMic)
    monkeypatch.setattr(meetings, "current_meetings", lambda: [])
    for name in ("TYPE", "MEETING", "PARTICIPANTS"):
        monkeypatch.delenv(f"MIC2MD_{name}", raising=False)
    (tmp_path / "m.bin").write_bytes(b"")
    return seen


def _fake_args(tmp_path, out, *extra):
    model = ["--model-path", tmp_path / "m.bin", "--threshold", "0.01", "--no-calendar"]
    return [*model, *extra, "-o", out]


def test_ctrl_c_while_a_sentence_is_transcribed_loses_nothing(tmp_path, monkeypatch, capfd):
    import signal

    seen = _fake_recording(tmp_path, monkeypatch)
    _fake_llm(monkeypatch, "# T\n\nText.")
    result = _invoke(*_fake_args(tmp_path, tmp_path / "out"))

    assert result.exit_code == 0, result.output
    from mic2md.writer import read_raw

    # Both sentences: the one being transcribed, and the one still being spoken.
    raw = read_raw(_only_session(tmp_path / "out"))
    assert raw == "[00:00:00] We ship.\n\n[00:00:01] We ship."
    assert seen[0].calls == 2 and seen[0].closed
    assert signal.getsignal(signal.SIGINT) is signal.default_int_handler
    lines = result.output.splitlines()
    assert lines[0].startswith("Saving to ") and "● Listening" in result.output
    assert any(line.startswith("✔ Saved") for line in lines)


@pytest.mark.parametrize("show", [False, True])
def test_fullscreen_prints_the_transcript_afterwards_only_with_flag(tmp_path, monkeypatch, show):
    from contextlib import ExitStack

    from mic2md import cli

    _fake_recording(tmp_path, monkeypatch)
    printed, live = [], []

    class FakeLive:
        def __init__(self, view, **kwargs):
            live.append(kwargs)

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            live.append("closed")

    monkeypatch.setattr(cli, "Live", FakeLive)
    monkeypatch.setattr(cli.console, "_force_terminal", True)
    monkeypatch.setattr(
        cli.console, "print", lambda obj="", **k: printed.append((len(live), str(obj)))
    )
    opts = cli.RecordOptions(
        model_path=tmp_path / "m.bin",
        threshold=0.01,
        no_calendar=True,
        no_llm=True,
        show_transcript=show,
    )
    with ExitStack() as stack:
        cli._record(opts, cli.Backend.ollama, "m", "u", tmp_path / "o", stack=stack)
        assert live[0]["screen"] is True and len(live) == 1  # still up for the LLM steps
        view = cli._screen.view
    assert [t.plain for _, t, _ in view.lines] == ["We ship.", "We ship."] and view.stage == ""
    assert not any(n == 1 for n, _ in printed)  # nothing prints while the screen is up
    assert [t for _, t in printed].count("We ship.") == (2 if show else 0)


def test_note_open_at_ctrl_c_is_kept(tmp_path, monkeypatch):
    from mic2md import cli
    from mic2md.writer import extract_notes

    pressed = [list("nun")]
    monkeypatch.setattr(cli.keys.KeyReader, "read", lambda self: pressed.pop() if pressed else [])
    _fake_recording(tmp_path, monkeypatch)
    _fake_llm(monkeypatch, "# T\n\nText.")
    result = _invoke(*_fake_args(tmp_path, tmp_path / "out", "--no-fullscreen"))
    assert result.exit_code == 0, result.output
    assert extract_notes(_only_session(tmp_path / "out").read_text()) == ["[00:00:00] un"]


def test_nothing_said(tmp_path, monkeypatch):
    import os
    import signal

    from mic2md import cli

    ticks = []

    def read(self):
        ticks.append(1)
        if len(ticks) == 3:
            os.kill(os.getpid(), signal.SIGINT)
        return []

    monkeypatch.setattr(cli.keys.KeyReader, "read", read)
    _fake_recording(tmp_path, monkeypatch, frames=_frames(0.5, 0.0001))
    monkeypatch.setattr(cli.llm, "check", lambda *a, **k: None)
    result = _invoke(*_fake_args(tmp_path, tmp_path / "out"))
    assert result.exit_code == 0 and "No speech detected" in result.output
    assert _sessions(tmp_path / "out") == []


def test_mic_that_cannot_be_opened(tmp_path, monkeypatch):
    from mic2md import cli

    class NoMic:
        def __init__(self, device=None):
            self.device = device

        def __enter__(self):
            raise RuntimeError(f"No input device {self.device!r} [x]")

        def __exit__(self, *exc):
            pass

    seen = _fake_recording(tmp_path, monkeypatch)
    monkeypatch.setattr(cli, "MicStream", NoMic)
    _fake_llm(monkeypatch, "# T")
    result = _invoke(*_fake_args(tmp_path, tmp_path / "out", "-d", "7"))
    assert result.exit_code == 1 and "Microphone error: No input device 7 [x]" in result.output
    assert seen[0].closed and not (tmp_path / "out").exists()


def test_whisper_that_breaks_while_recording_keeps_the_text(tmp_path, monkeypatch):
    from mic2md import transcriber

    quiet, loud = _frames(0.9, 0.0001), _frames(1.0, 0.1)
    _fake_recording(tmp_path, monkeypatch, frames=4 * [*loud, *quiet])

    def transcribe(self, audio, prompt=None, partial=False):
        self.calls += not partial
        if self.calls > 1:
            raise RuntimeError("out of memory")
        return "We ship."

    monkeypatch.setattr(transcriber.Transcriber, "transcribe", transcribe)
    calls = _fake_llm(monkeypatch, "# T")
    out = tmp_path / "out"
    result = _invoke(*_fake_args(tmp_path, out))
    assert result.exit_code == 1 and "Whisper failed: out of memory" in result.output
    f = _only_session(out)
    assert "3 sentences could not be transcribed" in result.output
    assert f.read_text().count("(not transcribed, 2 s)") == 3
    assert "[00:00:00] We ship." in f.read_text() and str(f) in result.output.replace("\n", "")
    assert calls == [] and f.stem in (out / "index.md").read_text()


@pytest.fixture
def end_signals():
    """As in a program started from a shell, whatever the tests were started from."""
    import signal

    before = {s: signal.signal(s, signal.SIG_DFL) for s in (signal.SIGTERM, signal.SIGHUP)}
    yield
    assert all(signal.getsignal(s) is signal.SIG_DFL for s in before)
    for signum, handler in before.items():
        signal.signal(signum, handler)


@pytest.mark.parametrize("name", ["SIGTERM", "SIGHUP"])
def test_logout_while_recording_saves_without_a_model(tmp_path, monkeypatch, end_signals, name):
    import os
    import signal

    signum = getattr(signal, name)
    _fake_recording(tmp_path, monkeypatch, when_heard=lambda: os.kill(os.getpid(), signum))
    calls = _fake_llm(monkeypatch, "# T")
    from mic2md.writer import parse_document

    out = tmp_path / "out"
    result = _invoke(*_fake_args(tmp_path, out))
    assert result.exit_code == 128 + signum and calls == []
    f = _only_session(out)
    assert parse_document(f.read_text())[1] == "[00:00:00] We ship.\n\n[00:00:01] We ship."
    assert "duration" in _meta(f) and f.stem in (out / "index.md").read_text()


def test_kill_while_the_model_loads(tmp_path, monkeypatch, end_signals):
    import os
    import signal

    from mic2md import transcriber

    _fake_recording(tmp_path, monkeypatch)
    _fake_llm(monkeypatch, "# T")
    kill = lambda *a, **k: os.kill(os.getpid(), signal.SIGTERM)  # noqa: E731
    monkeypatch.setattr(transcriber, "Transcriber", kill)
    result = _invoke(*_fake_args(tmp_path, tmp_path / "out"))
    assert result.exit_code == 143 and not (tmp_path / "out").exists()


@pytest.mark.parametrize("command", ["polish", "summarize", "tag"])
def test_kill_during_an_llm_step_ends_the_model_and_notes_what_is_missing(
    tmp_path, monkeypatch, end_signals, command
):
    import os

    log, exe = tmp_path / "log", tmp_path / "bin" / "claude"
    exe.parent.mkdir()
    exe.write_text(
        "#!/usr/bin/env python3\n"
        "import os, signal, time\n"
        f"open({str(log)!r}, 'a').write(f'{{os.getpid()}} {{os.getcwd()}}\\n')\n"
        "os.kill(os.getppid(), signal.SIGTERM)\n"
        "time.sleep(60)\n"
    )
    exe.chmod(0o755)
    monkeypatch.setenv("PATH", f"{exe.parent}:{os.environ['PATH']}")
    f = _raw_session(tmp_path / "out")
    _raw_session(tmp_path / "out", name="2026-09-24T10-00-00.md")
    before = _body(f)
    what = ["--all"] if command == "tag" else [f]
    result = _invoke(command, *what, "-o", tmp_path / "out", "-b", "claude")
    assert result.exit_code == 143, result.output
    (run,) = log.read_text().splitlines()  # no other step or session after it
    pid, cwd = run.split()
    with pytest.raises(ProcessLookupError):
        os.kill(int(pid), 0)
    assert not os.path.exists(cwd) and _body(f) == before
    sessions = (tmp_path / "out").rglob("*T10-00-00.md")
    step = {"summarize": "summary", "tag": "tags"}.get(command, command)
    (failed,) = [_meta(s)["failed"] for s in sessions if "failed" in _meta(s)]
    assert step in failed.split(", ")


HANGING = """
import ctypes, signal, sys, time
from pathlib import Path
import numpy as np, queue
from mic2md import cli, transcriber

libc = ctypes.CDLL(None)
mutex = ctypes.create_string_buffer(256)
libc.pthread_mutex_init(mutex, None)

class Whisper:
    last_uncertain, vocabulary, calls = set(), "", 0
    def __init__(self, *a, **k): pass
    def transcribe(self, audio, prompt=None, partial=False):
        if partial: return ""
        self.calls += 1
        if self.calls == 1: return "We ship."
        libc.pthread_mutex_lock(mutex)
        print("HANGS", file=sys.stderr, flush=True)
        libc.pthread_mutex_lock(mutex)  # for ever, in C, as a GPU driver could
    def close(self): pass

class Mic:
    def __init__(self, device=None): self.frames = queue.Queue()
    def __enter__(self):
        rng = np.random.default_rng(0)
        for level in 2 * [*30 * [0.1], *30 * [0.0001]]:
            self.frames.put(rng.normal(0, level, 480).astype(np.float32))
        return self
    def __exit__(self, *exc): pass

transcriber.Transcriber, cli.MicStream = Whisper, Mic
cli._CtrlCWatch.AFTER_S, cli._CtrlCWatch.PAUSE_S = 1.5, 0.5
cli.app()
"""


def test_second_kill_gives_up_on_a_hanging_whisper(tmp_path):
    import signal
    import subprocess
    import sys
    import time

    (tmp_path / "m.bin").write_bytes(b"")
    args = _fake_args(tmp_path, tmp_path / "out", "--no-fullscreen")
    code = "import signal; signal.signal(signal.SIGTERM, signal.SIG_DFL)\n" + HANGING
    with subprocess.Popen(
        [sys.executable, "-c", code, *map(str, args)], stderr=subprocess.PIPE, text=True
    ) as proc:
        try:
            while "HANGS" not in proc.stderr.readline():
                pass
            for _ in range(2):
                proc.send_signal(signal.SIGTERM)
                time.sleep(0.4)
            assert proc.poll() is None
            time.sleep(1.3)
            proc.send_signal(signal.SIGTERM)
            assert "Gave up" in proc.stderr.read() and proc.wait(20) == 143
        finally:
            proc.kill()


@pytest.mark.parametrize("moment", ["before the model", "after the last step"])
def test_no_gap_between_the_steps_where_a_kill_is_not_handled(
    tmp_path, monkeypatch, end_signals, moment
):
    import os
    import signal

    from mic2md import cli

    _fake_recording(tmp_path, monkeypatch)
    calls = _fake_llm(monkeypatch, "# T")
    name = "_say_missing" if moment == "before the model" else "_say_index"
    real = getattr(cli, name)

    def kill(*args):
        os.kill(os.getpid(), signal.SIGTERM)
        real(*args)

    monkeypatch.setattr(cli, name, kill)
    result = _invoke(*_fake_args(tmp_path, tmp_path / "out"))
    assert result.exit_code == 143
    f = _only_session(tmp_path / "out")
    if moment == "before the model":
        assert calls == [] and "We ship." in f.read_text()
        assert "polish" in _meta(f)["failed"]


def test_ctrl_c_after_the_message_gives_up_on_a_hanging_whisper(tmp_path):
    import signal
    import subprocess
    import sys
    import time

    out = tmp_path / "out"
    (tmp_path / "m.bin").write_bytes(b"")
    args = _fake_args(tmp_path, out, "--ollama-url", "http://127.0.0.1:9")
    with subprocess.Popen(
        [sys.executable, "-c", HANGING, *map(str, args)], stderr=subprocess.PIPE, text=True
    ) as proc:
        try:
            text = ""
            while "HANGS" not in text:
                text += proc.stderr.readline()
            for _ in range(2):  # a signal that is still waiting swallows the next one
                proc.send_signal(signal.SIGINT)
                time.sleep(0.3)
            while "gives up" not in text:
                text += proc.stderr.readline()
            for _ in range(20):  # impatient, or a key that is held down: no answer to the message
                proc.send_signal(signal.SIGINT)
                time.sleep(0.1)
            assert proc.poll() is None
            time.sleep(0.7)
            proc.send_signal(signal.SIGINT)
            text += proc.stderr.read()
            assert proc.wait(20) == 130
        finally:
            proc.kill()
    f = _only_session(out)
    assert "Gave up" in text and str(f) in text
    assert "[00:00:00] We ship." in f.read_text() and f.stem in (out / "index.md").read_text()


def test_a_file_that_is_no_longer_utf8_gives_a_message(tmp_path, monkeypatch):
    import os
    import signal

    out = tmp_path / "out"

    def spoil():
        (f,) = out.rglob("transcripts/**/*.md")
        f.write_bytes(f.read_bytes() + b"r\xe5\n\n")
        os.kill(os.getpid(), signal.SIGINT)

    _fake_recording(tmp_path, monkeypatch, when_heard=spoil)
    _fake_llm(monkeypatch, "# T")
    result = _invoke(*_fake_args(tmp_path, out))
    f = next(p for p in out.rglob("transcripts/**/*.md") if ".raw" not in p.name)
    assert result.exit_code == 1 and "UTF-8" in result.output
    assert b"r\xe5" in f.read_bytes() and f.read_bytes().count(b"We ship.") == 2
    for command in ("polish", "summarize", "tag"):
        again = _invoke(command, f, "-o", out)
        assert isinstance(again.exception, SystemExit) and "UTF-8" in again.output


def test_a_failed_polish_is_noted_for_a_retry(tmp_path, monkeypatch):
    from mic2md import cli

    _stub_recording(tmp_path, monkeypatch)

    def fail(*a, **k):
        raise cli.llm.LLMError("no answer")

    monkeypatch.setattr(cli.llm, "polish", fail)
    _invoke("--no-calendar", "-o", tmp_path / "out")
    assert "polish" in _meta(_only_session(tmp_path / "out"))["failed"]


def test_lines_that_never_reached_the_disk_are_printed(tmp_path, monkeypatch):
    """The terminal is then the only place they are in."""
    from mic2md import writer

    def full(*args, **kwargs):
        raise OSError(28, "No space left on device")

    def fill():
        monkeypatch.setattr(writer.SessionWriter, "_append_unsaved", full)
        monkeypatch.setattr(writer.SessionWriter, "finalize", full)
        os.kill(os.getpid(), signal.SIGINT)

    import os
    import signal

    _fake_recording(tmp_path, monkeypatch, when_heard=fill)
    _fake_llm(monkeypatch, "# T")
    result = _invoke(*_fake_args(tmp_path, tmp_path / "out"))
    assert result.exit_code == 1 and "No space left" in result.output
    _, _, lines = result.output.partition("not in the file:")
    assert "[00:00:00] We ship." in lines and "[00:00:01] We ship." in lines


def test_recording_twice_is_refused(tmp_path, monkeypatch):
    from mic2md.engine import recording_lock

    _fake_recording(tmp_path, monkeypatch)
    _fake_llm(monkeypatch, "# T")
    with recording_lock():
        result = _invoke(*_fake_args(tmp_path, tmp_path / "out"))
    assert result.exit_code == 1 and "already recording" in result.output
    assert not (tmp_path / "out").exists()


def test_ctrl_c_while_the_model_loads_aborts(tmp_path, monkeypatch):
    import os
    import signal

    from mic2md import transcriber

    _fake_recording(tmp_path, monkeypatch)
    _fake_llm(monkeypatch, "# T")

    def load(*a, **k):
        os.kill(os.getpid(), signal.SIGINT)

    monkeypatch.setattr(transcriber, "Transcriber", load)
    result = _invoke(*_fake_args(tmp_path, tmp_path / "out"))
    assert result.exit_code != 0 and not (tmp_path / "out").exists()


def test_the_meeting_is_asked_for_when_the_model_is_ready(tmp_path, monkeypatch):
    from mic2md import cli

    seen = _fake_recording(tmp_path, monkeypatch)
    _fake_llm(monkeypatch, "# T")

    def meta(opts):
        assert len(seen) == 1  # loaded
        return {"meeting": "Standup", "participants": "Ada"}

    monkeypatch.setattr(cli, "_session_meta", meta)
    result = _invoke(*_fake_args(tmp_path, tmp_path / "out"))
    assert result.exit_code == 0, result.output
    f = _only_session(tmp_path / "out")
    assert f.name.endswith("-standup.md") and _meta(f)["participants"] == "Ada"
    assert seen[0].vocabulary == "Meeting: Standup. Participants: Ada."


def _note_recorder(tmp_path, monkeypatch, show_transcript=False):
    from mic2md import cli

    printed = []
    monkeypatch.setattr(cli.console, "print", lambda obj, **k: printed.append(obj))
    return _recording_screen(tmp_path, show_transcript=show_transcript), printed


def test_typed_note_is_saved_on_enter(tmp_path, monkeypatch):
    from mic2md import keys
    from mic2md.engine import RecordingEngine

    rec, printed = _note_recorder(tmp_path, monkeypatch, show_transcript=True)
    monkeypatch.setattr(RecordingEngine, "elapsed", 75.0)
    rec.handle_keys(["x", "n"])  # keys before `n` are ignored
    assert rec.view.note == "" and rec.view.note_at == pytest.approx(75.0)
    rec.handle_keys(list("hej nn") + [keys.BACKSPACE, "å", keys.ENTER])
    assert rec.view.note is None
    assert rec.engine.writer.notes == ["[00:01:15] hej nå"]
    assert rec.view.notes == 1 and printed[0].plain == "✎ hej nå"


def test_m_toggles_matrix_but_is_typed_inside_a_note(tmp_path, monkeypatch):
    from mic2md import keys

    rec, _ = _note_recorder(tmp_path, monkeypatch)
    rec.handle_keys(["m"])
    assert rec.view.matrix is not None
    rec.handle_keys(["n", "m"])
    assert rec.view.note == "m" and rec.view.matrix is not None
    rec.handle_keys([keys.ESC, "M"])
    assert rec.view.matrix is None


def test_esc_and_empty_notes_save_nothing(tmp_path, monkeypatch):
    from mic2md import keys

    rec, _ = _note_recorder(tmp_path, monkeypatch)
    rec.handle_keys(["n", "a", keys.ESC, "n", " ", keys.ENTER, "n", "b", keys.CLEAR, keys.ENTER])
    assert rec.engine.writer.notes == [] and rec.view.note is None


def test_polish_command_carries_notes_over(tmp_path, monkeypatch):
    from typer.testing import CliRunner

    from mic2md import cli
    from mic2md.writer import extract_notes

    f = tmp_path / "transcripts" / "2026-10" / "2026-10-01T10-00-00.md"
    f.parent.mkdir(parents=True)
    f.write_text(
        "---\ndate: 2026-10-01T10:00:00+02:00\nlanguage: en\n---\n\n"
        "# Transcript 2026-10-01 10:00\n\n"
        "[00:00:01] Hello.\n\n[00:00:05] NOTE: my note\n\n",
        encoding="utf-8",
    )
    calls = _fake_llm(monkeypatch, "# Hi\n\nHello.")
    result = CliRunner().invoke(cli.app, ["polish", str(f), "-o", str(tmp_path)])
    assert result.exit_code == 0, result.output
    assert calls[0][:2] == ("polish", "[00:00:01] Hello.")
    assert extract_notes(f.read_text(encoding="utf-8")) == ["[00:00:05] my note"]


def test_llm_pass_inside_fullscreen_streams_into_the_view_and_replays(tmp_path, monkeypatch):
    from mic2md import cli

    class FakeLive:
        def __init__(self, *a, **k):
            assert k["screen"] is True

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

    printed = []
    monkeypatch.setattr(cli, "Live", FakeLive)
    monkeypatch.setattr(cli.console, "print", lambda obj, **k: printed.append(obj))
    monkeypatch.setattr(cli.llm, "check", lambda *a, **k: None)
    seen = []

    def polish(transcript, *, on_token, **kwargs):
        for token in ["# Ti", "tle\n\nBody"]:
            on_token(token)
            seen.append(view.output)
        return "# Title\n\nBody"

    monkeypatch.setattr(cli.llm, "polish", polish)
    view = cli.LiveView("en", "m", fullscreen=True)
    f = _raw_session(tmp_path)
    with cli.Screen(view):
        result = cli._process(f, tmp_path, cli.LlmConfig(), ["polish"])
        cli._say("[green]✔ Saved[/] x")
        assert printed == []  # nothing prints while the screen is up
        assert view.tasks[0].status == "done" and view.tasks[0].chars == 13
        assert view.log[-1].plain == "✔ Saved x"
    assert result.polished == "# Title\n\nBody"
    assert seen == ["# Ti", "# Title\n\nBody"]
    assert cli._screen is None
    texts = [str(p) for p in printed]
    assert "# Title\n\nBody" in texts and texts[-1] == "[green]✔ Saved[/] x"
    assert texts[-2].startswith("[dim]Done in ")


def test_failed_llm_pass_inside_fullscreen_is_logged(tmp_path, monkeypatch):
    from mic2md import cli

    monkeypatch.setattr(cli, "Live", lambda *a, **k: cli.ExitStack())
    monkeypatch.setattr(cli.console, "print", lambda obj, **k: None)
    _fake_llm(monkeypatch, None)
    view = cli.LiveView("en", "m", fullscreen=True)
    with cli.Screen(view):
        result = cli._process(_raw_session(tmp_path), tmp_path, cli.LlmConfig(), ["polish"])
    assert result.polished is None and result.failed == ["polish"]
    assert view.tasks[0].status == "failed"
    assert view.log[-1].plain == "⚠ Polishing failed, keeping raw transcript: no answer"


def _output(capsys):
    """What was printed to stderr, on lines without trailing blanks."""
    return "\n".join(line.rstrip() for line in capsys.readouterr().err.splitlines())


def test_llm_steps_print_as_they_always_did(tmp_path, monkeypatch, capsys):
    from mic2md import cli

    f = _raw_session(tmp_path)

    def polish(transcript, *, on_token, **kwargs):
        for token in ["# Ti", "tle\nBo", "dy [x]"]:
            on_token(token)
        return "# Title\nBody [x]"

    _fake_llm(monkeypatch, "## S", ["a", "b"])
    monkeypatch.setattr(cli.llm, "polish", polish)
    cli._process(f, tmp_path, cli.LlmConfig(model="m"), ["polish", "tags"])
    rule, *rest = _output(capsys).splitlines()
    assert " Polishing with m " in rule and rule.startswith("─")
    assert rest == ["# Title", "Body [x]", "Done in 0s (16 characters).", "Tags: a, b"]

    _fake_llm(monkeypatch, None, None)
    cli._process(f, tmp_path, cli.LlmConfig(model="m"), ["tags", "summary"])
    assert "⚠ Tagging failed, no tags added: no answer" in (out := _output(capsys))
    assert "⚠ Summarizing failed, file left unchanged: no answer" in out

    def interrupted(*a, **k):
        raise KeyboardInterrupt

    monkeypatch.setattr(cli.llm, "polish", interrupted)
    cli._process(f, tmp_path, cli.LlmConfig(model="m"), ["polish", "tags"])
    assert "⚠ Polishing cancelled, keeping raw transcript." in _output(capsys)

    def down(*a, **k):
        raise cli.llm.LLMError("Ollama is not reachable")

    monkeypatch.setattr(cli.llm, "check", down)
    cli._process(f, tmp_path, cli.LlmConfig(model="m"), ["polish"])
    assert _output(capsys) == "⚠ Skipping polishing: Ollama is not reachable"


def _two_meetings():
    from datetime import datetime

    from mic2md.meetings import Meeting

    return [
        Meeting(
            "Standup", ["Ada", "Bob"], datetime(2026, 10, 1, 10), datetime(2026, 10, 1, 10, 30)
        ),
        Meeting("Workshop", [], datetime(2026, 10, 1, 9), datetime(2026, 10, 1, 12)),
    ]


@pytest.mark.parametrize(
    ("answers", "expected"),
    [([""], "Standup"), (["2"], "Workshop"), (["x", "9", "2"], "Workshop"), (["0"], None)],
)
def test_choose_meeting_asks_when_several_are_scheduled(monkeypatch, answers, expected):
    from mic2md import cli

    replies = iter(answers)
    printed = []
    monkeypatch.setattr(cli.sys.stdin, "isatty", lambda: True)
    monkeypatch.setattr(cli.console, "input", lambda prompt: next(replies))
    monkeypatch.setattr(cli.console, "print", lambda obj="", **k: printed.append(str(obj)))
    chosen = cli._choose_meeting(_two_meetings())
    assert (chosen.title if chosen else None) == expected
    assert any("10:00–10:30  Standup  (2 people)" in p for p in printed)


def test_choose_meeting_without_a_terminal_takes_the_latest(monkeypatch):
    from mic2md import cli

    monkeypatch.setattr(cli.sys.stdin, "isatty", lambda: False)
    monkeypatch.setattr(cli.console, "print", lambda *a, **k: None)
    assert cli._choose_meeting(_two_meetings()).title == "Standup"
    assert cli._choose_meeting([]) is None


def test_meeting_meta_none_of_these_asks_for_a_name(monkeypatch):
    from mic2md import cli, meetings

    replies = iter(["0", "Planning", "Ada, Bob"])
    monkeypatch.setattr(meetings, "current_meetings", _two_meetings)
    monkeypatch.setattr(cli.sys.stdin, "isatty", lambda: True)
    monkeypatch.setattr(cli.console, "input", lambda prompt: next(replies))
    monkeypatch.setattr(cli.console, "print", lambda *a, **k: None)
    assert cli._meeting_meta() == {"meeting": "Planning", "participants": "Ada, Bob"}


def test_thoughts_skip_the_calendar(monkeypatch):
    from mic2md import cli
    from mic2md.writer import SessionType

    monkeypatch.setattr(cli, "_meeting_meta", lambda: {"meeting": "Standup", "participants": ""})
    assert cli._session_meta(cli.RecordOptions()) == {"meeting": "Standup", "participants": ""}
    assert cli._session_meta(cli.RecordOptions(no_calendar=True)) == {}
    monkeypatch.setattr(cli, "_meeting_meta", lambda: pytest.fail("calendar used for thoughts"))
    assert cli._session_meta(cli.RecordOptions(session_type=SessionType.thoughts)) == {}


def test_type_option_reaches_the_recording(tmp_path, monkeypatch):
    from datetime import datetime

    from typer.testing import CliRunner

    from mic2md import cli
    from mic2md.writer import SessionType

    seen = []

    def fake_record(
        opts, backend, llm_model, ollama_url, output_dir, terms=None, tag=True, stack=None
    ):
        seen.append(opts.session_type)
        writer = cli.SessionWriter(
            output_dir, datetime(2026, 10, 2, 9), "en", "m", session_type=opts.session_type
        )
        writer.append("an idea")
        save_polished(writer, "# Idea\n\nAn idea.", "qwen", datetime(2026, 10, 2, 9, 5))
        return writer, "# Idea\n\nAn idea."

    monkeypatch.setattr(cli, "_record", fake_record)
    _fake_llm(monkeypatch, "## Summary\n\nAn idea.")
    monkeypatch.delenv("MIC2MD_TYPE", raising=False)
    runner = CliRunner()
    assert runner.invoke(cli.app, ["-o", str(tmp_path / "a")]).exit_code == 0
    assert runner.invoke(cli.app, ["-T", "thoughts", "-o", str(tmp_path / "b")]).exit_code == 0
    args = ["summarize", "--type", "thoughts", "-o", str(tmp_path / "c")]
    assert runner.invoke(cli.app, args).exit_code == 0
    assert seen == [SessionType.meeting, SessionType.thoughts, SessionType.thoughts]
    assert list((tmp_path / "b" / "transcripts" / "thoughts").rglob("*.md"))


def test_import_as_thoughts_lands_in_thoughts_folder(tmp_path, monkeypatch):
    from typer.testing import CliRunner

    from mic2md import cli

    calls = _fake_llm(monkeypatch, "## Summary", ["idea"])
    ext = tmp_path / "elsewhere" / "idea.md"
    ext.parent.mkdir()
    ext.write_text("Maybe we should rewrite the parser.\n")
    out = tmp_path / "out"

    args = ["summarize", str(ext), "-o", str(out), "-T", "thoughts"]
    result = CliRunner().invoke(cli.app, args, input="")

    assert result.exit_code == 0, result.output
    (imported,) = (out / "transcripts" / "thoughts").rglob("*.md")
    assert "type: thoughts" in imported.read_text()
    assert calls[-1][2]["session_type"] == "thoughts"
    assert "| thoughts |" in (out / "index.md").read_text()


def test_summarize_file_uses_its_type(tmp_path, monkeypatch):
    from typer.testing import CliRunner

    from mic2md import cli

    calls = _fake_llm(monkeypatch, "## Summary", ["idea"])
    f = tmp_path / "transcripts" / "thoughts" / "2026-10" / "2026-10-02T09-00-00.md"
    f.parent.mkdir(parents=True)
    f.write_text("---\nlanguage: en\ntype: thoughts\n---\n\n# Idea\n\nBody.\n")

    result = CliRunner().invoke(cli.app, ["summarize", str(f), "-o", str(tmp_path)])

    assert result.exit_code == 0, result.output
    assert calls[-1][2]["session_type"] == "thoughts"


def _no_llm(monkeypatch):
    from mic2md import cli

    def fail(*a, **k):
        pytest.fail("notes must not call the LLM")

    monkeypatch.setattr(cli.llm, "chat", fail)
    monkeypatch.setattr(cli.llm, "check", fail)


def test_notes_saves_pasted_text_verbatim(tmp_path, monkeypatch):
    from typer.testing import CliRunner

    from mic2md import cli
    from mic2md.writer import split_front_matter

    _no_llm(monkeypatch)
    monkeypatch.delenv("MIC2MD_TYPE", raising=False)
    pasted = "Anna: um, we ship Friday?\n\nBo: yes.\n"

    result = CliRunner().invoke(cli.app, ["notes", "-o", str(tmp_path)], input=pasted)

    assert result.exit_code == 0, result.output
    (saved,) = (tmp_path / "transcripts" / "meeting").rglob("*.md")
    meta, body = split_front_matter(saved.read_text())
    assert body.strip() == pasted.strip()
    assert meta["type"] == "meeting" and meta["source"] == "pasted"
    assert meta["language"] == "en" and meta["date"]
    assert saved.name in (tmp_path / "index.md").read_text()


def test_notes_alias_type_and_language(tmp_path, monkeypatch):
    from typer.testing import CliRunner

    from mic2md import cli

    _no_llm(monkeypatch)
    args = ["n", "-T", "thoughts", "-l", "sv", "-o", str(tmp_path)]
    result = CliRunner().invoke(cli.app, args, input="En tanke.\n")

    assert result.exit_code == 0, result.output
    (saved,) = (tmp_path / "transcripts" / "thoughts").rglob("*.md")
    text = saved.read_text()
    assert "type: thoughts" in text and "language: sv" in text


def test_notes_asks_the_import_questions_on_a_terminal(tmp_path, monkeypatch):
    from typer.testing import CliRunner

    from mic2md import cli

    _no_llm(monkeypatch)
    answers = iter(["2026-09-30 14:00", "en", "meeting", "Teams sync", "Ada,Bo"])
    monkeypatch.setattr(cli, "_interactive", lambda: True)
    monkeypatch.setattr(cli, "_ask", lambda q, default="": next(answers))

    result = CliRunner().invoke(cli.app, ["notes", "-o", str(tmp_path)], input="Hi.\n")

    assert result.exit_code == 0, result.output
    (saved,) = (tmp_path / "transcripts" / "meeting" / "2026-09").glob("*.md")
    assert saved.name == "2026-09-30T14-00-00-teams-sync.md"
    text = saved.read_text()
    assert "meeting: Teams sync" in text and "participants: Ada, Bo" in text


def test_notes_with_nothing_pasted_saves_nothing(tmp_path, monkeypatch):
    from typer.testing import CliRunner

    from mic2md import cli

    _no_llm(monkeypatch)
    result = CliRunner().invoke(cli.app, ["notes", "-o", str(tmp_path)], input="  \n")
    assert result.exit_code == 1
    assert not (tmp_path / "transcripts").exists()


def _stub_recording(tmp_path, monkeypatch, on_transcribe=lambda: None):
    """Run the real `_record` without a mic, Whisper, the calendar or Ollama: one sentence, then
    Ctrl+C.

    Returns a dict: ``calendar`` counts calendar lookups, ``transcriber`` has the Whisper prompt.
    """
    import os
    import signal
    from types import SimpleNamespace

    from mic2md import cli, meetings
    from mic2md.audio import Segmenter

    def heard():
        on_transcribe()
        os.kill(os.getpid(), signal.SIGINT)

    seen = {"calendar": 0}
    seen["transcribers"] = _fake_recording(
        tmp_path,
        monkeypatch,
        frames=[*_frames(1.0, 0.1), *_frames(0.9, 0.0001)],
        when_heard=heard,
        text="We ship on Friday.",
    )

    def calendar():
        seen["calendar"] += 1
        return []

    monkeypatch.setattr(cli.RecordingEngine, "_segmenter", lambda self: Segmenter(threshold=0.01))
    monkeypatch.setattr(cli.models, "get_spec", lambda lang, size: SimpleNamespace(size="tiny"))
    monkeypatch.setattr(cli.models, "ensure_model", lambda spec, console: tmp_path / "m.bin")
    monkeypatch.setattr(meetings, "current_meetings", calendar)
    _fake_llm(monkeypatch, "## Summary\n\nWe ship.")
    return seen


def _only_session(out):
    (session,) = _sessions(out)
    return session


def test_meeting_and_participants_skip_calendar_and_set_front_matter(tmp_path, monkeypatch):
    from typer.testing import CliRunner

    from mic2md import cli

    seen = _stub_recording(tmp_path, monkeypatch)
    out = tmp_path / "out"
    args = ["--meeting", "Sprint  Review", "--participants", " Ana ,Erik,, ", "-o", str(out)]
    result = CliRunner().invoke(cli.app, [*args, "summarize"], input="")

    assert result.exit_code == 0, result.output
    assert seen["calendar"] == 0
    session = _only_session(out)
    assert session.name.endswith("-sprint-review.md")
    text = session.read_text()
    assert "meeting: Sprint Review\n" in text
    assert "participants: Ana, Erik\n" in text
    assert "Meeting: Sprint Review." in seen["transcribers"][0].vocabulary
    assert "Participants: Ana, Erik." in seen["transcribers"][0].vocabulary


def test_only_meeting_leaves_participants_empty(tmp_path, monkeypatch):
    from typer.testing import CliRunner

    from mic2md import cli

    seen = _stub_recording(tmp_path, monkeypatch)
    # Non-TTY stdin and no prompt allowed: a missing participants list must not ask.
    monkeypatch.setattr(cli, "_ask", lambda *a, **k: pytest.fail("prompted"))
    out = tmp_path / "out"
    args = ["--meeting", "Standup", "-o", str(out), "summarize"]
    assert CliRunner().invoke(cli.app, args, input="").exit_code == 0

    assert seen["calendar"] == 0
    session = _only_session(out)
    assert session.name.endswith("-standup.md")
    assert "meeting: Standup\n" in session.read_text()
    assert "\nparticipants:\n" in session.read_text()


def test_meeting_env_vars_are_used_and_flags_win(tmp_path, monkeypatch):
    from typer.testing import CliRunner

    from mic2md import cli

    seen = _stub_recording(tmp_path, monkeypatch)
    monkeypatch.setenv("MIC2MD_MEETING", "Env Meeting")
    monkeypatch.setenv("MIC2MD_PARTICIPANTS", "Ada, Bob")
    out = tmp_path / "out"
    assert CliRunner().invoke(cli.app, ["-o", str(out), "summarize"], input="").exit_code == 0
    assert seen["calendar"] == 0
    text = _only_session(out).read_text()
    assert "meeting: Env Meeting\n" in text and "participants: Ada, Bob\n" in text

    out2 = tmp_path / "out2"
    args = ["--meeting", "Flag Meeting", "-o", str(out2), "summarize"]
    assert CliRunner().invoke(cli.app, args, input="").exit_code == 0
    text = _only_session(out2).read_text()
    assert "meeting: Flag Meeting\n" in text and "participants: Ada, Bob\n" in text


def test_meeting_options_are_ignored_for_thoughts(tmp_path, monkeypatch):
    from typer.testing import CliRunner

    from mic2md import cli

    seen = _stub_recording(tmp_path, monkeypatch)
    out = tmp_path / "out"
    args = ["-T", "thoughts", "--meeting", "Standup", "--participants", "Ada", "-o", str(out)]
    assert CliRunner().invoke(cli.app, [*args, "summarize"], input="").exit_code == 0
    assert seen["calendar"] == 0
    session = next((out / "transcripts" / "thoughts").rglob("*.md"))
    assert "meeting" not in session.read_text()
    assert "participants" not in session.read_text()


def test_meeting_options_go_before_the_command_only(tmp_path, monkeypatch):
    from typer.testing import CliRunner

    from mic2md import cli

    _stub_recording(tmp_path, monkeypatch)
    args = ["summarize", "--meeting", "Standup", "-o", str(tmp_path)]
    assert CliRunner().invoke(cli.app, args, input="").exit_code == 2


def test_session_meta_uses_given_values_before_the_calendar(monkeypatch):
    from mic2md import cli

    monkeypatch.setattr(cli, "_meeting_meta", lambda: pytest.fail("calendar used"))
    opts = cli.RecordOptions(meeting=" Review ", participants="Ana,Bob", no_calendar=True)
    assert cli._session_meta(opts) == {"meeting": "Review", "participants": "Ana, Bob"}
    assert cli._session_meta(cli.RecordOptions(participants="Ana")) == {
        "meeting": "",
        "participants": "Ana",
    }


def test_session_file_gets_the_absolute_path_as_soon_as_it_exists(tmp_path, monkeypatch):
    from typer.testing import CliRunner

    from mic2md import cli

    target = tmp_path / "session.txt"
    written_during_run = []
    _stub_recording(tmp_path, monkeypatch, lambda: written_during_run.append(target.read_text()))
    out = tmp_path / "out"
    args = ["--session-file", str(target), "--meeting", "Standup", "-o", str(out)]
    assert CliRunner().invoke(cli.app, [*args, "summarize"], input="").exit_code == 0

    session = _only_session(out)
    assert written_during_run == [str(session.resolve()) + "\n"]
    assert target.read_text() == str(session.resolve()) + "\n"
    assert not list(tmp_path.glob("session.txt.*"))


RAW_BODY = "[00:00:01] um we ship(?) friday\n\n[00:00:04] ok"


def _raw_session(out, meta="", body=RAW_BODY, name="2026-09-23T10-00-00.md"):
    f = out / "transcripts" / "meeting" / "2026-09" / name
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_text(
        f"---\ndate: 2026-09-23T10:00:00\nlanguage: en\n{meta}---\n\n"
        f"# Transcript 2026-09-23 10:00\n\n{body}\n"
    )
    return f


def _fake_polish(monkeypatch, *answers):
    """Each polish returns the next answer (None = failed); returns the texts that were sent."""
    from mic2md import llm

    sent, replies = [], iter(answers)

    def fake(transcript, **k):
        sent.append(transcript)
        if (reply := next(replies)) is None:
            raise llm.LLMError("no answer")
        return reply

    _fake_llm(monkeypatch, "")
    monkeypatch.setattr(llm, "polish", fake)
    monkeypatch.delenv("MIC2MD_KEEP_RAW", raising=False)
    return sent


def _invoke(*args, input=""):
    from typer.testing import CliRunner

    from mic2md import cli

    return CliRunner().invoke(cli.app, [str(a) for a in args], input=input)


def test_polishing_twice_starts_from_the_same_untouched_original(tmp_path, monkeypatch):
    from mic2md.writer import extract_notes, raw_path

    f = _raw_session(tmp_path, body=RAW_BODY + "\n\n[00:00:05] NOTE: ask Bo")
    sent = _fake_polish(monkeypatch, "# One", "# Two")

    assert _invoke("polish", f, "-o", tmp_path).exit_code == 0
    first = raw_path(f).read_bytes()
    assert _invoke("polish", f, "-o", tmp_path).exit_code == 0

    assert sent == [RAW_BODY, RAW_BODY]
    assert raw_path(f).read_bytes() == first == (RAW_BODY + "\n").encode()
    text = f.read_text()
    assert "# Two" in text and "# One" not in text
    assert extract_notes(text) == ["[00:00:05] ask Bo"]


def test_already_polished_file_without_original_gets_none(tmp_path, monkeypatch):
    from mic2md.writer import raw_path

    f = _raw_session(tmp_path, meta="llm_model: qwen\n", body="Polished long ago.")
    sent = _fake_polish(monkeypatch, "# Again")
    assert _invoke("polish", f, "-o", tmp_path).exit_code == 0
    assert sent == ["Polished long ago."]
    assert "# Again" in f.read_text() and not raw_path(f).exists()


def test_legacy_raw_section_becomes_the_original(tmp_path, monkeypatch):
    from mic2md.writer import raw_path

    body = "# Title\n\n<details>\n<summary>Raw transcript</summary>\n\nraw words\n\n</details>\n"
    f = _raw_session(tmp_path, meta="llm_model: qwen\n", body=body)
    sent = _fake_polish(monkeypatch, "# New")
    assert _invoke("polish", f, "-o", tmp_path).exit_code == 0
    assert sent == ["raw words"]
    assert raw_path(f).read_text() == "raw words\n"
    assert "raw words" not in f.read_text()


def test_first_polish_of_an_import_keeps_its_text(tmp_path, monkeypatch):
    from mic2md.writer import raw_path

    ext = tmp_path / "ext.md"
    ext.write_text("um we ship friday\n")
    out = tmp_path / "out"
    _fake_polish(monkeypatch, "# T")
    assert _invoke("polish", ext, "-o", out).exit_code == 0
    (session,) = _sessions(out)
    assert raw_path(session).read_text() == "um we ship friday\n"


def _body(path):
    from mic2md.writer import split_front_matter

    return split_front_matter(path.read_text())[1]


def test_crash_between_original_and_polished_text_loses_nothing(tmp_path, monkeypatch):
    from mic2md import pipeline
    from mic2md.writer import raw_path

    f = _raw_session(tmp_path)
    before = _body(f)
    sent = _fake_polish(monkeypatch, "# One", "# Two")
    real = pipeline.write_final

    def crash(*a, **k):
        raise OSError("disk full")

    monkeypatch.setattr(pipeline, "write_final", crash)
    result = _invoke("polish", f, "-o", tmp_path)
    assert result.exit_code == 1 and "disk full" in result.output
    assert _body(f) == before
    assert raw_path(f).read_text() == RAW_BODY + "\n"

    monkeypatch.setattr(pipeline, "write_final", real)
    assert _invoke("polish", f, "-o", tmp_path).exit_code == 0
    assert sent == [RAW_BODY, RAW_BODY]
    assert "# Two" in f.read_text()


def test_original_that_cannot_be_saved_leaves_the_session_alone(tmp_path, monkeypatch):
    from mic2md import pipeline

    f = _raw_session(tmp_path)
    before = _body(f)
    _fake_polish(monkeypatch, "# One")

    def fail(*a):
        raise OSError("disk full")

    monkeypatch.setattr(pipeline, "keep_raw", fail)
    assert _invoke("polish", f, "-o", tmp_path).exit_code == 1
    assert _body(f) == before


def test_failed_polish_keeps_no_original(tmp_path, monkeypatch):
    from mic2md.writer import raw_path

    f = _raw_session(tmp_path)
    before, meta = _body(f), _meta(f)
    _fake_polish(monkeypatch, None)
    assert _invoke("polish", f, "-o", tmp_path).exit_code == 1
    assert _body(f) == before and not raw_path(f).exists()
    assert _meta(f) == {**meta, "failed": "polish, tags"}  # tags were never tried


@pytest.mark.parametrize("how", ["after", "before", "env"])
def test_no_keep_raw_on_polish(tmp_path, monkeypatch, how):
    from mic2md.writer import raw_path

    f = _raw_session(tmp_path)
    _fake_polish(monkeypatch, "# One")
    args = ["polish", f, "-o", tmp_path]
    if how == "after":
        args.append("--no-keep-raw")
    elif how == "before":
        args.insert(0, "--no-keep-raw")
    else:
        monkeypatch.setenv("MIC2MD_KEEP_RAW", "0")
    assert _invoke(*args).exit_code == 0
    assert "# One" in f.read_text() and not raw_path(f).exists()


@pytest.mark.parametrize("command", ["polish", "summarize", "tag"])
def test_commands_refuse_a_kept_original(tmp_path, monkeypatch, command):
    from mic2md import cli

    f = _raw_session(tmp_path, name="2026-09-23T10-00-00.raw.md")
    before = f.read_bytes()
    link = f.with_name("link.md")
    link.symlink_to(f)
    others = [f.with_name("A.RAW.md"), f.with_name("a.raw.1.md")]
    for other in others:
        other.write_bytes(before)
    monkeypatch.setattr(cli.llm, "check", lambda *a, **k: pytest.fail("LLM called"))
    for path in (f, link, *others):
        for out in (tmp_path, tmp_path / "elsewhere"):
            result = _invoke(command, path, "-o", out)
            assert result.exit_code == 2 and "kept original" in result.output
            assert f.read_bytes() == path.read_bytes() == before


def test_recording_keeps_the_original_unless_turned_off(tmp_path, monkeypatch):
    from mic2md.writer import raw_path

    _stub_recording(tmp_path, monkeypatch)
    monkeypatch.delenv("MIC2MD_KEEP_RAW", raising=False)
    base = ["--no-calendar", "-o"]
    assert _invoke(*base, tmp_path / "a").exit_code == 0
    assert raw_path(_only_session(tmp_path / "a")).read_text() == "[00:00:00] We ship on Friday.\n"
    assert _invoke("--no-keep-raw", *base, tmp_path / "b", "summarize").exit_code == 0
    assert not raw_path(_only_session(tmp_path / "b")).exists()


def _meta(path):
    from mic2md.writer import split_front_matter

    return split_front_matter(path.read_text())[0]


def test_own_tags_survive_recording_polish_summarize_and_tag(tmp_path, monkeypatch):
    on_disk = []
    out = tmp_path / "out"
    _stub_recording(tmp_path, monkeypatch, lambda: on_disk.append(_meta(_only_session(out))))
    args = ["--no-calendar", "--tags", "#Q4 Budget, mine,mine", "-o", out]
    assert _invoke(*args).exit_code == 0
    f = _only_session(out)
    assert on_disk[0]["tags"] == on_disk[0]["user_tags"] == "[q4-budget, mine]"
    assert _meta(f)["tags"] == "[q4-budget, mine, shipping, release-planning]"

    for i, command in enumerate(("polish", "summarize", "tag")):
        _fake_llm(monkeypatch, "# T\n\nPolished.", [f"new-{i}", "mine"])
        assert _invoke(command, f, "-o", out).exit_code == 0
        assert _meta(f)["tags"] == f"[q4-budget, mine, new-{i}]"
        assert _meta(f)["user_tags"] == "[q4-budget, mine]"


def test_failed_tagging_keeps_all_tags(tmp_path, monkeypatch):
    f = _raw_session(tmp_path, meta="tags: [mine, old]\nuser_tags: [mine]\n")
    _fake_llm(monkeypatch, "# T\n\nPolished.", None)
    for command in ("polish", "summarize"):
        assert _invoke(command, f, "-o", tmp_path).exit_code == 0
        assert _meta(f)["tags"] == "[mine, old]"
    assert _invoke("tag", f, "-o", tmp_path).exit_code == 1
    assert _meta(f)["tags"] == "[mine, old]"


def test_own_tags_are_kept_without_an_llm(tmp_path, monkeypatch):
    from contextlib import ExitStack

    from mic2md import cli

    _stub_recording(tmp_path, monkeypatch)
    for i, no_llm in enumerate((True, False)):
        _fake_llm(monkeypatch, None, None)  # every step fails
        opts = cli.RecordOptions(no_llm=no_llm, no_calendar=True, tags="mine")
        with ExitStack() as stack:
            writer, polished = cli._record(
                opts, cli.Backend.ollama, "m", "u", tmp_path / str(i), stack=stack
            )
        assert polished is None
        assert _meta(writer.path)["tags"] == _meta(writer.path)["user_tags"] == "[mine]"


def test_record_tags_with_the_llm_after_your_own(tmp_path, monkeypatch):
    from contextlib import ExitStack

    from mic2md import cli

    _stub_recording(tmp_path, monkeypatch)
    opts = cli.RecordOptions(no_calendar=True, tags="mine")
    with ExitStack() as stack:
        writer, _ = cli._record(opts, cli.Backend.ollama, "m", "u", tmp_path / "o", stack=stack)
    assert _meta(writer.path)["tags"] == "[mine, shipping, release-planning]"


def test_too_many_own_tags_warns_and_keeps_the_first():
    from mic2md import cli

    with cli.console.capture() as capture:
        meta = cli._own_tags(",".join(f"t{i}" for i in range(9)))
    assert "At most 8 tags" in capture.get()
    assert meta["tags"] == meta["user_tags"] == "[t0, t1, t2, t3, t4, t5, t6, t7]"
    assert cli._own_tags(" , #") == {}


def test_tags_from_environment_and_on_notes(tmp_path, monkeypatch):
    _stub_recording(tmp_path, monkeypatch)
    monkeypatch.setenv("MIC2MD_TAGS", "from-env")
    assert _invoke("--no-calendar", "-o", tmp_path / "a").exit_code == 0
    assert _meta(_only_session(tmp_path / "a"))["user_tags"] == "[from-env]"
    monkeypatch.delenv("MIC2MD_TAGS")
    assert _invoke("notes", "--tags", "Pasted", "-o", tmp_path / "b", input="Hi").exit_code == 0
    assert _meta(_only_session(tmp_path / "b"))["tags"] == "[pasted]"


def test_tag_all_picks_sessions_with_only_your_own_tags(tmp_path, monkeypatch):
    own = _raw_session(tmp_path, meta="tags: [mine]\nuser_tags: [mine]\n")
    done = _raw_session(
        tmp_path, meta="tags: [mine, x]\nuser_tags: [mine]\n", name="2026-09-24T10-00-00.md"
    )
    _fake_llm(monkeypatch, "# T\n\nPolished.", ["new"])
    assert _invoke("tag", "--all", "-o", tmp_path).exit_code == 0
    assert _meta(own)["tags"] == "[mine, new]"
    assert _meta(done)["tags"] == "[mine, x]"


@pytest.fixture
def llm_calls(monkeypatch):
    """The real LLM call path with only the transport faked; collects what would be sent."""
    from mic2md import cli

    calls = []

    def chat(messages, model, url, on_token=None, timeout=0, backend="ollama", cancel=None):
        calls.append((backend, messages))
        return '["llm-tag"]' if "You pick tags" in messages[0]["content"] else "# T\n\nLLM text."

    monkeypatch.setattr(cli.llm, "chat", chat)
    monkeypatch.setattr(cli.llm, "check", lambda *a, **k: None)
    monkeypatch.setattr(cli.llm, "is_remote_model", lambda *a, **k: False)
    monkeypatch.setattr(cli, "_ask", lambda *a, **k: pytest.fail("prompted"))
    return calls


CLOUD = [
    ["-b", "claude"],
    ["-b", "copilot"],
    ["--llm", "gpt-oss:120b-cloud"],
    ["--ollama-url", "http://gpu.example.com:11434"],
]
SENSITIVE = "meeting: Layoffs\nsensitive: true\n"


@pytest.mark.parametrize("cloud", CLOUD, ids=lambda c: c[-1])
@pytest.mark.parametrize("command", ["polish", "summarize", "tag"])
def test_sensitive_session_needs_consent_for_the_cloud(tmp_path, llm_calls, command, cloud):
    f = _raw_session(tmp_path, meta=SENSITIVE)
    before = f.read_bytes()

    result = _invoke(command, f, "-o", tmp_path, *cloud)
    assert result.exit_code == 1 and "--allow-cloud" in result.output
    assert llm_calls == [] and f.read_bytes() == before
    assert not list(f.parent.glob("*.raw.md"))

    assert _invoke(command, f, "-o", tmp_path, *cloud, "--allow-cloud").exit_code == 0
    assert llm_calls and f.read_bytes() != before
    assert _meta(f)["sensitive"] == "true"
    # Consent is for that run only, and may also be given before the command.
    llm_calls.clear()
    assert _invoke(command, f, "-o", tmp_path, *cloud).exit_code == 1
    assert llm_calls == []
    assert _invoke("--allow-cloud", command, f, "-o", tmp_path, *cloud).exit_code == 0


@pytest.mark.parametrize("command", ["polish", "summarize", "tag"])
def test_sensitive_session_needs_no_consent_for_a_local_model(tmp_path, llm_calls, command):
    f = _raw_session(tmp_path, meta=SENSITIVE)
    assert _invoke(command, f, "-o", tmp_path).exit_code == 0
    assert llm_calls


@pytest.mark.parametrize(("answer", "sent"), [("y", True), ("n", False), ("", False)])
def test_consent_can_be_given_in_the_terminal_once_per_run(
    tmp_path, monkeypatch, llm_calls, answer, sent
):
    from mic2md import cli

    asked = []
    monkeypatch.setattr(cli, "_interactive", lambda: True)
    monkeypatch.setattr(cli, "_ask", lambda q, default="": asked.append(q) or answer or default)
    f = _raw_session(tmp_path, meta=SENSITIVE)
    assert _invoke("polish", f, "-o", tmp_path, "-b", "claude").exit_code == (0 if sent else 1)
    assert len(asked) == 1 and bool(llm_calls) is sent


def test_tag_all_skips_sensitive_sessions_without_asking(tmp_path, monkeypatch, llm_calls):
    from mic2md import cli

    monkeypatch.setattr(cli, "_interactive", lambda: True)  # llm_calls fails on any prompt
    private = _raw_session(tmp_path, meta=SENSITIVE)
    normal = _raw_session(tmp_path, name="2026-09-24T10-00-00.md")
    assert _invoke("tag", "--all", "-o", tmp_path, "-b", "claude").exit_code == 0
    assert len(llm_calls) == 1
    assert "tags" not in _meta(private) and _meta(normal)["tags"] == "[llm-tag]"
    assert _invoke("tag", "--all", "-o", tmp_path, "-b", "claude", "--allow-cloud").exit_code == 0
    assert _meta(private)["tags"] == "[llm-tag]"


def test_tags_of_sensitive_sessions_never_reach_another_prompt(tmp_path, llm_calls):
    _raw_session(tmp_path, meta=SENSITIVE + "tags: [secret-project]\n")
    f = _raw_session(tmp_path, name="2026-09-24T10-00-00.md")
    assert _invoke("tag", f, "-o", tmp_path, "-b", "claude").exit_code == 0
    assert "secret-project" not in str(llm_calls)


@pytest.mark.parametrize("command", ["polish", "summarize"])
@pytest.mark.parametrize("marked_in", ["flag", "file"])
def test_sensitive_import(tmp_path, llm_calls, command, marked_in):
    ext = tmp_path / "ext.md"
    mark = "sensitive: true\n" if marked_in == "file" else ""
    ext.write_text(f"---\nmeeting: Layoffs\n{mark}---\n\nWe let ten people go.\n")
    out = tmp_path / "out"
    flag = ["--sensitive"] if marked_in == "flag" else []
    assert _invoke(command, ext, "-o", out, "-b", "claude", *flag).exit_code == 1
    assert llm_calls == []
    (f,) = _sessions(out)
    assert "layoffs" not in f.name and "We let ten people go." in f.read_text()
    assert _meta(f)["sensitive"] == "true" and _meta(f)["meeting"] == "Layoffs"
    index_text = (out / "index.md").read_text()
    assert "Layoffs" not in index_text and "Private session" in index_text


def test_sensitive_notes(tmp_path):
    result = _invoke("notes", "--sensitive", "-o", tmp_path, input="Hi")
    assert result.exit_code == 0, result.output
    assert _meta(_only_session(tmp_path))["sensitive"] == "true"


@pytest.mark.parametrize("command", ["polish", "summarize", "tag"])
def test_sensitive_flag_on_an_existing_session_is_refused(tmp_path, llm_calls, command):
    f = _raw_session(tmp_path)
    before = f.read_bytes()
    result = _invoke("--sensitive", command, f, "-o", tmp_path, "-b", "claude")
    assert result.exit_code == 2 and "sensitive: true" in result.output
    assert llm_calls == [] and f.read_bytes() == before


def _stub_sensitive_recording(tmp_path, monkeypatch):
    from mic2md import cli

    real = cli.llm.polish, cli.llm.summarize, cli.llm.extract_tags
    _stub_recording(tmp_path, monkeypatch)
    # The real ones; llm_calls fakes the transport.
    for name, call in zip(("polish", "summarize", "extract_tags"), real, strict=True):
        monkeypatch.setattr(cli.llm, name, call)


def test_sensitive_recording_without_consent_keeps_the_raw_transcript(
    tmp_path, monkeypatch, llm_calls
):
    _stub_sensitive_recording(tmp_path, monkeypatch)
    out = tmp_path / "out"
    base = ["--sensitive", "--meeting", "Layoffs", "--tags", "mine", "-b", "claude", "-o", out]
    result = _invoke(*base)

    assert result.exit_code == 1 and "raw transcript is saved" in result.output
    assert llm_calls == []
    f = _only_session(out)
    assert "layoffs" not in f.name and "We ship on Friday." in f.read_text()
    meta = _meta(f)
    assert (meta["sensitive"], meta["meeting"], meta["tags"]) == ("true", "Layoffs", "[mine]")
    # The real title is nowhere else.
    others = [p for p in out.rglob("*") if p.is_file() and p != f]
    assert others and all("Layoffs" not in p.read_text() for p in others)


@pytest.mark.parametrize("how", ["flag", "after command", "prompt"])
def test_sensitive_recording_with_consent_runs_every_step(tmp_path, monkeypatch, llm_calls, how):
    from mic2md import cli

    _stub_sensitive_recording(tmp_path, monkeypatch)
    out = tmp_path / "out"
    args = ["--sensitive", "--no-calendar", "-b", "claude", "-o", out]
    asked = []
    if how == "flag":
        args.append("--allow-cloud")
    elif how == "after command":
        args = ["--no-calendar", "summarize", "--sensitive", "--allow-cloud", "-b", "claude"]
        args += ["-o", out]
    else:
        monkeypatch.setattr(cli, "_interactive", lambda: True)
        monkeypatch.setattr(cli, "_ask", lambda q, default="": asked.append(q) or "y")
    result = _invoke(*args)

    assert result.exit_code == 0, result.output
    assert len(llm_calls) == 3  # polish, summary, tags
    assert len(asked) == (how == "prompt")
    assert _meta(_only_session(out))["sensitive"] == "true"


def test_no_llm_recording_never_asks_for_consent(tmp_path, monkeypatch, llm_calls):
    from contextlib import ExitStack

    from mic2md import cli

    _stub_sensitive_recording(tmp_path, monkeypatch)
    monkeypatch.setattr(cli, "_interactive", lambda: True)
    opts = cli.RecordOptions(no_llm=True, no_calendar=True, sensitive=True)
    with ExitStack() as stack:
        writer, _ = cli._record(opts, cli.Backend.claude, "m", "u", tmp_path / "o", stack=stack)
    assert llm_calls == [] and "We ship on Friday." in writer.path.read_text()


@pytest.mark.parametrize("command", ["polish", "summarize", "tag"])
@pytest.mark.parametrize(
    "front",
    [
        "\ufeff---\nsensitive: true\n---\n",
        "---\nSensitive: true\n---\n",
        "---\nsensitive:\n---\n",
        "---\ndate: 2026-09-23T10:00:00\nsensitive: true\n",
    ],
    ids=["bom", "capital", "empty", "never closed"],
)
def test_cloud_gate_fails_closed(tmp_path, llm_calls, command, front):
    f = _raw_session(tmp_path)
    f.write_text(front + "\nsecret words\n", encoding="utf-8")
    assert _invoke(command, f, "-o", tmp_path, "-b", "claude").exit_code == 1
    assert llm_calls == []


@pytest.mark.parametrize("lookup", ["remote", "fails"])
@pytest.mark.parametrize("command", ["polish", "summarize", "tag"])
def test_sensitive_session_and_a_local_name_for_a_remote_model(
    tmp_path, monkeypatch, llm_calls, command, lookup
):
    from mic2md import cli

    def ask_server(url, model):
        if lookup == "fails":
            raise cli.llm.LLMError("no answer")
        return True

    monkeypatch.setattr(cli.llm, "is_remote_model", ask_server)
    f = _raw_session(tmp_path, meta=SENSITIVE)
    assert _invoke(command, f, "-o", tmp_path, "--llm", "my-notes").exit_code == 1
    assert llm_calls == []
    # Other sessions don't need the lookup.
    normal = _raw_session(tmp_path, name="2026-09-24T10-00-00.md")
    assert _invoke(command, normal, "-o", tmp_path, "--llm", "my-notes").exit_code == 0


@pytest.mark.parametrize("command", ["polish", "summarize", "tag"])
def test_a_local_model_is_not_a_consent(tmp_path, monkeypatch, llm_calls, command):
    """The server may start to pass the text on after the question whether it does."""
    from mic2md import cli

    answers = iter([False])
    monkeypatch.setattr(cli.llm, "is_remote_model", lambda *a, **k: next(answers, True))
    f = _raw_session(tmp_path, meta=SENSITIVE)
    result = _invoke(command, f, "-o", tmp_path, "--llm", "my-notes")
    assert result.exit_code == 1 and llm_calls == []


def test_a_recording_marked_while_it_is_made_is_not_sent(tmp_path, monkeypatch, llm_calls):
    from mic2md import cli

    out = tmp_path / "out"

    def mark():
        (f,) = out.rglob("transcripts/**/*.md")
        f.write_text(f.read_text().replace("---\n", "---\nsensitive: true\n", 1))

    monkeypatch.setattr(cli, "_interactive", lambda: False)
    _fake_recording(tmp_path, monkeypatch, when_heard=mark)
    real = cli.RecordingEngine._save_text

    def save(self, *args, **kwargs):
        real(self, *args, **kwargs)
        self.stop()

    monkeypatch.setattr(cli.RecordingEngine, "_save_text", save)
    result = _invoke(*_fake_args(tmp_path, out), "-b", "claude")
    assert llm_calls == [] and result.exit_code == 1
    f = _only_session(out)
    assert _meta(f)["sensitive"] == "true" and "We ship." in f.read_text()


def test_titles_from_calendar_and_keyboard_lose_control_characters(monkeypatch):
    from mic2md import cli, meetings

    bad = meetings.Meeting("A\x1b]0;x\x07", ["Ada\x9b2J"])
    monkeypatch.setattr(meetings, "current_meetings", lambda: [bad])
    monkeypatch.setattr(cli, "_interactive", lambda: False)
    monkeypatch.setattr(cli, "_choose_meeting", lambda found: found[0], raising=False)
    meta = cli._session_meta(cli.RecordOptions())
    assert (meta["meeting"], meta["participants"]) == ("A]0;x", "Ada2J")


def test_consent_question_names_the_host_but_not_the_password(tmp_path, monkeypatch, llm_calls):
    from mic2md import cli

    asked = []
    monkeypatch.setattr(cli, "_interactive", lambda: True)
    monkeypatch.setattr(cli, "_ask", lambda q, default="": asked.append(q) or "n")
    f = _raw_session(tmp_path, meta=SENSITIVE)
    url = "http://me:hunter2@gpu.example.com:11434"
    result = _invoke("polish", f, "-o", tmp_path, "--ollama-url", url)
    assert "gpu.example.com" in asked[0] and "hunter2" not in asked[0] + result.output


def _everything(out):
    return "\n".join(p.read_text() for p in out.rglob("*.md"))


def test_edit_after_a_stopped_polish_is_polished_and_the_old_original_kept(tmp_path, llm_calls):
    from mic2md.writer import keep_raw, read_raw

    f = _raw_session(tmp_path)
    keep_raw(f, RAW_BODY)  # stopped here, before the polished text was written
    f.write_text(f.read_text() + "\nADDED LATER\n")

    result = _invoke("polish", f, "-o", tmp_path)

    assert result.exit_code == 0 and "2026-09-23T10-00-00.raw.1.md" in result.output
    assert "ADDED LATER" in str(llm_calls[0])
    assert read_raw(f) == RAW_BODY + "\n\nADDED LATER"
    assert f.with_name("2026-09-23T10-00-00.raw.1.md").read_text() == RAW_BODY + "\n"
    assert "raw.1" not in (tmp_path / "index.md").read_text()
    # Now it is an ordinary polished session again.
    assert _invoke("polish", f, "-o", tmp_path).exit_code == 0
    assert not f.with_name("2026-09-23T10-00-00.raw.2.md").exists()


@pytest.mark.parametrize("flag", ["--keep-raw", "--no-keep-raw"])
def test_unrelated_original_beside_a_session_is_set_aside(tmp_path, llm_calls, flag):
    from mic2md.writer import raw_path, read_raw

    f = _raw_session(tmp_path)
    raw_path(f).write_text("something else\n")
    assert _invoke("polish", f, "-o", tmp_path, flag).exit_code == 0
    assert "something else" not in str(llm_calls)
    assert "something else" in _everything(tmp_path)
    assert read_raw(f) == (RAW_BODY if flag == "--keep-raw" else None)


def test_failed_polish_leaves_a_differing_original_in_place(tmp_path, monkeypatch):
    from mic2md.writer import raw_path

    f = _raw_session(tmp_path)
    raw_path(f).write_text("something else\n")
    _fake_polish(monkeypatch, None)
    assert _invoke("polish", f, "-o", tmp_path).exit_code == 1
    assert raw_path(f).read_text() == "something else\n"
    assert not list(f.parent.glob("*.raw.1.md"))


def test_empty_original_is_filled_by_polish(tmp_path, llm_calls):
    from mic2md.writer import raw_path

    f = _raw_session(tmp_path)
    raw_path(f).write_text("")
    assert _invoke("polish", f, "-o", tmp_path).exit_code == 0
    assert raw_path(f).read_text() == RAW_BODY + "\n"


@pytest.mark.parametrize("command", ["polish", "summarize"])
def test_own_tags_on_imports(tmp_path, llm_calls, command):
    ext = tmp_path / "ext.md"
    ext.write_text("---\nuser_tags: [theirs]\ntags: [theirs, old]\n---\nWe ship.\n")
    for i, args in enumerate(([command, ext, "--tags", "Mine"], ["--tags", "Mine", command, ext])):
        out = tmp_path / str(i)
        assert _invoke(*args, "-o", out).exit_code == 0
        assert _meta(_only_session(out))["user_tags"] == "[mine, theirs]"
        assert _meta(_only_session(out))["tags"] == "[mine, theirs, llm-tag]"


@pytest.mark.parametrize("command", ["polish", "summarize", "tag"])
def test_own_tags_on_an_existing_session_are_refused(tmp_path, monkeypatch, llm_calls, command):
    f = _raw_session(tmp_path)
    before = f.read_bytes()
    result = _invoke("--tags", "mine", command, f, "-o", tmp_path)
    assert result.exit_code == 2 and "user_tags:" in result.output
    assert llm_calls == [] and f.read_bytes() == before
    # A default from the environment is for new sessions, so it doesn't stop anything.
    monkeypatch.setenv("MIC2MD_TAGS", "mine")
    assert _invoke(command, f, "-o", tmp_path).exit_code == 0
    assert "user_tags" not in _meta(f)


def test_tags_after_summarize_reach_the_recording(tmp_path, monkeypatch):
    _stub_recording(tmp_path, monkeypatch)
    out = tmp_path / "out"
    assert _invoke("--no-calendar", "summarize", "--tags", "mine", "-o", out).exit_code == 0
    assert _meta(_only_session(out))["user_tags"] == "[mine]"


def test_notes_with_front_matter_keeps_its_meaning(tmp_path):
    front = "date: 2026-01-02 10:00\nmeeting: Layoffs\nsensitive: true\ntags:\n  - hr\n"
    pasted = f"---\n{front}---\n\nHi.\n"
    result = _invoke("notes", "-o", tmp_path, "--tags", "mine", input=pasted)
    assert result.exit_code == 0, result.output
    f = _only_session(tmp_path)
    meta = _meta(f)
    assert f.name == "2026-01-02T10-00-00.md"
    assert meta["sensitive"] == "true" and meta["tags"] == "[mine, hr]"
    assert f.read_text().count("Layoffs") == 1 and f.read_text().count("---\n") == 2
    assert "Layoffs" not in (tmp_path / "index.md").read_text()

    assert _invoke("notes", "-o", tmp_path / "x", input="---\na: b\n---\n\n").exit_code == 1


def test_tag_all_does_not_repeat_when_the_llm_adds_nothing(tmp_path, llm_calls):
    f = _raw_session(tmp_path, meta="tags: [llm-tag]\nuser_tags: [llm-tag]\n")
    for _ in range(3):
        assert _invoke("tag", "--all", "-o", tmp_path).exit_code == 0
    assert len(llm_calls) == 1
    assert _meta(f)["tags"] == "[llm-tag]" and _meta(f)["tags_model"]


def test_tag_does_each_file_once_and_keeps_links(tmp_path, monkeypatch, llm_calls):
    f = _raw_session(tmp_path)
    link = tmp_path / "link.md"
    link.symlink_to(f)
    monkeypatch.chdir(tmp_path)
    assert _invoke("tag", f.relative_to(tmp_path), link, "--all", "-o", tmp_path).exit_code == 0
    assert len(llm_calls) == 1
    assert link.is_symlink() and _meta(f)["tags"] == "[llm-tag]"


@pytest.mark.parametrize("command", ["polish", "summarize"])
def test_a_link_to_a_session_is_not_replaced(tmp_path, llm_calls, command):
    f = _raw_session(tmp_path)
    link = tmp_path / "link.md"
    link.symlink_to(f)
    assert _invoke(command, link, "-o", tmp_path).exit_code == 0
    assert link.is_symlink() and "LLM text." in f.read_text()
    assert not (tmp_path / "link.raw.md").exists()


def test_import_reads_yaml_as_the_api_does(tmp_path):
    from typer.testing import CliRunner

    from mic2md import cli

    def notes(front):
        text = f"---\n{front}\n---\nhej"
        args = ["notes", "-o", str(tmp_path / "out")]
        result = CliRunner().invoke(cli.app, args, input=text)
        assert result.exit_code == 0, result.output
        return result.output

    notes(
        "date: \"2026-09-23T10:00\" # x\nlanguage: SV # x\ntype: 'thoughts'\n"
        'meeting: "Budget: Q4"\nparticipants: "Bo, Åsa"'
    )
    (path,) = (tmp_path / "out" / "transcripts").rglob("*.md")
    assert path.parent.parent.name == "thoughts" and path.name == "2026-09-23T10-00-00-budget-q4.md"
    text = path.read_text()
    assert "\nlanguage: sv\n" in text and "\nmeeting: Budget: Q4\n" in text
    assert "\nparticipants: Bo, Åsa\n" in text
    assert "Can't read the date" in notes("date: i går")
