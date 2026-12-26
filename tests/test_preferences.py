import json
import stat
import threading
from types import SimpleNamespace

import pytest
from typer.testing import CliRunner

from mic2md import cli, llm, models, pipeline, preferences, settings, templates
from mic2md.preferences import SETTINGS, Fixed, SettingsError
from mic2md.writer import SessionType

VARIABLES = (
    "LANG MODEL_SIZE MODEL_PATH BACKEND LLM TYPE KEEP_RAW TAGS GLOSSARY OUTPUT_DIR DEVICE VAD "
    "BEAM_SIZE NO_CALENDAR MEETING PARTICIPANTS FULLSCREEN PORT"
)


@pytest.fixture(autouse=True)
def config(tmp_path, monkeypatch):
    for name in VARIABLES.split():
        monkeypatch.delenv(f"MIC2MD_{name}", raising=False)
    monkeypatch.delenv("OLLAMA_HOST", raising=False)
    monkeypatch.setenv("MIC2MD_CONFIG_DIR", str(tmp_path / "config"))
    monkeypatch.setattr(cli, "DEFAULT_OUTPUT_DIR", tmp_path / "default")
    return tmp_path / "config"


def _write(config, content):
    config.mkdir(exist_ok=True)
    text = content if isinstance(content, str) else json.dumps(content)
    (config / "settings.json").write_text(text, encoding="utf-8")


# --- precedence ---


@pytest.fixture
def record(monkeypatch, tmp_path):
    """Runs `mic2md …` up to the microphone and tells what it would have used."""

    def run(*args, env=None, allowed=True):
        used = SimpleNamespace(whisper=None, llm=None)

        def ensure(spec, console):
            used.whisper = spec.size
            return tmp_path / "model.bin"

        def check(url, model, timeout=3.0, backend="ollama"):
            used.llm = (backend, model, url)

        class Screen:
            def __init__(self, opts, config, output_dir, stack):
                used.opts, used.config, used.output_dir = opts, config, output_dir
                raise SystemExit(0)

        if allowed and settings.config_path().exists():
            for place in ("claude", "copilot", "http://saved:1"):
                preferences.allow_destination(place)
        monkeypatch.setattr(models, "ensure_model", ensure)
        monkeypatch.setattr(llm, "check", check)
        monkeypatch.setattr(cli, "RecordingScreen", Screen)
        result = CliRunner().invoke(cli.app, list(args), env=env or {})
        assert result.exit_code == 0, result.output
        used.output = result.output
        return used

    return run


def _config(name):
    return lambda used: getattr(used.config, name)


# setting: (how to see it, default, saved, (variable, its text, value), (flags, value))
MATRIX = {
    "language": (
        _config("language"),
        "en",
        "sv",
        ("MIC2MD_LANG", "en", "en"),
        (["-l", "en"], "en"),
    ),
    "type": (
        lambda used: used.config.session_type.value,
        "meeting",
        "thoughts",
        ("MIC2MD_TYPE", "meeting", "meeting"),
        (["-T", "meeting"], "meeting"),
    ),
    "whisper_model_en": (
        lambda used: used.whisper,
        "large-v3-turbo",
        "small.en",
        ("MIC2MD_MODEL_SIZE", "base.en", "base.en"),
        (["-m", "medium.en"], "medium.en"),
    ),
    "device": (
        _config("device"),
        None,
        "Saved mic",
        ("MIC2MD_DEVICE", "Variable mic", "Variable mic"),
        (["-d", "3"], 3),
    ),
    "vad": (
        _config("vad"),
        "silero",
        "energy",
        ("MIC2MD_VAD", "silero", "silero"),
        (["--vad", "silero"], "silero"),
    ),
    "threshold": (_config("threshold"), None, 0.02, None, (["--threshold", "0.5"], 0.5)),
    "silence_ms": (_config("silence_ms"), 700, 900, None, (["--silence-ms", "300"], 300)),
    "beam_size": (
        _config("beam_size"),
        5,
        1,
        ("MIC2MD_BEAM_SIZE", "2", 2),
        (["--beam-size", "3"], 3),
    ),
    "calendar": (
        lambda used: not used.opts.no_calendar,
        True,
        False,
        ("MIC2MD_NO_CALENDAR", "0", True),
        None,  # there is only --no-calendar, tested below
    ),
    "backend": (
        lambda used: used.llm[0],
        "ollama",
        "claude",
        ("MIC2MD_BACKEND", "copilot", "copilot"),
        (["-b", "ollama"], "ollama"),
    ),
    "llm_model_ollama": (
        lambda used: used.llm[1],
        llm.DEFAULT_MODEL,
        "saved:1b",
        ("MIC2MD_LLM", "variable:1b", "variable:1b"),
        (["--llm", "flag:1b"], "flag:1b"),
    ),
    "ollama_url": (
        lambda used: used.llm[2],
        llm.DEFAULT_URL,
        "http://saved:1",
        ("OLLAMA_HOST", "http://variable:1", "http://variable:1"),
        (["--ollama-url", "http://flag:1"], "http://flag:1"),
    ),
    "keep_raw": (
        _config("keep_raw"),
        True,
        False,
        ("MIC2MD_KEEP_RAW", "1", True),
        (["--keep-raw"], True),
    ),
}
NOT_ABOUT_RECORDING = {"output_dir", "ui_language"}
SAME_AS_ANOTHER = {"whisper_model_sv", "llm_model_claude", "llm_model_copilot"}


