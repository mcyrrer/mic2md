from datetime import datetime

from mic2md import index
from mic2md.writer import SessionWriter


def _session(root, started, meeting):
    w = SessionWriter(root, started, "en", "base.en", {"meeting": meeting, "participants": ""})
    w.append("hello")
    w.finalize("# Polished", None, started)
    return w.path


def test_sessions_are_stored_by_year_month(tmp_path):
    path = _session(tmp_path, datetime(2026, 9, 23, 20, 5, 7), "")
    assert (
        path.relative_to(tmp_path).as_posix()
        == "transcripts/meeting/2026-09/2026-09-23T20-05-07.md"
    )


def test_index_lists_all_sessions_newest_first_grouped_by_month(tmp_path):
    _session(tmp_path, datetime(2026, 8, 31, 9, 0, 0), "Retro | August")
    _session(tmp_path, datetime(2026, 9, 23, 20, 5, 7), "Sprint planning")
    _session(tmp_path, datetime(2026, 9, 24, 8, 30, 0), "")
    (tmp_path / "transcripts" / "notes.md").write_text("not a session")

    text = index.update(tmp_path).read_text()

    assert text.index("## 2026-09") < text.index("## 2026-08")
    assert text.index("2026-09-24") < text.index("2026-09-23")
    assert (
        "| [2026-09-23](transcripts/meeting/2026-09/2026-09-23T20-05-07-sprint-planning.md) "
        "| 20:05 | meeting | Sprint planning |" in text
    )
    assert "| 08:30 | meeting |  |" in text
    assert "| Date | Time | Type | Title | Tags |" in text
    assert "Retro \\| August" in text
    assert "notes.md" not in text


def test_empty_index(tmp_path):
    assert "No transcripts yet." in index.update(tmp_path).read_text()


def test_migrate_flat_moves_old_sessions(tmp_path):
    old = tmp_path / "2026-09-23T20-26-07.md"
    old.write_text("---\ndate: 2026-09-23T20:26:07+02:00\nmeeting: Old\n---\n\nhi\n")
    (tmp_path / "README.md").write_text("keep me")

    moved = index.migrate_flat(tmp_path)

    assert moved == [tmp_path / "transcripts/meeting/2026-09/2026-09-23T20-26-07.md"]
    assert not old.exists() and (tmp_path / "README.md").exists()
    assert "| 20:26 | meeting | Old |" in index.update(tmp_path).read_text()


def test_migrate_flat_moves_month_folders_under_meeting(tmp_path):
    month = tmp_path / "transcripts" / "2026-09"
    month.mkdir(parents=True)
    old = month / "2026-09-23T20-26-07-old.md"
    old.write_text("---\ndate: 2026-09-23T20:26:07+02:00\nmeeting: Old\n---\n\nhi\n")
    taken = month / "2026-09-24T08-00-00.md"
    taken.write_text("mine")
    target = tmp_path / "transcripts/meeting/2026-09/2026-09-24T08-00-00.md"
    target.parent.mkdir(parents=True)
    target.write_text("already there")
    (month / "notes.txt").write_text("not a session")

    moved = index.migrate_flat(tmp_path)

    assert moved == [tmp_path / "transcripts/meeting/2026-09/2026-09-23T20-26-07-old.md"]
    assert taken.read_text() == "mine" and target.read_text() == "already there"
    assert (month / "notes.txt").exists()
    assert index.migrate_flat(tmp_path) == []


def test_migrate_flat_removes_emptied_month_folder(tmp_path):
    month = tmp_path / "transcripts" / "2026-08"
    month.mkdir(parents=True)
    (month / "2026-08-01T10-00-00.md").write_text("---\ndate: 2026-08-01T10:00:00\n---\n\nx\n")

    index.migrate_flat(tmp_path)

    assert not month.exists()
    assert (tmp_path / "transcripts/meeting/2026-08/2026-08-01T10-00-00.md").exists()


def test_index_shows_type_and_reads_legacy_layout(tmp_path):
    from mic2md.writer import SessionType

    w = SessionWriter(
        tmp_path, datetime(2026, 10, 2, 9), "en", "m", session_type=SessionType.thoughts
    )
    w.append("an idea")
    legacy = tmp_path / "transcripts" / "2026-09" / "2026-09-01T10-00-00.md"
    legacy.parent.mkdir(parents=True)
    legacy.write_text("---\ndate: 2026-09-01T10:00:00\ntype: bogus\n---\n\nx\n")

    text = index.update(tmp_path).read_text()

    assert "| 09:00 | thoughts |" in text
    assert "(transcripts/2026-09/2026-09-01T10-00-00.md) | 10:00 | meeting |" in text


