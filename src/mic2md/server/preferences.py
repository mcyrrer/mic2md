"""The settings: what applies now, and changing them through the API."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import replace
from typing import Annotated

from fastapi import APIRouter, Body, Request

from mic2md import preferences
from mic2md.engine import RecordingConfig
from mic2md.pipeline import LlmConfig
from mic2md.preferences import SETTINGS, Fixed, Saved, Source
from mic2md.server.auth import BY_COOKIE
from mic2md.server.errors import ApiError
from mic2md.server.schemas import ErrorBody, SettingProblem, Settings, SettingsChange

API_SETTINGS = [s for s in SETTINGS.values() if s.api]


class LiveSettings:
    """The settings of a running server: what it was started with, else the file as it is now.

    The file is read at every use, so a change made in the terminal counts at once too. Work that
    sends text takes one :meth:`llm_config` and compares it with what the user was shown."""

    def __init__(self, fixed: Mapping[str, Fixed] | None = None) -> None:
        self.fixed = dict(fixed or {})

    @classmethod
    def always(cls, llm: LlmConfig) -> LiveSettings:
        """With this LLM, as if it was given as options."""
        fixed = {"backend": llm.backend, "ollama_url": llm.url}
        fixed[f"llm_model_{llm.backend}"] = llm.model
        return cls({name: Fixed(value, "flag") for name, value in fixed.items()})

    def read(self) -> tuple[Saved, dict[str, tuple[object, Source]]]:
        saved = preferences.load()
        return saved, saved.effective(self.fixed)

    def value(self, name: str) -> object:
        """One setting; None means the default."""
        return self.read()[1][name][0]

    def recording_config(self, base: RecordingConfig, language: str) -> RecordingConfig:
        """How a recording that begins now is made. ``base`` has what isn't a setting."""
        now = {name: value for name, (value, _) in self.read()[1].items()}
        return replace(
            base,
            # With a model file of your own the size is only its name.
            model_size=None if base.model_path else now[f"whisper_model_{language}"],
            device=now["device"],
            vad=now["vad"],
            threshold=now["threshold"],
            silence_ms=now["silence_ms"],
            beam_size=now["beam_size"],
            keep_raw=now["keep_raw"],
        )

    def llm_config(self) -> LlmConfig:
        """Where text goes now, from one reading of the file."""
        now = self.read()[1]
        backend = str(now["backend"][0])
        model = str(now[f"llm_model_{backend}"][0] or "") or Saved().llm_model(backend)
        return LlmConfig(backend, model, str(now["ollama_url"][0]))


# Where a browser's cookie isn't enough. What is at this address gets every text, also from the
# terminal, long after the cookie has ended.
_KEY_ONLY = "ollama_url"


def _answer(live: LiveSettings, by_cookie: bool) -> Settings:
    saved, now = live.read()
    values = {s.name: now[s.name][0] for s in API_SETTINGS}
    values["ollama_url"] = preferences.shown_url(str(values["ollama_url"]))
    locked = {_KEY_ONLY: "key"} if by_cookie else {}
    locked |= {s.name: f.source for s in API_SETTINGS if (f := live.fixed.get(s.name))}
    return Settings.model_construct(
        **values,
        sources={s.name: now[s.name][1] for s in API_SETTINGS},
        locked=locked,
        choices={s.name: list(s.choices) for s in API_SETTINGS if s.choices},
        problems=[
            SettingProblem(key=p.key, message=p.message) for p in (*saved.problems, *saved.notes())
        ],
    )


def _wanted(live: LiveSettings, changes: SettingsChange, by_cookie: bool) -> dict[str, object]:
    wanted = changes.model_dump(exclude_unset=True)
    url = wanted.get("ollama_url")
    if isinstance(url, str):
        if url.strip() == preferences.shown_url(str(live.value("ollama_url"))):
            del wanted["ollama_url"]  # sent back as it was shown, perhaps without its password
        elif preferences.has_credentials(url):
            raise ApiError(
                422,
                "invalid",
                "ollama_url: an address with a user name or password can only be set with "
                "OLLAMA_HOST or in settings.json.",
            )
    if locked := [name for name in wanted if name in live.fixed]:
        given = {live.fixed[name].source for name in locked}
        how = "an option" if given == {"flag"} else "an environment variable"
        how = how if len(given) == 1 else "options and environment variables"
        raise ApiError(
            409, "locked", f"Decided by {how} when the server was started: {', '.join(locked)}."
        )
    if by_cookie and _KEY_ONLY in wanted:
        raise ApiError(
            403,
            "key_required",
            "The address of Ollama can only be changed in the terminal: "
            "mic2md settings set ollama_url ADDRESS",
        )
    return wanted


def create_router(live: LiveSettings) -> APIRouter:
    router = APIRouter(prefix="/api")

    @router.get("/settings")
    def get_settings(request: Request) -> Settings:
        """What applies now, and which settings can't be changed here."""
        return _answer(live, request.scope[BY_COOKIE])

    @router.patch("/settings", responses={409: {"model": ErrorBody}})
    def change_settings(request: Request, changes: Annotated[SettingsChange, Body()]) -> Settings:
        """Save the settings that are given; `null` means the default. All of them, or none."""
        try:
            preferences.change(_wanted(live, changes, request.scope[BY_COOKIE]))
        except ValueError as e:
            raise ApiError(422, "invalid", f"{e}.") from None
        except preferences.SettingsError as e:
            raise ApiError(409, "not_saved", str(e)) from None
        return _answer(live, request.scope[BY_COOKIE])

    return router
