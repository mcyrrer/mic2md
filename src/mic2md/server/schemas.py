"""What the API answers with. See the plan in docs/superpowers/plans/2026-12-25-web-ui.md.

Times in a recording are whole seconds, dates are ISO 8601."""

from __future__ import annotations

from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StrictBool

from mic2md.writer import SessionType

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
