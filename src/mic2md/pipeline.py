"""The LLM steps on a session file: polish, tags, actions and summary. No terminal code.

Used by the CLI and the web server. Progress goes to a callback as :class:`Event`; the outcome is a
:class:`Result`, also when a step fails. Every finished step is written to the file at once.
"""

from __future__ import annotations

import contextlib
import threading
from collections.abc import Callable, Iterable, Sequence
from contextlib import ExitStack
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal, TypeVar, get_args

from mic2md import actions, index, llm, templates
from mic2md.edit import BODY_EDITED, SUMMARY_EDITED, is_edited, normalize, replaces_edited
from mic2md.llm import Cancelled
from mic2md.locks import file_lock
from mic2md.writer import (
    FileChanged,
    PolishSource,
    carried_notes,
    drop_gaps,
    extract_actions,
    extract_notes,
    extract_summary,
    failed_steps,
    format_tags,
    insert_actions,
    insert_summary,
    is_raw_path,
    is_sensitive,
    keep_gaps,
    keep_raw,
    keep_replaced,
    merge_tags,
    parse_document,
    polish_source,
    readable_body,
    same_transcript,
    session_type,
    set_aside_raw,
    split_front_matter,
    update_front_matter,
    user_tags,
    write_final,
)

__all__ = [
    "Cancelled",
    "ConsentRequired",
    "EditedText",
    "Event",
    "LlmConfig",
    "NoTranscript",
    "Result",
    "Step",
    "check_consent",
    "mark_failed",
    "process_session",
]

T = TypeVar("T")
Step = Literal["polish", "tags", "actions", "summary"]
STEPS: tuple[Step, ...] = get_args(Step)
EventKind = Literal["started", "token", "done", "failed", "cancelled", "message"]


@dataclass(frozen=True)
class LlmConfig:
    backend: str = llm.OLLAMA
    model: str = llm.DEFAULT_MODEL
    url: str = llm.DEFAULT_URL

    @property
    def label(self) -> str:
        """The model's name in the UI and in front matter."""
        return llm.describe(self.backend, self.model)


@dataclass(frozen=True)
class Event:
    """What a run reports. ``text``: the token, the reason of a failure, a message, or when the step
    is done the tags, or the number of actions and decisions ("3, 1"). ``chars``: received so far in
    this step. A step that fails without having ``started`` couldn't reach its model, and nothing
    was read or sent."""

    kind: EventKind
    step: Step
    text: str = ""
    chars: int = 0


@dataclass
class Result:
    path: Path
    done: list[Step] = field(default_factory=list)
    # Every step asked for that didn't finish: failed, cancelled, or never run because of that.
    failed: list[Step] = field(default_factory=list)
    errors: dict[Step, str] = field(default_factory=dict)  # the reasons, for those that ran
    cancelled: bool = False
    polished: str | None = None
    summary: str | None = None
    tags: list[str] | None = None
    actions: str | None = None  # the list of decisions and actions as it is in the file now
    index: Path | None = None  # index.md, if it was updated
    index_error: str = ""


class NoTranscript(ValueError):
    """The file has no text to work on."""


class ConsentRequired(Exception):
    """A sensitive session would leave the computer, and nobody allowed that for this run.

    ``destination`` is where it would go. ``uncertain`` says that this could not be found out."""

    def __init__(self, destination: str, uncertain: str = "") -> None:
        super().__init__(
            uncertain or f"The session is sensitive, and its text would be sent to {destination}."
        )
        self.destination = destination
        self.uncertain = uncertain


class EditedText(Exception):
    """The steps would replace what the user has changed, and nobody agreed to that."""

    def __init__(self, steps: list[str]) -> None:
        super().__init__(EDITED)
        self.steps = steps


EDITED = "You have changed what this step would replace, so nothing was replaced."


