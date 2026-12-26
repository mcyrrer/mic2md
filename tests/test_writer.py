import os
import re
from datetime import datetime, timedelta
from pathlib import Path

import pytest
from conftest import save_polished

from mic2md.writer import (
    SessionWriter,
    format_duration,
    parse_document,
    session_filename,
    write_final,
)


def test_session_filename_is_iso_and_filesystem_safe():
    assert session_filename(datetime(2026, 9, 23, 20, 5, 7)) == "2026-09-23T20-05-07.md"


def test_session_filename_appends_title_slug_max_20_chars():
    when = datetime(2026, 9, 23, 20, 5, 7)
    assert (
        session_filename(when, "Q4 Budget Planning Session Kickoff")
        == "2026-09-23T20-05-07-q4-budget-planning-s.md"
    )
    assert session_filename(when, "  ") == "2026-09-23T20-05-07.md"


def test_format_duration():
    assert format_duration(timedelta(hours=1, minutes=2, seconds=3)) == "01:02:03"


def test_append_is_written_immediately(tmp_path):
    w = SessionWriter(tmp_path, datetime(2026, 9, 23, 20, 5, 7), "en", "base.en")
    w.append("Hello world.")
    text = w.path.read_text()
    assert w.path.name == "2026-09-23T20-05-07.md"
    assert text.startswith("---\ndate: 2026-09-23T20:05:07")
    assert "language: en" in text
    assert "# Transcript 2026-09-23 20:05" in text
    assert "Hello world." in text


def test_finalize_with_polish_drops_raw(tmp_path):
    start = datetime(2026, 9, 23, 20, 0, 0)
    w = SessionWriter(tmp_path, start, "sv", "large")
    w.append("hej hej")
    w.append("hur mår du")
    save_polished(w, "# Hälsning\n\nHej! Hur mår du?", "qwen3.5:9b", start + timedelta(seconds=75))
    text = w.path.read_text()
    assert "llm_model: qwen3.5:9b" in text
    assert "duration: 00:01:15" in text
    assert "<details>" not in text and "hej hej" not in text
    meta, body = parse_document(text)
    assert meta["language"] == "sv"
    assert body == "# Hälsning\n\nHej! Hur mår du?"


def test_finalize_without_polish(tmp_path):
    w = SessionWriter(tmp_path, datetime(2026, 9, 23, 20, 0, 0), "en", "base.en")
    w.append("just raw")
    w.finalize(datetime(2026, 9, 23, 20, 0, 10))
    text = w.path.read_text()
    assert "llm_model" not in text
    assert "<details>" not in text
    assert parse_document(text)[1] == "just raw"


def test_discard_if_empty(tmp_path):
    w = SessionWriter(tmp_path, datetime.now(), "en", "base.en")
    assert w.discard_if_empty()
    assert not w.path.exists()


def test_write_final_is_repeatable(tmp_path):
    p = tmp_path / "x.md"
    write_final(p, {"language": "en"}, "raw text", "# One")
    meta, raw = parse_document(p.read_text())
    assert raw == "# One"
    write_final(p, meta, raw, "# Two")
    text = p.read_text()
    assert "# Two" in text and "# One" not in text


def test_parse_document_reads_raw_section_from_old_files():
    text = (
        "---\nlanguage: en\n---\n\n# Title\n\n---\n\n"
        "<details>\n<summary>Raw transcript</summary>\n\nraw words\n\n</details>\n"
    )
    assert parse_document(text) == ({"language": "en"}, "raw words")


def test_meeting_meta_round_trips_and_empty_values_have_no_trailing_space(tmp_path):
    extra = {"meeting": "Sprint planning: Q4", "participants": "Ada, Bob"}
    w = SessionWriter(tmp_path, datetime(2026, 9, 23, 20, 0, 0), "en", "base.en", extra)
    w.append("hi")
    w.finalize(datetime(2026, 9, 23, 20, 0, 10))
    meta, _ = parse_document(w.path.read_text())
    assert meta["meeting"] == "Sprint planning: Q4"
    assert meta["participants"] == "Ada, Bob"

    empty = {"meeting": "", "participants": ""}
    w = SessionWriter(tmp_path / "e", datetime(2026, 9, 23, 20, 0, 0), "en", "base.en", empty)
    text = w.path.read_text()
    assert "\nmeeting:\nparticipants:\n" in text
    assert parse_document(text)[0]["meeting"] == ""


def test_insert_summary_goes_on_top_and_replaces_previous(tmp_path):
    from mic2md.writer import extract_summary, insert_summary

    p = tmp_path / "x.md"
    write_final(p, {"language": "en"}, "raw", "# Title\n\nBody.")
    meta, _ = parse_document(p.read_text())
    insert_summary(p, {**meta, "summary_model": "m"}, p.read_text(), "## Executive summary\n\nA")
    text = p.read_text()
    head = r"---\nlanguage: en\nbody_hash: h\w{16}\nsummary_model: m\nsummary_hash: h\w{16}\n---\n"
    assert re.match(head + "\n<!-- mic2md:summary", text)
    assert text.index("## Executive summary") < text.index("# Title")
    assert parse_document(text)[1] == "# Title\n\nBody."

    insert_summary(p, meta, text, "## Executive summary\n\nB")
    text = p.read_text()
    assert text.count("<!-- mic2md:summary -->") == 1 and "\n\nA\n" not in text
    assert extract_summary(text) == "## Executive summary\n\nB"
    assert text.count("---\n") == 3  # front matter (2) + separator (1)
    assert text.endswith("# Title\n\nBody.\n")


