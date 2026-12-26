"""Deleting and restoring sessions, also when something goes wrong halfway."""

import json
import os
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from mic2md import index, trash
from mic2md.writer import move_to_new, originals, raw_path

NAME = "2026-09-01T10-00-00-plan.md"


def tree(folder):
    return {
        p.relative_to(folder).as_posix(): p.read_bytes()
        for p in sorted(folder.rglob("*"))
        if p.is_file() and p.name != "entry.json"
    }


@pytest.fixture
def out(tmp_path):
    folder = tmp_path / "out"
    folder.mkdir()
    return folder


def make(out):
    path = out / "transcripts" / "meeting" / "2026-09" / NAME
    path.parent.mkdir(parents=True)
    path.write_bytes("---\nmeeting: Plan\n---\r\ntext å".encode())
    path.chmod(0o640)
    raw_path(path).write_text("raw")
    path.with_name(path.stem + ".raw.1.md").write_text("older raw")
    path.with_name("2026-09-02T10-00-00.md").write_text("another")
    return path


@pytest.fixture
def session(out):
    return make(out)


def delete(out, path):
    return trash.delete(out, path, path.read_bytes())


def test_there_and_back(out, session):
    before = tree(out)
    trash_id = delete(out, session)
    assert not session.exists() and not originals(session)
    folder = out / trash.TRASH_DIR
    assert {p.stat().st_mode & 0o777 for p in (folder, folder / trash_id)} == {0o700}
    assert {p.stat().st_mode & 0o777 for p in (folder / trash_id).iterdir()} == {0o600}
    assert len(list((folder / trash_id).iterdir())) == 4
    assert index.collect(out)[0].path.name == "2026-09-02T10-00-00.md"
    assert trash.session_name(out, trash_id) == NAME
    assert trash.restore(out, trash_id) == session
    assert tree(out) == before and session.stat().st_mode & 0o777 == 0o640
    assert not list(folder.iterdir())
    with pytest.raises(trash.Gone):
        trash.restore(out, trash_id)


class Fault:
    """Makes the n:th change of the disk fail, as OSError or as if the program was killed."""

    def __init__(self, monkeypatch, n, error, after):
        self.left, self.error, self.after, self.on = n, error, after, True
        for owner, name in (
            (Path, "mkdir"),
            (Path, "unlink"),
            (Path, "replace"),
            (Path, "rmdir"),
            (Path, "chmod"),
            (os, "link"),
            (os, "fsync"),
        ):
            monkeypatch.setattr(owner, name, self.wrap(getattr(owner, name)))

    def wrap(self, real):
        def call(*args, **kwargs):
            if not self.on or "locks" in str(args[0]):
                return real(*args, **kwargs)
            self.left -= 1
            dead = self.error is Killed and self.left < 0
            if self.left == 0 and self.after and real.__name__ != "link":
                real(*args, **kwargs)
            if self.left == 0 or dead:
                raise self.error("disk")
            return real(*args, **kwargs)

        return call


class Killed(BaseException):
    pass


@pytest.mark.parametrize("error", [OSError, Killed])
@pytest.mark.parametrize("after", [False, True])
@pytest.mark.parametrize("what", ["delete", "restore", "rename"])
def test_nothing_is_lost_wherever_it_stops(tmp_path, error, after, what):
    for n in range(1, 200):
        out = tmp_path / str(n)
        out.mkdir()
        session = make(out)
        texts = [p.read_bytes() for p in (session, *originals(session))]
        everything = tree(out)
        trash_id = delete(out, session) if what == "restore" else ""
        deleted = tree(out)
        raised, new = False, session
        with pytest.MonkeyPatch.context() as patch:
            fault = Fault(patch, n, error, after)
            try:
                if what == "delete":
                    trash_id = delete(out, session)
                elif what == "restore":
                    trash.restore(out, trash_id)
                else:
                    new = index.hide_title(out, session)
            except (error, trash.TrashError):
                raised = True
            fault.on = False
        if fault.left > 0:  # everything went well
            assert not raised and n > 10
            return
        now = tree(out)
        if what == "rename":
            here = [p for p in session.parent.glob("2026-09-01*.md") if ".raw" not in p.name]
            if raised and error is OSError and not after:
                assert here == [session]
            for path in here:  # two names for a moment, at most
                assert [p.read_bytes() for p in (path, *originals(path))] == texts
            assert here and (raised or here == [new])
            continue
        if raised and error is OSError and what == "delete" and session.exists():
            assert now == everything
        if raised and error is OSError and what == "restore":
            assert now == deleted
        assert set(texts) <= set(now.values())
        trash.clean(out)  # the next start
        if session.exists():
            assert everything.items() <= tree(out).items()
        else:
            assert not originals(session)
            folders = [p.name for p in (out / trash.TRASH_DIR).iterdir()]
            assert [trash.restore(out, f) for f in folders] == [session]
            left = {k: v for k, v in tree(out).items() if not k.endswith(".tmp")}
            assert left == everything
    raise AssertionError("never finished")


