"""Your saved settings, ``settings.json`` in the config folder.

The order is flag, environment variable, this file, default. The CLI gets the file's values
through Click's ``default_map`` (``cli.SettingsGroup``), so a setting applies exactly where its
variable does.
The server reads the file again at every use (``server.preferences.LiveSettings``).

Reading never fails and never changes the file: what can't be used is left out and reported.
"""

from __future__ import annotations

import contextlib
import json
import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal

import httpx

from mic2md import llm, models
from mic2md.locks import file_lock
from mic2md.settings import config_dir, config_path
from mic2md.writer import DEFAULT_TYPE, SessionType, atomic_write

SETTINGS_FILE = "settings.json"
MAX_BYTES = 256 * 1024
UI_LANGUAGES = ("sv", "en")
Source = Literal["flag", "variable", "file", "default"]
# In argv after `--model`, so it must not look like an option.
_MODEL_NAME = re.compile(r"\A\w[\w.:/@+\-\[\]]{0,199}\Z", re.ASCII)
_UNPRINTABLE = re.compile(r"[\x00-\x1f\x7f-\x9f\u2028\u2029\ud800-\udfff]")


class SettingsError(RuntimeError):
    """The settings can't be saved; the message says why and holds no saved value."""


def _choice(*allowed: str) -> Callable[[object], object]:
    def parse(value: object) -> str:
        if not isinstance(value, str) or value not in allowed:
            raise ValueError(f"use {' or '.join(allowed)}")
        return value

    return parse


def _whole(low: int, high: int) -> Callable[[object], object]:
    def parse(value: object) -> int:
        if type(value) is not int or not low <= value <= high:
            raise ValueError(f"use a whole number from {low} to {high}")
        return value

    return parse


def _flag(value: object) -> bool:
    if not isinstance(value, bool):
        raise ValueError("use true or false")
    return value


def _threshold(value: object) -> float:
    if type(value) not in (int, float) or not 0 < value <= 1:
        raise ValueError("use a number above 0, at most 1")
    return float(value)


def _line(value: object) -> str:
    if not isinstance(value, str) or not value.strip() or len(value) > 500:
        raise ValueError("use a text of 1 to 500 characters")
    if _UNPRINTABLE.search(value):
        raise ValueError("use a single line of ordinary text")
    return value.strip()


def _model(value: object) -> str:
    if not isinstance(value, str) or not _MODEL_NAME.match(value):
        raise ValueError("this is not a model name")
    return value


def _url(value: object) -> str:
    problem = ValueError("use an address such as http://localhost:11434")
    if not isinstance(value, str) or len(value) > 500 or re.search(r"\s", value.strip()):
        raise problem
    value = value.strip()
    value = value if "://" in value else f"http://{value}"
    try:
        url = httpx.URL(value)
    except (httpx.InvalidURL, ValueError):
        raise problem from None
    host = re.match(r"[\w.\-]+\Z", url.host) or ":" in url.host  # a name, or IPv6
    if url.scheme not in ("http", "https") or not host or url.query or url.fragment:
        raise problem
    return value.rstrip("/")


def _folder(value: object) -> str:
    value = _line(value)
    if not value.startswith(("/", "~")):
        raise ValueError("use a whole path, from / or ~")
    try:
        Path(value).expanduser()
    except RuntimeError:
        raise ValueError("there is no such user") from None
    return value


@dataclass(frozen=True)
class Setting:
    """One key in the file. ``param`` is the CLI's name for the same thing, if there is one that
    takes this value as it is. ``None`` as a value means the default."""

    name: str
    default: object
    parse: Callable[[object], object]  # raises ValueError with what to use instead
    param: str | None = None
    choices: tuple[str, ...] = ()
    api: bool = True  # may be read and changed through the server


def _one_of(name: str, default: str | None, *allowed: str, param: str | None = None) -> Setting:
    return Setting(name, default, _choice(*allowed), param, allowed)