def check_consent(meta: dict[str, str], cfg: LlmConfig, allow_cloud: bool) -> None:
    """Raise :class:`ConsentRequired` unless the LLM may see a session with this front matter."""
    if allow_cloud or not is_sensitive(meta):
        return
    if not llm.leaves_machine(cfg.backend, cfg.model, cfg.url):
        # The name and address say local, but only the server knows if it passes the model on.
        try:
            if not llm.is_remote_model(cfg.url, cfg.model):
                return
        except llm.LLMError as e:
            raise ConsentRequired(cfg.label, uncertain=str(e)) from e
    raise ConsentRequired(llm.destination(cfg.backend, cfg.model, cfg.url))


class _StepFailed(Exception):
    """A step can't go on; the message is the reason."""


_CHANGED = "The file was changed in the meantime, so nothing in it was replaced. Run it again."


def _same(a: PolishSource, b: PolishSource) -> bool:
    return a[1:] == b[1:] and a.text.split() == b.text.split()


_NOT_TEXT = "The file is not UTF-8 text. Save it as UTF-8 in your editor, and run it again."


def _set_failed(meta: dict[str, str], *, add: Iterable[str] = (), remove: str = "") -> None:
    now = {*failed_steps(meta), *add} - {remove}
    meta.pop("failed", None)
    if now:
        meta["failed"] = ", ".join(s for s in STEPS if s in now)


def mark_failed(path: Path, steps: Iterable[Step], failed: bool = True) -> None:
    """Add steps to ``failed:`` in the front matter, or take them away with ``failed=False``. Best
    effort: only a mark in a list."""
    with contextlib.suppress(OSError, UnicodeDecodeError), file_lock(path, timeout=5.0):
        data = path.read_bytes()
        text = normalize(data.decode("utf-8"))
        meta, body = split_front_matter(text)
        before = meta.get("failed")
        if failed:
            _set_failed(meta, add=steps)
        for step in () if failed else steps:
            _set_failed(meta, remove=step)
        # Never add front matter to a file that has none, or none that can be read.
        if body != text and meta.get("failed") != before:
            update_front_matter(path, meta, data)


def process_session(
    path: Path,
    output_dir: Path,
    cfg: LlmConfig,
    steps: Sequence[Step],
    *,
    terms: Sequence[str] = (),
    on_event: Callable[[Event], None] | None = None,
    cancel: threading.Event | None = None,
    allow_cloud: bool = False,
    language: str | None = None,
    keep_original: bool = True,
    update_index: bool = True,
    before_send: Callable[[], None] | None = None,
    replace_edited: bool = False,
) -> Result:
    """Run ``steps`` in the order given on the session file ``path`` and save what they give.

    A step that fails or is cancelled stops the run, except ``tags`` and ``actions``: without a list
    of decisions and actions, the summary gets sections for them.
    The steps that didn't finish are kept in ``failed:`` until they succeed; the file is otherwise
    left as it was. ``cancel`` stops the run from another thread; Ctrl+C stops the step it hits.

    ``before_send`` is called just before each step sends its text, of any session, after all
    waiting; for a long text also before every further part of it. If it raises, that step and those
    after it fail with that reason, and nothing (more) is sent.

    With ``replace_edited`` a text or summary that the user changed may be replaced; a copy is kept
    if ``keep_original`` (also in an old file, where a change can't be seen). Without it such a step
    fails, also when the change came during the run.

    Raises before anything is sent or changed: :class:`ConsentRequired`, :class:`NoTranscript`,
    :class:`EditedText`,
    ValueError (a kept original, an unknown step), OSError (the file can't be read). After that
    nothing is raised but KeyboardInterrupt outside a step.
    """
    path = path.resolve()  # a link must not be replaced by a file
    if is_raw_path(path):
        raise ValueError(f"{path.name} is a kept original, not a session.")
    if unknown := [s for s in steps if s not in STEPS]:
        raise ValueError(f"Unknown step: {unknown[0]!r}")
    steps = list(dict.fromkeys(steps))
    run = _Run(path, output_dir, cfg, terms, on_event, cancel, allow_cloud, language, keep_original)
    run.before_send, run.replace_edited = before_send, replace_edited
    try:
        text = path.read_text(encoding="utf-8")
    except UnicodeDecodeError:
        for step in steps:
            run.result.errors[step] = _NOT_TEXT
            run.emit("failed", step, _NOT_TEXT)
        run.result.failed = steps
        return run.result
    if not drop_gaps(run.transcript(steps[0] if steps else "summary", text)):
        raise NoTranscript(f"There is no transcript in {path.name}.")
    meta = split_front_matter(text)[0]
    if not replace_edited and (edited := replaces_edited(text, steps)):
        raise EditedText(edited)
    check_consent(meta, cfg, allow_cloud)

    with ExitStack() as stack:
        if not run.lock(stack, steps):
            run.result.failed = steps
            return run.result
        for i, step in enumerate(steps):
            if run.run(step):
                continue
            if run.refused:
                for later in steps[i + 1 :]:
                    run.result.errors[later] = run.result.errors[step]
                    run.emit("failed", later, run.result.errors[step])
                break
            if step not in ("tags", "actions") or run.result.cancelled:
                break
    result = run.result
    result.failed = [s for s in steps if s not in result.done]
    if result.failed:
        mark_failed(path, result.failed)
    if result.done and update_index:
        try:
            result.index = index.update(output_dir)
        except OSError as e:
            result.index_error = str(e)
    return result


