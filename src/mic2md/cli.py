"""Command line interface: record, transcribe live, save Markdown, polish with Ollama."""

from __future__ import annotations

import os
import signal
import sys
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import ExitStack, contextmanager, nullcontext, suppress
from dataclasses import dataclass, field
from datetime import datetime
from enum import StrEnum
from pathlib import Path
from typing import Annotated

import httpx
import typer
from rich.console import Console
from rich.live import Live
from rich.markup import escape
from rich.rule import Rule
from rich.table import Table
from typer.core import TyperGroup

from mic2md import __version__, index, keys, llm, models, pipeline, preferences
from mic2md import engine as engine_module
from mic2md.audio import MicStream, list_input_devices
from mic2md.edit import replaces_edited
from mic2md.engine import AlreadyRecording, RecordingConfig, RecordingEngine
from mic2md.pipeline import LlmConfig
from mic2md.transcriber import GLOSSARY_FILE, read_glossary, word_key
from mic2md.ui import LiveView, LlmProgress, highlight_uncertain
from mic2md.writer import (
    DEFAULT_TYPE,
    MAX_TAGS,
    SessionType,
    SessionWriter,
    clean_line,
    drop_gaps,
    format_tags,
    import_document,
    is_raw_path,
    merge_tags,
    normalize_tag,
    parse_document,
    parse_tags,
    polish_source,
    session_type,
    split_front_matter,
    user_tags,
)
from mic2md.yaml_values import read_values

# The UI goes to stderr so stdout can be piped (e.g. `mic2md | pbcopy`).
console = Console(stderr=True)

_SAVED_KEY = "mic2md.saved"


class SettingsGroup(TyperGroup):
    """Gives every command the saved settings as Click's ``default_map``: they come after options
    and environment variables, and before the defaults in the code."""

    def make_context(self, info_name, args, parent=None, **extra):
        saved = preferences.load()
        for problem in saved.problems:
            console.print(f"[yellow]⚠[/] {escape(str(problem))}", soft_wrap=True)
        params = {
            s.param: saved.values[s.name]
            for s in preferences.SETTINGS.values()
            if s.param and s.name in saved.values
        }
        if "calendar" in saved.values:
            params["no_calendar"] = not saved.values["calendar"]
        # A command gets a setting where it reads the environment variable: `polish --lang` has
        # none, since a default must not override the language in the file.
        extra["default_map"] = params | {
            name: {p.name: params[p.name] for p in command.params if p.envvar and p.name in params}
            for name, command in self.commands.items()
        }
        ctx = super().make_context(info_name, args, parent, **extra)
        ctx.meta[_SAVED_KEY] = saved  # shared with the commands' contexts
        return ctx


app = typer.Typer(
    cls=SettingsGroup,
    add_completion=False,
    no_args_is_help=False,
    rich_markup_mode="rich",
    help="Real-time voice-to-text. Speak, watch the text appear, get a polished Markdown file.",
    epilog="Without a command it records and summarizes (same as `summarize`). --backend, "
    "--llm, --lang, --ollama-url, "
    "--output-dir and --glossary also apply to the commands, before or after the command "
    "name, e.g. "
    "[bold]mic2md -b claude summarize FILE[/] or [bold]mic2md summarize FILE -b claude[/]. "
    "For lower GPU load: "
    "[bold]mic2md -m small.en --beam-size 1 --vad energy[/].",
)

DEFAULT_OUTPUT_DIR = Path.home() / "Documents" / "mic2md"
DEFAULT_PORT = 8765  # of `mic2md web`


class Backend(StrEnum):
    ollama = "ollama"
    claude = "claude"
    copilot = "copilot"


BackendOpt = Annotated[
    Backend,
    typer.Option(
        "--backend",
        "-b",
        envvar="MIC2MD_BACKEND",
        help="LLM backend: local Ollama, Claude via `claude -p` or GitHub Copilot via "
        "`copilot -p` (the last two send the text to the cloud).",
    ),
]
ModelOpt = Annotated[
    str | None,
    typer.Option(
        "--llm",
        envvar="MIC2MD_LLM",
        help=f"Model name. ollama: any pulled model (default {llm.DEFAULT_MODEL}). "
        f"claude: {llm.DEFAULT_CLAUDE_MODEL} (default), opus, fable, haiku or a full model ID. "
        "copilot: e.g. gpt-5.4 (default: Copilot's own).",
    ),
]
TypeOpt = Annotated[
    SessionType | None,
    typer.Option(
        "--type",
        "-T",
        envvar="MIC2MD_TYPE",
        help="Kind of recording: meeting (calendar lookup, meeting notes; the default) or "
        "thoughts (no calendar, ideas and next steps). Sets the folder under transcripts/.",
    ),
]
KeepRawOpt = Annotated[
    bool,
    typer.Option(
        "--keep-raw/--no-keep-raw",
        envvar="MIC2MD_KEEP_RAW",
        help="Keep the original transcript as <name>.raw.md beside the session file when the "
        "polished text replaces it.",
    ),
]
TagsOpt = Annotated[
    str,
    typer.Option(
        "--tags",
        envvar="MIC2MD_TAGS",
        help=f"Your own tags, comma-separated (at most {MAX_TAGS}). They come before the LLM's "
        "tags and are never replaced by them.",
    ),
]
SensitiveOpt = Annotated[
    bool,
    typer.Option(
        "--sensitive",
        help="Mark a new recording or import as sensitive: no title in the file name, a neutral "
        "title in index.md, and no text to a cloud LLM unless you confirm it.",
    ),
]
AllowCloudOpt = Annotated[
    bool,
    typer.Option(
        "--allow-cloud",
        help="Let this run send sensitive sessions to a cloud LLM without asking.",
    ),
]
ReplaceEditedOpt = Annotated[
    bool,
    typer.Option(
        "--replace-edited",
        help="Replace a text or summary that you have changed without asking.",
    ),
]
GlossaryOpt = Annotated[
    Path | None,
    typer.Option(
        "--glossary",
        envvar="MIC2MD_GLOSSARY",
        exists=True,
        dir_okay=False,
        help="Names and terms, one per line, that Whisper and the LLM should spell correctly. "
        f"Default: {GLOSSARY_FILE} in the output folder, if it exists.",
    ),
]


class Lang(StrEnum):
    en = "en"
    sv = "sv"


class Vad(StrEnum):
    silero = "silero"
    energy = "energy"


def _version(value: bool) -> None:
    if value:
        console.print(f"mic2md {__version__}")
        raise typer.Exit()


def _parse_device(device: str | None) -> int | str | None:
    if device is None:
        return None
    return int(device) if device.isdigit() else device


def _print_devices() -> None:
    table = Table(title="Input devices", show_edge=False)
    table.add_column("ID", justify="right")
    table.add_column("Name")
    table.add_column("")
    for idx, name, is_default in list_input_devices():
        table.add_row(str(idx), name, "[green]default[/]" if is_default else "")
    console.print(table)


# Options that may also be given before a subcommand (`mic2md -b claude summarize F`).
SHARED_OPTIONS = (
    "lang",
    "backend",
    "llm_model",
    "ollama_url",
    "output_dir",
    "glossary",
    "session_type",
    "keep_raw",
    "tags",
    "sensitive",
    "allow_cloud",
)


def _source(ctx: typer.Context, name: str) -> str | None:
    # As a name: ParameterSource lives in click or in typer's private copy of it.
    return getattr(ctx.get_parameter_source(name), "name", None)


def _from_command_line(ctx: typer.Context, name: str) -> bool:
    return _source(ctx, name) == "COMMANDLINE"


def _saved(ctx: typer.Context) -> preferences.Saved:
    return ctx.meta.get(_SAVED_KEY) or preferences.Saved()


def _fixed_settings(ctx: typer.Context) -> dict[str, preferences.Fixed]:
    """The settings that an option or an environment variable decides in this run, for the server
    and `mic2md settings`."""
    contexts = [ctx, *([ctx.parent] if ctx.parent else [])]

    def given(param: str) -> preferences.Fixed | None:
        for name, source in (("COMMANDLINE", "flag"), ("ENVIRONMENT", "variable")):
            for c in contexts:
                if _source(c, param) == name:
                    value = c.params[param]
                    return preferences.Fixed(getattr(value, "value", value), source)
        return None

    fixed = {
        s.name: found
        for s in preferences.SETTINGS.values()
        if s.param and (found := given(s.param))
    }
    if found := given("no_calendar"):
        fixed["calendar"] = preferences.Fixed(not found.value, found.source)
    if found := given("llm_model"):
        fixed |= {f"llm_model_{backend}": found for backend in llm.BACKENDS}
    if found := given("model_path"):
        fixed |= {
            f"whisper_model_{lang}": preferences.Fixed(Path(found.value).stem, found.source)
            for lang in models.REGISTRY
        }
    elif found := given("model_size"):
        # One size for every language, though it only exists for one of them.
        fixed |= {
            f"whisper_model_{lang}": preferences.Fixed(
                found.value if found.value in sizes else None, found.source
            )
            for lang, sizes in models.REGISTRY.items()
        }
    return fixed


def _inherit(ctx: typer.Context, name: str, value):
    """Use the top-level value of a shared option unless the subcommand got it on its own
    command line. A command-line value beats one from an environment variable."""
    parent = ctx.obj or {}
    if name in parent and not _from_command_line(ctx, name):
        return parent[name]
    return value


def _emit_stdout(text: str) -> None:
    """When stdout is redirected, hand the final document to it."""
    if not sys.stdout.isatty():
        sys.stdout.write(text.rstrip() + "\n")
        sys.stdout.flush()


# The signal that asked this program to end (SIGTERM, SIGHUP) while it was busy; 0 if none did.
_ended_by = 0
# What such a signal does now; None when it isn't handled here.
_on_end: Callable[[], None] | None = None


@contextmanager
def _saves_when_ended(stop: Callable[[], None]) -> Iterator[None]:
    """Inside this, a logout, `kill` or a closed terminal calls ``stop`` instead of ending the
    program at once. The caller saves what there is and calls ``_exit_if_ended``.

    Inside another one it only changes what is called, also if the signal has come already."""
    global _ended_by, _on_end
    if _on_end is not None:
        outer, _on_end = _on_end, stop
        try:
            if _ended_by:
                stop()
            yield
        finally:
            _on_end = outer
        return
    _ended_by, _on_end = 0, stop
    terminal = console.is_terminal  # asked now: one that is gone says no

    def handler(signum: int, frame: object) -> None:
        global _ended_by
        if _ended_by:
            return
        _ended_by = signum
        if signum == signal.SIGHUP and terminal:
            # The terminal is gone, and writing to it would fail in the middle of the saving.
            with suppress(OSError):
                null = os.open(os.devnull, os.O_WRONLY)
                os.dup2(null, 2)
                os.close(null)
        _on_end()

    before = []
    if threading.current_thread() is threading.main_thread():
        # One that is ignored (nohup) stays ignored.
        before = [
            s for s in (signal.SIGTERM, signal.SIGHUP) if signal.getsignal(s) is signal.SIG_DFL
        ]
    for signum in before:
        signal.signal(signum, handler)
    try:
        yield
    finally:
        for signum in before:
            signal.signal(signum, signal.SIG_DFL)
        _on_end = None