_ALL = [
    _one_of("language", "en", *models.REGISTRY, param="lang"),
    _one_of("type", DEFAULT_TYPE.value, *(t.value for t in SessionType), param="session_type"),
    # A size only exists for one language, so there is one key for each.
    *(_one_of(f"whisper_model_{lang}", None, *sizes) for lang, sizes in models.REGISTRY.items()),
    Setting("device", None, _line, "device"),
    _one_of("vad", "silero", "silero", "energy", param="vad"),
    Setting("threshold", None, _threshold, "threshold"),
    Setting("silence_ms", 700, _whole(100, 10_000), "silence_ms"),
    Setting("beam_size", 5, _whole(1, 20), "beam_size"),
    Setting("calendar", True, _flag),  # the option is the opposite, --no-calendar
    _one_of("backend", llm.OLLAMA, *llm.BACKENDS, param="backend"),
    # A model belongs to one backend: `-b ollama` must not get the name of a Claude model.
    *(Setting(f"llm_model_{backend}", None, _model) for backend in llm.BACKENDS),
    Setting("ollama_url", llm.DEFAULT_URL, _url, "ollama_url"),
    Setting("keep_raw", True, _flag, "keep_raw"),
    # Not through the API: whoever has the key could make the server read any folder.
    Setting("output_dir", None, _folder, "output_dir", api=False),
    _one_of("ui_language", None, *UI_LANGUAGES),
]
SETTINGS: dict[str, Setting] = {s.name: s for s in _ALL}


@dataclass(frozen=True)
class Problem:
    """Something in the file that isn't used. ``key`` is empty when it is the whole file."""

    key: str
    message: str

    def __str__(self) -> str:
        return f"{SETTINGS_FILE}: {self.key + ': ' if self.key else ''}{self.message}"


@dataclass(frozen=True)
class Fixed:
    """A value given when the program was started; the file can't change it."""

    value: object
    source: Literal["flag", "variable"]


@dataclass(frozen=True)
class Saved:
    """The file as it was at one moment: only values that can be used."""

    values: Mapping[str, object] = field(default_factory=dict)
    problems: tuple[Problem, ...] = ()
    unknown: tuple[str, ...] = ()  # names in the file that mean nothing here

    def notes(self) -> list[Problem]:
        """What is right in itself but does nothing."""
        if self.values.get("vad") == "silero" and "threshold" in self.values:
            return [Problem("vad", "not used, since a threshold means energy.")]
        return []

    def effective(self, fixed: Mapping[str, Fixed]) -> dict[str, tuple[object, Source]]:
        """What applies, and where it comes from."""
        result: dict[str, tuple[object, Source]] = {}
        for name, setting in SETTINGS.items():
            if name in fixed:
                result[name] = fixed[name].value, fixed[name].source
            elif name in self.values:
                result[name] = self.values[name], "file"
            else:
                result[name] = setting.default, "default"
        if "vad" in fixed and result["threshold"][1] == "file":
            # A threshold implies energy, so a saved one would undo `--vad silero`.
            result["threshold"] = None, "default"
        return result

    def whisper_models(self) -> dict[str, str]:
        """The saved model size per language."""
        names = {lang: self.values.get(f"whisper_model_{lang}") for lang in models.REGISTRY}
        return {lang: str(size) for lang, size in names.items() if size}

    def llm_model(self, backend: str) -> str:
        """The LLM for ``backend`` when no option or variable names one."""
        return str(self.values.get(f"llm_model_{backend}") or "") or llm.default_model(backend)


def settings_path() -> Path:
    """Where the file is, or would be. Creates nothing."""
    return config_path() / SETTINGS_FILE


def _read(path: Path) -> dict[str, object]:
    """Everything in the file; SettingsError if it can't be read as settings."""
    try:
        if not path.exists():
            return {}
        if not path.is_file():
            raise SettingsError("it is not a file")
        with path.open("rb") as fh:
            data = fh.read(MAX_BYTES + 1)
        if len(data) > MAX_BYTES:
            raise SettingsError("it is too large")
        found = json.loads(data.decode("utf-8-sig"))
    except OSError as e:
        raise SettingsError(f"it can't be read ({e.strerror or type(e).__name__})") from None
    except json.JSONDecodeError as e:
        raise SettingsError(f"it is not valid JSON (line {e.lineno})") from None
    except (ValueError, RecursionError):
        raise SettingsError("it is not valid JSON") from None
    if not isinstance(found, dict):
        raise SettingsError("it must hold one JSON object")
    return found