def test_summary_with_legacy_voice2text_markers_is_read_and_replaced(tmp_path):
    from mic2md.writer import extract_summary, insert_summary

    p = tmp_path / "x.md"
    text = (
        "---\nlanguage: en\n---\n\n<!-- voice2text:summary -->\n## Old\n"
        "<!-- /voice2text:summary -->\n\n---\n\n# Title\n\nBody.\n"
    )
    assert extract_summary(text) == "## Old"
    meta, body = parse_document(text)
    assert body == "# Title\n\nBody."

    insert_summary(p, meta, text, "## New")
    text = p.read_text()
    assert "voice2text" not in text and text.count("<!-- mic2md:summary -->") == 1
    assert text.endswith("# Title\n\nBody.\n")


def test_write_final_keeps_summary(tmp_path):
    p = tmp_path / "x.md"
    write_final(p, {"language": "en"}, "raw", "# Two", summary="## Summary\n\nS")
    text = p.read_text()
    assert text.index("## Summary") < text.index("# Two")
    assert parse_document(text)[1] == "# Two"


def test_import_document_uses_session_pattern_and_avoids_collisions(tmp_path):
    from mic2md.writer import import_document, split_front_matter

    when = datetime(2026, 9, 1, 14, 0, 0)
    meta = {"date": when.isoformat(), "meeting": "Ext", "source": "/x/notes.md"}
    first = import_document(tmp_path, when, meta, "Some notes.")
    second = import_document(tmp_path, when, meta, "Other notes.")
    assert (
        first.relative_to(tmp_path).as_posix()
        == "transcripts/meeting/2026-09/2026-09-01T14-00-00-ext.md"
    )
    assert second.name == "2026-09-01T14-00-01-ext.md"
    got_meta, body = split_front_matter(first.read_text())
    assert got_meta["meeting"] == "Ext" and body.strip() == "Some notes."


def test_append_prefixes_session_time(tmp_path):
    from datetime import datetime

    from mic2md.writer import SessionWriter

    w = SessionWriter(tmp_path, datetime(2026, 9, 23, 10), "en", "m")
    w.append("Hello.", at=3725.4)
    w.append("No time.")
    assert w.raw_text == "[01:02:05] Hello.\n\nNo time."
    assert "[01:02:05] Hello.\n\nNo time.\n\n" in w.path.read_text()


def test_notes_are_saved_immediately_and_kept_out_of_raw_text(tmp_path):
    from datetime import datetime

    from mic2md.writer import SessionWriter, extract_notes, parse_document

    w = SessionWriter(tmp_path, datetime(2026, 10, 1, 10), "en", "m")
    w.append("Hello.", at=1.0)
    w.append_note("check  budget\nwith Bo", at=5.0)
    w.append("Bye.", at=9.0)
    assert w.raw_text == "[00:00:01] Hello.\n\n[00:00:09] Bye."
    on_disk = w.path.read_text(encoding="utf-8")
    assert "[00:00:05] NOTE: check budget with Bo" in on_disk
    # A crashed session: notes come back from the raw lines, not as transcript.
    assert extract_notes(on_disk) == ["[00:00:05] check budget with Bo"]
    assert parse_document(on_disk)[1] == w.raw_text


def test_finalize_writes_notes_section_for_polished_and_raw(tmp_path):
    from datetime import datetime

    from mic2md.writer import SessionWriter, extract_notes, parse_document

    for polished in ("# Title\n\nHello.", None):
        w = SessionWriter(tmp_path / str(bool(polished)), datetime(2026, 10, 1, 10), "sv", "m")
        w.append("Hello.", at=1.0)
        w.append_note("åäö note", at=65.0)
        save_polished(w, polished, "llm", datetime(2026, 10, 1, 11))
        text = w.path.read_text(encoding="utf-8")
        assert "## Anteckningar\n\n- **00:01:05** åäö note" in text
        assert "NOTE:" not in text
        assert extract_notes(text) == ["[00:01:05] åäö note"]
        assert "åäö" not in parse_document(text)[1]


def test_notes_only_session_is_not_discarded(tmp_path):
    from datetime import datetime

    from mic2md.writer import SessionWriter

    w = SessionWriter(tmp_path, datetime(2026, 10, 1, 10), "en", "m")
    w.append_note("only a note", at=1.0)
    assert not w.discard_if_empty()


