"""Front matter written by other programs, for imports: the API's and the CLI's.

``writer`` reads the flat lines that mic2md writes and keeps every value as it is. Others follow
YAML: they put quotes around values and comments after them.
"""

from __future__ import annotations

import re

_DOUBLE = re.compile(r'\A"((?:[^"\\]|\\.)*)"(?:\s+#.*)?\Z')
_SINGLE = re.compile(r"\A'((?:[^']|'')*)'(?:\s+#.*)?\Z")
_COMMENT = re.compile(r"(?:\A|\s)#.*\Z")


def unquote(value: str) -> str:
    """The text inside a matching pair of quotes, else ``value`` as it is."""
    value = value.strip()
    if m := _DOUBLE.match(value):
        return re.sub(r'\\(["\\/])', r"\1", m[1]).strip()
    if m := _SINGLE.match(value):
        return m[1].replace("''", "'").strip()
    return value


def _word(value: str) -> str:
    """A value that can't hold a ``#`` itself, so what follows one is a comment."""
    plain = unquote(value)
    return plain if plain != value.strip() else _COMMENT.sub("", plain).strip()


def _names(value: str) -> str:
    value = unquote(value)
    if value.startswith("[") and value.endswith("]"):
        value = value[1:-1]
    return ", ".join(name for part in value.split(",") if (name := unquote(part)))


_READ = {
    "date": _word,
    "language": lambda value: _word(value).lower(),
    "type": _word,
    "meeting": unquote,
    "participants": _names,
}


def read_values(meta: dict[str, str]) -> dict[str, str]:
    """``meta`` with the values that an import uses in mic2md's own form."""
    return {k: _READ[k](v) if k in _READ else v for k, v in meta.items()}