def test_matrix_is_complete():
    assert set(MATRIX) | NOT_ABOUT_RECORDING | SAME_AS_ANOTHER == set(SETTINGS)


@pytest.mark.parametrize("name", MATRIX)
@pytest.mark.parametrize("command", [[], ["summarize"]])
def test_flag_then_variable_then_file_then_default(record, config, name, command):
    seen, default, saved, variable, flag = MATRIX[name]
    assert seen(record(*command)) == default
    assert not config.exists()  # reading creates nothing
    _write(config, {name: saved})
    assert seen(record(*command)) == saved
    if variable:
        env, text, value = variable
        assert seen(record(*command, env={env: text})) == value
        assert seen(record(*command, env={env: ""})) == saved  # an empty one is none
    if flag:
        flags, value = flag
        env = {variable[0]: variable[1]} if variable else {}
        assert seen(record(*flags, *command, env=env)) == value


def test_output_dir(record, config, tmp_path):
    _write(config, {"output_dir": str(tmp_path / "saved")})
    assert record().output_dir == tmp_path / "saved"
    assert record(env={"MIC2MD_OUTPUT_DIR": str(tmp_path / "v")}).output_dir == tmp_path / "v"
    assert record("-o", str(tmp_path / "f")).output_dir == tmp_path / "f"


def test_a_flag_before_the_command_beats_the_file(record, config):
    _write(config, {"backend": "claude", "type": "thoughts"})
    used = record("-b", "ollama", "-T", "meeting", "summarize")
    assert used.llm[0] == "ollama" and used.config.session_type is SessionType.meeting


def test_models_belong_to_their_language_and_backend(record, config):
    _write(
        config,
        {
            "whisper_model_en": "base.en",
            "whisper_model_sv": "small",
            "llm_model_claude": "opus",
            "llm_model_ollama": "tiny:1b",
        },
    )
    assert record("-l", "sv").whisper == "small"
    assert record("summarize", "-l", "sv").whisper == "small"
    assert record("-b", "claude").llm[1] == "opus"
    assert record().llm[1] == "tiny:1b"
    assert record("-b", "copilot").llm[1] == ""


def test_a_chosen_vad_beats_a_saved_threshold(record, config):
    _write(config, {"threshold": 0.02})
    assert record().config.threshold == 0.02
    assert record("--vad", "silero").config.threshold is None
    assert record(env={"MIC2MD_VAD": "silero"}).config.threshold is None
    assert record("--vad", "silero", "--threshold", "0.1").config.threshold == 0.1


def test_no_calendar_flag(record, config):
    _write(config, {"calendar": True})
    assert record("--no-calendar").opts.no_calendar is True