def test_changed_while_it_is_copied(out, session, monkeypatch):
    real = trash.atomic_write

    def write(path, *args, **kwargs):
        real(path, *args, **kwargs)
        session.write_text("newer")

    data = session.read_bytes()
    monkeypatch.setattr(trash, "atomic_write", write)
    with pytest.raises(trash.Changed):
        trash.delete(out, session, data)
    assert session.read_text() == "newer" and len(originals(session)) == 2
    assert not list((out / trash.TRASH_DIR).iterdir())


def test_a_name_that_is_taken(out, session):
    trash_id = delete(out, session)
    other = out / "transcripts" / "thoughts" / NAME
    other.parent.mkdir()
    other.write_text("x")
    with pytest.raises(trash.Taken):
        trash.restore(out, trash_id)
    other.unlink()
    raw_path(session).write_text("not its own")
    with pytest.raises(trash.Taken):
        trash.restore(out, trash_id)
    assert not session.exists()
    raw_path(session).unlink()
    assert trash.restore(out, trash_id) == session


@pytest.mark.parametrize(
    "trash_id",
    ["", ".", "..", "../transcripts", "20260901T100000Z-0123456789abcdef/..", "x" * 5000]
    + ["20260901T100000Z-0123456789abcdef", "20260901T100000Z-0123456789abcdef\n", "\x00"],
)
def test_only_ids_of_the_trash(out, session, trash_id):
    (out / trash.TRASH_DIR).mkdir()
    with pytest.raises(trash.Gone):
        trash.restore(out, trash_id)


@pytest.mark.parametrize(
    "change",
    [
        {"place": "../.."},
        {"place": "/etc"},
        {"place": "a/../../b"},
        {"place": "link"},
        {"place": 3},
        {"files": []},
        {"files": [{"name": "../x.md", "sha256": "", "mode": 0}]},
        {"files": [{"name": NAME, "sha256": "", "mode": 0}, {"name": "../2.raw.md", "mode": 1}]},
        {"version": 2},
    ],
)
def test_a_tampered_entry_reaches_nothing_else(out, session, tmp_path, change):
    (out / "transcripts" / "link").symlink_to(tmp_path)
    trash_id = delete(out, session)
    entry = out / trash.TRASH_DIR / trash_id / "entry.json"
    entry.write_text(json.dumps({**json.loads(entry.read_text()), **change}))
    before = tree(tmp_path)
    with pytest.raises(trash.TrashError):
        trash.restore(out, trash_id)
    trash.clean(out)
    assert tree(tmp_path) == before


def test_links_are_left_alone(out, session, tmp_path):
    outside = tmp_path / "outside.md"
    outside.write_text("private")
    raw_path(session).unlink()
    raw_path(session).symlink_to(outside)
    with pytest.raises(trash.TrashError):
        delete(out, session)
    raw_path(session).unlink()
    trash_id = delete(out, session)
    kept = out / trash.TRASH_DIR / trash_id / NAME
    kept.unlink()
    kept.symlink_to(outside)
    with pytest.raises(trash.Gone):
        trash.restore(out, trash_id)
    trash.clean(out, datetime.now(UTC) + timedelta(days=31))
    assert outside.read_text() == "private" and kept.is_symlink()

    (out / trash.TRASH_DIR).rename(tmp_path / "elsewhere")
    (out / trash.TRASH_DIR).symlink_to(tmp_path / "elsewhere")
    other = session.with_name("2026-09-02T10-00-00.md")
    with pytest.raises(trash.TrashError):
        delete(out, other)
    assert other.exists()


def test_emptied_after_thirty_days(out, session):
    folder = out / trash.TRASH_DIR
    trash_id = delete(out, session)
    old = trash_id.split("-")[0]
    (folder / "mine.md").write_text("mine")
    (folder / "2020-01-01").mkdir()
    (folder / f"{old}-{'0' * 16}").mkdir()  # killed before anything was in it
    mine = folder / f"{old}-{'1' * 16}"
    mine.mkdir()
    (mine / "entry.json").write_text("{}")
    (folder / trash_id / f"{NAME}.abc_12.tmp").write_text("half")
    now = datetime.now(UTC)
    trash.clean(out, now + timedelta(days=29))
    assert (folder / trash_id / NAME).exists()
    trash.clean(out, now + timedelta(days=31))
    assert {p.name for p in folder.iterdir()} == {"mine.md", "2020-01-01", mine.name}

    trash_id = delete(out, session.with_name("2026-09-02T10-00-00.md"))
    (folder / trash_id / "added by hand.md").write_text("mine")
    trash.clean(out, now + timedelta(days=31))
    assert [p.name for p in (folder / trash_id).iterdir()] == ["added by hand.md"]


def test_a_name_without_the_title(out, session):
    contents = [p.read_bytes() for p in (session, *originals(session))]
    session.with_name("2026-09-01T10-00-00.md").write_text("taken")
    new = index.hide_title(out, session)
    assert new.name == "2026-09-01T10-00-01.md" and not index.shows_title(new.name)
    assert [p.read_bytes() for p in (new, *originals(new))] == contents
    assert not list(new.parent.glob("*plan*"))