def test_tags_round_trip_and_known_tags_most_used_first(tmp_path):
    from mic2md.writer import format_tags, parse_tags

    assert format_tags(["a", "b-c"]) == "[a, b-c]"
    assert parse_tags("[a, b-c]") == ["a", "b-c"]
    assert parse_tags("") == [] and format_tags([]) == ""

    for i, tags in enumerate((["budget", "hiring"], ["budget"], ["roadmap"])):
        w = SessionWriter(
            tmp_path, datetime(2026, 9, 20 + i, 9), "en", "base.en", {"tags": format_tags(tags)}
        )
        w.append("hi")
        w.finalize(None, None, datetime(2026, 9, 20 + i, 10))
    assert index.known_tags(tmp_path)[0] == "budget"
    assert set(index.known_tags(tmp_path)) == {"budget", "hiring", "roadmap"}


def test_index_has_tag_section_and_repo_footer(tmp_path):
    from mic2md import REPO_URL
    from mic2md.writer import format_tags

    for day, meeting, tags in (
        (20, "Budget sync", ["q4-budget"]),
        (27, "", ["q4-budget", "hiring"]),
    ):
        extra = {"meeting": meeting, "tags": format_tags(tags)}
        w = SessionWriter(tmp_path, datetime(2026, 9, day, 9), "en", "base.en", extra)
        w.append("hi")
        w.finalize(None, None, datetime(2026, 9, day, 10))

    text = index.update(tmp_path).read_text()

    tags = text[text.index("## Tags") :]
    assert tags.index("`hiring` (1)") < tags.index("`q4-budget` (2)")
    assert (
        "- `q4-budget` (2): "
        "[2026-09-27 09:00](transcripts/meeting/2026-09/2026-09-27T09-00-00.md), "
        "[2026-09-20 09:00 Budget sync]"
        "(transcripts/meeting/2026-09/2026-09-20T09-00-00-budget-sync.md)"
    ) in tags
    assert text.rstrip().splitlines()[-1].startswith(f"Generated by [mic2md]({REPO_URL})")


def test_index_without_tags_has_no_tag_section(tmp_path):
    _session(tmp_path, datetime(2026, 9, 23, 20, 5, 7), "x")
    text = index.update(tmp_path).read_text()
    assert "## Tags" not in text and "Generated by [mic2md]" in text


def _legacy(tmp_path, folder):
    old = tmp_path / folder / "2026-09-23T20-26-07-old.md"
    old.parent.mkdir(parents=True, exist_ok=True)
    old.write_text("---\ndate: 2026-09-23T20:26:07\n---\n\npolished\n")
    old.with_name("2026-09-23T20-26-07-old.raw.md").write_text("original\n")
    return old


def test_migrate_flat_moves_session_and_original_together(tmp_path):
    new = tmp_path / "transcripts/meeting/2026-09/2026-09-23T20-26-07-old.md"
    for i, folder in enumerate((".", "transcripts/2026-09")):
        root = tmp_path / str(i)
        old = _legacy(root, folder)
        target = root / new.relative_to(tmp_path)
        assert index.migrate_flat(root) == [target]
        assert target.read_text().endswith("polished\n")
        assert target.with_name(target.stem + ".raw.md").read_text() == "original\n"
        assert not old.exists() and not list(old.parent.glob("*.raw.md"))
        text = index.update(root).read_text()
        assert text.count(target.name) == 1 and ".raw.md" not in text


def test_migrate_flat_leaves_both_when_either_target_is_taken(tmp_path):
    for i, taken in enumerate(("2026-09-23T20-26-07-old.md", "2026-09-23T20-26-07-old.raw.md")):
        root = tmp_path / str(i)
        old = _legacy(root, "transcripts/2026-09")
        target = root / "transcripts/meeting/2026-09" / taken
        target.parent.mkdir(parents=True)
        target.write_text("taken")
        assert index.migrate_flat(root) == []
        assert old.exists() and old.with_name(old.stem + ".raw.md").exists()
        assert target.read_text() == "taken"


def test_migrate_flat_stopped_halfway_is_completed_or_undone(tmp_path, monkeypatch):
    import pytest

    from mic2md.writer import raw_path

    old = _legacy(tmp_path, "transcripts/2026-09")
    target = tmp_path / "transcripts/meeting/2026-09" / old.name
    real = index.Path.replace

    def fail_on_session(self, to):
        if self == old:
            raise OSError("busy")
        return real(self, to)

    with monkeypatch.context() as m:
        m.setattr(index.Path, "replace", fail_on_session)
        with pytest.raises(OSError):
            index.migrate_flat(tmp_path)
    assert old.exists() and raw_path(old).exists() and not raw_path(target).exists()

    # Killed after the original moved: the next run moves the session file after it.
    raw_path(old).replace(raw_path(target))
    assert index.migrate_flat(tmp_path) == [target]
    assert target.exists() and raw_path(target).exists()