@contextmanager
def _whole_run() -> Iterator[None]:
    """From the start of a recording to the last LLM step, so that no moment between the two ends
    the program with the terminal as the fullscreen view had it. What runs then goes on to the next
    ``_exit_if_ended``."""
    with _saves_when_ended(lambda: None):
        yield
        _exit_if_ended()


def _exit_now() -> None:
    raise SystemExit(128 + _ended_by)


def _exit_if_ended() -> None:
    if _ended_by:
        raise typer.Exit(128 + _ended_by)


def _ask(question: str, default: str = "") -> str:
    """Prompt on stderr (stdout is reserved for the document); Enter or EOF keeps the default."""
    hint = f"[{default}]" if default else "(Enter for none)"
    try:
        with _saves_when_ended(_exit_now) if _on_end else nullcontext():
            answer = console.input(f"{question} [dim]{escape(hint)}[/]: ")
    except EOFError:
        return default
    return clean_line(answer) or default


def _parse_when(text: str) -> datetime | None:
    """Accept ISO 8601 or ``YYYY-MM-DD HH:MM[:SS]``; returns local, timezone-aware time."""
    try:
        return datetime.fromisoformat(text.strip()).astimezone()
    except ValueError:
        return None


def _normalize_participants(text: str) -> str:
    return ", ".join(name for p in text.split(",") if (name := clean_line(p)))


def _own_tags(text: str) -> dict[str, str]:
    """Front matter for ``--tags``: ``tags:`` (everything shown) and ``user_tags:`` (yours)."""
    given = parse_tags(text.replace("\n", ","))
    tags = merge_tags(given, [])
    if len({t for g in given if (t := normalize_tag(g))}) > MAX_TAGS:
        console.print(f"[yellow]⚠ At most {MAX_TAGS} tags; using the first {MAX_TAGS}.[/]")
    return {"tags": format_tags(tags), "user_tags": format_tags(tags)} if tags else {}


def _meeting_meta() -> dict[str, str]:
    """Front matter for the current meeting, from the calendar or else asked interactively."""
    from mic2md import meetings

    found: list[meetings.Meeting] = []
    try:
        with console.status("Checking calendar…"):
            found = meetings.current_meetings()
        for meeting in found:  # anyone can send an invitation
            meeting.title = clean_line(meeting.title)
            meeting.participants = [clean_line(p) for p in meeting.participants]
    except Exception as e:  # never block a recording on the calendar
        console.print(f"[yellow]⚠ Calendar lookup skipped:[/] {e}")
    meeting = _choose_meeting(found)
    if meeting:
        console.print(f"Meeting: {meeting.title}", style="dim", markup=False, highlight=False)
        return {"meeting": meeting.title, "participants": ", ".join(meeting.participants)}
    if not sys.stdin.isatty():
        return {"meeting": "", "participants": ""}
    if not found:
        console.print("[dim]No meeting in the calendar right now.[/]")
    return {
        "meeting": _ask("Meeting name"),
        "participants": _normalize_participants(_ask("Participants, comma-separated")),
    }


def _session_meta(opts: RecordOptions) -> dict[str, str]:
    """Meeting front matter for a new recording; thoughts never look at the calendar.

    A given --meeting or --participants (for a caller such as McBrain) is used as it is:
    no calendar lookup and no prompts. Thoughts ignore both options."""
    if opts.session_type is not SessionType.meeting:
        return {}
    if opts.meeting or opts.participants:
        return {
            "meeting": clean_line(opts.meeting),
            "participants": _normalize_participants(opts.participants),
        }
    if opts.no_calendar:
        return {}
    return _meeting_meta()


def _meeting_line(meeting) -> str:
    """``10:00–10:30  Standup  (3 people)`` for the meeting picker."""
    when = ""
    if meeting.start and meeting.end:
        when = f"{meeting.start:%H:%M}–{meeting.end:%H:%M}  "
    people = len(meeting.participants)
    count = f"  ({people} {'person' if people == 1 else 'people'})" if people else ""
    return f"{when}{meeting.title or '(no title)'}{count}"


def _choose_meeting(found: list):
    """The meeting to record; asks which one when several are scheduled right now.

    The first one (the one starting last) is the default, also without a terminal.
    0 means none of them: the caller then asks for a name like when there is no meeting.
    """
    if len(found) < 2:
        return found[0] if found else None
    if not sys.stdin.isatty():
        console.print(f"[dim]{len(found)} meetings right now; using the one that started last.[/]")
        return found[0]
    console.print(f"[bold]{len(found)} meetings right now:[/]")
    for i, meeting in enumerate(found, 1):
        console.print(f"  [cyan]{i}[/]  {escape(_meeting_line(meeting))}", highlight=False)
    console.print("  [cyan]0[/]  [dim]none of these[/]")
    while True:
        answer = _ask("Which meeting?", "1")
        if answer.isdigit() and int(answer) <= len(found):
            return found[int(answer) - 1] if int(answer) else None
        console.print(f"[yellow]Choose a number from 0 to {len(found)}.[/]")


def _update_index(output_dir: Path) -> None:
    try:
        path = index.update(output_dir)
    except OSError as e:
        _say_index(None, str(e))
    else:
        _say_index(path)


def _say_index(path: Path | None, error: str = "") -> None:
    if path is None:
        _say(f"[yellow]⚠ Could not update the index:[/] {escape(error)}")
    else:
        _say(f"[dim]Index updated: {path}[/]", highlight=False, soft_wrap=True)


class Screen:
    """Keeps the fullscreen view on the alternate screen from recording through the LLM passes.

    While it is up nothing may print: messages (``_say``) go to the view's log, LLM output to
    its transcript panel, and both are replayed into the scrollback when it closes.
    """

    def __init__(self, view: LiveView) -> None:
        self.view = view
        # (renderable, console.print kwargs) to print once the alternate screen is gone.
        self.replay: list[tuple[object, dict]] = []
        self._stack = ExitStack()
        self.keys: keys.KeyReader | None = None

    def __enter__(self) -> Screen:
        global _screen
        self.keys = self._stack.enter_context(keys.KeyReader())
        self._stack.enter_context(
            Live(self.view, console=console, refresh_per_second=10, screen=True)
        )
        _screen = self
        return self

    def __exit__(self, *exc: object) -> None:
        global _screen
        _screen = None
        self._stack.close()
        for obj, kwargs in self.replay:
            console.print(obj, **kwargs)

    def handle_keys(self) -> None:
        """`m` toggles the matrix rain; everything else is ignored after recording."""
        for key in self.keys.read() if self.keys else []:
            if key in ("m", "M"):
                self.view.toggle_matrix()

    def start_step(self, progress: LlmProgress, title: str, quiet: bool) -> None:
        """An LLM step begins: list it in the sidebar, and show its text in the panel."""
        self.view.tasks.append(progress)
        if not quiet:
            self.view.output_title, self.view.output = title, ""

    def step_text(self, token: str, quiet: bool) -> None:
        if not quiet:
            self.view.output += token
        self.handle_keys()

    def end_step(self, progress: LlmProgress, title: str, quiet: bool) -> None:
        """The step is done: print its text once the view has closed."""
        if not quiet:
            self.replay.append((Rule(f"[bold]{escape(title)}[/]", style="magenta"), {}))
            self.replay.append((self.view.output.strip(), {"markup": False, "highlight": False}))
            self.replay.append((progress.summary(), {}))


# The fullscreen view while it is up (from recording until the last LLM pass is done).
_screen: Screen | None = None


def _say(obj, **kwargs) -> None:
    """Print a message, or while the fullscreen view is up, log it there and print it later."""
    if _screen is None:
        console.print(obj, **kwargs)
        return
    if isinstance(obj, str):
        _screen.view.log.append(console.render_str(obj, markup=kwargs.get("markup", True)))
    _screen.replay.append((obj, kwargs))


def _later(obj, **kwargs) -> None:
    """Print ``obj`` now, or once the fullscreen view has closed (without logging it)."""
    if _screen is None:
        console.print(obj, **kwargs)
    else:
        _screen.replay.append((obj, kwargs))


class LineStreamer:
    """Prints streamed tokens a full line at a time so they don't fight the spinner."""

    def __init__(self) -> None:
        self.buf = ""

    def __call__(self, token: str) -> None:
        self.buf += token
        *lines, self.buf = self.buf.split("\n")
        for line in lines:
            console.print(line, markup=False, highlight=False)

    def flush(self) -> None:
        if self.buf:
            console.print(self.buf, markup=False, highlight=False)
            self.buf = ""


# How each step is named here, and what its failure means for the file.
STEP_TASKS = {
    "polish": ("polishing", "keeping raw transcript"),
    "tags": ("tagging", "no tags added"),
    "actions": ("collecting decisions and actions", "no list added"),
    "summary": ("summarizing", "file left unchanged"),
}


class StepPrinter:
    """Shows the events of a pipeline run: with a spinner, the text streaming above it, or in the
    fullscreen view while that is up. Tagging only shows its result."""

    def __init__(self, label: str) -> None:
        self.label = label
        self.progress: LlmProgress | None = None  # of the step that runs now
        self.stream = LineStreamer()
        self._status = ExitStack()

    def __enter__(self) -> StepPrinter:
        return self

    def __exit__(self, *exc: object) -> None:
        self._status.close()

    def __call__(self, event: pipeline.Event) -> None:
        if event.kind == "message":
            _say(f"[yellow]⚠ {escape(event.text)}[/]", soft_wrap=True)
            return
        task, fallback = STEP_TASKS[event.step]
        title = f"{task.capitalize()} with {self.label}"
        quiet = event.step in ("tags", "actions")  # nothing to read while it works
        if event.kind == "started":
            self._start(task, title, quiet)
        elif event.kind == "token":
            self._token(event, quiet)
        else:
            self._end(event, task, title, fallback, quiet)

    def _start(self, task: str, title: str, quiet: bool) -> None:
        self.progress = LlmProgress(task, self.label)
        if _screen is not None:
            _screen.start_step(self.progress, title, quiet)
            return
        if not quiet:
            console.rule(f"[bold]{escape(title)}[/]", style="magenta")
        self._status.enter_context(console.status(self.progress, spinner="dots"))

    def _token(self, event: pipeline.Event, quiet: bool) -> None:
        self.progress.chars = event.chars
        if _screen is not None:
            _screen.step_text(event.text, quiet)
        elif not quiet:
            self.stream(event.text)

    def _end(
        self, event: pipeline.Event, task: str, title: str, fallback: str, quiet: bool
    ) -> None:
        progress, self.progress = self.progress, None
        self.stream.flush()
        self._status.close()
        if progress is None:  # the model couldn't be reached
            if event.kind == "failed":
                _say(f"[yellow]⚠ Skipping {task}:[/] {escape(event.text)}")
            return
        progress.end(event.kind)
        if event.kind == "failed":
            _say(f"[yellow]⚠ {task.capitalize()} failed, {fallback}:[/] {escape(event.text)}")
        elif event.kind == "cancelled":
            _say(f"[yellow]⚠ {task.capitalize()} cancelled, {fallback}.[/]")
        elif event.step == "tags":
            _say(f"[dim]Tags:[/] {escape(event.text)}", highlight=False)
        elif event.step == "actions":
            found, _, decided = event.text.partition(", ")
            _say(f"[dim]Actions:[/] {found} [dim]· Decisions:[/] {decided}", highlight=False)
        elif _screen is not None:
            _screen.end_step(progress, title, quiet)
        else:
            console.print(progress.summary())