def test_only_the_same_original_is_a_leftover(out, session):
    contents = raw_path(session).read_bytes()
    trash_id = delete(out, session)
    raw_path(session).write_text("someone else's")
    trash.clean(out)
    assert raw_path(session).read_text() == "someone else's"
    raw_path(session).write_bytes(contents)
    kept = out / trash.TRASH_DIR / trash_id / raw_path(session).name
    kept.write_text("damaged")
    trash.clean(out)
    assert raw_path(session).read_bytes() == contents
    kept.write_bytes(contents)
    trash.clean(out)
    assert not raw_path(session).exists()


def test_a_disk_that_has_no_modes(out, session, monkeypatch):
    real = Path.chmod

    def chmod(self, *args, **kwargs):
        if self.name == trash.TRASH_DIR:
            raise PermissionError
        real(self, *args, **kwargs)

    monkeypatch.setattr(Path, "chmod", chmod)
    assert delete(out, session)


def test_files_of_the_system_are_no_reason_to_warn(out, session, caplog):
    folder = out / trash.TRASH_DIR / delete(out, session)
    (folder / ".DS_Store").write_text("x")
    for _ in range(2):
        trash.clean(out, datetime.now(UTC) + timedelta(days=31))
    assert [p.name for p in folder.iterdir()] == [".DS_Store"] and not caplog.records


# --- interrupted renames ---


def sensitive(path):
    path.write_text("---\nmeeting: Plan\nsensitive: true\n---\ntext")
    return path


NEUTRAL = "2026-09-01T10-00-00"


def neutral(session, name=".md"):
    return session.with_name(NEUTRAL + name)


def test_what_is_left_of_a_rename(out, session):
    sensitive(session)
    titled = {p.name: p.read_bytes() for p in (session, *originals(session))}
    copies = {name.replace("-plan", ""): content for name, content in titled.items()}

    def put(files):
        for p in session.parent.glob(NEUTRAL + "*"):
            p.unlink()
        for name, content in files.items():
            (session.parent / name).write_bytes(content)

    def here():
        return {p.name: p.read_bytes() for p in session.parent.glob(NEUTRAL + "*")}

    raws = {n: c for n, c in titled.items() if ".raw" in n}
    raw_copies = {n: c for n, c in copies.items() if ".raw" in n}
    for before, after in (
        (titled | raw_copies, titled),  # only the originals were copied
        (titled | copies, copies),  # it has both names
        (copies | raws, copies),  # the old originals were not removed
    ):
        put(before)
        index.finish_renames(session.parent)
        assert here() == after
        index.finish_renames(session.parent)
        assert here() == after
        put(before)
        index.finish_renames(session.parent, "2026-09-02T10-00-00.md")
        assert here() == before
    # Nothing goes that isn't somewhere else as well.
    for before in (
        copies | {f"{NEUTRAL}-plan.raw.md": b"other"},
        copies | titled | {f"{NEUTRAL}-plan.raw.md": b"other"},
        copies | titled | {f"{NEUTRAL}-plan.raw.7.md": b"another"},
        copies | titled | {f"{NEUTRAL}.md": copies[f"{NEUTRAL}.md"] + b"newer"},
        raws,
        {n: c.replace(b"sensitive: true", b"x: y") for n, c in (copies | titled).items()},
    ):
        put(before)
        index.finish_renames(session.parent)
        assert set(here().values()) == set(before.values())
        assert before.keys() == here().keys() or f"{NEUTRAL}-plan.raw.7.md" not in before


def test_a_date_that_does_not_exist(out):
    path = out / "transcripts" / "meeting" / "2026-02" / "2026-02-31T10-00-00-plan.md"
    path.parent.mkdir(parents=True)
    path.write_text("x")
    other = path.with_name("2026-02-31T10-00-00.md")
    other.write_text("y")
    with pytest.raises(OSError):
        index.hide_title(out, path)
    other.unlink()
    assert index.hide_title(out, path) == other


@pytest.mark.parametrize("links", [True, False])
def test_a_move_never_replaces_a_file(tmp_path, monkeypatch, links):
    if not links:

        def link(*args, **kwargs):
            raise PermissionError

        monkeypatch.setattr(os, "link", link)
    a, b = tmp_path / "a", tmp_path / "b"
    a.write_text("a")
    b.write_text("b")
    with pytest.raises(FileExistsError):
        move_to_new(a, b)
    assert (a.read_text(), b.read_text()) == ("a", "b")
    b.unlink()
    move_to_new(a, b)
    assert b.read_text() == "a" and not a.exists()


def test_two_names_of_an_ordinary_session_are_no_interrupted_rename(session):
    """Only marking a session as sensitive takes the title out of a name. Without the mark a copy
    under the other name is somebody's own."""
    for p in (session, *originals(session)):
        p.with_name(p.name.replace("-plan", "")).write_bytes(p.read_bytes())
    before = sorted(session.parent.iterdir())
    assert index.rename_leftovers(session.parent) == []
    index.finish_renames(session.parent)
    assert sorted(session.parent.iterdir()) == before
    for p in (session, neutral(session)):
        sensitive(p)
    index.finish_renames(session.parent)
    assert not session.exists() and neutral(session).exists()