def test_insert_summary_keeps_notes_block(tmp_path):
    from mic2md.writer import extract_notes, format_notes, insert_summary

    path = tmp_path / "a.md"
    text = "---\ndate: x\n---\n\nBody.\n\n" + format_notes(["[00:00:01] n1"], "en")
    path.write_text(text, encoding="utf-8")
    insert_summary(path, {"date": "x"}, text, "Summary.")
    assert extract_notes(path.read_text(encoding="utf-8")) == ["[00:00:01] n1"]


def test_session_type_folder_and_front_matter(tmp_path):
    from mic2md.writer import SessionType, session_path

    when = datetime(2026, 10, 2, 9, 0, 0)
    assert session_path(tmp_path, when).relative_to(tmp_path).as_posix() == (
        "transcripts/meeting/2026-10/2026-10-02T09-00-00.md"
    )
    w = SessionWriter(tmp_path, when, "en", "m", session_type=SessionType.thoughts)
    assert w.path.relative_to(tmp_path).as_posix() == (
        "transcripts/thoughts/2026-10/2026-10-02T09-00-00.md"
    )
    assert parse_document(w.path.read_text())[0]["type"] == "thoughts"


def test_session_type_defaults_to_meeting():
    from mic2md.writer import SessionType, session_type

    assert session_type({}) is SessionType.meeting
    assert session_type({"type": "podcast"}) is SessionType.meeting
    assert session_type({"type": " Thoughts "}) is SessionType.thoughts


def test_import_document_uses_type_folder(tmp_path):
    from mic2md.writer import import_document

    when = datetime(2026, 10, 2, 9, 0, 0)
    path = import_document(tmp_path, when, {"type": "thoughts"}, "An idea.")
    assert path.relative_to(tmp_path).as_posix() == (
        "transcripts/thoughts/2026-10/2026-10-02T09-00-00.md"
    )


def test_finalize_without_polish_or_when_turned_off_keeps_no_original(tmp_path):
    from mic2md.writer import read_raw

    start = datetime(2026, 9, 23, 20, 0, 0)
    w = SessionWriter(tmp_path, start, "en", "m")
    w.append("hi")
    w.finalize(start)
    assert read_raw(w.path) is None
    save_polished(w, "# T", "llm", start, keep_original=False)
    assert read_raw(w.path) is None


def test_keep_raw_never_overwrites_and_skips_empty_text(tmp_path):
    from mic2md.writer import keep_raw, raw_path, read_raw

    session = tmp_path / "2026-09-23T20-00-00-x.md"
    keep_raw(session, "  \n")
    assert not raw_path(session).exists()
    keep_raw(session, "first åäö")
    keep_raw(session, "second")
    assert raw_path(session).name == "2026-09-23T20-00-00-x.raw.md"
    assert read_raw(session) == "first åäö"
    assert not list(tmp_path.glob("*.tmp"))


def test_import_never_adopts_the_original_of_a_deleted_session(tmp_path):
    from mic2md.writer import import_document, keep_raw, read_raw

    when = datetime(2026, 9, 1, 14, 0, 0)
    gone = import_document(tmp_path, when, {}, "Old.")
    keep_raw(gone, "Old.")
    gone.unlink()
    path = import_document(tmp_path, when, {}, "New.")
    assert path.name == "2026-09-01T14-00-01.md" and read_raw(path) is None


def test_merge_tags_puts_yours_first_without_duplicates_and_caps():
    from mic2md.writer import MAX_TAGS, merge_tags

    assert merge_tags(["#Q4 Budget", "", "budget"], ["hiring", "q4-budget"]) == [
        "q4-budget",
        "budget",
        "hiring",
    ]
    own = [f"mine-{i}" for i in range(6)]
    merged = merge_tags(own, [f"llm-{i}" for i in range(8)])
    assert len(merged) == MAX_TAGS and merged[:6] == own
    assert merge_tags([], []) == []


def test_normalize_tag_has_one_definition():
    from mic2md import llm, writer

    assert llm.normalize_tag is writer.normalize_tag
    assert llm.MAX_TAGS == writer.MAX_TAGS


def test_sensitive_sessions_have_no_title_in_the_file_name(tmp_path):
    from mic2md.writer import import_document

    when = datetime(2026, 9, 1, 14, 0, 0)
    meta = {"meeting": "Layoffs", "sensitive": "true"}
    w = SessionWriter(tmp_path / "a", when, "en", "m", meta)
    assert w.path.name == "2026-09-01T14-00-00.md"
    assert parse_document(w.path.read_text())[0]["meeting"] == "Layoffs"
    assert import_document(tmp_path / "b", when, meta, "x").name == "2026-09-01T14-00-00.md"


def test_is_sensitive_doubts_in_favour_of_yes():
    from mic2md.writer import is_sensitive

    for value in ("true", "True", '"true"', "yes", "1", "maybe", "", "null", "false # why"):
        assert is_sensitive({"sensitive": value}), value
    for meta in ({}, {"sensitive": "false"}, {"sensitive": "No"}, {"Sensitive": "'off'"}):
        assert not is_sensitive(meta), meta