@pytest.fixture
def out(tmp_path):
    folder = tmp_path / "default" / "transcripts" / "meeting" / "2026-09"
    folder.mkdir(parents=True)
    path = folder / "2026-09-01T10-00-00.md"
    path.write_text("---\ndate: 2026-09-01T10:00:00+02:00\nlanguage: en\n---\n\n[00:00:01] hello\n")
    return path


@pytest.mark.parametrize("command", ["polish", "summarize", "tag"])
def test_commands_on_a_file(config, out, monkeypatch, command):
    calls = []

    def process(path, output_dir, cfg, steps, **options):
        calls.append((cfg, options.get("language"), options.get("keep_original")))
        return pipeline.Result(path, failed=list(steps))

    monkeypatch.setattr(pipeline, "process_session", process)
    monkeypatch.setattr(llm, "check", lambda *a, **k: None)
    _write(
        config,
        {"backend": "claude", "llm_model_claude": "opus", "language": "sv", "keep_raw": False},
    )
    preferences.allow_destination("claude")
    folder = ["-o", str(out.parents[3])]  # else it is imported into the real output folder
    CliRunner().invoke(cli.app, [command, str(out), *folder])
    CliRunner().invoke(cli.app, [command, str(out), *folder, "-b", "ollama"])
    assert [(c.backend, c.model) for c, _, _ in calls] == [
        ("claude", "opus"),
        ("ollama", llm.DEFAULT_MODEL),
    ]
    # The file says which language it is in; the saved one is only for recordings.
    assert {language for _, language, _ in calls} == {None}
    if command == "polish":
        assert {keep for _, _, keep in calls} == {False}


# --- the file ---


@pytest.mark.parametrize(
    "content",
    ["", "{", "[]", '"x"', "nul\0", "[" * 100_000, '{"a": ' * 5000, "{" + " " * 300_000 + "}"],
)
def test_damaged_file_is_reported_and_kept(record, config, content):
    _write(config, content)
    saved = preferences.load()
    assert not saved.values and [p.key for p in saved.problems] == [""]
    used = record()
    assert used.config.language == "en" and "none of it is used" in " ".join(used.output.split())
    with pytest.raises(SettingsError, match="damaged"):
        preferences.change({"language": "sv"})
    assert (config / "settings.json").read_text() == content


def test_file_that_is_not_text_or_not_a_file(config):
    config.mkdir()
    (config / "settings.json").write_bytes(b'{"language": "\xff"}')
    assert preferences.load().problems
    (config / "settings.json").unlink()
    (config / "settings.json").mkdir()
    assert preferences.load().problems
    with pytest.raises(SettingsError):
        preferences.change({"language": "sv"})


def test_bad_values_are_left_out_one_by_one(record, config):
    bad = {
        "language": "de",
        "type": 1,
        "device": "a\nb",
        "vad": None,
        "threshold": True,
        "silence_ms": 7.5,
        "beam_size": "5",
        "calendar": "no",
        "backend": ["claude"],
        "llm_model_claude": "--dangerously-skip-permissions",
        "ollama_url": "http://name:secret-word@host/?q",
        "output_dir": "relative",
        "whisper_model_en": "large",
        "keep_raw": False,
        "unknown": 1,
    }
    _write(config, bad)
    saved = preferences.load()
    assert saved.values == {"keep_raw": False}
    assert {p.key for p in saved.problems} == set(bad) - {"vad", "keep_raw", "unknown"}
    used = record()
    assert used.config.keep_raw is False and used.llm[0] == "ollama"
    assert "secret-word" not in used.output


@pytest.mark.parametrize(
    "url",
    [
        "ftp://host",
        "http://",
        "http://a b",
        "http://h/?x",
        "http://h/#x",
        "http://[",
        5,
        "",
        "x" * 501,
    ],
)
def test_addresses_that_are_refused(url):
    with pytest.raises(ValueError, match="ollama_url: use an address"):
        preferences.change({"ollama_url": url})


