"""index.md in the output folder: a table of every session, built from their front matter."""

from __future__ import annotations

import re
from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

from mic2md import REPO_URL
from mic2md.writer import (
    DEFAULT_TYPE,
    MAX_TAGS,
    TRANSCRIPTS_DIR,
    SessionType,
    is_sensitive,
    merge_tags,
    parse_document,
    parse_tags,
    raw_path,
    session_type,
    user_tags,
)

INDEX_FILE = "index.md"
# Shown instead of the title of a sensitive session, everywhere outside its own files.
PRIVATE_TITLE = "Private session"
_SESSION_NAME = re.compile(r"\A(\d{4}-\d{2}-\d{2}T\d{2}-\d{2}-\d{2})(?:-[a-z0-9-]+)?\.md\Z")
_MONTH_DIR = re.compile(r"\A\d{4}-\d{2}\Z")


@dataclass
class Entry:
    started: datetime
    meeting: str
    path: Path  # relative to the output folder
    tags: list[str] = field(default_factory=list)
    session_type: SessionType = DEFAULT_TYPE
    needs_tags: bool = False  # see _needs_tags
    # The title and tags above are then the neutral ones; the real ones are only in the file.
    sensitive: bool = False


def _started(meta: dict[str, str], path: Path) -> datetime:
    try:
        return datetime.fromisoformat(meta["date"])
    except (KeyError, ValueError):
        return datetime.strptime(_SESSION_NAME.match(path.name).group(1), "%Y-%m-%dT%H-%M-%S")


def _needs_tags(meta: dict[str, str]) -> bool:
    """Whether `tag --all` should tag the session: it has no tags beyond the user's own.

    Your own tags say nothing about whether the LLM has been asked, so a session with only those
    counts as untagged. If they already fill the list, the LLM can't add anything.
    """
    own = merge_tags(user_tags(meta), [])
    shown = merge_tags(parse_tags(meta.get("tags", "")), [])
    return len(own) < MAX_TAGS and set(shown) <= set(own)


def find_session(output_dir: Path, session_id: str) -> Path | None:
    """The file of the session with this id (its file name without ``.md``), or None.

    Only names in the session format are looked for, so an id can't contain a path, and only
    files that really are under ``transcripts/`` are returned.
    """
    name = session_id + ".md"
    if not _SESSION_NAME.match(name):
        return None
    root = output_dir / TRANSCRIPTS_DIR
    # Deepest first: transcripts/<type>/YYYY-MM/ wins over the older transcripts/YYYY-MM/.
    for path in sorted(root.rglob(name), key=lambda p: (-len(p.parts), p)):
        if path.is_file() and path.resolve().is_relative_to(root.resolve()):
            return path
    return None


def collect(output_dir: Path) -> list[Entry]:
    """All session files under ``transcripts/``, newest first.

    Sensitive sessions get a neutral title and no tags already here, so nothing built from the
    entries (``index.md``, the web list, tag suggestions, the tagger's prompt) can show them.
    """
    entries = []
    for path in (output_dir / TRANSCRIPTS_DIR).rglob("*.md"):
        if not _SESSION_NAME.match(path.name):
            continue
        # Only the front matter is needed; it sits at the top of the file.
        with path.open(encoding="utf-8") as fh:
            head = fh.read(4096)
        meta, _ = parse_document(head)
        try:
            started = _started(meta, path)
        except ValueError:
            continue
        sensitive = is_sensitive(meta)
        entries.append(
            Entry(
                started,
                PRIVATE_TITLE if sensitive else meta.get("meeting", ""),
                path.relative_to(output_dir),
                [] if sensitive else parse_tags(meta.get("tags", "")),
                session_type(meta),
                _needs_tags(meta),
                sensitive,
            )
        )
    entries.sort(key=lambda e: e.started.replace(tzinfo=None), reverse=True)
    return entries


def _cell(text: str) -> str:
    return text.replace("|", "\\|")


def _link_text(text: str) -> str:
    return text.replace("[", "\\[").replace("]", "\\]")


