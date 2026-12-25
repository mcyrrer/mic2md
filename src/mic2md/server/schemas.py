"""What the API answers with. See the plan in docs/superpowers/plans/2026-12-25-web-ui.md.

Times in a recording are whole seconds, dates are ISO 8601."""

from __future__ import annotations

from typing import Annotated, Literal

from pydantic import BaseModel, Field

from mic2md.writer import SessionType

StepName = Literal["polish", "tags", "actions", "summary"]
Name = Annotated[str, Field(max_length=200)]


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
    field: Literal["title", "participants", "summary", "notes", "body", "original"]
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
