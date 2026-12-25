from datetime import datetime, timedelta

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
    w.finalize("# Hälsning\n\nHej! Hur mår du?", "qwen3.5:9b", start + timedelta(seconds=75))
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
    w.finalize(None, "qwen3.5:9b", datetime(2026, 9, 23, 20, 0, 10))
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
    w.finalize(None, None, datetime(2026, 9, 23, 20, 0, 10))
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
    assert text.startswith("---\nlanguage: en\nsummary_model: m\n---\n\n<!-- mic2md:summary")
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
        w.finalize(polished, "llm", datetime(2026, 10, 1, 11))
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


def test_finalize_keeps_original_before_polished_text(tmp_path, monkeypatch):
    import pytest

    from mic2md import writer

    start = datetime(2026, 9, 23, 20, 0, 0)
    w = SessionWriter(tmp_path, start, "en", "m")
    w.append("we ship(?)", at=1.0)
    w.append_note("mine", at=2.0)
    w.append("ok", at=3.0)
    on_disk = w.path.read_text()

    def crash(*a, **k):
        raise OSError("disk full")

    with monkeypatch.context() as m:
        m.setattr(writer, "write_final", crash)
        with pytest.raises(OSError):
            w.finalize("# T", "llm", start)
    assert w.path.read_text() == on_disk
    assert writer.read_raw(w.path) == "[00:00:01] we ship(?)\n\n[00:00:03] ok" == w.raw_text

    w.finalize("# T", "llm", start)
    assert "# T" in w.path.read_text() and "mine" in w.path.read_text()
    assert writer.read_raw(w.path) == w.raw_text


def test_finalize_without_polish_or_when_turned_off_keeps_no_original(tmp_path):
    from mic2md.writer import read_raw

    start = datetime(2026, 9, 23, 20, 0, 0)
    w = SessionWriter(tmp_path, start, "en", "m")
    w.append("hi")
    w.finalize(None, "llm", start)
    assert read_raw(w.path) is None
    w.finalize("# T", "llm", start, keep_original=False)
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

    for value in ("true", "True", '"true"', "yes", "1", "maybe"):
        assert is_sensitive({"sensitive": value}), value
    for meta in ({}, {"sensitive": ""}, {"sensitive": "false"}, {"sensitive": "No"}):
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
