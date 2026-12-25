"""Markdown from the session files (speech, LLM output, hand edits) to harmless HTML."""

from __future__ import annotations

import re

from markdown_it import MarkdownIt
from markdown_it.rules_core import StateCore
from markdown_it.token import Token

# Everything else is refused: javascript:, data:, file:, and relative links, which would point
# into this server.
_SAFE_LINK = re.compile(r"\A(?:https?://|mailto:|#)", re.I)

# Everything nested deeper than maxNesting is silently left out; the default 20 is ten lists.
_md = MarkdownIt("commonmark", {"html": False, "maxNesting": 100}).enable("table").disable("image")
_md.validateLink = lambda url: bool(_SAFE_LINK.match(url))


def _align_with_classes(state: StateCore) -> None:
    """Table cells get ``class="ta-right"``: the page's CSP doesn't allow style attributes."""
    for token in state.tokens:
        style = token.attrs.pop("style", None)
        if style is not None:
            token.attrSet("class", "ta-" + str(style).removeprefix("text-align:"))


_md.core.ruler.push("align_with_classes", _align_with_classes)


def parse(text: str) -> list[Token]:
    """The same as :func:`render`, as tokens for other formats."""
    return _md.parse(text)


def render(text: str) -> str:
    """HTML without raw HTML or images, and with links only to http(s), mailto and #fragments."""
    return _md.render(text)