def load() -> Saved:
    """The settings in the file. Never raises; without a file there are none."""
    try:
        found = _read(settings_path())
    except SettingsError as e:
        return Saved(problems=(Problem("", f"{e}, so none of it is used."),))
    values, problems = {}, []
    for name, setting in SETTINGS.items():
        if (value := found.get(name)) is None:
            continue
        try:
            values[name] = setting.parse(value)
        except ValueError as e:
            problems.append(Problem(name, f"ignored; {e}."))
    unknown = tuple(_UNPRINTABLE.sub("?", name)[:50] for name in found if name not in SETTINGS)
    return Saved(values, tuple(problems), unknown)


def change(changes: Mapping[str, object]) -> bool:
    """Save new values (``None``: back to the default) and keep everything else in the file, also
    what isn't known here. False if nothing changed.

    Raises ValueError for a value that can't be used, ``"key: reason"``, and
    :class:`SettingsError` if the file can't be written, or can't be read and so not kept."""
    new = {}
    for name, value in changes.items():
        if name not in SETTINGS:
            raise ValueError(f"{name[:50]}: there is no such setting")
        try:
            new[name] = None if value is None else SETTINGS[name].parse(value)
        except ValueError as e:
            raise ValueError(f"{name}: {e}") from None
    try:
        config_dir()
        path = settings_path().resolve()  # a link, e.g. to a dotfiles folder, stays a link
        with file_lock(path, timeout=10.0):
            try:
                before = _read(path)
            except SettingsError as e:
                raise SettingsError(
                    f"{SETTINGS_FILE} is damaged: {e}. Correct it, or move it away."
                ) from None
            after = {k: v for k, v in before.items() if k not in new or new[k] is not None}
            after |= {k: v for k, v in new.items() if v is not None}
            if after == before and list(map(type, after.values())) == list(
                map(type, before.values())
            ):
                return False
            with contextlib.suppress(OSError):  # it may hold a password in an address
                path.chmod(0o600)
            atomic_write(path, json.dumps(after, indent=2, ensure_ascii=False) + "\n", sync=True)
    except TimeoutError:
        raise SettingsError(f"{SETTINGS_FILE} is being changed by another program.") from None
    except OSError as e:
        raise SettingsError(
            f"{SETTINGS_FILE} can't be written ({e.strerror or type(e).__name__})."
        ) from None
    return True


def from_text(name: str, text: str) -> object:
    """A value typed in the terminal, in the type that the file has."""
    if name not in SETTINGS:
        raise ValueError(f"{name}: there is no such setting")
    if name in ("calendar", "keep_raw"):
        words = {"true": True, "yes": True, "on": True, "1": True}
        words |= {"false": False, "no": False, "off": False, "0": False}
        return words.get(text.strip().lower(), text)
    if name in ("threshold", "silence_ms", "beam_size"):
        for number in (int, float):
            with contextlib.suppress(ValueError):
                return number(text)
    return text


# --- where a saved setting may send text ---

DESTINATIONS_FILE = "allowed-destinations"
OLLAMA_CLOUD = "ollama-cloud"


def destination(backend: str, model: str, url: str) -> str:
    """The place outside this computer that text goes to, as a name to remember; empty if it stays.
    A cloud model that Ollama has under another name isn't noticed: see ``llm.is_remote_model``."""
    if backend != llm.OLLAMA:
        return backend
    if llm.leaves_machine(backend, "", url):
        return llm.shown_url(url)
    return OLLAMA_CLOUD if llm.leaves_machine(backend, model, url) else ""


def destination_allowed(name: str) -> bool:
    try:
        return name in (config_path() / DESTINATIONS_FILE).read_text("utf-8").splitlines()
    except (OSError, UnicodeDecodeError):
        return False


def allow_destination(name: str) -> None:
    """Remember a yes. Not in settings.json, which the web page can change. Raises OSError."""
    if destination_allowed(name):
        return
    path = config_dir() / DESTINATIONS_FILE
    with file_lock(path, timeout=10.0):
        try:
            before = path.read_text("utf-8")
        except (FileNotFoundError, UnicodeDecodeError):
            before = ""
        atomic_write(path, f"{before}{name}\n")


def shown_url(url: str) -> str:
    """The address without anything secret: no user name, password or query, and only a sign that
    there is a path."""
    try:
        path = httpx.URL(llm.normalize_url(url)).path.strip("/")
    except (httpx.InvalidURL, ValueError):
        path = ""
    return llm.shown_url(url) + ("/…" if path else "")


def has_credentials(url: str) -> bool:
    try:
        return bool(httpx.URL(llm.normalize_url(url)).userinfo)
    except (httpx.InvalidURL, ValueError):
        return False