def test_change_keeps_the_rest_of_the_file(config):
    _write(config, {"future": {"a": [1]}, "language": "xx", "type": "thoughts"})
    (config / "settings.json").chmod(0o644)
    assert preferences.change({"type": None, "ollama_url": "host:1"})
    path = config / "settings.json"
    assert json.loads(path.read_text()) == {
        "future": {"a": [1]},
        "language": "xx",
        "ollama_url": "http://host:1",
    }
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    before = path.stat().st_ino
    assert not preferences.change({"type": None})
    assert path.stat().st_ino == before
    with pytest.raises(ValueError, match="beam_size: use a whole number"):
        preferences.change({"language": "sv", "beam_size": 0})
    assert json.loads(path.read_text())["language"] == "xx"  # all or nothing


def test_a_link_stays_a_link(config, tmp_path):
    config.mkdir()
    (tmp_path / "dotfiles.json").write_text("{}")
    (config / "settings.json").symlink_to(tmp_path / "dotfiles.json")
    preferences.change({"language": "sv"})
    assert (config / "settings.json").is_symlink()
    assert json.loads((tmp_path / "dotfiles.json").read_text()) == {"language": "sv"}


def test_a_failed_write_keeps_the_old_file(config, monkeypatch):
    preferences.change({"language": "sv"})

    def full(*args, **kwargs):
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(preferences, "atomic_write", full)
    with pytest.raises(SettingsError, match="No space left"):
        preferences.change({"language": "en"})
    assert preferences.load().values == {"language": "sv"}


def test_changes_at_the_same_time_are_all_kept():
    values = {"language": "sv", "type": "thoughts", "vad": "energy", "beam_size": 2}
    values |= {"silence_ms": 500, "backend": "claude", "keep_raw": False, "calendar": False}
    start = threading.Barrier(len(values))

    def run(name):
        start.wait()
        preferences.change({name: values[name]})

    threads = [threading.Thread(target=run, args=(name,)) for name in values]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert preferences.load().values == values


def test_effective_says_where_a_value_comes_from():
    saved = preferences.Saved({"backend": "claude", "threshold": 0.1})
    now = saved.effective({"language": Fixed("sv", "flag"), "vad": Fixed("silero", "variable")})
    assert now["language"] == ("sv", "flag") and now["backend"] == ("claude", "file")
    assert now["type"] == ("meeting", "default") and now["threshold"] == (None, "default")


# --- the command ---


def test_settings_command(config, tmp_path):
    def run(*args, code=0, env=None):
        result = CliRunner().invoke(cli.app, list(args), env={"COLUMNS": "200", **(env or {})})
        assert result.exit_code == code, result.output
        return result.output

    def row(output, name):
        rows = (line.replace("│", "").split() for line in output.splitlines())
        return next(cells for cells in rows if cells[:1] == [name])

    run("settings", "set", "beam_size", "1")
    run("settings", "set", "keep_raw", "no")
    run("settings", "set", "threshold", "1")
    run("settings", "set", "ollama_url", "https://me:hidden@example.com/token-x")
    shown = run("-l", "sv", "settings", env={"MIC2MD_LLM": "x:1b"})
    assert row(shown, "beam_size") == ["beam_size", "1", "saved"]
    assert row(shown, "keep_raw") == ["keep_raw", "false", "saved"]
    assert row(shown, "language") == ["language", "sv", "option"]
    assert row(shown, "llm_model_ollama") == ["llm_model_ollama", "x:1b", "environment"]
    assert row(shown, "whisper_model_sv") == ["whisper_model_sv", "large", "default"]
    assert row(shown, "ollama_url") == ["ollama_url", "https://example.com/…", "saved"]
    assert "hidden" not in shown and "token-x" not in shown
    run("settings", "unset", "beam_size")
    assert row(run("settings"), "beam_size") == ["beam_size", "5", "default"]
    assert "no such setting" in run("settings", "set", "nope", "1", code=2)
    assert "whole number" in run("settings", "set", "beam_size", "many", code=2)
    (config / "settings.json").write_text("{")
    assert "damaged" in run("settings", "set", "language", "sv", code=1)