class _Run:
    """One call of :func:`process_session`."""

    def __init__(
        self,
        path: Path,
        output_dir: Path,
        cfg: LlmConfig,
        terms: Sequence[str],
        on_event: Callable[[Event], None] | None,
        cancel: threading.Event | None,
        allow_cloud: bool,
        language: str | None,
        keep_original: bool,
    ) -> None:
        self.path, self.output_dir, self.cfg = path, output_dir, cfg
        self.terms, self.on_event = list(terms), on_event
        self.cancel = cancel or threading.Event()
        self.allow_cloud, self.language, self.keep_original = allow_cloud, language, keep_original
        self.result = Result(path)
        # What was polished in this run: the tags are taken from it, not from the shorter result.
        self.polished_from: str | None = None
        self.known_tags: list[str] = []
        self.before_send: Callable[[], None] | None = None
        self.refused = False  # by before_send
        self.replace_edited = False
        self.read = b""  # the file as _read_again found it
        self.copied = ""  # the last text that _keep_edited saved

    def emit(self, kind: EventKind, step: Step, text: str = "", chars: int = 0) -> None:
        if self.on_event is not None:
            # Whoever watches must not be able to stop the work.
            with contextlib.suppress(Exception):
                self.on_event(Event(kind, step, text, chars))

    def lock(self, stack: ExitStack, steps: list[Step]) -> bool:
        """One run per file at a time. False if it was cancelled while waiting for another."""
        try:
            stack.enter_context(file_lock(self.path, "run", timeout=0))
            return True
        except TimeoutError:
            if steps:
                self.emit("message", steps[0], "Waiting for another run on the same file.")
        try:
            stack.enter_context(file_lock(self.path, "run", stopped=self.cancel.is_set))
            return True
        except TimeoutError:
            self.result.cancelled = True
            if steps:
                self.emit("cancelled", steps[0])
            return False

    def transcript(self, step: Step | str, text: str) -> str:
        if step == "polish":
            return polish_source(self.path, text).text
        if step == "tags" and self.polished_from:
            return self.polished_from
        return parse_document(text)[1]

    def run(self, step: Step) -> bool:
        """Run one step and save its result; False (with the reason in ``result``) if it failed."""
        try:
            if self.cancel.is_set():
                raise Cancelled
            llm.check(self.cfg.url, self.cfg.model, backend=self.cfg.backend)
            if self.cancel.is_set():
                raise Cancelled
            self.emit("started", step)
            if step == "tags":
                self.known_tags = self._known_tags()
            # From here to the call to the model nothing may take long: the file can be marked
            # sensitive at any time, and what is read now is what is sent.
            text = self.path.read_text(encoding="utf-8")
            meta = split_front_matter(text)[0]
            if not self.replace_edited and replaces_edited(text, [step]):
                raise _StepFailed(EDITED)
            self._check_allowed(meta)
            done = getattr(self, f"_{step}")(text, meta)
        except (Cancelled, KeyboardInterrupt) as e:
            # Ctrl+C is for the step it interrupts. The event is for the whole run.
            self.result.cancelled |= isinstance(e, Cancelled)
            self.result.errors[step] = "Cancelled."
            self.emit("cancelled", step)
            return False
        except Exception as e:  # LLMError, _StepFailed, a full disk: the transcript is still there
            reason = _NOT_TEXT if isinstance(e, UnicodeDecodeError) else str(e)
            self.result.errors[step] = llm.short_reason(reason) or type(e).__name__
            self.emit("failed", step, self.result.errors[step])
            return False
        self.result.done.append(step)
        self.emit("done", step, done)
        return True

    def _check_allowed(self, meta: dict[str, str]) -> None:
        """Raises if the text of a session with this front matter may not be sent now."""
        check_consent(meta, self.cfg, self.allow_cloud)
        if self.before_send is not None:
            try:
                self.before_send()
            except Exception:
                self.refused = True
                raise

    def _before_part(self) -> None:
        """A long text is sent in parts, minutes apart: the answer may be another by now."""
        self._check_allowed(split_front_matter(self._read_again())[0])

    def _options(self, step: Step, meta: dict[str, str]) -> dict:
        """The arguments that every LLM call has in common."""
        chars = 0

        def on_token(token: str) -> None:
            nonlocal chars
            chars += len(token)
            self.emit("token", step, token, chars)

        return {
            "language": self.language or meta.get("language", "en"),
            "model": self.cfg.model,
            "url": self.cfg.url,
            "backend": self.cfg.backend,
            "on_token": on_token,
            "cancel": self.cancel,
            "before_part": self._before_part,
        }

    def _polish(self, text: str, meta: dict[str, str]) -> str:
        source = polish_source(self.path, text)
        names = [n.strip() for n in meta.get("participants", "").split(",") if n.strip()]
        polished = llm.polish(
            source.text,
            terms=list(dict.fromkeys([*names, *self.terms])),
            **self._options("polish", meta),
        )
        polished = keep_gaps(source.text, polished)
        with file_lock(self.path, timeout=30.0):
            try:
                self._write_polished(text, source, polished)
            except FileChanged:
                raise _StepFailed(_CHANGED) from None
        self.result.polished, self.polished_from = polished, source.text
        return ""

    def _write_polished(self, text: str, source: PolishSource, polished: str) -> None:
        # Unlike tags and a summary this replaces the text, so an edit of that would be gone. All
        # else may have changed meanwhile (a title, a note, a mark that the session is sensitive),
        # and is taken from the file as it is now.
        now = self._read_again()
        if not same_transcript(now, text) or not _same(polish_source(self.path, now), source):
            raise _StepFailed(_CHANGED)
        meta = split_front_matter(now)[0]
        self._keep_edited("polish", meta, readable_body(now))
        meta.pop(BODY_EDITED, None)
        meta["llm_model"] = self.cfg.label
        _set_failed(meta, remove="polish")
        if source.replaces_original:
            old = set_aside_raw(self.path)
            self.emit(
                "message",
                "polish",
                "The kept original has another text than the session, which is newer. "
                f"Polished the session's text; the old original is now {old.name}.",
            )
        if self.keep_original and source.is_original:
            keep_raw(self.path, source.text)
        write_final(
            self.path,
            meta,
            source.text,
            polished,
            summary=extract_summary(now),
            notes=carried_notes(now),
            actions=extract_actions(now),
            before=self.read,
        )

    def _keep_edited(self, step: Step, meta: dict[str, str], text: str) -> None:
        """A copy of what the user changed, or may have changed, before it is replaced."""
        edited = is_edited(meta, step, text)
        if self.keep_original and edited is not False and text != self.copied:
            copy = keep_replaced(self.path, text)
            self.copied = text
            what = "What you had changed" if edited else "The old text, in case you had changed it,"
            self.emit("message", step, f"{what} is now in {copy.name}.")

    def _known_tags(self) -> list[str]:
        try:
            return index.known_tags(self.output_dir)
        except OSError:
            return []

    def _tags(self, text: str, meta: dict[str, str]) -> str:
        found = llm.extract_tags(
            drop_gaps(self.transcript("tags", text)),
            known_tags=self.known_tags,
            **self._options("tags", meta),
        )

        def write(now: str) -> list[str]:
            meta = split_front_matter(now)[0]
            tags = merge_tags(user_tags(meta), found)
            meta["tags"] = format_tags(tags)
            meta["tags_model"] = self.cfg.label
            _set_failed(meta, remove="tags")
            update_front_matter(self.path, meta, self.read)
            return tags

        tags = self._write(write)
        self.result.tags = tags
        return ", ".join(tags)

    def _actions(self, text: str, meta: dict[str, str]) -> str:
        found = actions.suggest(
            drop_gaps(self.transcript("actions", text)),
            said=index.session_date(meta, self.path),
            meeting=meta.get("meeting", ""),
            participants=meta.get("participants", ""),
            terms=self.terms,
            notes=extract_notes(text),
            **self._options("actions", meta),
        )

        def write(now: str) -> str:
            meta = split_front_matter(now)[0]
            language = self.language or meta.get("language", "en")
            block = actions.merge(extract_actions(now), found, language)
            meta["actions_model"] = self.cfg.label
            _set_failed(meta, remove="actions")
            insert_actions(self.path, meta, now, block, self.read)
            return block

        block = self._write(write)
        self.result.actions = actions.readable(block)
        return ", ".join(str(len(items)) for items in actions.read(self._read_again()))

    def _summary(self, text: str, meta: dict[str, str]) -> str:
        kind = session_type(meta)
        own = {}
        try:
            if template := templates.own(kind):
                own["template"] = template
        except templates.TemplateError as e:
            self.emit("message", "summary", f"{e} The built-in instructions are used.")
        summary = llm.summarize(
            self.transcript("summary", text),
            meeting=meta.get("meeting", ""),
            participants=meta.get("participants", ""),
            terms=self.terms,
            notes=extract_notes(text),
            session_type=kind.value,
            # So that nothing is said twice in the document.
            actions_listed="actions_model" in meta or bool(extract_actions(text)),
            **own,
            **self._options("summary", meta),
        )

        def write(now: str) -> None:
            if extract_summary(now) != extract_summary(text):
                raise _StepFailed(_CHANGED)
            meta = split_front_matter(now)[0]
            self._keep_edited("summary", meta, extract_summary(now) or "")
            meta.pop(SUMMARY_EDITED, None)
            meta["summary_model"] = self.cfg.label
            _set_failed(meta, remove="summary")
            insert_summary(self.path, meta, now, summary, self.read)

        self._write(write)
        self.result.summary = summary
        return ""

    def _write(self, change: Callable[[str], T]) -> T:
        """Add to the file with ``change``, which gets it as it is now; once more if someone saved
        it at that very moment."""
        with file_lock(self.path, timeout=30.0):
            for _ in range(3):
                with contextlib.suppress(FileChanged):
                    return change(self._read_again())
        raise _StepFailed(_CHANGED)

    def _read_again(self) -> str:
        """The file as it is now; tags and a summary are added to that, not to what was read
        before the model started."""
        try:
            self.read = self.path.read_bytes()
            return normalize(self.read.decode("utf-8"))
        except FileNotFoundError:
            raise _StepFailed("The file was moved or deleted in the meantime.") from None