def test_front_matter_values_cannot_add_lines(tmp_path):
    from mic2md.writer import render_front_matter, split_front_matter

    for br in ("\n", "\r\n", "\r", "\u2028", "\x85", "\x0b"):
        meta = {"meeting": f"A{br}sensitive: false{br}---{br}body", "sensitive": "true"}
        path = tmp_path / "x.md"
        path.write_text(render_front_matter(meta) + "\nreal body\n", encoding="utf-8")
        got, body = split_front_matter(path.read_text(encoding="utf-8"))
        assert got == {"meeting": "A sensitive: false --- body", "sensitive": "true"}, repr(br)
        assert body == "\nreal body\n"
    # Anything else in a value is left as it is, such as two spaces in a path.
    assert "source: /a  b.md\n" in render_front_matter({"source": "/a  b.md"})


MARKED = {
    "bom": "\ufeff---\nsensitive: true\n---\nbody\n",
    "space after opening": "--- \nsensitive: true\n---\nbody\n",
    "space after closing": "---\nsensitive: true\n---\t \nbody\n",
    "blank lines first": "\n \n---\nsensitive: true\n---\nbody\n",
    "closing at end of file": "---\nsensitive: true\n---",
    "capitals": "---\nSensitive: true\n---\nbody\n",
    "quoted key": '---\n"sensitive": true\n---\nbody\n',
    "list item": "---\nmeeting:\n- sensitive: true\n---\nbody\n",
    "block list": "---\nsensitive:\n  - true\n---\nbody\n",
    "yes then no": "---\nsensitive: true\nsensitive: false\n---\nbody\n",
    "no then yes": "---\nsensitive: false\nSENSITIVE: true\n---\nbody\n",
    "empty": "---\nsensitive:\n---\nbody\n",
    "unknown value": "---\nsensitive: n\n---\nbody\n",
    "never closed": "---\ndate: x\nsensitive: true\n\nbody\n",
    "closed by the document's own line": (
        "---\ndate: x\n\n<!-- mic2md:summary -->\nS\n<!-- /mic2md:summary -->\n\n---\n\nbody\n"
    ),
    "flow mapping": "---\n{date: x, sensitive: true}\n---\nbody\n",
    # Invisible characters, and dashes that only look like front matter.
    "zero-width space in the key": "---\n\u200bsensi\u200btive: true\n---\nbody\n",
    "zero-width space before the dashes": "\u200b---\nsensitive: true\n---\nbody\n",
    "two boms": "\ufeff\ufeff---\nsensitive: true\n---\nbody\n",
    "no colon": "---\nsensitive true\nlanguage: en\n---\nbody\n",
    "full-width colon": "---\nsensitive\uff1a true\n---\nbody\n",
    "question mark": "---\n? sensitive\n: true\n---\nbody\n",
    "no-break space": "---\n\u00a0sensitive: true\n---\nbody\n",
    "a longer key": "---\nsensitive-content: x\n---\nbody\n",
    "comment": "---\nsensitive: false # not yet\n---\nbody\n",
    "four dashes": "----\nsensitive: true\n----\nbody\n",
    "windows line ends": "---\r\nsensitive: true\r\n---\r\nbody\n",
    "no keys": "---\njust text\n---\nbody\n",
}


@pytest.mark.parametrize("name", MARKED)
def test_sensitive_mark_fails_closed(tmp_path, name):
    from mic2md.writer import is_sensitive, read_front_matter, split_front_matter

    path = tmp_path / "x.md"
    path.write_text(MARKED[name], encoding="utf-8")
    meta, body = split_front_matter(path.read_text(encoding="utf-8"))
    assert is_sensitive(meta) and is_sensitive(read_front_matter(path))
    assert body == "" or body.endswith("body\n")


def test_text_without_front_matter_is_not_sensitive():
    from mic2md.writer import is_sensitive, split_front_matter

    plain = "---\na: b\n---\nx"
    for text in ("", "body", "# T\n\n---\nx: y\n---\n", plain, "\ufeff" + plain):
        assert not is_sensitive(split_front_matter(text)[0]), text


def test_unreadable_front_matter_loses_no_text(tmp_path):
    from mic2md.writer import split_front_matter, update_front_matter

    for name in ("never closed", "closed by the document's own line", "no keys"):
        path = tmp_path / "x.md"
        path.write_text(MARKED[name])
        meta, body = split_front_matter(MARKED[name])
        assert body == MARKED[name]
        update_front_matter(path, meta)
        assert path.read_text() == "---\nsensitive: true\n---\n\n" + MARKED[name]


def test_existing_files_round_trip_unchanged(tmp_path):
    from mic2md.writer import split_front_matter, update_front_matter

    text = (
        "---\ndate: 2026-09-23T20:00:00+02:00\nlanguage: sv\nmeeting: Q4: plan  B\n"
        "participants: Ada, Bo\ntags: [a, b-c]\nsource: /x/a  b.md\nsensitive: true\nempty:\n"
        "---\n\n# Åäö\n\nText.\n\n---\n\n- item: x\n"
    )
    path = tmp_path / "x.md"
    path.write_text(text, encoding="utf-8")
    update_front_matter(path, split_front_matter(text)[0])
    assert path.read_text(encoding="utf-8") == text


