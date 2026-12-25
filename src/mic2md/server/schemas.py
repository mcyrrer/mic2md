"""What the API answers with. See the plan in docs/superpowers/plans/2026-12-25-web-ui.md.

Times in a recording are whole seconds, dates are ISO 8601."""

from __future__ import annotations

from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StrictBool, StringConstraints

from mic2md.writer import DEFAULT_TYPE, MAX_NOTE_CHARS, MAX_TAGS, SessionType

StepName = Literal["polish", "tags", "actions", "summary"]


class ErrorDetail(BaseModel):
    code: str
    message: str


class ErrorBody(BaseModel):
    error: ErrorDetail


class Status(BaseModel):
    version: str
    output_dir: str
    backend: str
    model: str
    cloud: bool
    llm_ok: bool
    llm_code: str  # as in Job.error; "" when llm_ok
    llm_message: str
    recording: bool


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
    missing: int  # sentences that could not be transcribed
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
Name = Annotated[str, StringConstraints(max_length=200)]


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


class NewNote(Request):
    text: Annotated[
        str, StringConstraints(strip_whitespace=True, min_length=1, max_length=MAX_NOTE_CHARS)
    ]


class NewJob(Request):
    steps: Annotated[list[Literal["polish", "tags", "summary"]], Field(min_length=1, max_length=4)]
    allow_cloud: StrictBool = False
    cloud_shown: StrictBool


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


class Settings(BaseModel):
    ui_language: Literal["sv", "en"] | None