def _process(
    path: Path,
    output_dir: Path,
    cfg: LlmConfig,
    steps: list[pipeline.Step],
    *,
    place_is_saved: bool = False,
    allow_cloud: bool = False,
    **options,
) -> pipeline.Result | None:
    """Run LLM steps on a session file and show them. None if the text may not be sent.
    Call ``_exit_if_ended`` afterwards."""

    def before_send() -> None:
        # Ollama may not have answered when `_may_go_there` asked it, or have another model by now.
        if place_is_saved and not allow_cloud:
            place = _saved_place(cfg)
            if place and place not in _agreed and not preferences.destination_allowed(place):
                raise llm.LLMError(
                    f"The text would go to {llm.destination(cfg.backend, cfg.model, cfg.url)}, and "
                    "you haven't said yes to that. Run it again in a terminal, or use --allow-cloud"
                )

    cancel = threading.Event()
    label = llm.described_with_place(cfg.backend, cfg.model, cfg.url)
    with StepPrinter(label) as printer, _saves_when_ended(cancel.set):
        try:
            return pipeline.process_session(
                path,
                output_dir,
                cfg,
                steps,
                on_event=printer,
                cancel=cancel,
                allow_cloud=allow_cloud,
                before_send=before_send,
                **options,
            )
        except pipeline.EditedText:
            _say_edited()
        except pipeline.ConsentRequired as e:
            _say_not_sent(e)
        except pipeline.NoTranscript as e:
            _say(f"[yellow]⚠ {escape(str(e))}[/]", soft_wrap=True)
        return None


def _may_send(
    meta: dict[str, str], cfg: LlmConfig, allow_cloud: bool, *, ask: bool = True
) -> bool | None:
    """Whether the LLM may see this session, asking in the terminal if that takes a yes.

    None: no. Otherwise what to give the pipeline as ``allow_cloud``: True only if you allowed the
    text to leave the computer. A local model needs no consent, and gets none: if the server turns
    out to pass the text on, the pipeline still refuses.

    The pipeline refuses on its own; this comes first so that you can be asked. Only a sensitive
    session whose text would leave the computer needs consent: --allow-cloud, or a yes in the
    terminal (never asked for with ``ask=False``). It holds for this run only.
    """
    try:
        pipeline.check_consent(meta, cfg, allow_cloud)
        return allow_cloud
    except pipeline.ConsentRequired as e:
        if ask and not e.uncertain and _interactive():
            question = (
                f"This session is sensitive. Send its text to {escape(e.destination)}, "
                "outside this computer?"
            )
            if _ask(f"{question} (y/n)", "n").lower() in ("y", "yes", "j", "ja"):
                return True
        _say_not_sent(e)
        return None


def _may_replace(file: Path, steps: list[pipeline.Step], replace_edited: bool) -> bool | None:
    """Whether the steps may replace what you have changed. None: no. Otherwise what to give the
    pipeline as ``replace_edited``: True only if you said yes."""
    edited = replaces_edited(_read_session(file), steps)
    if replace_edited or not edited:
        return replace_edited
    if _interactive():
        what = "summary" if edited == ["summary"] else "text"
        question = f"You have changed the {what} of this session. Replace it?"
        if _ask(f"{question} (y/n)", "n").lower() in ("y", "yes", "j", "ja"):
            return True
    _say_edited()
    return None


def _say_edited() -> None:
    _say(
        "[yellow]⚠ You have changed this session's text or summary, so nothing was replaced.[/] "
        "[dim]Use --replace-edited to replace it anyway.[/]",
        soft_wrap=True,
    )


# Yes in this run, for when the answer couldn't be saved.
_agreed: set[str] = set()


def _saved_place(cfg: LlmConfig) -> str | None:
    """The name under which a yes to this destination is remembered; None if the text stays on
    this computer. Raises LLMError if that can't be found out."""
    if place := preferences.destination(cfg.backend, cfg.model, cfg.url):
        return place
    return preferences.OLLAMA_CLOUD if llm.is_remote_model(cfg.url, cfg.model) else None


def _place_is_saved(ctx: typer.Context, cfg: LlmConfig) -> bool:
    """Whether settings.json, and no option or variable, decides that text goes where it does."""
    now = _saved(ctx).effective(_fixed_settings(ctx))
    names = ["backend"] if cfg.backend != llm.OLLAMA else ["ollama_url", "llm_model_ollama"]
    return any(now[name][1] == "file" for name in names)


def _may_go_there(saved: bool, cfg: LlmConfig, allow_cloud: bool) -> bool:
    """Ask the first time that a saved setting (``saved``) sends text out of the computer: the web
    page can change it, and it then counts here too. The answer is remembered if it is yes."""
    if not saved or allow_cloud:
        return True
    try:
        place = _saved_place(cfg)
    except llm.LLMError:
        # It doesn't answer now, and may when a recording ends. `_process` asks it again just before
        # the text is sent, and sends nothing without an answer.
        return True
    if not place or place in _agreed or preferences.destination_allowed(place):
        return True
    where = escape(llm.destination(cfg.backend, cfg.model, cfg.url))
    if _interactive():
        console.print("Your saved settings send the text out of this computer.")
        if _ask(f"Send it to {where} from now on? (y/n)", "n").lower() in ("y", "yes", "j", "ja"):
            try:
                preferences.allow_destination(place)
            except OSError as e:
                _agreed.add(place)
                console.print(f"[yellow]⚠ The answer could not be saved:[/] {escape(str(e))}")
            return True
    _say(
        f"[yellow]⚠ Nothing is sent to {where}, so there is no LLM pass.[/] [dim]It is in your "
        "saved settings, but you haven't said yes to it. Say yes in a terminal, use --allow-cloud, "
        "or see `mic2md settings`.[/]",
        soft_wrap=True,
    )
    return False


def _say_not_sent(e: pipeline.ConsentRequired) -> None:
    if e.uncertain:
        _say(
            f"[yellow]⚠ Sensitive session: nothing is sent, since it isn't certain that "
            f"the model runs on this computer.[/] {escape(e.uncertain)}",
            soft_wrap=True,
        )
        return
    _say(
        f"[yellow]⚠ Sensitive session: nothing is sent to {escape(e.destination)}, so there is no "
        "LLM pass and the text stays as it is.[/] [dim]Use --allow-cloud to allow it, or a local "
        "model with -b ollama.[/]",
        soft_wrap=True,
    )


def _refuse_sensitive_flag(sensitive: bool) -> None:
    """--sensitive on an existing session can't be ignored (its text might be sent off) and
    can't be honoured fully (its file name may hold the title), so stop and say what to do."""
    if sensitive:
        console.print(
            "[red]--sensitive only applies to a new recording or import.[/] For an existing "
            "session, add `sensitive: true` to its front matter and run `mic2md reindex`. "
            "[dim]A title in its file name stays there.[/]",
            soft_wrap=True,
        )
        raise typer.Exit(2)


def _glossary_terms(glossary: Path | None, output_dir: Path) -> list[str]:
    """Terms from ``--glossary``, else from glossary.txt in the output folder (if any)."""
    path = glossary.expanduser() if glossary else output_dir / GLOSSARY_FILE
    if not path.is_file():
        return []
    try:
        return read_glossary(path)
    except (OSError, UnicodeDecodeError) as e:
        console.print(f"[yellow]⚠ Could not read the glossary:[/] {e}")
        return []


