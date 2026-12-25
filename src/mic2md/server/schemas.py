"""What the API answers with. See the plan in docs/superpowers/plans/2026-12-25-web-ui.md.

Times in a recording are whole seconds, dates are ISO 8601."""

from __future__ import annotations

from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictFloat, StrictInt

from mic2md.writer import SessionType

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
    llm_ok: bool
    llm_code: str  # "" when llm_ok
    llm_message: str
    recording: bool
    problems: list[StatusProblem]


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
    status: Literal["running", "done", "failed", "cancelled"]
    steps: list[Step]
    error: str | None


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
    job: Job | None


class TagCount(BaseModel):
    tag: str
    count: int


class TagList(BaseModel):
    items: list[TagCount]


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


class ActionChange(BaseModel):
    """What to change; ``null`` or left out means no change."""

    model_config = ConfigDict(extra="forbid")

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
    locked: dict[str, Literal["flag", "variable"]]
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
    key: str
