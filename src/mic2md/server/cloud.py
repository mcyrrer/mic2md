"""Whether text may be sent to the LLM: what the user was shown, against what is true when it is
about to happen."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

from mic2md import llm
from mic2md.pipeline import LlmConfig
from mic2md.preferences import shown_url
from mic2md.server.errors import ApiError, llm_problem
from mic2md.server.schemas import ErrorDetail, LlmShown


@dataclass(frozen=True)
class Consent:
    """What the user accepted, for this backend, model and address only."""

    cfg: LlmConfig
    cloud: bool  # that the text leaves the computer
    allow_sensitive: bool  # also that of a sensitive session


class Refused(Exception):
    """Nothing may be sent; ``problem`` says why."""

    def __init__(self, problem: ErrorDetail) -> None:
        super().__init__(problem.message)
        self.problem = problem


class CloudGuard:
    def __init__(
        self,
        config: Callable[[], LlmConfig],
        *,
        check_llm: Callable[..., None] = llm.check,
        on_changed: Callable[[], None] = lambda: None,
    ) -> None:
        """``config`` gives the settings as they are now. ``on_changed`` is called when the user
        was shown something that is no longer right."""
        self.config, self._check_llm, self._on_changed = config, check_llm, on_changed

    def leaves(self, cfg: LlmConfig, timeout: float = 2.0) -> bool | None:
        """Whether text for ``cfg`` leaves this computer; None if that can't be found out."""
        if llm.leaves_machine(cfg.backend, cfg.model, cfg.url):
            return True
        try:
            return llm.is_remote_model(cfg.url, cfg.model, timeout=timeout)
        except llm.LLMError:
            return None

    def agree(
        self, *, shown: bool, seen: LlmShown | None, allow_cloud: bool, sensitive: bool
    ) -> Consent:
        """Check a request before anything is done; ApiError if the user has to be asked (again).

        ``shown``: whether the user was told that the text leaves the computer. ``seen``: the LLM
        that the user was told about. The settings may have changed since, in another tab or a
        terminal, so a yes to a cloud must say which one it was about.

        When it can't be found out where a model runs, the status says "local", so that is no
        change; but a sensitive text then needs a yes, and :meth:`verify` sends nothing."""
        cfg = self.config()
        leaves = self.leaves(cfg)
        if seen is None:  # fine for an LLM on this computer
            right = not shown and not (allow_cloud and leaves is None)
        else:
            now = (cfg.backend, cfg.model, shown_url(cfg.url))
            right = (seen.backend, seen.model, seen.llm_url) == now
        if shown != (leaves is True) or not right:
            self._on_changed()
            raise ApiError(
                409,
                "cloud_changed",
                "Where the text goes is not as shown, or llm_shown is missing for a cloud.",
            )
        if sensitive and leaves is not False and not allow_cloud:
            raise ApiError(
                409,
                "cloud_consent_required",
                "The session is sensitive, and its text would be sent to a cloud service."
                if leaves
                else "The session is sensitive, and it could not be checked whether the model "
                "runs on this computer.",
            )
        # A yes is about what was known when it was given. If the text was to stay here, it doesn't
        # cover a cloud that shows up later. Nor does a yes for an ordinary session count after it
        # has been marked sensitive.
        return Consent(cfg, shown or (allow_cloud and leaves is None), allow_cloud and sensitive)

    def verify(self, consent: Consent, using: LlmConfig | None = None) -> tuple[LlmConfig, bool]:
        """Just before sending: the LLM to use, and ``allow_cloud`` for the pipeline.

        Raises :class:`Refused` if the text would go somewhere else than the user accepted. An LLM
        on this computer is always fine. ``using``: the LLM of a run that has begun."""
        cfg = using or self.config()
        leaves = self.leaves(cfg)
        if leaves is None:
            try:  # for a message that says what to do
                self._check_llm(cfg.url, cfg.model, backend=cfg.backend)
            except llm.LLMError as e:
                raise Refused(llm_problem(str(e))) from e
            raise Refused(
                ErrorDetail(
                    code="cloud_unknown",
                    message="It could not be checked whether the model runs on this computer.",
                )
            )
        if leaves and not (consent.cloud and consent.cfg == cfg):
            raise Refused(
                ErrorDetail(
                    code="cloud_moved",
                    message="The text would now go to another service than when you started, so it "
                    "was not sent. Run the steps again if that is right.",
                )
            )
        return cfg, leaves and consent.allow_sensitive
