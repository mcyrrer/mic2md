"""What the API answers with. See the plan in docs/superpowers/plans/2026-12-25-web-ui.md.

Times in a recording are whole seconds, dates are ISO 8601."""

from __future__ import annotations

from typing import Annotated, Literal

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StrictBool,
    StrictFloat,
    StrictInt,
    StringConstraints,
)

from mic2md.edit import MAX_NOTE_AT
from mic2md.writer import DEFAULT_TYPE, MAX_NOTE_CHARS, MAX_TAGS, SessionType

StepName = Literal["polish", "tags", "actions", "summary"]
Name = Annotated[str, Field(max_length=200)]


class ErrorDetail(BaseModel):
    code: str
    message: str


class ErrorBody(BaseModel):
    error: ErrorDetail


class StatusProblem(BaseModel):
    """Something to do before everything works. The UI has a text of its own for every ``code``."""

    code: str
    message: str
    data: dict[str, str]


class Status(BaseModel):
    version: str
    output_dir: str
    backend: str
    model: str
    cloud: bool
    llm_url: str  # of Ollama, without anything secret
    llm_ok: bool
    llm_code: str  # as in Job.error; "" when llm_ok
    llm_message: str
    recording: bool
    problems: list[StatusProblem]
    unsaved: list[str]  # sessions with lines that are not in their file, since the disk was full


class LoginCode(BaseModel):
    code: str


class SessionItem(BaseModel):
    id: str
    title: str
    type: SessionType
    started: str
    duration: int | None
    language: str
    participants: list[str]
    tags: list[str]
    sensitive: bool
    polished: bool
    has_summary: bool
    failed_steps: list[StepName]
    open_actions: int
    duplicate: bool = False


class SessionList(BaseModel):
    total: int
    items: list[SessionItem]


class Line(BaseModel):
    at: int | None
    text: str
    uncertain: list[str]


class Note(BaseModel):
    at: int | None
    text: str


class Action(BaseModel):
    n: int
    text: str
    done: bool
    owner: str
    owner_confirmed: bool
    due: str
    at: int | None


class Decision(BaseModel):
    n: int
    text: str
    at: int | None


class Step(BaseModel):
    name: StepName
    status: Literal["waiting", "running", "done", "failed", "cancelled", "skipped"]
    chars: int


class Job(BaseModel):
    id: str
    session_id: str
    status: Literal["waiting", "running", "done", "failed", "cancelled"]
    steps: list[Step]
    error: ErrorDetail | None


class JobList(BaseModel):
    items: list[Job]


class Session(SessionItem):
    user_tags: list[str]
    revision: str
    summary: str | None
    summary_html: str | None
    body_html: str
    body_markdown: str
    original: list[Line] | None
    notes: list[Note]
    actions: list[Action]
    decisions: list[Decision]
    llm_model: str | None
    summary_model: str | None
    whisper_model: str | None
    summary_edited: bool  # by you: `process` needs `replace_edited` to replace it
    body_edited: bool  # the same, after it was polished
    name_shows_title: bool  # sensitive, but the id still has a part of the title
    missing: int  # sentences that could not be transcribed
    unsaved: list[Line]  # not in the file, since the disk was full
    job: Job | None


class TagCount(BaseModel):
    tag: str
    count: int


class TagList(BaseModel):
    items: list[TagCount]


# Recording


class RecordedLine(BaseModel):
    id: int
    at: int | None
    text: str
    uncertain: list[str]


RecordingState = Literal["idle", "loading", "recording", "finishing", "done", "failed"]


class Download(BaseModel):
    """Bytes of a speech recognition model; ``total`` is null if the server didn't say."""

    done: int
    total: int | None


class Recording(BaseModel):
    state: RecordingState = "idle"
    session_id: str | None = None
    title: str = ""
    type: SessionType = DEFAULT_TYPE
    language: str = ""
    participants: list[str] = []
    tags: list[str] = []
    sensitive: bool = False
    elapsed: int = 0
    lines: list[RecordedLine] = []
    notes: list[Note] = []
    partial: str = ""
    missing: int = 0  # sentences that could not be transcribed
    use_llm: bool = False
    download: Download | None = None
    error: ErrorDetail | None = None


class StateEvent(BaseModel):
    state: RecordingState
    session_id: str | None
    elapsed: int
    missing: int
    error: ErrorDetail | None


class PartialEvent(BaseModel):
    text: str


class LevelEvent(BaseModel):
    level: float
    speaking: bool


class Request(BaseModel):
    """A misspelled field is refused: ``sensitve: true`` must not pass unnoticed."""

    model_config = ConfigDict(extra="forbid")


Language = Literal["en", "sv"]


class LlmShown(Request):
    """Which LLM the user was told about, as `GET /api/status` has it."""

    backend: Annotated[str, StringConstraints(max_length=50)]
    model: Annotated[str, StringConstraints(max_length=500)]
    llm_url: Annotated[str, StringConstraints(max_length=1000)]


class NewRecording(Request):
    title: Name = ""
    participants: Annotated[list[Name], Field(max_length=200)] = []
    type: SessionType = DEFAULT_TYPE
    language: Language = "en"
    device: Annotated[str, StringConstraints(max_length=500)] | None = None
    tags: Annotated[list[Name], Field(max_length=MAX_TAGS)] = []
    sensitive: StrictBool = False
    allow_cloud: StrictBool = False
    use_llm: StrictBool = True
    cloud_shown: StrictBool
    llm_shown: LlmShown | None = None  # required for a cloud


class NewNote(Request):
    text: Annotated[
        str, StringConstraints(strip_whitespace=True, min_length=1, max_length=MAX_NOTE_CHARS)
    ]
    # The recording it is meant for: the next one may have started. Null: the one in progress.
    session_id: Name | None = None


