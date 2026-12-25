"""Errors in the API's shape: ``{"error": {"code": …, "message": …}}``."""

from __future__ import annotations

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException

# Fixed texts, so nothing from the request ends up in an answer.
_BY_STATUS = {
    401: ("unauthorized", "Sign in, or send the API key as a bearer token."),
    403: ("forbidden", "Not allowed."),
    404: ("not_found", "There is nothing here."),
    405: ("method_not_allowed", "This address doesn't support that method."),
    409: ("conflict", "The request conflicts with the current state."),
}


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