class RecordingScreen:
    """The terminal side of a recording: shows the engine's events and reads the keys for typed
    notes. A fullscreen view goes onto ``stack`` and stays up afterwards, for the LLM steps."""

    def __init__(
        self,
        opts: RecordOptions,
        config: RecordingConfig,
        output_dir: Path,
        *,
        stack: ExitStack,
    ) -> None:
        self.opts = opts
        self.stack = stack
        self.fullscreen = opts.fullscreen and console.is_terminal
        self.engine = RecordingEngine(
            config, output_dir, on_event=self.on_event, mic_factory=MicStream
        )
        self.view: LiveView | None = None  # from the moment recording starts
        self._reader: keys.KeyReader | None = None
        self._status = ExitStack()  # the spinner
        self._inline = ExitStack()  # the status line and the keys, when not in fullscreen
        self._disk_warned = False

    def run(self) -> None:
        with (
            self._status,
            self._inline,
            _saves_when_ended(self._ended),
            _CtrlCWatch(self.engine, self._say_how_to_give_up, self._give_up),
        ):
            self.engine.run(self._on_tick, self._on_loaded)

    def _ended(self) -> None:
        if self.engine.state in ("idle", "loading"):
            _exit_now()  # nothing to save, and it may be waiting for input
        self.engine.stop()

    def _say_how_to_give_up(self) -> None:
        text = "If this hangs: Ctrl+C again in 3 seconds gives up on the last words."
        if self.fullscreen and self.view is not None:
            self.view.stage = text
        else:
            console.print(f"[yellow]{text}[/]")

    def _give_up(self, signum: int) -> None:
        """End the program while Whisper hangs. Nothing here may wait for the main thread."""
        if self._reader is not None:
            self._reader.__exit__()
        where = "Nothing was saved."
        if (writer := self.engine.writer) is not None:
            unsaved = "".join(f"\n{line}" for line in writer.unsaved)
            where = f"What was saved until then is in {writer.path}"
            where += f"\nThese lines are not in the file:{unsaved}" if unsaved else ""
            with suppress(Exception):
                index.update(self.engine.output_dir)
        screen = "\x1b[?1049l" if self.fullscreen else "\r\x1b[J"
        start = f"{screen}\x1b[?25h" if console.is_terminal else ""
        message = f"{start}Gave up on the last words; they were not transcribed.\n{where}\n"
        with suppress(OSError):
            os.write(2, message.encode())
        os._exit(128 + signum)

    def _on_loaded(self) -> None:
        self._status.close()
        # Asked for when the model is ready, so recording starts right after the answers.
        meta = _session_meta(self.opts)
        self.engine.config.meeting = meta.get("meeting")
        self.engine.config.participants = meta.get("participants")

    def _on_tick(self) -> None:
        if self._reader is not None:
            self.handle_keys(self._reader.read())

    def on_event(self, event: engine_module.Event) -> None:
        view = self.view
        match event:
            case engine_module.StateChanged():
                self._on_state(event.state)
            case engine_module.Problem():
                self._on_problem(event)
            case engine_module.Line():
                unsure = {word_key(w) for w in event.uncertain}
                line = highlight_uncertain(event.text, unsure)
                view.add_line(line, event.at, unsure=len(unsure))
                self._print(line)
            case engine_module.Note():
                self._print(view.add_note(event.text, event.at))
            case engine_module.Partial():
                view.partial = event.text
            case engine_module.Busy():
                view.busy = event.busy
            case engine_module.Level():
                view.update_level(event.level, event.speaking)
                view.calibrated = event.calibrated

    def _print(self, line) -> None:
        if self.opts.show_transcript and not self.fullscreen:
            console.print(line, highlight=False)

    def _on_state(self, state: engine_module.State) -> None:
        if state == "loading":
            name = self.engine.config.model_name
            self._status.enter_context(console.status(f"Loading Whisper model [cyan]{name}[/]…"))
        elif state == "recording":
            self._show()
        elif state == "finishing":
            self.save_note()  # a note still being typed at Ctrl+C is kept
            self.view.stop()
            self._inline.close()
            if self.fullscreen:
                self.view.stage = "Transcribing the last words…"
            else:
                self._status.enter_context(console.status("Transcribing the last words…"))
        else:
            self._status.close()
            if self.view is not None:
                self.view.stage = ""
                if self.fullscreen and self.opts.show_transcript:
                    # Into the scrollback once the alternate screen is gone.
                    for _, line, _ in self.view.lines:
                        _later(line, highlight=False)

    def _show(self) -> None:
        config, path = self.engine.config, self.engine.writer.path
        self.view = LiveView(
            config.language,
            config.model_name,
            fullscreen=self.fullscreen,
            meeting=config.meeting or "",
            participants=config.participants or "",
            path=str(path),
            session_type=config.session_type.value,
        )
        console.print(f"[dim]Saving to {path}[/]")
        if self.fullscreen:
            self._reader = self.stack.enter_context(Screen(self.view)).keys
            return
        console.rule("[bold red]● Listening[/]", style="red")
        self._reader = self._inline.enter_context(keys.KeyReader())
        self._inline.enter_context(
            Live(self.view, console=console, refresh_per_second=10, transient=True)
        )

    def _on_problem(self, problem: engine_module.Problem) -> None:
        if self.engine.error is not None:
            return  # what ends the recording is said when it has ended
        if problem.code == "vad":
            _say(
                "[yellow]⚠ Silero VAD unavailable, using the energy threshold:[/] "
                + escape(problem.message)
            )
        elif problem.code == "transcription":
            _say(
                "[yellow]⚠ Whisper failed on a sentence. It is marked in the text and tried again "
                f"at the end:[/] {escape(problem.message)}"
            )
        elif problem.code in ("mic", "edited"):
            _say(f"[yellow]⚠ {escape(problem.message)}[/]")
        elif problem.code == "disk" and self.view is not None and not self._disk_warned:
            self._disk_warned = True
            _say(
                f"[yellow]⚠ Can't write to the file; trying again as you speak:[/] "
                f"{escape(problem.message)}"
            )

    def handle_keys(self, pressed: list[str]) -> None:
        """`n` opens a note; then Enter saves it, Esc cancels, Backspace/Ctrl+U edit.

        `m` (outside the note editor) toggles the matrix rain behind the transcript.
        """
        view = self.view
        for key in pressed:
            if view.note is None:
                if key in ("n", "N"):
                    view.note, view.note_at = "", self.engine.elapsed
                elif key in ("m", "M"):
                    view.toggle_matrix()
            elif key == keys.ENTER:
                self.save_note()
            elif key == keys.ESC:
                view.note = None
            elif key == keys.BACKSPACE:
                view.note = view.note[:-1]
            elif key == keys.CLEAR:
                view.note = ""
            elif len(key) == 1:
                view.note += key

    def save_note(self) -> None:
        """Save the note being typed (if it has text) and close the editor."""
        text, self.view.note = self.view.note or "", None
        if text.strip():
            self.engine.add_note(text, self.view.note_at)


class _CtrlCWatch:
    """Watches Ctrl+C while the last words are saved: the second says how to give up, and one more
    does it, but only when there has been time to read that. A key that is held down, or pressed
    many times, does nothing. A second SIGTERM does it as well, as late after the first.

    In a thread that reads the signals from a pipe: Python runs its own signal handlers in the main
    thread, but never while that hangs inside Whisper."""

    AFTER_S = 3.0  # since the message
    PAUSE_S = 1.0  # since the press before; a key that is held repeats much faster

    def __init__(
        self, engine: RecordingEngine, hint: Callable[[], None], give_up: Callable[[int], None]
    ) -> None:
        self._engine, self._hint, self._give_up = engine, hint, give_up
        self._write: int | None = None

    def __enter__(self) -> _CtrlCWatch:
        if threading.current_thread() is threading.main_thread():
            read, self._write = os.pipe()
            os.set_blocking(self._write, False)
            self._before = signal.set_wakeup_fd(self._write, warn_on_full_buffer=False)
            threading.Thread(target=self._watch, args=(read,), daemon=True).start()
        return self

    def __exit__(self, *exc: object) -> None:
        if self._write is not None:
            signal.set_wakeup_fd(self._before)
            os.close(self._write)

    def _watch(self, read: int) -> None:
        pressed, last, told, asked = 0, 0.0, None, None
        with os.fdopen(read, "rb", buffering=0) as signals:
            while signum := signals.read(1):
                if signum[0] == signal.SIGTERM:
                    asked = asked or time.monotonic()
                    if time.monotonic() - asked >= self.AFTER_S:
                        self._give_up(signum[0])
                if signum[0] != signal.SIGINT or self._engine.state in ("idle", "loading"):
                    continue
                pressed, before, last = pressed + 1, last, time.monotonic()
                if pressed < 2:
                    continue
                if told is None:
                    with suppress(Exception):
                        self._hint()
                    told = time.monotonic()
                elif last - told >= self.AFTER_S and last - before >= self.PAUSE_S:
                    self._give_up(signum[0])


@app.callback(invoke_without_command=True)
def main(
    ctx: typer.Context,
    lang: Annotated[
        Lang, typer.Option("--lang", "-l", envvar="MIC2MD_LANG", help="Spoken language.")
    ] = Lang.en,
    model_size: Annotated[
        str | None,
        typer.Option(
            "--model-size",
            "-m",
            envvar="MIC2MD_MODEL_SIZE",
            help="Whisper model size (see `mic2md models`). "
            "Default: large-v3-turbo for en, large for sv.",
        ),
    ] = None,
    model_path: Annotated[
        Path | None,
        typer.Option(
            "--model-path",
            envvar="MIC2MD_MODEL_PATH",
            exists=True,
            dir_okay=False,
            help="Use a local ggml model file instead of downloading one.",
        ),
    ] = None,
    backend: BackendOpt = Backend.ollama,
    llm_model: ModelOpt = None,
    no_llm: Annotated[
        bool, typer.Option("--no-llm", help="Skip the Ollama pass; save the raw transcript.")
    ] = False,
    ollama_url: Annotated[
        str, typer.Option("--ollama-url", envvar="OLLAMA_HOST", help="Ollama server URL.")
    ] = llm.DEFAULT_URL,
    output_dir: Annotated[
        Path,
        typer.Option(
            "--output-dir",
            "-o",
            envvar="MIC2MD_OUTPUT_DIR",
            file_okay=False,
            help="Where index.md and transcripts/YYYY-MM/ session files are saved.",
        ),
    ] = DEFAULT_OUTPUT_DIR,
    device: Annotated[
        str | None,
        typer.Option(
            "--device",
            "-d",
            envvar="MIC2MD_DEVICE",
            help="Input device ID or name (see --list-devices).",
        ),
    ] = None,
    vad: Annotated[
        Vad,
        typer.Option(
            "--vad",
            envvar="MIC2MD_VAD",
            help="Speech detection: silero (neural, robust to noise) or energy (loudness "
            "threshold). --threshold implies energy.",
        ),
    ] = Vad.silero,
    beam_size: Annotated[
        int,
        typer.Option(
            "--beam-size",
            envvar="MIC2MD_BEAM_SIZE",
            min=1,
            help="Beam search width for finished sentences (1 = greedy, faster). "
            "The live partial line is always greedy.",
        ),
    ] = 5,
    silence_ms: Annotated[
        int, typer.Option("--silence-ms", help="Pause length (ms) that ends a sentence.")
    ] = 700,
    threshold: Annotated[
        float | None,
        typer.Option("--threshold", help="Fixed speech RMS threshold (default: auto-calibrate)."),
    ] = None,
    no_calendar: Annotated[
        bool,
        typer.Option(
            "--no-calendar",
            envvar="MIC2MD_NO_CALENDAR",
            help="Don't look up or ask for the current meeting.",
        ),
    ] = False,
    meeting: Annotated[
        str,
        typer.Option(
            "--meeting",
            envvar="MIC2MD_MEETING",
            help="Meeting title for the session (skips the calendar and the prompts). "
            "Meetings only; ignored with --type thoughts.",
        ),
    ] = "",
    participants: Annotated[
        str,
        typer.Option(
            "--participants",
            envvar="MIC2MD_PARTICIPANTS",
            help="Comma-separated participant names, with --meeting. Ignored with --type thoughts.",
        ),
    ] = "",
    session_file: Annotated[
        Path | None,
        typer.Option(
            "--session-file",
            dir_okay=False,
            help="Write the absolute path of the session file to this file as soon as it "
            "is created, so another program can follow the transcript.",
        ),
    ] = None,
    glossary: GlossaryOpt = None,
    show_transcript: Annotated[
        bool,
        typer.Option(
            "--transcript",
            "-t",
            help="Print the live transcript to the terminal as sentences finish "
            "(in fullscreen: when recording stops, so it stays in the scrollback).",
        ),
    ] = False,
    fullscreen: Annotated[
        bool,
        typer.Option(
            "--fullscreen/--no-fullscreen",
            envvar="MIC2MD_FULLSCREEN",
            help="Use the whole terminal while recording (transcript, session info, mic "
            "history). --no-fullscreen keeps the compact inline status line.",
        ),
    ] = True,
    list_devices: Annotated[
        bool, typer.Option("--list-devices", help="List microphones and exit.")
    ] = False,
    session_type: TypeOpt = None,
    keep_raw: KeepRawOpt = True,
    tags: TagsOpt = "",
    sensitive: SensitiveOpt = False,
    allow_cloud: AllowCloudOpt = False,
    version: Annotated[
        bool | None, typer.Option("--version", callback=_version, is_eager=True)
    ] = None,
) -> None:
    """Record from the microphone until Ctrl+C, then polish and summarize (like `summarize`)."""
    if _source(ctx, "threshold") == "DEFAULT_MAP" and _source(ctx, "vad") in (
        "COMMANDLINE",
        "ENVIRONMENT",
    ):
        threshold = None  # it implies energy, so a saved one would undo `--vad silero`
    opts = RecordOptions(
        session_type=session_type or DEFAULT_TYPE,
        lang=lang,
        model_size=model_size,
        model_path=model_path,
        no_llm=no_llm,
        device=device,
        silence_ms=silence_ms,
        threshold=threshold,
        no_calendar=no_calendar,
        meeting=meeting,
        participants=participants,
        session_file=session_file,
        vad=vad,
        beam_size=beam_size,
        show_transcript=show_transcript,
        fullscreen=fullscreen,
        keep_raw=keep_raw,
        tags=tags,
        sensitive=sensitive,
        allow_cloud=allow_cloud,
        whisper_models=_saved(ctx).whisper_models(),
    )
    if ctx.invoked_subcommand is not None:
        # The converted values (Path, enums), not the raw strings in ctx.params.
        values = {
            "lang": lang,
            "backend": backend,
            "llm_model": llm_model,
            "ollama_url": ollama_url,
            "output_dir": output_dir,
            "glossary": glossary,
            "session_type": session_type,
            "keep_raw": keep_raw,
            "tags": tags,
            "sensitive": sensitive,
            "allow_cloud": allow_cloud,
        }
        ctx.obj = {n: values[n] for n in SHARED_OPTIONS if _from_command_line(ctx, n)}
        # For `summarize` without a file, which records first.
        ctx.obj[RECORD_KEY] = opts
        return
    if list_devices:
        _print_devices()
        raise typer.Exit()

    ctx.obj = {RECORD_KEY: opts}
    ctx.invoke(
        summarize,
        ctx,
        lang=lang,
        output_dir=output_dir,
        backend=backend,
        llm_model=llm_model,
        ollama_url=ollama_url,
        glossary=glossary,
        session_type=None,
        allow_cloud=allow_cloud,
    )


