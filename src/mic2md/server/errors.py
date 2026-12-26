"""Errors in the API's shape: ``{"error": {"code": …, "message": …}}``."""

from __future__ import annotations

import re

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException

from mic2md.server.schemas import ErrorDetail

# Fixed texts, so nothing from the request ends up in an answer.
_BY_STATUS = {
    401: ("unauthorized", "Sign in, or send the API key as a bearer token."),
    403: ("forbidden", "Not allowed."),
    404: ("not_found", "There is nothing here."),
    405: ("method_not_allowed", "This address doesn't support that method."),
    409: ("conflict", "The request conflicts with the current state."),
}

# What follows is output of a model or a program, which can repeat the transcript.
_OUTPUT = re.compile(
    r"\A(Ollama sent something unreadable|Ollama error|Ollama returned HTTP \d+"
    r"|Ollama request failed|(?:claude|copilot) -p failed|Could not start `\w+`): .*",
    re.S,
)
_CREDENTIALS = re.compile(r"://\S*@")
MAX_ERROR_CHARS = 300
_ERRNO = re.compile(r"\A\[Errno -?\d+\] ([^:]+)")
_PATH = re.compile(r"""(['"])/.*?\1|(?<![\w:/])/[^\s'"]+""")


def public_text(message: str) -> str:
    """The message of an exception, fit for an answer or the log: no paths, no password from
    a URL, and no text that a model or another program wrote."""
    if m := _OUTPUT.match(message):
        return f"{m[1]}. {_SEE_WHY}"
    if m := _ERRNO.match(message):
        return m[1]
    return _PATH.sub("…", _CREDENTIALS.sub("://", message))[:MAX_ERROR_CHARS]


_SEE_WHY = "Run `mic2md polish` on the session in the terminal to see why."
# What the LLM steps can say: (what to look for, code, text; None: the message as it is).
_LLM: tuple[tuple[str, str, str | None], ...] = (
    (
        r"Ollama is not reachable at (\S+) .*",
        "llm_unreachable",
        r"Ollama is not reachable at \1. Start it with `ollama serve`.",
    ),
    (r"The server at .* doesn't answer like Ollama\.", "llm_unreachable", None),
    (r"Ollama model .* is not installed\..*", "llm_model_missing", None),
    (r"The `\w+` CLI was not found on PATH\..*", "llm_cli_missing", None),
    (
        r"Ollama didn't say where .*",
        "cloud_unknown",
        "It could not be checked whether the model runs on this computer.",
    ),
    (r"The model sent no text for \d+ minutes\.", "llm_timeout", None),
    (r"The model's answer got too long.*|The model stopped before the end.*", "llm_too_long",
     "The model's answer got too long."),
    (r"(?:(?:claude|copilot) -p failed: )?The text is too long (?:for|to summarize with) .*",
     "llm_text_too_long", "The text is too long for the model."),
    (r"The instructions, glossary and notes leave no room for the text\.", "llm_no_room", None),
    (r"The model returned no usable tags\.|The model's answer wasn't a list of .*"
     r"|None of the decisions and actions in .*|(?:Ollama|\w+ -p) returned an empty response\.",
     "llm_bad_answer", "The model's answer could not be used."),
    (r"The session is sensitive, .*", "cloud_consent_required",
     "The session is sensitive, and its text would be sent to a cloud service."),
    (r"You have changed what this step would replace, .*", "would_replace_edited", None),
    (r"The file was (changed|moved).*", "file_changed", None),
    (r"\[Errno 28\].*|No space left.*", "disk", "The disk is full."),
    (
        r"(Ollama returned HTTP \d+).*",
        "llm_failed",
        rf"\1. {_SEE_WHY}",
    ),
)  # fmt: skip


def llm_problem(message: str) -> ErrorDetail:
    """Why an LLM step failed: a code for the UI, and a text of our own. Only messages that are
    known to be harmless are passed on, since others can repeat the transcript."""
    for pattern, code, text in _LLM:
        if m := re.fullmatch(pattern, message, re.S):
            return ErrorDetail(code=code, message=public_text(m.expand(text) if text else message))
    return ErrorDetail(code="llm_failed", message=f"The LLM failed. {_SEE_WHY}")


class ApiError(Exception):
    """Raise anywhere in a request to answer with this status, code and message."""

    def __init__(self, status: int, code: str, message: str) -> None:
        super().__init__(message)
        self.status, self.code, self.message = status, code, message


def error_response(
    status: int, code: str, message: str, headers: dict[str, str] | None = None
) -> JSONResponse:
    body = {"error": {"code": code, "message": message}}
    return JSONResponse(body, status_code=status, headers=headers)


def status_response(status: int, headers: dict[str, str] | None = None) -> JSONResponse:
    fallback = ("internal", "Something went wrong.") if status >= 500 else ("invalid", "Bad input.")
    code, message = _BY_STATUS.get(status, fallback)
    return error_response(status, code, message, headers)


def _validation_message(exc: RequestValidationError) -> str:
    """Which fields are wrong and why; never the values that were sent."""
    parts = []
    for error in exc.errors()[:3]:
        field = ".".join(str(p)[:50] for p in error["loc"][1:]) or "body"
        parts.append(f"{field}: {error['msg']}")
    return "; ".join(parts)


def install(app: FastAPI) -> None:
    @app.exception_handler(ApiError)
    async def api_error(request: Request, exc: ApiError) -> JSONResponse:
        return error_response(exc.status, exc.code, exc.message)

    @app.exception_handler(HTTPException)
    async def http_error(request: Request, exc: HTTPException) -> JSONResponse:
        return status_response(exc.status_code, dict(exc.headers or {}))

    @app.exception_handler(RequestValidationError)
    async def invalid(request: Request, exc: RequestValidationError) -> JSONResponse:
        return error_response(422, "invalid", _validation_message(exc))
