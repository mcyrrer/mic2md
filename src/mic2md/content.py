"""Reading session files that anyone may have edited: used by the API and the search index."""

from __future__ import annotations

from pathlib import Path

from mic2md.writer import TRANSCRIPTS_DIR, own_transcript, raw_path, split_front_matter


def decode(data: bytes) -> str:
    """Like ``Path.read_text``, but bytes that aren't UTF-8 are shown as � instead of failing."""
    return data.decode("utf-8", errors="replace").replace("\r\n", "\n").replace("\r", "\n")


def original_text(output_dir: Path, path: Path, text: str, limit: int = -1) -> str | None:
    """What was said, chosen as in ``writer.polish_source``: the session's own text if it was
    never polished, else the kept ``.raw.md`` (at most ``limit`` bytes) or the raw section of an old
    file."""
    own, is_original = own_transcript(text)
    if own and not split_front_matter(text)[0].get("llm_model"):
        return own
    raw = raw_path(path)
    root = (output_dir / TRANSCRIPTS_DIR).resolve()
    try:
        # is_file: opening a pipe would wait forever.
        if raw.is_file() and raw.resolve().is_relative_to(root):
            with raw.open("rb") as fh:
                kept = decode(fh.read(limit)).strip()
            if kept:
                return kept
    except OSError:
        pass
    return own if is_original else None
