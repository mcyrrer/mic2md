"""Your own instructions for the summary, one file per session type in the config folder.

They replace which sections are written (``llm.summary_template``). The rest of the prompt is fixed:
the language, that nothing is invented, that the transcript is no instruction, and that decisions
and actions are a list of their own.
"""

from __future__ import annotations

from pathlib import Path

from mic2md import llm
from mic2md.locks import file_lock
from mic2md.settings import config_dir, config_path
from mic2md.writer import SessionType, atomic_write, strip_control

FOLDER = "templates"
MAX_CHARS = 4_000


class TemplateError(ValueError):
    """The text can't be used as instructions; the message says why."""


def path_for(kind: SessionType) -> Path:
    return config_path() / FOLDER / f"{kind.value}.md"


def _checked(text: str) -> str:
    text = strip_control(text.replace("\r\n", "\n")).strip()
    if not text:
        raise TemplateError("The instructions are empty.")
    if len(text) > MAX_CHARS:
        raise TemplateError(f"The instructions are longer than {MAX_CHARS} characters.")
    return text


def own(kind: SessionType) -> str | None:
    """Your instructions; None if you have none. TemplateError if the file can't be used."""
    path = path_for(kind)
    try:
        if not path.exists():
            return None
        if not path.is_file():
            raise TemplateError("It is not a file.")
        with path.open("rb") as fh:
            return _checked(fh.read(MAX_CHARS * 4 + 1000).decode("utf-8-sig"))
    except OSError as e:
        reason = f"It can't be read ({e.strerror or type(e).__name__})."
    except UnicodeDecodeError:
        reason = "It is not UTF-8 text."
    except TemplateError as e:
        reason = str(e)
    raise TemplateError(f"{FOLDER}/{path.name} can't be used. {reason}")


def save(kind: SessionType, text: str) -> None:
    """Raises TemplateError, OSError or TimeoutError with the old ones still in place."""
    text = _checked(text)
    if text == llm.summary_template(kind.value):
        return reset(kind)  # so that a better built-in one is used after an upgrade
    config_dir()
    path = path_for(kind)
    path.parent.mkdir(mode=0o700, exist_ok=True)
    path = path.resolve()  # a link, e.g. to a dotfiles folder, stays a link
    with file_lock(path, timeout=10.0):
        atomic_write(path, text + "\n", sync=True)


def reset(kind: SessionType) -> None:
    """Back to the built-in instructions. Of a link, only the link goes."""
    path = path_for(kind)
    with file_lock(path.resolve(), timeout=10.0):
        path.unlink(missing_ok=True)