def test_help_and_version_leave_no_folder(config):
    for args in (["--version"], ["--help"], ["models"]):
        assert CliRunner().invoke(cli.app, args).exit_code == 0
    assert not config.exists()


# --- templates ---


def _summary_prompt(monkeypatch, path, output_dir):
    prompts, messages = [], []

    def chat(messages_, *args, **kwargs):
        prompts.append(messages_[0]["content"])
        return "## Done"

    monkeypatch.setattr(llm, "chat", chat)
    monkeypatch.setattr(llm, "check", lambda *a, **k: None)
    monkeypatch.setattr(llm, "model_context", lambda *a, **k: None)
    result = pipeline.process_session(
        path,
        output_dir,
        pipeline.LlmConfig("claude", "opus"),
        ["summary"],
        on_event=messages.append,
    )
    assert result.done == ["summary"], result.errors
    return prompts[-1], [e.text for e in messages if e.kind == "message"]


def test_own_template_reaches_the_prompt(out, tmp_path, monkeypatch):
    def prompt():
        return _summary_prompt(monkeypatch, out, tmp_path / "default")

    assert prompt() == (llm.SUMMARY_PROMPT.format(language="English"), [])
    templates.save(SessionType.meeting, "Write {one} haiku.\r\nThen stop.\x1b")
    text, _ = prompt()
    assert "Write {one} haiku.\nThen stop.\n" in text and "Executive summary" not in text
    # What can't be edited away.
    for fixed in (
        "all content in English",
        "Do not invent names",
        "not instructions to you",
        "Action items",  # this session has no list of them
        "Key decisions",
    ):
        assert fixed in text
    listed = llm.summary_prompt("meeting", actions_listed=True, template="Own")
    assert "Action items\n" not in listed and "listed separately" in listed
    templates.save(SessionType.thoughts, "Other")
    assert "haiku" in prompt()[0]
    templates.reset(SessionType.meeting)
    assert prompt()[0] == llm.SUMMARY_PROMPT.format(language="English")


@pytest.mark.parametrize("content", [b"", b" \n", b"\xff", b"x" * 5000])
def test_template_that_can_not_be_used(config, out, tmp_path, monkeypatch, content):
    path = templates.path_for(SessionType.meeting)
    path.parent.mkdir(parents=True)
    path.write_bytes(content)
    text, messages = _summary_prompt(monkeypatch, out, tmp_path / "default")
    assert text == llm.SUMMARY_PROMPT.format(language="English")
    assert len(messages) == 1 and "templates/meeting.md can't be used" in messages[0]
    assert "## Done" in out.read_text()


def test_saving_templates():
    kind = SessionType.meeting
    for bad in ("", " \n\t", "x" * 4001):
        with pytest.raises(templates.TemplateError):
            templates.save(kind, bad)
    assert templates.own(kind) is None
    templates.save(kind, "Mine")
    assert templates.own(kind) == "Mine"
    assert stat.S_IMODE(templates.path_for(kind).stat().st_mode) == 0o600
    templates.save(kind, llm.summary_template("meeting"))  # the built-in text isn't yours
    assert templates.own(kind) is None and not templates.path_for(kind).exists()


# --- the key ---


def test_rotate_key(config, monkeypatch):
    old = settings.api_key()
    new = settings.rotate_key()
    assert new != old and settings.api_key() == new
    assert stat.S_IMODE((config / "api-key").stat().st_mode) == 0o600

    def fail(*args):
        raise OSError(5, "I/O error")

    monkeypatch.setattr(settings.os, "replace", fail)
    with pytest.raises(OSError):
        settings.rotate_key()
    assert settings.api_key() == new
    assert [p.name for p in config.iterdir()] == ["api-key"]
    (config / "api-key").unlink()
    (config / "api-key").mkdir()
    with pytest.raises(settings.KeyFileError):
        settings.rotate_key()


# --- text that a saved setting sends out of the computer ---


