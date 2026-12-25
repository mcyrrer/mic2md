"""Markdown from the session files (speech, LLM output, hand edits) to harmless HTML."""

from __future__ import annotations

import re
from html import escape

from markdown_it import MarkdownIt
from markdown_it.rules_block import StateBlock
from markdown_it.rules_core import StateCore
from markdown_it.rules_inline import StateInline
from markdown_it.token import Token

# Everything else is refused: javascript:, data:, file:, and relative links, which would point
# into this server.
_SAFE_LINK = re.compile(r"\A(?:https?://|mailto:|#)", re.I)
# How much work one text may be: seconds at most, and many times more than a day of speech needs.
# Counted rather than timed, so that the same text always looks the same.
MAX_CHARS = 1_000_000
MAX_STEPS = 150_000
MAX_TOKENS = 100_000
TOO_COMPLEX = {
    "en": "This text is too long or too complex to format, so it is shown as it is.",
    "sv": "Texten är för lång eller för komplicerad att formatera, så den visas som den är.",
}


class TooComplex(Exception):
    """The text would take too long to parse; show it as plain text."""


# Everything nested deeper than maxNesting is silently left out; the default 20 is ten lists.
_md = MarkdownIt("commonmark", {"html": False, "maxNesting": 100}).enable("table").disable("image")
_md.validateLink = lambda url: bool(_SAFE_LINK.match(url))


def _spend(env: dict) -> None:
    env["steps"] = env.get("steps", 0) + 1
    if env["steps"] > MAX_STEPS:
        raise TooComplex


def _count_block(state: StateBlock, start_line: int, end_line: int, silent: bool) -> bool:
    _spend(state.env)
    if len(state.tokens) > MAX_TOKENS:
        raise TooComplex
    return False


def _count_inline(state: StateInline, silent: bool) -> bool:
    _spend(state.env)
    return False


def _align_with_classes(state: StateCore) -> None:
    """Table cells get ``class="ta-right"``: the page's CSP doesn't allow style attributes."""
    for token in state.tokens:
        style = token.attrs.pop("style", None)
        if style is not None:
            token.attrSet("class", "ta-" + str(style).removeprefix("text-align:"))


# These two never match; as the first rules they see every step the parser takes.
_EVERY_LINE = ["paragraph", "reference", "blockquote", "list"]
_md.block.ruler.before("table", "count", _count_block, {"alt": _EVERY_LINE})
_md.inline.ruler.before("text", "count", _count_inline)
_md.core.ruler.push("align_with_classes", _align_with_classes)


def parse(text: str) -> list[Token]:
    """The same as :func:`render`, as tokens for other formats. Raises :class:`TooComplex`."""
    if len(text) > MAX_CHARS:
        raise TooComplex
    tokens = _md.parse(text, {})
    if len(tokens) > MAX_TOKENS:
        raise TooComplex
    return tokens


def render(text: str, language: str = "en") -> str:
    """HTML without raw HTML or images, and with links only to http(s), mailto and #fragments.

    A text that would take too long is shown as it is, after a sentence that says so."""
    try:
        return _md.renderer.render(parse(text), _md.options, {})
    except TooComplex:
        notice = TOO_COMPLEX.get(language, TOO_COMPLEX["en"])
        return f"<p><strong>{notice}</strong></p>\n<pre>{escape(text)}</pre>\n"