class NewJob(Request):
    steps: Annotated[list[StepName], Field(min_length=1, max_length=4)]
    allow_cloud: StrictBool = False
    cloud_shown: StrictBool
    llm_shown: LlmShown | None = None  # required for a cloud
    # Yes to losing your changes to what `polish` or `summary` replaces.
    replace_edited: StrictBool = False


class Device(BaseModel):
    id: str
    name: str
    default: bool


class DeviceList(BaseModel):
    items: list[Device]


class Model(BaseModel):
    language: Language
    name: str
    size_mb: int
    downloaded: bool
    download: Download | None  # while it is being fetched
    error: ErrorDetail | None  # why the last try didn't work


class ModelList(BaseModel):
    items: list[Model]


class CalendarEvent(BaseModel):
    title: str
    participants: list[str]
    start: str | None
    end: str | None


class Calendar(BaseModel):
    items: list[CalendarEvent]
    error: str | None


class SearchHit(BaseModel):
    at: int | None
    field: Literal["title", "participants", "summary", "actions", "notes", "body", "original"]
    before: str
    match: str
    after: str


class SearchItem(BaseModel):
    session: SessionItem
    hits: list[SearchHit]


class Indexing(BaseModel):
    done: int
    total: int


class SearchResult(BaseModel):
    total: int
    items: list[SearchItem]
    # Set while the index is being built: sessions are still missing from the answer.
    indexing: Indexing | None


class ImportRequest(BaseModel):
    """Everything but the text may be left out or empty."""

    # The size of the body is limited to less. With a limit here, too, pydantic refuses text that
    # isn't valid Unicode (half a surrogate pair), which can't be saved.
    text: Annotated[str, Field(max_length=4_000_000)]
    title: Annotated[str, Field(max_length=200)] = ""
    started: Annotated[str, Field(max_length=40)] = ""
    language: Annotated[str, Field(max_length=10)] = ""
    type: SessionType | Literal[""] = ""
    participants: Annotated[list[Name], Field(max_length=200)] = []
    tags: Annotated[list[Name], Field(max_length=50)] = []
    sensitive: bool = False
    source_name: Annotated[str, Field(max_length=1000)] = ""


class SessionChange(Request):
    """What to change; ``null`` or left out means no change."""

    revision: Annotated[str, Field(max_length=100)]
    title: Name | None = None
    participants: Annotated[list[Name], Field(max_length=200)] | None = None
    tags: Annotated[list[Name], Field(max_length=50)] | None = None
    sensitive: StrictBool | None = None
    summary: Annotated[str, Field(max_length=200_000)] | None = None  # "" removes it
    body: Annotated[str, Field(max_length=1_000_000)] | None = None


class LateNote(Request):
    text: Annotated[
        str, StringConstraints(strip_whitespace=True, min_length=1, max_length=MAX_NOTE_CHARS)
    ]
    at: Annotated[StrictInt, Field(ge=0, le=MAX_NOTE_AT)] | None = None


class Deleted(BaseModel):
    trash_id: str


class ActionChange(Request):
    """What to change; ``null`` or left out means no change."""

    revision: Annotated[str, Field(max_length=100)]
    done: StrictBool | None = None
    text: Annotated[str, Field(max_length=500)] | None = None
    owner: Annotated[str, Field(max_length=100)] | None = None
    owner_confirmed: StrictBool | None = None
    due: Annotated[str, Field(max_length=100)] | None = None


class ActionChanged(BaseModel):
    revision: str
    action: Action


class ActionCounts(BaseModel):
    open: int
    done: int
    unconfirmed: int
    decisions: int


class ActionItem(BaseModel):
    session: SessionItem
    revision: str
    action: Action


class ActionList(BaseModel):
    counts: ActionCounts
    items: list[ActionItem]


class DecisionItem(BaseModel):
    session: SessionItem
    decision: Decision


class DecisionList(BaseModel):
    items: list[DecisionItem]


# Settings


class SettingProblem(BaseModel):
    key: str  # empty: the whole file
    message: str


class SettingsChange(BaseModel):
    """``null`` is the default. ``mic2md.preferences`` checks the values, as for the file."""

    model_config = ConfigDict(extra="forbid")

    language: str | None = None
    type: str | None = None
    whisper_model_en: str | None = None
    whisper_model_sv: str | None = None
    device: str | None = None
    vad: str | None = None
    threshold: StrictInt | StrictFloat | None = None
    silence_ms: StrictInt | None = None
    beam_size: StrictInt | None = None
    calendar: StrictBool | None = None
    backend: str | None = None
    llm_model_ollama: str | None = None
    llm_model_claude: str | None = None
    llm_model_copilot: str | None = None
    ollama_url: str | None = None
    keep_raw: StrictBool | None = None
    ui_language: str | None = None


class Settings(SettingsChange):
    """The values that apply now; ``null`` is the default of the model in question."""

    sources: dict[str, Literal["flag", "variable", "file", "default"]]
    locked: dict[str, Literal["flag", "variable", "key"]]  # key: not with a browser's cookie
    choices: dict[str, list[str]]
    problems: list[SettingProblem]


class Glossary(BaseModel):
    text: str
    revision: str
    editable: bool  # false: the server was started with --glossary


class NewGlossary(BaseModel):
    model_config = ConfigDict(extra="forbid")

    text: Annotated[str, Field(max_length=50_000)]
    revision: Annotated[str, Field(max_length=100)] | None = None


class Template(BaseModel):
    text: str
    builtin: bool
    problem: str | None  # why your own file isn't used


class NewTemplate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    text: Annotated[str, Field(max_length=20_000)]


class NewKey(BaseModel):
    key: str | None  # null for a browser: it is in the key file