def test_block_lists_become_the_flat_form():
    from mic2md.writer import parse_tags, split_front_matter

    meta, body = split_front_matter(
        "---\ntags:\n  - q4\n  - 'my tag'\nuser_tags:\n- q4\nparticipants:\n  - Ada\n"
        '  - "Bo Ek"\naliases:\n  - "a, b"\nlast: x\n---\nbody'
    )
    assert parse_tags(meta["tags"]) == ["q4", "my tag"]
    assert meta["user_tags"] == "[q4]" and meta["participants"] == "Ada, Bo Ek"
    assert meta["aliases"] == '["a, b"]' and meta["last"] == "x" and body == "body"


def test_markers_in_front_matter_are_not_the_documents():
    from mic2md.writer import extract_notes, extract_summary, format_notes, render_front_matter

    body = "\n<!-- mic2md:summary -->\nreal\n<!-- /mic2md:summary -->\n\n---\n\nbody\n\n"
    body += format_notes(["[00:00:01] n"], "en")
    title = "Q4 <!-- mic2md:summary --> <!-- mic2md:notes -->"
    assert "<!--" not in render_front_matter({"meeting": title})
    # Also in a file from before that rule.
    for front in (render_front_matter({"meeting": title}), f"---\nmeeting: {title}\n---\n"):
        assert extract_summary(front + body) == "real"
        assert extract_notes(front + body) == ["[00:00:01] n"]


def test_empty_original_does_not_block_a_real_one(tmp_path):
    from mic2md.writer import keep_raw, raw_path, read_raw

    session = tmp_path / "2026-09-23T20-00-00.md"
    raw_path(session).write_text("\n")
    keep_raw(session, "words")
    assert read_raw(session) == "words"


def _mode(path):
    return path.stat().st_mode & 0o777


def test_files_are_private_and_rewrites_keep_the_mode(tmp_path, monkeypatch):
    from mic2md import writer

    old = os.umask(0o022)
    try:
        start = datetime(2026, 9, 23, 20)
        w = SessionWriter(tmp_path, start, "en", "m")
        assert _mode(w.path) == 0o600
        w.append("hi")
        save_polished(w, "# T", "llm", start)
        assert _mode(w.path) == _mode(writer.raw_path(w.path)) == 0o600
        assert _mode(writer.import_document(tmp_path, start, {}, "x")) == 0o600

        w.path.chmod(0o640)
        writer.update_front_matter(w.path, w.meta)
        assert _mode(w.path) == 0o640

        seen = []
        real = Path.replace
        monkeypatch.setattr(Path, "replace", lambda s, t: seen.append(_mode(s)) or real(s, t))
        writer.atomic_write(tmp_path / "new.md", "x")
        assert seen == [0o600]
    finally:
        os.umask(old)


def test_failed_write_removes_its_temp_file(tmp_path, monkeypatch):
    from mic2md import writer

    path = tmp_path / "a.md"
    path.write_text("old")

    def fail(self, target):
        raise OSError("busy")

    monkeypatch.setattr(Path, "replace", fail)
    for write in (
        lambda: writer.atomic_write(path, "SECRET"),
        lambda: writer.keep_raw(path, "SECRET"),
        lambda: writer.write_final(path, {}, "SECRET", None),
        lambda: writer.insert_summary(path, {}, "SECRET", "S"),
        lambda: writer.update_front_matter(path, {}),
    ):
        with pytest.raises(OSError):
            write()
        assert [p.name for p in tmp_path.iterdir()] == ["a.md"] and path.read_text() == "old"


def test_session_ids_are_unique_across_types(tmp_path):
    from mic2md.writer import SessionType, import_document, keep_raw

    when = datetime(2026, 9, 1, 14, 0, 0)
    thoughts = import_document(tmp_path, when, {"type": "thoughts"}, "a")
    meeting = import_document(tmp_path, when, {}, "b")
    recorded = SessionWriter(tmp_path, when, "en", "m", session_type=SessionType.thoughts)
    assert [p.stem[-2:] for p in (thoughts, meeting, recorded.path)] == ["00", "01", "02"]
    assert "b" in meeting.read_text()

    keep_raw(recorded.path, "x")
    recorded.path.unlink()
    assert import_document(tmp_path, when, {}, "c").stem[-2:] == "03"


def test_lines_that_could_not_be_written_are_saved_with_the_next_one(tmp_path, monkeypatch):
    w = SessionWriter(tmp_path, datetime(2026, 9, 23, 10), "en", "m")
    folder = w.path.parent
    folder.rename(tmp_path / "away")
    with pytest.raises(OSError):
        w.append("First.", at=1.0)
    with pytest.raises(OSError):
        w.append_note("a note", at=2.0)
    assert w.unsaved == ["[00:00:01] First.", "[00:00:02] NOTE: a note"]
    (tmp_path / "away").rename(folder)
    w.append("Second.", at=3.0)
    assert w.unsaved == []
    text = w.path.read_text()
    assert text.endswith("[00:00:01] First.\n\n[00:00:02] NOTE: a note\n\n[00:00:03] Second.\n\n")