# ctx.obj key for the recording options given before a subcommand.
RECORD_KEY = "_record"


@dataclass
class RecordOptions:
    lang: Lang = Lang.en
    model_size: str | None = None
    model_path: Path | None = None
    no_llm: bool = False
    device: str | None = None
    silence_ms: int = 700
    threshold: float | None = None
    no_calendar: bool = False
    meeting: str = ""
    participants: str = ""
    session_file: Path | None = None
    vad: Vad = Vad.silero
    beam_size: int = 5
    show_transcript: bool = False
    fullscreen: bool = True
    session_type: SessionType = DEFAULT_TYPE
    keep_raw: bool = True
    tags: str = ""
    sensitive: bool = False
    allow_cloud: bool = False
    place_is_saved: bool = False  # that text goes where it does: see _may_go_there
    whisper_models: dict[str, str] = field(default_factory=dict)  # saved sizes, by language


def _done() -> None:
    """Show the finished state in the fullscreen view (if it is up) before it closes."""
    if _screen is not None:
        _screen.view.done = True
        _screen.view.stage = ""


# What ended a recording, by the engine's code for it.
RECORDING_ERRORS = {
    "model": "Could not load the Whisper model",
    "mic": "Microphone error",
    "transcription": "Whisper failed",
    "disk": "Could not save the recording",
}


def _say_missing(engine: RecordingEngine) -> None:
    if n := engine.missing:
        what = "1 sentence" if n == 1 else f"{n} sentences"
        _say(
            f"[yellow]⚠ {what} could not be transcribed.[/] The text says where: "
            "`(not transcribed, … s)`.",
            soft_wrap=True,
        )


def _recording_failed(engine: RecordingEngine, output_dir: Path) -> None:
    """Say why the recording ended by itself, and where the text is; exits."""
    _say_missing(engine)
    reason = RECORDING_ERRORS.get(engine.error_code, "The recording stopped")
    _say(f"[red]{reason}:[/] {escape(engine.error)}")
    if engine.session_path is not None:
        if engine.writer.unsaved:
            _say("[red]These lines are not in the file:[/]")
            for line in engine.writer.unsaved:
                _say(line, markup=False, highlight=False)
        _update_index(output_dir)
        _say(
            f"[yellow]⚠ What was recorded until then is in[/] {engine.session_path}\n"
            "[dim]Run `mic2md polish` and `mic2md summarize` on it to finish it.[/]",
            soft_wrap=True,
        )
    raise typer.Exit(1)


def _record(
    opts: RecordOptions,
    backend: Backend,
    llm_model: str,
    ollama_url: str,
    output_dir: Path,
    terms: list[str] | None = None,
    tag: bool = True,
    *,
    stack: ExitStack,
) -> tuple[SessionWriter, str | None]:
    """Record until Ctrl+C, then polish, tag, save and update the index.

    In fullscreen mode the view goes onto ``stack``, so it stays up for the LLM passes and
    for whatever the caller does next, until the caller closes the stack.
    ``terms`` (the glossary) prime Whisper and the polish prompt with the right spelling.

    Returns the writer (its ``path`` is the session file) and the polished text, or None when
    the raw transcript was kept. Exits when nothing was said.
    """
    language = opts.lang.value
    model_size = opts.model_size or opts.whisper_models.get(language)
    model_path, no_llm = opts.model_path, opts.no_llm
    cfg = LlmConfig(backend.value, llm_model, ollama_url)
    if not no_llm:
        # Asked before recording: the fullscreen view can't prompt. A yes also covers the summary
        # that may follow. Without one the pipeline decides again from the file, which keeps a mark
        # that was added while recording.
        allowed = _may_send({"sensitive": "true"} if opts.sensitive else {}, cfg, opts.allow_cloud)
        no_llm = allowed is None or not _may_go_there(opts.place_is_saved, cfg, allowed)
        opts.allow_cloud = bool(allowed)
    try:
        if model_path:
            path, model_name = model_path.expanduser(), model_path.stem
        else:
            spec = models.get_spec(language, model_size)
            path, model_name = models.ensure_model(spec, console), spec.size
    except ValueError as e:
        raise typer.BadParameter(str(e), param_hint="--model-size") from e
    except models.ModelDamaged as e:
        console.print(f"[red]No model:[/] {e}")
        raise typer.Exit(1) from e
    except models.CachedModelWrong as e:
        why = escape(str(e.__cause__)) or type(e.__cause__).__name__
        console.print(f"[red]No model:[/] {e}")
        console.print(f"The file: {escape(str(models.local_path(spec)))}", soft_wrap=True)
        console.print(f"[dim]The download: {why}[/]")
        raise typer.Exit(1) from e
    except (httpx.HTTPError, OSError) as e:
        why = escape(str(e)) or type(e).__name__
        console.print(f"[red]The speech recognition model could not be downloaded:[/] {why}")
        console.print("Is the computer online, and is there room on the disk?")
        raise typer.Exit(1) from e

    if not no_llm:
        try:
            llm.check(ollama_url, llm_model, backend=backend.value)
        except llm.LLMError as e:
            console.print(
                f"[yellow]⚠ {e}[/]\n[dim]Recording anyway; the raw transcript will be "
                "saved and you can run `mic2md polish FILE` later.[/]"
            )

    config = RecordingConfig(
        language=language,
        model_path=path,
        model_name=model_name,
        beam_size=opts.beam_size,
        device=_parse_device(opts.device),
        vad=opts.vad.value,
        threshold=opts.threshold,
        silence_ms=opts.silence_ms,
        session_type=opts.session_type,
        tags=parse_tags(_own_tags(opts.tags).get("tags", "")),
        sensitive=opts.sensitive,
        terms=terms or [],
        keep_raw=opts.keep_raw,
        session_file=opts.session_file,
    )
    stack.enter_context(_whole_run())  # below the view, so it lasts until that is closed
    screen = RecordingScreen(opts, config, output_dir, stack=stack)
    engine = screen.engine
    try:
        screen.run()
    except AlreadyRecording:
        console.print(
            "[red]mic2md is already recording on this computer[/], in another terminal or in "
            "`mic2md web`. Stop that recording first.",
            soft_wrap=True,
        )
        raise typer.Exit(1) from None
    if engine.error:
        _recording_failed(engine, output_dir)
    writer = engine.writer
    if _ended_by:
        if engine.session_path is not None:
            _say_missing(engine)
            _update_index(output_dir)
            _say(f"[green]✔ Saved[/] {writer.path}", soft_wrap=True)
        _exit_if_ended()
    if engine.session_path is None:
        _say("[yellow]No speech detected — nothing saved.[/]")
        raise typer.Exit()
    _say_missing(engine)
    # Only typed notes: nothing for the LLM, the notes are saved as they are.
    no_llm = no_llm or not writer.has_speech

    result = None
    if not no_llm:
        result = _process(
            writer.path,
            output_dir,
            cfg,
            ["polish", "tags"] if tag else ["polish"],
            terms=terms or [],
            place_is_saved=opts.place_is_saved,
            allow_cloud=opts.allow_cloud,
            keep_original=opts.keep_raw,
        )
        if result and result.failed and not tag:
            pipeline.mark_failed(
                writer.path, ["tags", "actions", "summary"]
            )  # the caller's, now skipped
    if result and result.done:
        _say_index(result.index, result.index_error)
    else:
        _update_index(output_dir)
    _later(Rule(style="green"))
    _say(f"[green]✔ Saved[/] [link=file://{writer.path}]{writer.path}[/link]")
    _exit_if_ended()
    return writer, result.polished if result else None


def _read_session(file: Path) -> str:
    try:
        return file.read_text(encoding="utf-8")
    except UnicodeDecodeError:
        _say(f"[red]{escape(file.name)} is not UTF-8 text.[/] Save it as UTF-8 first.")
        raise typer.Exit(1) from None


def _refuse_original(file: Path) -> None:
    """Stop before a command rewrites a kept original (``.raw.md``) as if it were a session, or
    sends it off: it has no front matter, so nothing in it says that the session is sensitive."""
    if is_raw_path(file):
        console.print(
            f"[red]{escape(file.name)} is a kept original.[/] Use the session file beside it "
            "(the same name without `.raw`).",
            soft_wrap=True,
        )
        raise typer.Exit(2)


def _refuse_own_tags(ctx: typer.Context, tags: str) -> None:
    """--tags on an existing session would be ignored, so say so. Only when typed: MIC2MD_TAGS is
    a default for new sessions."""
    typed = _from_command_line(ctx, "tags") or "tags" in (ctx.obj or {})
    if tags.strip() and typed:
        console.print(
            "[red]--tags only applies to a new recording or import.[/] For an existing session, "
            "add the tags to `user_tags:` and `tags:` in its front matter.",
            soft_wrap=True,
        )
        raise typer.Exit(2)