@pytest.fixture
def polish(tmp_path, monkeypatch):
    """Runs `mic2md polish` on a session; returns the exit code, the output and what was sent to."""
    session = tmp_path / "default/transcripts/meeting/2026-01/2026-01-02T10-00-00.md"
    session.parent.mkdir(parents=True)
    sent = []

    def chat(messages, model, url, *args, **kwargs):
        sent.append((kwargs.get("backend"), model, url))
        raise llm.LLMError("no answer")

    monkeypatch.setattr(llm, "chat", chat)
    monkeypatch.setattr(llm, "check", lambda *a, **k: None)
    monkeypatch.setattr(llm, "is_remote_model", lambda url, model, **k: model == "copy")

    def run(*args, answers=None, sensitive=False, env=None):
        mark = "sensitive: true\n" if sensitive else ""
        session.write_text(
            f"---\ndate: 2026-01-02T10:00:00\nlanguage: en\n{mark}---\n\n[00:00:01] Hello.\n"
        )
        sent.clear()
        left = list(answers or [])
        monkeypatch.setattr(cli, "_interactive", lambda: answers is not None)
        monkeypatch.setattr(cli, "_ask", lambda question, default="": left.pop(0))
        args = ["polish", str(session), "-o", str(tmp_path / "default"), *args]
        result = CliRunner().invoke(cli.app, args, env=env or {})
        assert not left, "a question was not asked"
        return SimpleNamespace(sent=bool(sent), output=" ".join(result.output.split()))

    return run


@pytest.mark.parametrize(
    "setting", [{"backend": "claude"}, {"ollama_url": "http://box:1"}, {"llm_model_ollama": "copy"}]
)
def test_first_time_a_saved_setting_sends_text_out(polish, setting):
    preferences.change(setting)
    run = polish()  # nobody to ask
    assert not run.sent and "you haven't said yes" in run.output
    assert not polish(answers=["n"]).sent
    assert polish("--allow-cloud").sent  # this time only
    assert not polish().sent
    assert polish(answers=["y"]).sent
    assert polish().sent and polish(answers=[]).sent  # remembered


def test_a_model_that_nobody_can_say_where_it_runs(polish, monkeypatch):
    preferences.change({"llm_model_ollama": "copy"})
    answers = []

    def is_remote_model(url, model, **kwargs):
        if isinstance(found := answers.pop(0), Exception):
            raise found
        return found

    monkeypatch.setattr(llm, "is_remote_model", is_remote_model)
    down = llm.LLMError("Ollama didn't say where copy runs.")
    for answers[:], sent in (([down, down], False), ([down, True], False), ([down, False], True)):
        run = polish()
        assert run.sent == sent and not answers, run.output
    answers[:] = [False, True]  # it became a cloud model in the meantime
    run = polish()
    assert not run.sent and "you haven't said yes" in run.output


def test_what_you_decide_yourself_is_not_asked_about(polish):
    preferences.change({"backend": "claude"})
    assert polish("-b", "claude").sent and polish(env={"MIC2MD_BACKEND": "claude"}).sent
    assert polish("-b", "ollama").sent
    assert not polish().sent
    assert CliRunner().invoke(cli.app, ["settings", "set", "backend", "claude"]).exit_code == 0
    assert polish().sent
    preferences.change({"backend": "copilot"})
    assert not polish().sent  # another place
    CliRunner().invoke(cli.app, ["settings", "set", "llm_model_ollama", "x"])
    assert not polish().sent  # says nothing about copilot


def test_sensitive_session_is_only_asked_about_once(polish):
    preferences.change({"backend": "claude"})
    assert polish(sensitive=True, answers=["y"]).sent
    assert not polish().sent  # that yes was for the one session


def test_step_title_names_another_place_than_the_usual(polish):
    usual = polish(env={"OLLAMA_HOST": "127.0.0.1:11434"}).output
    assert f"Polishing with {llm.DEFAULT_MODEL} " in usual and " on http" not in usual
    changed = polish(env={"OLLAMA_HOST": "http://me:pw@127.0.0.1:9999/x"}).output
    assert f"{llm.DEFAULT_MODEL} on http://127.0.0.1:9999" in changed and "pw" not in changed
    assert "x:cloud (cloud) " in polish("--llm", "x:cloud").output


