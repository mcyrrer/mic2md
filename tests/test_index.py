from datetime import datetime

from conftest import save_polished

from mic2md import index
from mic2md.writer import SessionWriter


def _session(root, started, meeting):
    w = SessionWriter(root, started, "en", "base.en", {"meeting": meeting, "participants": ""})
    w.append("hello")
    save_polished(w, "# Polished", None, started)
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
        w.finalize(datetime(2026, 9, 20 + i, 10))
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
        w.finalize(datetime(2026, 9, day, 10))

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

    real = index.Path.replace
    for i, step in enumerate(("move fails", "killed after copy", "killed after move")):
        root = tmp_path / str(i)
        old = _legacy(root, "transcripts/2026-09")
        target = root / "transcripts/meeting/2026-09" / old.name

        if step == "move fails":

            def fail_on_session(self, to, old=old):
                if self == old:
                    raise OSError("busy")
                return real(self, to)

            with monkeypatch.context() as m:
                m.setattr(index.Path, "replace", fail_on_session)
                with pytest.raises(OSError):
                    index.migrate_flat(root)
            assert old.exists() and raw_path(old).exists() and not raw_path(target).exists()
        else:
            target.parent.mkdir(parents=True)
            raw_path(target).write_bytes(raw_path(old).read_bytes())
            if step == "killed after move":
                old.replace(target)

        index.migrate_flat(root)
        assert target.exists() and raw_path(target).read_text() == "original\n", step
        assert not old.parent.exists(), step


def test_migrate_flat_never_joins_a_session_with_an_unrelated_original(tmp_path):
    from mic2md.writer import raw_path

    old = _legacy(tmp_path, "transcripts/2026-09")
    raw_path(old).unlink()
    target = tmp_path / "transcripts/meeting/2026-09" / old.name
    target.parent.mkdir(parents=True)
    raw_path(target).write_text("someone else\n")
    assert index.migrate_flat(tmp_path) == []
    assert old.exists() and raw_path(target).read_text() == "someone else\n"


def test_migrate_flat_moves_originals_that_were_set_aside(tmp_path):
    old = _legacy(tmp_path, "transcripts/2026-09")
    old.with_name(f"{old.stem}.raw.1.md").write_text("older")
    (target,) = index.migrate_flat(tmp_path)
    assert target.with_name(f"{old.stem}.raw.1.md").read_text() == "older"
    assert not old.parent.exists()


def _file(root, name, front="", folder="transcripts/meeting/2026-09"):
    path = root / folder / f"{name}.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f"---\nlanguage: en\n{front}---\n\nbody\n")
    return path


def test_tag_counts_most_used_first_then_alphabetical(tmp_path):
    _file(tmp_path, "2026-09-01T10-00-00", "tags: [zeta, beta]\n")
    _file(tmp_path, "2026-09-02T10-00-00", "tags: [zeta, alpha, alpha]\n")
    assert index.tag_counts(tmp_path) == [("zeta", 2), ("alpha", 1), ("beta", 1)]
    assert index.known_tags(tmp_path, limit=2) == ["zeta", "alpha"]
    assert index.tag_counts(tmp_path / "missing") == []


def test_sessions_with_only_your_own_tags_still_need_tagging(tmp_path):
    full = ", ".join(f"t{i}" for i in range(8))
    cases = {
        "2026-09-01T10-00-00": ("", True),
        "2026-09-02T10-00-00": ("tags: [mine]\nuser_tags: [mine]\n", True),
        "2026-09-03T10-00-00": ("tags: [mine, llm]\nuser_tags: [mine]\n", False),
        "2026-09-04T10-00-00": ("tags: [old]\n", False),
        "2026-09-05T10-00-00": (f"tags: [{full}]\nuser_tags: [{full}]\n", False),
    }
    for name, (front, _) in cases.items():
        _file(tmp_path, name, front)
    got = {e.path.stem: e.needs_tags for e in index.collect(tmp_path)}
    assert got == {name: needs for name, (_, needs) in cases.items()}