@app.command()
def polish(
    ctx: typer.Context,
    file: Annotated[
        Path,
        typer.Argument(
            exists=True,
            dir_okay=False,
            help="Session .md file. Files outside the output folder are imported into it first.",
        ),
    ],
    lang: Annotated[
        Lang | None, typer.Option("--lang", "-l", help="Override the language in the file.")
    ] = None,
    output_dir: Annotated[
        Path,
        typer.Option(
            "--output-dir",
            "-o",
            envvar="MIC2MD_OUTPUT_DIR",
            file_okay=False,
            help="Folder that holds index.md and transcripts/.",
        ),
    ] = DEFAULT_OUTPUT_DIR,
    backend: BackendOpt = Backend.ollama,
    llm_model: ModelOpt = None,
    ollama_url: Annotated[
        str, typer.Option("--ollama-url", envvar="OLLAMA_HOST", help="Ollama server URL.")
    ] = llm.DEFAULT_URL,
    glossary: GlossaryOpt = None,
    session_type: TypeOpt = None,
    keep_raw: KeepRawOpt = True,
    tags: TagsOpt = "",
    sensitive: SensitiveOpt = False,
    allow_cloud: AllowCloudOpt = False,
    replace_edited: ReplaceEditedOpt = False,
) -> None:
    """Re-run the LLM polish on a session file, from the original transcript if it was kept.

    The first polish of a raw transcript saves it as <name>.raw.md. Later runs start from that
    file and never change it, so edits to the polished text are replaced. You are asked first, also
    about those made in an editor, and they are kept as <name>.raw.1.md (.2 and so on).

    A file from outside the output folder is copied into transcripts/<type>/YYYY-MM/ first,
    with front matter you are asked for (--type sets the default type); the original is left
    untouched.
    """
    lang = _inherit(ctx, "lang", lang)
    backend = _inherit(ctx, "backend", backend)
    llm_model = _inherit(ctx, "llm_model", llm_model)
    ollama_url = _inherit(ctx, "ollama_url", ollama_url)
    output_dir = _inherit(ctx, "output_dir", output_dir).expanduser().resolve()
    terms = _glossary_terms(_inherit(ctx, "glossary", glossary), output_dir)
    keep_raw = _inherit(ctx, "keep_raw", keep_raw)
    _refuse_original(file)
    tags = _inherit(ctx, "tags", tags)
    sensitive = _inherit(ctx, "sensitive", sensitive)
    allow_cloud = _inherit(ctx, "allow_cloud", allow_cloud)
    file = file.resolve()  # a link must not be replaced by a file, nor get an original of its own
    imported = not file.is_relative_to(output_dir)
    if imported:
        kind = _inherit(ctx, "session_type", session_type)
        file = _import_external(ctx, file, output_dir, lang, kind, sensitive, tags)
        _update_index(output_dir)
    else:
        _refuse_sensitive_flag(sensitive)
        _refuse_own_tags(ctx, tags)
    text = _read_session(file)
    meta = split_front_matter(text)[0]
    if not drop_gaps(polish_source(file, text).text):
        console.print("[red]No transcript found in file.[/]")
        raise typer.Exit(1)
    cfg = LlmConfig(backend.value, llm_model or _saved(ctx).llm_model(backend.value), ollama_url)
    result = None
    steps: list[pipeline.Step] = ["polish", "tags"]
    saved = _place_is_saved(ctx, cfg)
    replace = _may_replace(file, steps, replace_edited)
    allowed = None if replace is None else _may_send(meta, cfg, allow_cloud)
    if allowed is not None and _may_go_there(saved, cfg, allowed):
        result = _process(
            file,
            output_dir,
            cfg,
            steps,
            terms=terms,
            language=lang.value if lang else None,
            keep_original=keep_raw,
            place_is_saved=saved,
            allow_cloud=allowed,
            replace_edited=replace,
        )
        _exit_if_ended()
    if result is None or result.polished is None:
        if imported:
            console.print(f"[dim]The imported file is kept: {file}[/]", soft_wrap=True)
        raise typer.Exit(1)
    _say_index(result.index, result.index_error)
    console.print(f"[green]✔ Updated[/] {file}", soft_wrap=True)
    _emit_stdout(result.polished)


def _import_external(
    ctx: typer.Context,
    file: Path,
    output_dir: Path,
    lang: Lang | None,
    kind: SessionType | None = None,
    sensitive: bool = False,
    tags: str = "",
) -> Path:
    """Copy a file from outside the output folder into it, asking for the front matter."""
    text = _read_session(file)
    if not split_front_matter(text)[1].strip():
        console.print("[red]The file is empty.[/]")
        raise typer.Exit(1)
    console.print(
        f"[bold]{escape(file.name)}[/] is outside {escape(str(output_dir))}; importing it.",
        soft_wrap=True,
    )
    modified = datetime.fromtimestamp(file.stat().st_mtime).astimezone()
    path = _import_text(
        ctx, text, output_dir, modified, lang, kind, sensitive, tags, source=str(file.resolve())
    )
    console.print(f"[green]✔ Imported to[/] {path}", soft_wrap=True)
    return path


def _import_text(
    ctx: typer.Context,
    text: str,
    output_dir: Path,
    default_when: datetime,
    lang: Lang | None,
    kind: SessionType | None,
    sensitive: bool,
    tags: str,
    *,
    source: str,
) -> Path:
    """Save a text from elsewhere as a session. Front matter it already has is kept and gives the
    defaults; the options (``--type``, ``--lang``, ``--sensitive``, ``--tags``) come first."""
    meta, body = split_front_matter(text)
    meta = read_values(meta)
    kind = _own_type_first(ctx, kind, meta)
    if date := meta.get("date"):
        if from_text := _parse_when(date):
            default_when = from_text
        else:
            console.print(
                "[yellow]⚠ Can't read the date in the front matter;[/] "
                f"using {default_when:%Y-%m-%d %H:%M}."
            )
    default_lang = lang.value if lang else meta.get("language", "en")
    if default_lang not in Lang.__members__:
        default_lang = "en"
    when, front = _ask_front_matter(meta, default_when, default_lang, kind or session_type(meta))
    front["source"] = source
    if sensitive:
        front["sensitive"] = "true"
    if own := _own_tags(tags):
        own = merge_tags(parse_tags(own["user_tags"]), user_tags(meta))
        front["user_tags"] = format_tags(own)
        front["tags"] = format_tags(merge_tags(own, parse_tags(meta.get("tags", ""))))
    return import_document(output_dir, when, front, body)


def _own_type_first(
    ctx: typer.Context, kind: SessionType | None, meta: dict[str, str]
) -> SessionType | None:
    """The type for an import: a saved setting is only for a text that doesn't say itself."""
    chosen = "type" in _fixed_settings(ctx)
    return None if not chosen and meta.get("type") in SessionType.__members__ else kind


def _interactive() -> bool:
    return sys.stdin.isatty()


def _ask_front_matter(
    meta: dict[str, str], default_when: datetime, default_lang: str, kind: SessionType
) -> tuple[datetime, dict[str, str]]:
    """Ask for date, language, type and (meetings) name and participants of an imported text.

    Without a terminal the defaults are used. Returns the start time and the front matter
    (``meta`` with those fields set).
    """
    when = default_when
    language, meeting = default_lang, meta.get("meeting", "")
    participants = meta.get("participants", "")
    if not _interactive():
        console.print("[dim]Not a terminal; using defaults for the front matter.[/]")
    else:
        while (
            answer := _parse_when(_ask("Date and time", f"{default_when:%Y-%m-%d %H:%M}"))
        ) is None:
            console.print("[yellow]Use YYYY-MM-DD HH:MM.[/]")
        when = answer
        while (language := _ask("Language (en/sv)", default_lang)) not in Lang.__members__:
            console.print("[yellow]Choose en or sv.[/]")
        types = "/".join(t.value for t in SessionType)
        while (answer := _ask(f"Type ({types})", kind.value)) not in SessionType.__members__:
            console.print(f"[yellow]Choose {types.replace('/', ' or ')}.[/]")
        kind = SessionType(answer)
        if kind is SessionType.meeting:
            meeting = _ask("Meeting name", meeting)
            participants = _normalize_participants(
                _ask("Participants, comma-separated", participants)
            )
    return when, {
        **meta,
        "date": when.isoformat(timespec="seconds"),
        "language": language,
        "type": kind.value,
        "meeting": meeting,
        "participants": participants,
    }


def _record_for_summary(
    ctx: typer.Context,
    lang: Lang | None,
    backend: Backend,
    llm_model: str,
    ollama_url: str,
    output_dir: Path,
    terms: list[str],
    stack: ExitStack,
    kind: SessionType | None = None,
    sensitive: bool = False,
    allow_cloud: bool = False,
    tags: str = "",
) -> tuple[Path, bool]:
    """Record and polish a new session for `summarize`; returns its file, and whether you allowed
    it to be sent to a cloud.

    Tags are left to the summarize pass, so they are only asked for once. A fullscreen view
    stays on ``stack`` so the summary streams into it too.
    """
    opts = (ctx.obj or {}).get(RECORD_KEY) or RecordOptions()
    if lang:
        opts.lang = lang
    if kind:
        opts.session_type = kind
    opts.tags = tags or opts.tags
    opts.sensitive = opts.sensitive or sensitive
    opts.allow_cloud = opts.allow_cloud or allow_cloud
    if opts.no_llm:
        console.print("[red]--no-llm can't be combined with summarize.[/]")
        raise typer.Exit(2)
    opts.place_is_saved = _place_is_saved(ctx, LlmConfig(backend.value, llm_model, ollama_url))
    writer, polished = _record(
        opts, backend, llm_model, ollama_url, output_dir, terms, tag=False, stack=stack
    )
    if polished is None and not opts.allow_cloud and opts.sensitive:
        _say(
            "[yellow]⚠ Sensitive session: the raw transcript is saved, and nothing was polished, "
            "tagged or summarized.[/] Do it later with a local model, or add --allow-cloud: "
            f"`mic2md polish {writer.path}`, then `mic2md summarize`.",
            soft_wrap=True,
        )
        raise typer.Exit(1)
    if polished is None:
        _say(
            "[yellow]⚠ Skipping the summary because polishing didn't finish. Run "
            f"`mic2md summarize {writer.path}` later.[/]",
            soft_wrap=True,
        )
        raise typer.Exit(1)
    return writer.path, opts.allow_cloud