def test_speech_that_looks_like_a_note_stays_in_the_transcript(tmp_path):
    w = SessionWriter(tmp_path, datetime(2026, 9, 23, 10), "en", "m")
    w.append("NOTE: buy milk", at=1.0)
    w.finalize(datetime(2026, 9, 23, 11))
    assert parse_document(w.path.read_text())[1] == "[00:00:01] Note: buy milk"


@pytest.mark.parametrize(
    "text",
    [
        "",
        "---",
        "---\n",
        "---\na: b\n---",
        "---\na: b\n---\nbody\n---\n",
        "\ufeff---\na: b\n--- \t\nbody",
        "\ufeff\n \n---\na: b\n---\nbody",
        "\n" * 9000 + "---\na: b\n---\nbody",
        " ---\na: b\n---\n",
        "--- x\na: b\n---\n",
        "----\na: b\n---\n",
        "Text\n---\na: b\n---\n",
        "---\na: b\nnever closed",
        "---\na: b\n" + "line\n" * 5000,
        "---\na: " + "b" * 4093 + "---\nc: d\n---\nbody",  # --- where a part begins, not a line
        "---\na: " + "b" * 9000 + "\nc: d\n---\nbody" * 3,
        "---\n<!-- x\n---\nbody",
    ],
)
def test_front_matter_reads_the_same_from_a_file(tmp_path, text):
    from mic2md.writer import read_front_matter, split_front_matter

    path = tmp_path / "a.md"
    path.write_text(text, encoding="utf-8")
    assert read_front_matter(path) == split_front_matter(text)[0]


def test_byte_order_mark_does_not_hide_the_front_matter(tmp_path):
    from mic2md.writer import is_sensitive, read_front_matter, split_front_matter

    path = tmp_path / "a.md"
    for mark, sensitive in (
        ("", False),
        ("sensitive: false\n", False),
        ("sensitive: true\n", True),
    ):
        text = f"\ufeff---\nmeeting: Plan\n{mark}---\nbody\n"
        path.write_text(text, encoding="utf-8")
        meta, body = split_front_matter(text)
        assert meta == read_front_matter(path)
        assert meta["meeting"] == "Plan" and body == "body\n"
        assert is_sensitive(meta) is sensitive


@pytest.mark.parametrize("space", ["\u2028", "\u00a0", "\x85", "\u3000", "\u200b"])
def test_list_and_file_agree_about_odd_white_space(tmp_path, space):
    from mic2md.writer import read_front_matter, split_front_matter

    path = tmp_path / "a.md"
    path.write_text(f"{space}\n---\nmeeting: T\nsensitive: true\n---\nx", encoding="utf-8")
    want = {"meeting": "T", "sensitive": "true"}
    assert read_front_matter(path) == split_front_matter(path.read_text())[0] == want


WHEN = datetime(2026, 9, 23, 10)


def _recorded(tmp_path, **meta):
    w = SessionWriter(tmp_path, WHEN, "en", "m", meta)
    w.append("First.", at=1.0)
    w.append_note("a note", at=2.0)
    return w


def test_edits_made_during_the_recording_are_kept(tmp_path):
    from mic2md.writer import extract_notes

    w = _recorded(tmp_path)
    text = w.path.read_text().replace("type: meeting", "type: meeting\nsensitive: true\ntags: [x]")
    w.path.write_text(text.replace("First.", "First!") + "My remark")  # no line end
    w.append("Second.", at=3.0)
    w.finalize(WHEN + timedelta(seconds=9))
    text = w.path.read_text()
    meta, transcript = parse_document(text)
    assert (meta["sensitive"], meta["tags"]) == ("true", "[x]")
    assert meta["duration"] == "00:00:09"
    assert transcript == "[00:00:01] First!\n\nMy remark\n\n[00:00:03] Second."
    assert extract_notes(text) == ["[00:00:02] a note"]


def test_the_sensitive_mark_survives_an_editor_that_dropped_it(tmp_path):
    from mic2md.writer import is_sensitive, split_front_matter

    for i, text in enumerate(("---\ndate: x\n---\n\nedited\n", "edited\n")):
        w = _recorded(tmp_path / str(i), sensitive="true")
        w.path.write_text(text)
        w.finalize(WHEN)
        meta, body = split_front_matter(w.path.read_text())
        assert is_sensitive(meta) and body.strip().startswith("edited") and meta["duration"]
    # Said in so many words, it is your decision.
    w = _recorded(tmp_path / "no", sensitive="true")
    w.path.write_text(w.path.read_text().replace("sensitive: true", "sensitive: false"))
    w.finalize(WHEN)
    assert not is_sensitive(split_front_matter(w.path.read_text())[0])


def test_text_typed_into_a_session_without_speech_is_kept(tmp_path):
    w = SessionWriter(tmp_path, WHEN, "en", "m")
    w.path.write_text(w.path.read_text() + "typed in an editor\n")
    assert not w.discard_if_empty() and "typed" in w.path.read_text()