def test_find_session_only_returns_sessions_under_transcripts(tmp_path):
    f = _file(tmp_path, "2026-09-01T10-00-00-standup")
    f.with_name("2026-09-01T10-00-00-standup.raw.md").write_text("raw")
    _file(tmp_path, "2026-09-02T10-00-00", folder=".")
    _file(tmp_path, "notes")
    outside = tmp_path / "outside.md"
    outside.write_text("secret")
    (f.parent / "2026-09-03T10-00-00.md").symlink_to(outside)

    assert index.find_session(tmp_path, "2026-09-01T10-00-00-standup") == f
    for bad in (
        "2026-09-01T10-00-00",
        "2026-09-01T10-00-00-standup.md",
        "2026-09-01T10-00-00-standup.raw",
        "2026-09-02T10-00-00",
        "2026-09-03T10-00-00",
        "../2026-09-01T10-00-00-standup",
        "meeting/2026-09/2026-09-01T10-00-00-standup",
        "2026-09-01T10-00-00-*",
        "notes",
        "*",
        "",
        "2026-09-01T10-00-00\n",
    ):
        assert index.find_session(tmp_path, bad) is None, bad


def test_find_session_returns_none_when_the_id_is_ambiguous(tmp_path):
    name = "2026-09-01T10-00-00"
    f = _file(tmp_path, name)
    assert index.find_session(tmp_path, name) == f
    _file(tmp_path, name, folder="transcripts/thoughts/2026-09")
    assert index.find_session(tmp_path, name) is None


def test_sensitive_sessions_are_neutral_everywhere_outside_their_file(tmp_path):
    front = "meeting: Layoffs\ntags: [secret, budget]\nuser_tags: [secret]\nsensitive: true\n"
    f = _file(tmp_path, "2026-09-01T10-00-00", front)
    _file(tmp_path, "2026-09-02T10-00-00", "meeting: Standup\ntags: [budget]\n")

    text = index.update(tmp_path).read_text()

    assert "| meeting | Private session |  |" in text and f.name in text
    assert "Layoffs" not in text and "secret" not in text
    assert "`budget` (1)" in text
    assert index.tag_counts(tmp_path) == [("budget", 1)]
    assert index.known_tags(tmp_path) == ["budget"]
    entry = index.collect(tmp_path)[1]
    assert entry.sensitive and not entry.needs_tags  # still known to be tagged already


def test_collect_reads_long_front_matter_to_its_end(tmp_path):
    people = ", ".join(f"Person {i} <p{i}@example.com>" for i in range(400))
    front = f"meeting: Layoffs\nparticipants: {people}\ntags: [x]\n"
    f = _file(tmp_path, "2026-09-01T10-00-00", front + "sensitive: true\n")
    _file(tmp_path, "2026-09-02T10-00-00", front)
    normal, private = index.collect(tmp_path)
    assert normal.meeting == "Layoffs" and normal.tags == ["x"]
    assert private.sensitive and private.meeting == index.PRIVATE_TITLE
    assert private.path == f.relative_to(tmp_path)


def test_unreadable_front_matter_is_listed_as_private(tmp_path):
    f = _file(tmp_path, "2026-09-01T10-00-00")
    f.write_text("---\nmeeting: Layoffs\nsensitive: true\n\nno closing line\n")
    (entry,) = index.collect(tmp_path)
    assert entry.sensitive and entry.meeting == index.PRIVATE_TITLE


def test_collect_normalizes_tags(tmp_path):
    _file(tmp_path, "2026-09-01T10-00-00", 'tags: ["#Q4 Budget", q4-budget, `<x>`]\n')
    assert index.tag_counts(tmp_path) == [("q4-budget", 1), ("x", 1)]


def test_collect_skips_what_find_session_refuses(tmp_path):
    f = _file(tmp_path, "2026-09-01T10-00-00")
    raw = f.with_name("2026-09-01T10-00-00.raw.md")
    raw.write_text("raw")
    outside = tmp_path / "outside.md"
    outside.write_text("---\nmeeting: Outside\n---\nx\n")
    (f.parent / "2026-09-02T10-00-00.md").symlink_to(outside)
    (f.parent / "2026-09-03T10-00-00.md").symlink_to(raw)
    (f.parent / "2026-09-04T10-00-00.md").symlink_to(tmp_path / "gone.md")
    assert [e.path for e in index.collect(tmp_path)] == [f.relative_to(tmp_path)]


def test_tags_model_says_that_the_llm_was_asked(tmp_path):
    _file(tmp_path, "2026-09-01T10-00-00", "tags: [a]\nuser_tags: [a]\ntags_model: qwen\n")
    assert not index.collect(tmp_path)[0].needs_tags