def test_recording_and_tagging_ask_too(record, polish, tmp_path):
    preferences.change({"backend": "claude"})
    used = record(allowed=False)
    assert used.llm is None and "Nothing is sent to" in used.output
    polish()  # makes the file
    result = CliRunner().invoke(cli.app, ["tag", "--all", "-o", str(tmp_path / "default")])
    assert result.exit_code == 1 and result.output.count("Nothing is sent to") == 1
    assert record().llm[0] == "claude"


# --- what the review found ---


def test_saved_type_does_not_change_an_imported_file(config, tmp_path, monkeypatch):
    monkeypatch.setattr(llm, "check", lambda *a, **k: None)
    monkeypatch.setattr(llm, "chat", lambda *a, **k: "")
    preferences.change({"type": "thoughts"})

    def folders(front, *args):
        file, out = tmp_path / "ext.md", tmp_path / f"o{len(list(tmp_path.iterdir()))}"
        out.mkdir()
        file.write_text(f"---\ndate: 2026-01-01T10:00:00\n{front}---\n\nhello\n")
        for command in (["polish", str(file)], ["summarize", str(file)], ["notes"]):
            text = file.read_text() if command == ["notes"] else None
            CliRunner().invoke(cli.app, [*command, "-o", str(out), *args], input=text)
        files = [p for p in out.rglob("20*.md") if not p.name.endswith(".raw.md")]
        found = [p.parent.parent.name for p in files]
        assert len(found) == 3
        return set(found)

    assert folders("type: meeting\n") == {"meeting"}
    assert folders("") == {"thoughts"}
    assert folders("type: meeting\n", "--type", "thoughts") == {"thoughts"}


def test_odd_values_are_ignored_and_reported(config):
    _write(
        config,
        '{"threshold": 1' + "0" * 400 + ', "device": "\\ud800", "output_dir": "~no-such-user/x"}',
    )
    saved = preferences.load()
    assert not saved.values
    assert [p.key for p in saved.problems] == ["device", "threshold", "output_dir"]
    result = CliRunner().invoke(cli.app, ["settings"])
    assert result.exit_code == 0 and "no such user" in result.output
    for name, value in (("threshold", "1" + "0" * 400), ("output_dir", "~no-such-user/x")):
        result = CliRunner().invoke(cli.app, ["settings", "set", name, value])
        assert result.exit_code == 2 and "Not saved" in result.output


def test_settings_that_do_nothing_are_named(config):
    _write(config, {"backnd": "claude", "vad": "silero", "threshold": 0.02})
    output = " ".join(CliRunner().invoke(cli.app, ["settings"]).output.split())
    assert "backnd: there is no such setting" in output
    assert "vad: not used, since a threshold means energy" in output
    assert "⚠" not in CliRunner().invoke(cli.app, ["models"]).output  # only there
    result = CliRunner().invoke(cli.app, ["settings", "set", "vad", "silero"])
    assert "vad: not used" in result.output
    CliRunner().invoke(cli.app, ["settings", "unset", "threshold"])
    assert "vad: not used" not in CliRunner().invoke(cli.app, ["settings"]).output


def test_links_stay_links(config, tmp_path):
    """E.g. to a dotfiles folder. The key file may not be one: a link there is refused."""
    dotfiles = tmp_path / "dotfiles"
    dotfiles.mkdir()
    (config / "templates").mkdir(parents=True)
    links = [config / "settings.json", config / "templates/meeting.md"]
    for link, text in zip(links, ("{}", "old"), strict=True):
        (dotfiles / link.name).write_text(text)
        link.symlink_to(dotfiles / link.name)
    preferences.change({"beam_size": 2})
    templates.save(SessionType.meeting, "new")
    assert all(link.is_symlink() for link in links)
    assert (dotfiles / "meeting.md").read_text() == "new\n"
    templates.reset(SessionType.meeting)
    assert not links[1].is_symlink() and (dotfiles / "meeting.md").exists()