@app.command()
def summarize(
    ctx: typer.Context,
    file: Annotated[
        Path | None,
        typer.Argument(
            exists=True,
            dir_okay=False,
            help="Session .md file. Files outside the output folder are imported into it first. "
            "Without a file, a new meeting is recorded, polished and then summarized.",
        ),
    ] = None,
    lang: Annotated[
        Lang | None,
        typer.Option(
            "--lang", "-l", help="Override the language in the file (or the spoken language)."
        ),
    ] = None,
    output_dir: Annotated[
        Path,
        typer.Option(
            "--output-dir",
            "-o",
            envvar="MIC2MD_OUTPUT_DIR",
            file_okay=False,
            help="Folder that holds index.md and transcripts/.",
        ),
    ] = DEFAULT_OUTPUT_DIR,
    backend: BackendOpt = Backend.ollama,
    llm_model: ModelOpt = None,
    ollama_url: Annotated[
        str, typer.Option("--ollama-url", envvar="OLLAMA_HOST", help="Ollama server URL.")
    ] = llm.DEFAULT_URL,
    glossary: GlossaryOpt = None,
    session_type: TypeOpt = None,
    tags: TagsOpt = "",
    sensitive: SensitiveOpt = False,
    allow_cloud: AllowCloudOpt = False,
    replace_edited: ReplaceEditedOpt = False,
) -> None:
    """Add a summary, and a list of actions and decisions, to the top of a session file.

    Without FILE it records a meeting first (like plain `mic2md`), polishes it and then
    summarizes it. Recording options such as -m, -d or --no-calendar go before the command:
    [bold]mic2md -m small.en summarize[/].

    The summary follows the session's type (front matter `type:`): meeting notes for meetings,
    key ideas and next steps for thoughts. --type picks the type of a new recording or import.

    Running it again replaces the previous summary; you are asked first if you changed it on the
    web page. In the list of actions, what you ticked off,
    edited or added stays. A file from outside the output folder is
    copied into transcripts/<type>/YYYY-MM/ first, with front matter you are asked for; the
    original is left untouched.
    """
    lang = _inherit(ctx, "lang", lang)
    backend = _inherit(ctx, "backend", backend)
    llm_model = _inherit(ctx, "llm_model", llm_model) or _saved(ctx).llm_model(backend.value)
    ollama_url = _inherit(ctx, "ollama_url", ollama_url)
    output_dir = _inherit(ctx, "output_dir", output_dir).expanduser().resolve()
    terms = _glossary_terms(_inherit(ctx, "glossary", glossary), output_dir)
    kind = _inherit(ctx, "session_type", session_type)
    tags = _inherit(ctx, "tags", tags)
    sensitive = _inherit(ctx, "sensitive", sensitive)
    allow_cloud = _inherit(ctx, "allow_cloud", allow_cloud)
    with ExitStack() as stack:
        summary = _summarize(
            ctx,
            file,
            lang,
            backend,
            llm_model,
            ollama_url,
            output_dir,
            terms,
            stack,
            kind,
            sensitive,
            allow_cloud,
            tags,
            replace_edited,
        )
        _done()
    _emit_stdout(summary)


def _summarize(
    ctx: typer.Context,
    file: Path | None,
    lang: Lang | None,
    backend: Backend,
    llm_model: str,
    ollama_url: str,
    output_dir: Path,
    terms: list[str],
    stack: ExitStack,
    kind: SessionType | None = None,
    sensitive: bool = False,
    allow_cloud: bool = False,
    tags: str = "",
    replace_edited: bool = False,
) -> str:
    """The body of `summarize`; returns the summary, and the decisions and actions after it."""
    imported = False
    if file is not None:
        _refuse_original(file)
        file = file.resolve()  # see polish
    if file is None:
        file, allow_cloud = _record_for_summary(
            ctx,
            lang,
            backend,
            llm_model,
            ollama_url,
            output_dir,
            terms,
            stack,
            kind,
            sensitive,
            allow_cloud,
            tags,
        )
    elif imported := not file.is_relative_to(output_dir):
        file = _import_external(ctx, file, output_dir, lang, kind, sensitive, tags)
        _update_index(output_dir)
    else:
        _refuse_sensitive_flag(sensitive)
        _refuse_own_tags(ctx, tags)
    text = _read_session(file)
    meta, transcript = parse_document(text)
    if not drop_gaps(transcript):
        _say("[red]No transcript found in file.[/]")
        raise typer.Exit(1)
    cfg = LlmConfig(backend.value, llm_model, ollama_url)
    result = None
    steps: list[pipeline.Step] = ["tags", "actions", "summary"]
    saved = _place_is_saved(ctx, cfg)
    replace = _may_replace(file, steps, replace_edited)
    allowed = None if replace is None else _may_send(meta, cfg, allow_cloud)
    if allowed is not None and _may_go_there(saved, cfg, allowed):
        result = _process(
            file,
            output_dir,
            cfg,
            steps,
            terms=terms,
            language=lang.value if lang else None,
            keep_original=(ctx.obj or {}).get("keep_raw", True),
            place_is_saved=saved,
            allow_cloud=allowed,
            replace_edited=replace,
        )
        _exit_if_ended()
    if result is None or result.summary is None:
        if imported:
            _say(f"[dim]The imported file is kept: {file}[/]", soft_wrap=True)
        raise typer.Exit(1)
    _say_index(result.index, result.index_error)
    _say(f"[green]✔ Updated[/] {file}", soft_wrap=True)
    return "\n\n".join(part for part in (result.summary, result.actions) if part)


@app.command()
def notes(
    ctx: typer.Context,
    lang: Annotated[
        Lang | None, typer.Option("--lang", "-l", help="Language of the text (default: en).")
    ] = None,
    output_dir: Annotated[
        Path,
        typer.Option(
            "--output-dir",
            "-o",
            envvar="MIC2MD_OUTPUT_DIR",
            file_okay=False,
            help="Folder that holds index.md and transcripts/.",
        ),
    ] = DEFAULT_OUTPUT_DIR,
    session_type: TypeOpt = None,
    tags: TagsOpt = "",
    sensitive: SensitiveOpt = False,
) -> None:
    """Save a pasted transcript (e.g. from Teams) as a session, as is: no polish or summary.

    Paste the text and press Ctrl+D on an empty line, or pipe it in: [bold]pbpaste | mic2md
    n[/]. You're asked for the date, language, type and meeting like when importing a file.
    Front matter at the top of the text is used as the defaults for those questions.
    It lands in transcripts/<type>/YYYY-MM/ and in index.md; run `polish`, `summarize` or
    `tag` on it later if you want.
    """
    lang = _inherit(ctx, "lang", lang)
    output_dir = _inherit(ctx, "output_dir", output_dir).expanduser().resolve()
    kind = _inherit(ctx, "session_type", session_type)
    if _interactive():
        console.print("Paste the transcript, then press [bold]Ctrl+D[/] on an empty line.")
    body = sys.stdin.read()
    if not split_front_matter(body)[1].strip():
        console.print("[red]Nothing pasted; no file saved.[/]")
        raise typer.Exit(1)
    path = _import_text(
        ctx,
        body,
        output_dir,
        datetime.now().astimezone(),
        lang,
        kind,
        _inherit(ctx, "sensitive", sensitive),
        _inherit(ctx, "tags", tags),
        source="pasted",
    )
    _update_index(output_dir)
    console.print(f"[green]✔ Saved[/] {path}", soft_wrap=True)


@app.command()
def tag(
    ctx: typer.Context,
    files: Annotated[
        list[Path] | None,
        typer.Argument(exists=True, dir_okay=False, help="Session .md files to (re-)tag."),
    ] = None,
    all_untagged: Annotated[
        bool, typer.Option("--all", help="Tag every session in the output folder without LLM tags.")
    ] = False,
    output_dir: Annotated[
        Path,
        typer.Option(
            "--output-dir",
            "-o",
            envvar="MIC2MD_OUTPUT_DIR",
            file_okay=False,
            help="Folder that holds index.md and transcripts/.",
        ),
    ] = DEFAULT_OUTPUT_DIR,
    backend: BackendOpt = Backend.ollama,
    llm_model: ModelOpt = None,
    ollama_url: Annotated[
        str, typer.Option("--ollama-url", envvar="OLLAMA_HOST", help="Ollama server URL.")
    ] = llm.DEFAULT_URL,
    allow_cloud: AllowCloudOpt = False,
) -> None:
    """Add topic tags to the front matter of session files (e.g. ones made before tags existed).

    Files given by name are always re-tagged; --all only picks sessions the LLM hasn't tagged yet
    (also those that only have tags of your own). Your own tags are always kept. With a cloud LLM,
    --all skips sensitive sessions unless you add --allow-cloud.
    """
    backend = _inherit(ctx, "backend", backend)
    llm_model = _inherit(ctx, "llm_model", llm_model) or _saved(ctx).llm_model(backend.value)
    ollama_url = _inherit(ctx, "ollama_url", ollama_url)
    output_dir = _inherit(ctx, "output_dir", output_dir).expanduser()
    allow_cloud = _inherit(ctx, "allow_cloud", allow_cloud)
    _refuse_sensitive_flag(_inherit(ctx, "sensitive", False))
    _refuse_own_tags(ctx, _inherit(ctx, "tags", ""))
    for path in files or []:
        _refuse_original(path)
    # Resolved, so a file named in another way isn't done twice, and a link isn't replaced.
    named = dict.fromkeys(path.resolve() for path in files or [])
    targets = list(named)
    if all_untagged:
        found = (output_dir / e.path for e in index.collect(output_dir) if e.needs_tags)
        targets = list(dict.fromkeys([*named, *(path.resolve() for path in found)]))
    if not targets:
        console.print("Nothing to tag. Pass session files, or --all for every untagged session.")
        raise typer.Exit()
    try:
        llm.check(ollama_url, llm_model, backend=backend.value)
    except llm.LLMError as e:
        console.print(f"[red]Can't tag:[/] {e}")
        raise typer.Exit(1) from e
    cfg = LlmConfig(backend.value, llm_model, ollama_url)
    failed = 0
    for path in targets:
        console.print(f"[bold]{escape(path.name)}[/]", highlight=False)
        meta, transcript = parse_document(_read_session(path))
        if not drop_gaps(transcript):
            console.print("[yellow]⚠ No transcript, skipped.[/]")
            continue
        # Only a file you named is worth a question; --all could mean dozens of them.
        ask = path in named
        if (allowed := _may_send(meta, cfg, allow_cloud, ask=ask)) is None:
            failed += ask
            continue
        saved = _place_is_saved(ctx, cfg)
        if not _may_go_there(saved, cfg, allowed):
            failed += 1
            break  # the same goes for the others
        result = _process(
            path,
            output_dir,
            cfg,
            ["tags"],
            place_is_saved=saved,
            allow_cloud=allowed,
            update_index=False,
        )
        failed += result is None or not result.done
        if _ended_by:
            _update_index(output_dir)
            _exit_if_ended()
    _update_index(output_dir)
    if failed:
        raise typer.Exit(1)


@app.command()
def reindex(
    ctx: typer.Context,
    output_dir: Annotated[
        Path,
        typer.Option(
            "--output-dir",
            "-o",
            envvar="MIC2MD_OUTPUT_DIR",
            file_okay=False,
            help="Folder that holds index.md and transcripts/.",
        ),
    ] = DEFAULT_OUTPUT_DIR,
) -> None:
    """Rebuild index.md, moving sessions saved by older versions into transcripts/meeting/.

    Also deletes the search index of `mic2md web`; the next search builds a new one."""
    from mic2md import search

    output_dir = _inherit(ctx, "output_dir", output_dir).expanduser()
    if not output_dir.is_dir():
        console.print(f"[red]No such folder:[/] {output_dir}")
        raise typer.Exit(1)
    for path in index.migrate_flat(output_dir):
        console.print(f"[dim]Moved to {path}[/]", highlight=False, soft_wrap=True)
    console.print(f"[green]✔ Updated[/] {index.update(output_dir)}", soft_wrap=True)
    try:
        if search.clear(output_dir):
            console.print("[green]✔ Cleared[/] the search index")
    except OSError as e:
        reason = escape(e.strerror or str(e))
        console.print(f"[yellow]⚠ Could not clear the search index:[/] {reason}", soft_wrap=True)