def test_a_session_file_deleted_during_the_recording_comes_back_whole(tmp_path):
    w = _recorded(tmp_path)
    w.path.unlink()
    w.append("Second.", at=3.0)
    w.finalize(WHEN)
    meta, transcript = parse_document(w.path.read_text())
    assert meta["language"] == "en" and transcript == "[00:00:01] First.\n\n[00:00:03] Second."


def test_half_a_line_on_a_full_disk_is_removed(tmp_path):
    import resource

    w = _recorded(tmp_path)
    before = w.path.read_text()
    limits = resource.getrlimit(resource.RLIMIT_FSIZE)
    resource.setrlimit(resource.RLIMIT_FSIZE, (len(before) + 12, limits[1]))
    try:
        for _ in range(2):
            with pytest.raises(OSError):
                w.append("A longer sentence.", at=3.0)
            assert w.path.read_text() == before
    finally:
        resource.setrlimit(resource.RLIMIT_FSIZE, limits)
    w.append("Last.", at=5.0)
    line = "[00:00:03] A longer sentence.\n\n"
    assert w.path.read_text() == before + 2 * line + "[00:00:05] Last.\n\n"


def test_a_line_waits_for_another_command_that_rewrites_the_file(tmp_path):
    import threading

    from mic2md.locks import file_lock
    from mic2md.writer import atomic_write

    w = _recorded(tmp_path)
    writing = threading.Thread(target=w.append, args=("Second.",))
    with file_lock(w.path):
        text = w.path.read_text()
        writing.start()
        writing.join(0.3)
        atomic_write(w.path, text + "from the other command\n\n")
    writing.join(20)
    assert w.path.read_text().endswith("from the other command\n\nSecond.\n\n")


def test_gaps_can_be_filled_in_later(tmp_path):
    from mic2md.writer import drop_gaps, gap_line

    w = SessionWriter(tmp_path, WHEN, "en", "m")
    first = w.append(gap_line("not transcribed", 3.6), at=1.0)
    other = w.append(gap_line("not transcribed", 0.2), at=5.0)
    assert first == "[00:00:01] (not transcribed, 4 s)" and other.endswith("(not transcribed, 1 s)")
    assert not w.has_speech and drop_gaps(w.raw_text) == ""
    w.append("After.", at=9.0)
    w.replace(first, "Before.", at=1.0)
    assert f"[00:00:01] Before.\n\n{other}\n\n[00:00:09] After." in w.path.read_text()
    w.path.write_text(w.path.read_text().replace(other, "removed by hand"))
    w.replace(other, "Late.", at=5.0)
    w.finalize(WHEN)
    transcript = parse_document(w.path.read_text())[1]
    assert transcript.endswith("removed by hand\n\n[00:00:09] After.\n\n[00:00:05] Late.")


def test_a_model_cannot_drop_a_gap():
    from mic2md.writer import keep_gaps

    a, b = "[00:00:01] (not transcribed, 4 s)", "[00:00:09] (no sound from the microphone, 8 s)"
    source = f"{a}\n\n[00:00:05] hi\n\n{b}"
    assert (
        keep_gaps(source, f"# T\n\n- **{a}**\n\nHi.\n\n{b}\n")
        == f"# T\n\n- **{a}**\n\nHi.\n\n{b}\n"
    )
    assert keep_gaps(source, f"# T\n\n{a}\n\nHi.\n") == f"# T\n\n{a}\n\nHi.\n\n{b}"


def test_control_characters_stay_out_of_front_matter():
    from mic2md.writer import render_front_matter

    assert render_front_matter({"meeting": "A\x1b[2J\x07\x9bB å\tc"}) == (
        "---\nmeeting: A[2JB å\tc\n---\n"
    )


def _stale(w):
    """An editor or a sync tool saves what the file was before the last line and note."""
    old = w.path.read_text()
    w.append("Second.", at=3.0)
    w.append_note("another", at=4.0)
    w.path.write_text(old.replace("type: meeting", "type: meeting\nproject: x"))


def test_lines_and_notes_lost_to_an_older_version_are_kept(tmp_path):
    from mic2md.writer import extract_notes, read_raw

    w = _recorded(tmp_path)
    _stale(w)
    w.append("Third.", at=5.0)
    w.finalize(WHEN)
    meta, transcript = parse_document(w.path.read_text())
    assert meta["project"] == "x"
    assert transcript == "[00:00:01] First.\n\n[00:00:05] Third."
    assert extract_notes(w.path.read_text()) == ["[00:00:02] a note", "[00:00:04] another"]
    assert read_raw(w.path) == w.raw_text and "Second." in w.raw_text
    assert w.path.stem + ".raw.md" in w.recovered


@pytest.mark.parametrize("emptied", [False, True])
def test_a_file_without_any_text_left_gets_its_lines_back(tmp_path, emptied):
    from mic2md.writer import extract_notes, read_raw

    w = _recorded(tmp_path)
    w.path.write_text("" if emptied else w.path.read_text().split("[00:")[0] + "\n")
    w.finalize(WHEN)
    meta, transcript = parse_document(w.path.read_text())
    assert transcript == "[00:00:01] First." and meta["duration"]
    assert extract_notes(w.path.read_text()) == ["[00:00:02] a note"]
    assert read_raw(w.path) is None and bool(w.recovered) is not emptied