def _tag_section(entries: list[Entry]) -> list[str]:
    """``- `tag` — [date meeting](path), …`` for every tag, alphabetically; newest note first."""
    by_tag: dict[str, list[Entry]] = {}
    for e in entries:
        for t in e.tags:
            by_tag.setdefault(t, []).append(e)
    if not by_tag:
        return []
    lines = ["", "## Tags", ""]
    for t in sorted(by_tag):
        links = []
        for e in by_tag[t]:
            label = f"{e.started:%Y-%m-%d %H:%M}" + (f" {e.meeting}" if e.meeting else "")
            links.append(f"[{_link_text(label)}]({e.path.as_posix()})")
        lines.append(f"- `{t}` ({len(links)}): " + ", ".join(links))
    return lines


def render(entries: list[Entry]) -> str:
    lines = ["# Transcripts"]
    if not entries:
        lines += ["", "No transcripts yet."]
    month = None
    for e in entries:
        if (m := f"{e.started:%Y-%m}") != month:
            month = m
            lines += [
                "",
                f"## {month}",
                "",
                "| Date | Time | Type | Title | Tags |",
                "|---|---|---|---|---|",
            ]
        link = f"[{e.started:%Y-%m-%d}]({e.path.as_posix()})"
        tags = " ".join(f"`{t}`" for t in e.tags)
        lines.append(
            f"| {link} | {e.started:%H:%M} | {e.session_type} | {_cell(e.meeting)} "
            f"| {_cell(tags)} |"
        )
    lines += _tag_section(entries)
    lines += [
        "",
        "---",
        "",
        f"Generated by [mic2md]({REPO_URL}). Rebuilt from the notes' front matter after every "
        "recording (or with `mic2md reindex`), so edits to this file are overwritten.",
    ]
    return "\n".join(lines).strip() + "\n"


def tag_counts(output_dir: Path) -> list[tuple[str, int]]:
    """(tag, number of sessions) for every tag in use, most used first, then alphabetical."""
    counts = Counter(t for e in collect(output_dir) for t in dict.fromkeys(e.tags))
    return sorted(counts.items(), key=lambda item: (-item[1], item[0]))


def known_tags(output_dir: Path, limit: int = 150) -> list[str]:
    """Tags already used in the output folder, most used first (fed to the tagger)."""
    return [t for t, _ in tag_counts(output_dir)[:limit]]


def update(output_dir: Path) -> Path:
    """Rebuild ``index.md`` from every session file and write it atomically."""
    path = output_dir / INDEX_FILE
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(render(collect(output_dir)), encoding="utf-8")
    tmp.replace(path)
    return path


def _move_session(path: Path, target: Path) -> bool:
    """Move a session file together with its original; False if either target is taken.

    The original goes first: if this stops halfway, the next run moves the session file after
    it. The other way around, the original would stay behind.
    """
    raw, raw_target = raw_path(path), raw_path(target)
    if target.exists() or (raw.exists() and raw_target.exists()):
        return False
    target.parent.mkdir(parents=True, exist_ok=True)
    raw_moved = raw.exists()
    if raw_moved:
        raw.replace(raw_target)
    try:
        path.replace(target)
    except OSError:
        if raw_moved:
            raw_target.replace(raw)
        raise
    return True


def migrate_flat(output_dir: Path) -> list[Path]:
    """Move sessions saved by older versions into ``transcripts/meeting/YYYY-MM/``.

    Older layouts: files directly in the output folder, and ``transcripts/YYYY-MM/`` (from
    before session types; all of those were meetings). Files are moved, never rewritten, and
    a file whose target already exists stays where it is. A session's original
    (``<id>.raw.md``) moves with it, and isn't listed in the result.
    """
    transcripts = output_dir / TRANSCRIPTS_DIR
    legacy_months = sorted(
        d for d in transcripts.glob("*") if d.is_dir() and _MONTH_DIR.match(d.name)
    )
    candidates = sorted(output_dir.glob("*.md")) + [
        p for d in legacy_months for p in sorted(d.glob("*.md"))
    ]
    moved = []
    for path in candidates:
        m = _SESSION_NAME.match(path.name)
        if not m:
            continue
        started = datetime.strptime(m.group(1), "%Y-%m-%dT%H-%M-%S")
        target = transcripts / DEFAULT_TYPE.value / f"{started:%Y-%m}" / path.name
        if _move_session(path, target):
            moved.append(target)
    for d in legacy_months:
        if not any(d.iterdir()):
            d.rmdir()
    return moved