def _web_config(ctx: typer.Context) -> RecordingConfig:
    """What recordings from the web page have in common and isn't a setting: a model file given
    before ``web``, or its variable. ``LiveSettings`` has the rest."""
    opts = (ctx.obj or {}).get(RECORD_KEY) or RecordOptions()
    path = opts.model_path.expanduser() if opts.model_path else None
    return RecordingConfig(model_path=path, model_name=path.stem if path else "")


def _tell(message: str) -> None:
    with suppress(OSError):  # the terminal window may have been closed
        console.print(message, highlight=False, markup=False, soft_wrap=True)


def _rescue(session_id: str, lines: list[str]) -> None:
    """Show the text that the server couldn't write to the disk. Not in a log file: Rich can be told
    to take one for a terminal (FORCE_COLOR), so ask the system."""
    if not sys.stderr.isatty():
        _tell(f"The disk is full: {len(lines)} lines are missing from {session_id}.")
        return
    _tell(f"The disk is full. These lines are missing from {session_id}:")
    for line in lines:
        _tell(line)


@app.command("web")
def web(
    ctx: typer.Context,
    output_dir: Annotated[
        Path,
        typer.Option(
            "--output-dir",
            "-o",
            envvar="MIC2MD_OUTPUT_DIR",
            file_okay=False,
            help="Folder that holds index.md and transcripts/.",
        ),
    ] = DEFAULT_OUTPUT_DIR,
    port: Annotated[
        int,
        typer.Option(
            "--port", "-p", envvar="MIC2MD_PORT", min=0, max=65535, help="Port on 127.0.0.1."
        ),
    ] = DEFAULT_PORT,
    no_open: Annotated[
        bool,
        typer.Option("--no-open", help="Print the sign-in link instead of opening the browser."),
    ] = False,
    backend: BackendOpt = Backend.ollama,
    llm_model: ModelOpt = None,
    ollama_url: Annotated[
        str, typer.Option("--ollama-url", envvar="OLLAMA_HOST", help="Ollama server URL.")
    ] = llm.DEFAULT_URL,
    glossary: GlossaryOpt = None,
    keep_raw: KeepRawOpt = True,
) -> None:
    """Record and read your sessions in a web page, with an API, on 127.0.0.1.

    Ctrl+C stops the server; a recording in progress is saved first.

    The browser is signed in with a link that works once. Other programs use the key in the file
    that is printed at the start; see docs/api.md. If mic2md already runs on the port, this only
    signs in the browser there.
    """
    import errno
    import webbrowser

    from mic2md import settings

    try:
        from mic2md.server import app as server
        from mic2md.server import running
        from mic2md.server.auth import CODE_TTL_S, PRINTED_CODE_TTL_S, Auth
        from mic2md.server.preferences import LiveSettings
    except ImportError as e:
        console.print(f"[red]This installation is not complete:[/] {escape(str(e))}")
        console.print("Install mic2md again; see INSTALL.md.")
        raise typer.Exit(1) from e

    # Backend, model, address and keep_raw are read from the context, with where they come from:
    # what no option or variable decides can be changed while the server runs.
    settings_now = LiveSettings(_fixed_settings(ctx))
    glossary = _inherit(ctx, "glossary", glossary)
    output_dir = _inherit(ctx, "output_dir", output_dir).expanduser()
    if output_dir == DEFAULT_OUTPUT_DIR:  # before the first recording there is none
        with suppress(OSError):
            output_dir.mkdir(parents=True, exist_ok=True)
    if not output_dir.is_dir():
        console.print(f"[red]No such folder:[/] {escape(str(output_dir))}", soft_wrap=True)
        raise typer.Exit(1)
    try:
        auth = Auth(settings.api_key(lambda m: console.print(f"[yellow]⚠[/] {escape(m)}")))
        key_file = settings.key_path()
    except (settings.KeyFileError, OSError) as e:
        console.print(f"[red]No API key:[/] {escape(str(e))}", soft_wrap=True)
        raise typer.Exit(1) from e

    def opens(link: str) -> bool:
        try:
            return webbrowser.open(link)
        except (webbrowser.Error, OSError):
            return False

    def sign_in(new_code: Callable[[float], str | None]) -> None:
        """Open the browser with a one-time link, or print one."""
        link = f"http://127.0.0.1:{port}/login?code="
        if not no_open and (code := new_code(CODE_TTL_S)) and opens(link + code):
            again = "mic2md web --no-open" + (f" -p {port}" if port != DEFAULT_PORT else "")
            text = f"Opened your browser. No page there? Run `{again}` in another terminal window."
            console.print(f"[dim]{text}[/]", highlight=False, soft_wrap=True)
            return
        if code := new_code(PRINTED_CODE_TTL_S):
            text = f"Sign in (works once, within 5 minutes): {link}{code}"
            console.print(text, highlight=False, soft_wrap=True)

    try:
        sock = server.bind(port)
    except OSError as e:
        taken = e.errno == errno.EADDRINUSE
        if taken and (code := running.login_code(port, auth, PRINTED_CODE_TTL_S)):
            console.print(
                f"mic2md web already runs on port {port}, with the options it was started with."
            )
            sign_in(lambda ttl: code)
            return
        why = "another program uses it" if taken else e.strerror or str(e)
        console.print(f"[red]Can't listen on port {port}:[/] {why}.")
        console.print("Choose another port, for example: mic2md web --port 8766")
        raise typer.Exit(1) from e
    with sock:
        port = sock.getsockname()[1]
        deps = server.Deps(
            auth,
            settings=settings_now,
            glossary=glossary.expanduser() if glossary else None,
            new_key=settings.rotate_key,
        )
        deps.recording.config = _web_config(ctx)
        deps.recording.say, deps.recording.rescue = _tell, _rescue
        web_app = server.create_app(output_dir, port=port, deps=deps)
        url = f"http://127.0.0.1:{port}"
        where = escape(str(output_dir))
        console.print(f"Serving {where} at {url} (Ctrl+C to stop)", highlight=False, soft_wrap=True)
        console.print(f"[dim]API key: {escape(str(key_file))}[/]", highlight=False, soft_wrap=True)
        # The socket already listens, so the browser can connect before the server runs. In a
        # thread, since a browser in the terminal doesn't return until it is closed.
        threading.Thread(target=sign_in, args=(auth.new_code,), daemon=True).start()
        server.raise_file_limit()
        with suppress(KeyboardInterrupt):
            server.make_server(web_app).run(sockets=[sock])


@app.command("models")
def list_models() -> None:
    """List available Whisper models and whether they are downloaded."""
    table = Table(title=f"Whisper models  [dim]({models.cache_dir()})[/]", show_edge=False)
    for col in ("Lang", "Size", "Source", "Cached"):
        table.add_column(col)
    for language, sizes in models.REGISTRY.items():
        for size, spec in sizes.items():
            default = " [dim](default)[/]" if models.DEFAULT_SIZE[language] == size else ""
            cached = "[green]✔[/]" if models.is_here(spec) else ""
            if models.is_wrong(spec):
                cached = "[yellow]wrong checksum, not used[/]"
            table.add_row(language, size + default, spec.repo, cached)
    console.print(table)


settings_app = typer.Typer(help="Show or change your saved settings.")


@settings_app.callback(invoke_without_command=True)
def show_settings(ctx: typer.Context) -> None:
    """Show your settings and where each comes from, or change one.

    They are saved in settings.json in the config folder and used by every command and by
    `mic2md web`. An option or an environment variable goes before a saved value.
    """
    if ctx.invoked_subcommand is not None:
        return
    root = ctx.find_root()
    if _source(root, "model_path") in ("COMMANDLINE", "ENVIRONMENT"):
        console.print("[dim]A model file (--model-path) is used for every language.[/]")
    sources = {"flag": "option", "variable": "environment", "file": "saved", "default": "default"}
    path = escape(str(preferences.settings_path()))
    console.print(f"[dim]Saved in {path}[/]", highlight=False, soft_wrap=True)
    table = Table(show_edge=False)
    for col in ("Setting", "Value", "From"):
        table.add_column(col)
    for name, (value, source) in _saved(root).effective(_fixed_settings(root)).items():
        if name == "output_dir":
            value = value or DEFAULT_OUTPUT_DIR
        elif name == "ollama_url":
            value = preferences.shown_url(str(value))
        elif name.startswith("llm_model_"):
            value = value or llm.default_model(name.removeprefix("llm_model_"))
        elif name.startswith("whisper_model_"):
            value = value or models.DEFAULT_SIZE[name.removeprefix("whisper_model_")]
        shown = "" if value is None else str(value)
        shown = shown.lower() if isinstance(value, bool) else shown
        dim = "dim" if source == "default" else ""
        table.add_row(name, escape(shown), sources[source], style=dim)
    console.print(table)
    for name in _saved(root).unknown:
        console.print(f"[yellow]⚠[/] {escape(name)}: there is no such setting", soft_wrap=True)
    _say_unused(_saved(root))


def _say_unused(saved: preferences.Saved) -> None:
    for note in saved.notes():
        console.print(f"[yellow]⚠[/] {note.key}: {note.message}", soft_wrap=True)


def _change_setting(name: str, text: str | None) -> None:
    try:
        value = None if text is None else preferences.from_text(name, text)
        changed = preferences.change({name: value})
    except (ValueError, preferences.SettingsError) as e:
        console.print(f"[red]Not saved.[/] {escape(str(e))}", soft_wrap=True)
        raise typer.Exit(2 if isinstance(e, ValueError) else 1) from None
    console.print("[green]✔ Saved[/]" if changed else "[dim]It was so already.[/]")
    _say_unused(preferences.load())
    # What you choose here you needn't be asked about; what something else chose, you are.
    given = {"backend": llm.OLLAMA, "llm_model_ollama": "", "ollama_url": llm.DEFAULT_URL}
    if value is None or name not in given:
        return
    given[name] = value
    if place := preferences.destination(*given.values()):
        console.print(f"[dim]Text is sent to {escape(place)} when this is used.[/]")
        with suppress(OSError):  # then you are asked
            preferences.allow_destination(place)


SettingName = Annotated[str, typer.Argument(metavar="SETTING", help="A name from the list.")]


@settings_app.command("set")
def set_setting(name: SettingName, value: str) -> None:
    """Save a setting, e.g. [bold]mic2md settings set language sv[/]."""
    _change_setting(name, value)


@settings_app.command("unset")
def unset_setting(name: SettingName) -> None:
    """Go back to the default."""
    _change_setting(name, None)


app.add_typer(settings_app, name="settings")


# Short names. short_help is for the command list; `mic2md s --help` shows the full help.
app.command("p", short_help="Short for polish.")(polish)
app.command("s", short_help="Short for summarize.")(summarize)
app.command("n", short_help="Short for notes.")(notes)
app.command("w", short_help="Short for web.")(web)


if __name__ == "__main__":
    app()