def test_an_edited_note_is_not_added_again(tmp_path):
    from mic2md.writer import extract_notes

    w = _recorded(tmp_path)
    w.path.write_text(w.path.read_text().replace("a note", "a better note"))
    w.finalize(WHEN)
    assert extract_notes(w.path.read_text()) == ["[00:00:02] a better note"]
    assert w.recovered == ""


def _with_gap(tmp_path):
    from mic2md.writer import gap_line

    w = SessionWriter(tmp_path, WHEN, "en", "m")
    return w, w.append(gap_line("not transcribed", 3), at=1.0)


@pytest.mark.parametrize(
    ("change", "want"),
    [
        (lambda b: b.rstrip() + b"\n", b"[00:00:01] Words.\n"),
        (lambda b: b.rstrip(), b"[00:00:01] Words."),
        (lambda b: b.replace(b" s)\n", b" s)\nmine\n"), b"[00:00:01] Words.\nmine\n"),
        (lambda b: b.replace(b" s)", b" s) mine"), b"[00:00:01] Words. mine\n"),
        (lambda b: b.replace(b"\n", b"\r\n"), b"[00:00:01] Words.\r\n"),
        (lambda b: b + b"r\xe5\n", b"[00:00:01] Words.\n\nr\xe5\n"),
    ],
    ids=["one line end", "no line end", "text below", "text beside", "crlf", "latin-1"],
)
def test_a_gap_is_filled_in_an_edited_file(tmp_path, change, want):
    w, gap = _with_gap(tmp_path)
    w.path.write_bytes(change(w.path.read_bytes()))
    w.replace(gap, "Words.", at=1.0)
    data = w.path.read_bytes()
    assert want in data and b"not transcribed" not in data and data.count(b"Words.") == 1
    w.finalize(WHEN)
    assert w.path.read_bytes().count(b"Words.") == 1


def test_removing_a_gap_leaves_what_is_typed_beside_it(tmp_path):
    w, gap = _with_gap(tmp_path)
    w.path.write_text(w.path.read_text().replace(gap, f"{gap} mine"))
    w.replace(gap, "")
    assert "not transcribed" not in w.path.read_text() and "mine" in w.path.read_text()


def test_words_that_could_not_replace_a_gap_are_not_lost(tmp_path, monkeypatch):
    from mic2md import writer

    for i, edited in enumerate((False, True)):
        w, gap = _with_gap(tmp_path / str(i))
        if edited:
            w.path.write_text(w.path.read_text() + "mine\n\n")

        def full(*args, **kwargs):
            raise OSError(28, "No space left on device")

        with monkeypatch.context() as m:
            m.setattr(writer, "atomic_write", full)
            with pytest.raises(OSError):
                w.replace(gap, "Words.", at=1.0)
        assert w.unsaved == ["[00:00:01] Words."]
        w.finalize(WHEN)
        assert w.path.read_text().count("[00:00:01] Words.") == 1
        assert w.unsaved == []


def test_only_the_duration_is_changed_in_front_matter_someone_wrote(tmp_path):
    front = (
        "---\n# mine\nabout: >-\n  long\n  text\nnested:\n  duration: 1\n"
        'tags:\n  - a\nmeeting: "Plan"\n{}---\n'
    )
    body = "\n# Transcript\n\n[00:00:01] First.\n\n[00:00:02] NOTE: a note\n"
    for i, (old, eol) in enumerate((("", "\n"), ("duration: x\n", "\n"), ("", "\r\n"))):
        w = _recorded(tmp_path / str(i))
        w.path.write_bytes((front.format(old) + body).replace("\n", eol).encode())
        w.finalize(WHEN + timedelta(seconds=9))
        want = (front.format("duration: 00:00:09\n") + body).replace("\n", eol)
        assert w.path.read_bytes().decode() == want


def test_only_a_silent_microphone_is_not_worth_a_file(tmp_path):
    from mic2md.writer import gap_line

    def new(name, *gaps):
        w = SessionWriter(tmp_path / name, WHEN, "en", "m")
        for gap in gaps:
            w.append(gap_line(gap, 3), at=1.0)
        return w

    silent, failed = "no sound from the microphone", "not transcribed"
    assert new("a", silent, silent).discard_if_empty()
    assert not new("b", silent, failed).discard_if_empty()
    noted = new("c", silent)
    noted.append_note("x")
    assert not noted.discard_if_empty()


@pytest.mark.parametrize(
    "line",
    ["### {}", "> {}", "`{}`", "**{}**", "text {} text", "\\{}", "- *{}*"],
)
def test_a_gap_inside_formatting_is_not_added_again(line):
    from mic2md.writer import keep_gaps

    gap = "[00:01:05] (not transcribed, 4 s)"
    polished = "# T\n\n" + line.format(gap)
    assert keep_gaps(gap, polished) == polished
    italic = "[00:01:05] *(not transcribed, 4 s)*"
    assert keep_gaps(gap, italic) == italic
