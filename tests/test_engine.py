"""The recording engine with synthetic sound: no microphone, no Whisper, no terminal."""

import itertools
import os
import queue
import signal
import subprocess
import sys
import threading
import time

import numpy as np
import pytest

from mic2md import engine as engine_module
from mic2md import settings
from mic2md.audio import FRAME_SAMPLES, SAMPLE_RATE, MicStream
from mic2md.engine import (
    AlreadyRecording,
    Level,
    Line,
    Note,
    Partial,
    Problem,
    RecordingConfig,
    RecordingEngine,
    StateChanged,
    recording_lock,
)
from mic2md.writer import MAX_NOTE_CHARS, extract_notes, parse_document, split_front_matter

RNG = np.random.default_rng(0)


def sound(seconds, amplitude):
    count = round(seconds * SAMPLE_RATE / FRAME_SAMPLES)
    return [RNG.normal(0, amplitude, FRAME_SAMPLES).astype(np.float32) for _ in range(count)]


def speech(seconds=1.0):
    return sound(seconds, 0.1)


def quiet(seconds=0.9):
    return sound(seconds, 0.0001)


class Mic:
    """Delivers all of ``frames`` at once when it opens."""

    def __init__(self, frames=()):
        self.first = list(frames)
        self.frames = queue.Queue()
        self.active = True
        self.closed = False

    def say(self, frames):
        for frame in frames:
            self.frames.put(frame)

    def __enter__(self):
        self.say(self.first)
        return self

    def __exit__(self, *exc):
        self.closed = True


class Whisper:
    """Returns "one.", "two."…; ``during`` maps the number of a call to something to do in it."""

    def __init__(self, during=None):
        self.during = during or {}
        self.calls = 0
        self.prompts = []
        self.partials = 0
        self.threads = set()
        self.closed = 0
        self.vocabulary = ""
        self.last_uncertain = set()

    def transcribe(self, audio, prompt=None, partial=False):
        self.threads.add(threading.get_ident())
        assert not self.closed
        if partial:
            self.partials += 1
            return "partial"
        self.calls += 1
        self.prompts.append(prompt)
        self.during.get(self.calls, lambda: None)()
        return ["one.", "two.", "three.", "four."][self.calls - 1]

    def close(self):
        self.threads.add(threading.get_ident())
        self.closed += 1


@pytest.fixture
def record(tmp_path):
    """Make an engine; ``.events`` has what it reported. Whatever still runs is stopped."""
    engines = []

    def make(frames=(), whisper=None, on_event=None, mic=None, **config):
        config = {"threshold": 0.01, "model_name": "tiny", **config}
        whisper = whisper or Whisper()

        def load(config):
            whisper.threads.add(threading.get_ident())
            return whisper

        engine = RecordingEngine(
            RecordingConfig(**config),
            tmp_path,
            on_event=lambda e: (events.append(e), on_event and on_event(e)),
            transcriber_factory=load,
            mic_factory=lambda device: mic or Mic(frames),
        )
        events = engine.events = []
        engine.whisper = whisper
        engines.append(engine)
        return engine

    yield make
    for engine in engines:
        engine.stop()
        assert engine._thread is None or engine.wait(20)


def until(condition, seconds=20):
    end = time.monotonic() + seconds
    while not condition():
        assert time.monotonic() < end, "waited too long"
        time.sleep(0.005)


def lines(engine):
    return [e.text for e in engine.events if isinstance(e, Line)]


def states(engine):
    return [e.state for e in engine.events if isinstance(e, StateChanged)]


def transcript(engine):
    return parse_document(engine.session_path.read_text())[1].split("\n\n")


def finish(engine):
    engine.stop()
    assert engine.wait(20)


ALL_STATES = ["loading", "recording", "finishing", "done"]


def test_a_recording_in_a_thread_keeps_the_last_sentence(record, tmp_path):
    engine = record(
        [*speech(), *quiet(), *speech()],
        meeting="Standup",
        participants="Ada, Bo",
        terms=["KBLab"],
        tags=["Mine"],
    )
    engine.start()
    until(lambda: lines(engine))
    live = engine.session_path.read_text()
    assert live.endswith("[00:00:00] one.\n\n")  # on disk while it goes on
    finish(engine)

    assert states(engine) == ALL_STATES and engine.error is None
    assert transcript(engine) == ["[00:00:00] one.", "[00:00:01] two."]
    assert engine.whisper.prompts == ["", "one."]  # without the times
    assert engine.whisper.vocabulary == ("Meeting: Standup. Participants: Ada, Bo. Terms: KBLab.")
    meta = split_front_matter(engine.session_path.read_text())[0]
    assert list(meta) == [
        *("date", "language", "whisper_model", "type", "meeting", "participants"),
        *("tags", "user_tags", "duration"),
    ]
    assert meta["user_tags"] == "[mine]" and meta["whisper_model"] == "tiny"
    last = engine.events[-1]
    assert last.session_id == engine.session_path.stem and last.elapsed == engine.elapsed > 0


def test_the_model_is_only_touched_by_one_thread(record):
    engine = record([*speech(), *quiet(), *speech()])
    engine.start()
    until(lambda: lines(engine))
    engine.add_note("from here")
    finish(engine)
    assert engine.whisper.threads == {engine._thread.ident} and engine.whisper.closed == 1


def test_stop_before_and_while_loading(record, tmp_path):
    early = record(speech())
    early.stop()
    early.run()
    assert states(early) == ["loading", "done"] and early.whisper.threads == set()

    loading, go_on = threading.Event(), threading.Event()
    engine = record(speech())
    factory = engine._transcriber_factory

    def slow(config):
        loading.set()
        assert go_on.wait(20)
        return factory(config)

    engine._transcriber_factory = slow
    engine.start()
    assert loading.wait(20)
    engine.stop()
    go_on.set()
    assert engine.wait(20)
    assert states(engine) == ["loading", "done"] and engine.whisper.closed == 1
    assert engine.session_path is None and not (tmp_path / "transcripts").exists()


def test_stop_while_a_sentence_is_transcribed(record):
    working, go_on = threading.Event(), threading.Event()

    def slow():
        working.set()
        assert go_on.wait(20)

    mic = Mic([*speech(), *quiet()])
    engine = record(mic=mic, whisper=Whisper({1: slow}))
    engine.start()
    assert working.wait(20)
    mic.say(speech())  # said while Whisper was busy
    threads = [threading.Thread(target=engine.stop) for _ in range(5)]  # and more than once
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    elapsed = engine.elapsed
    go_on.set()
    assert engine.wait(20)
    engine.stop()
    assert transcript(engine) == ["[00:00:00] one.", "[00:00:01] two."]
    assert engine.elapsed == elapsed  # the clock stopped when it was asked to


@pytest.mark.parametrize("nth", [1, 2])
def test_ctrl_c_while_a_sentence_is_transcribed(record, nth):
    """As when the signal arrives in Whisper: in the first sentence, and in the last words."""

    def ctrl_c():
        os.kill(os.getpid(), signal.SIGINT)

    engine = record([*speech(), *quiet(), *speech()], whisper=Whisper({1: ctrl_c, nth: ctrl_c}))
    engine.run()
    assert transcript(engine) == ["[00:00:00] one.", "[00:00:01] two."]
    assert states(engine) == ALL_STATES
    assert signal.getsignal(signal.SIGINT) is signal.default_int_handler


def test_keyboard_interrupt_raised_in_whisper_is_tried_again(record):
    """Without the engine's own signal handler (another program's is in place)."""

    def interrupted():
        raise KeyboardInterrupt

    whisper = Whisper({1: interrupted, 2: interrupted, 4: interrupted})
    whisper.transcribe = _after_interrupts(whisper)
    engine = record([*speech(), *quiet(), *speech(), *quiet(), *speech()], whisper=whisper)
    engine.run()
    assert transcript(engine) == ["[00:00:00] one.", "[00:00:01] two.", "[00:00:03] three."]


def _after_interrupts(whisper):
    texts = iter(["one.", "two.", "three."])

    def transcribe(audio, prompt=None, partial=False):
        if partial:
            return ""
        whisper.calls += 1
        whisper.during.get(whisper.calls, lambda: None)()
        return next(texts)

    return transcribe


def test_ctrl_c_while_loading_is_raised_and_frees_everything(record, tmp_path):
    engine = record(speech())

    def asked():
        os.kill(os.getpid(), signal.SIGINT)

    with pytest.raises(KeyboardInterrupt):
        engine.run(on_loaded=asked)
    assert engine.state == "failed" and engine.whisper.closed == 1
    assert engine.wait(0) and not (tmp_path / "transcripts").exists()
    with recording_lock():
        pass


def test_a_signal_handler_that_is_already_there_stays(record):
    seen = []

    def mine(*args):
        seen.append(1)
        engine.stop()

    engine = record([*speech(), *quiet()])
    engine.whisper.during = {1: lambda: os.kill(os.getpid(), signal.SIGINT)}
    before = signal.signal(signal.SIGINT, mine)
    try:
        engine.run()
        assert signal.getsignal(signal.SIGINT) is mine and seen == [1]
    finally:
        signal.signal(signal.SIGINT, before)


def test_nothing_said_leaves_no_file(record, tmp_path):
    engine = record(quiet())
    engine.start()
    until(lambda: any(isinstance(e, Level) for e in engine.events))
    path = engine.session_path
    assert path.exists()
    finish(engine)
    assert engine.session_path is None and not path.exists()
    assert engine.events[-1] == StateChanged("done", None, engine.elapsed, None)


def test_a_server_stops_it_on_the_first_ctrl_c(record):
    """The program has its own signal handler, and the engine runs in another thread."""
    engine = record([*speech(), *quiet(), *speech()])
    before = signal.signal(signal.SIGINT, lambda *args: engine.stop())
    try:
        engine.start()
        until(lambda: lines(engine))
        os.kill(os.getpid(), signal.SIGINT)
        assert engine.wait(20)
    finally:
        signal.signal(signal.SIGINT, before)
    assert engine.state == "done"
    assert transcript(engine) == ["[00:00:00] one.", "[00:00:01] two."]


def test_waiting_for_an_engine_that_never_ran_returns(record, monkeypatch):
    engine = record()
    engine.stop()
    assert engine.wait()

    def no_threads(self):
        raise RuntimeError("can't start new thread")  # as when Python is shutting down

    broken = record()
    with monkeypatch.context() as m:
        m.setattr(threading.Thread, "start", no_threads)
        with pytest.raises(RuntimeError, match="new thread"):
            broken.start()
    assert broken.wait() and broken.state == "failed"
    with recording_lock():
        pass


# Notes


def test_note_gets_the_time_of_the_call_on_one_line(record, monkeypatch):
    engine = record([*speech(), *quiet()])
    engine.start()
    until(lambda: engine.state == "recording" and lines(engine))
    engine._t0 -= 75
    note = engine.add_note("  ask\nBo \t <!-- now ")
    assert note.text == "ask Bo <!-- now" and int(note.at) == 75
    assert engine.add_note(" \n ") is None
    long = engine.add_note("x" * 5000, at=80.0)
    assert len(long.text) == MAX_NOTE_CHARS
    assert "[00:01:15] NOTE: ask Bo <! -- now\n" in engine.session_path.read_text()
    finish(engine)
    notes = extract_notes(engine.session_path.read_text())
    assert notes == ["[00:01:15] ask Bo <! -- now", "[00:01:20] " + "x" * MAX_NOTE_CHARS]
    assert [e for e in engine.events if isinstance(e, Note)] == [note, long]
    with pytest.raises(RuntimeError, match="Nothing is being recorded"):
        engine.add_note("too late")


def test_note_before_the_recording_is_refused(record):
    with pytest.raises(RuntimeError):
        record().add_note("x")


def test_every_accepted_note_is_saved_however_close_to_the_end(record):
    engine = record([*speech(), *quiet()])
    engine.start()
    until(lambda: lines(engine))
    accepted, go = [], threading.Event()

    def type_notes(who):
        go.wait()
        for i in itertools.count():
            try:
                engine.add_note(f"{who}-{i}")
            except RuntimeError:
                return
            accepted.append(f"{who}-{i}")

    threads = [threading.Thread(target=type_notes, args=(n,)) for n in range(4)]
    for t in threads:
        t.start()
    go.set()
    until(lambda: len(accepted) > 20)
    finish(engine)
    for t in threads:
        t.join(20)
    saved = [n.split("] ", 1)[1] for n in extract_notes(engine.session_path.read_text())]
    assert sorted(saved) == sorted(accepted)


def test_note_added_from_a_callback_does_not_hang(record):
    def on_event(event):
        if isinstance(event, StateChanged) and event.state in ("recording", "finishing"):
            engine.add_note(event.state)

    engine = record(speech(), on_event=on_event)
    engine.start()
    until(lambda: engine.state == "recording")
    finish(engine)
    notes = extract_notes(engine.session_path.read_text())
    assert [n[11:] for n in notes] == ["recording", "finishing"]


# Events


def test_callback_that_raises_does_not_stop_the_recording(record):
    def broken(event):
        raise RuntimeError("the page is gone")

    engine = record([*speech(), *quiet(), *speech()], on_event=broken)
    engine.start()
    until(lambda: lines(engine))
    engine.add_note("still works")
    finish(engine)
    assert engine.state == "done" and engine.error is None
    assert transcript(engine) == ["[00:00:00] one.", "[00:00:01] two."]


def test_uncertain_words(record):
    whisper = Whisper()
    whisper.last_uncertain = {"one"}
    engine = record([*speech(), *quiet()], whisper=whisper)
    engine.start()
    until(lambda: lines(engine))
    finish(engine)
    (line,) = [e for e in engine.events if isinstance(e, Line)]
    assert line == Line(1, 0.0, "one.", ("one",))
    assert transcript(engine) == ["[00:00:00] one(?)."]


def test_partials_are_sent_when_the_text_changes_and_cleared(record):
    mic = Mic(speech())
    engine = record(mic=mic)
    engine.start()
    until(lambda: engine.whisper.partials >= 1)
    until(lambda: mic.say(speech(0.03)) or engine.whisper.partials >= 2)
    mic.say(quiet())
    until(lambda: lines(engine))
    finish(engine)
    assert [e.text for e in engine.events if isinstance(e, Partial)] == ["partial", ""]


def test_partials_are_rate_limited_by_their_own_cost(record, monkeypatch):
    clock = [100.0]
    monkeypatch.setattr(engine_module.time, "monotonic", lambda: clock[0])

    class Speaking:
        in_speech = True

        def current(self):
            return np.zeros(SAMPLE_RATE, np.float32)

    engine = record()
    calls = []

    def transcribe(audio, prompt=None, partial=False):
        calls.append(partial)
        clock[0] += 0.5  # each partial "takes" 0.5 s
        return "partial"

    engine.whisper.transcribe = transcribe
    engine._seg, engine._transcriber = Speaking(), engine.whisper
    engine._maybe_partial()
    assert calls == [True]
    clock[0] += 0.9  # < 2 × 0.5 s since the last one ended
    engine._maybe_partial()
    assert len(calls) == 1
    clock[0] += 0.2
    engine._maybe_partial()
    assert len(calls) == 2


def test_levels_come_at_most_ten_times_a_second_with_the_peak(record, monkeypatch):
    clock = [100.0]
    monkeypatch.setattr(engine_module.time, "monotonic", lambda: clock[0])
    engine = record()
    engine._seg = engine._segmenter()
    for i in range(100):  # 3 s of frames, the 6th of which is loud
        engine._audio.frames.append(np.full(480, 0.5 if i == 5 else 0.001, np.float32))
        engine._feed()
        engine._send_level()
        clock[0] += 0.03
    levels = [e for e in engine.events if isinstance(e, Level)]
    assert 20 <= len(levels) <= 30
    assert max(e.level for e in levels) == pytest.approx(0.5)
    assert [e.speaking for e in levels].count(True) == 1


# Failures


def failed_with(engine, code):
    assert engine.wait(20)
    assert engine.state == "failed" and engine.error_code == code
    assert states(engine)[-1] == "failed" and engine.events[-1].error == engine.error
    assert Problem(code, engine.error) in engine.events
    return engine.error


def test_missing_microphone(record, tmp_path):
    class Missing(Mic):
        def __enter__(self):
            raise RuntimeError("no such device")

    mic = Missing()
    engine = record(mic=mic)
    engine.start()
    assert failed_with(engine, "mic") == "no such device"
    assert states(engine) == ["loading", "failed"] and mic.closed
    assert engine.whisper.closed == 1 and not (tmp_path / "transcripts").exists()


@pytest.mark.parametrize("how", ["stream ends", "only silence, no frames"])
def test_microphone_unplugged_while_speaking(record, how):
    class Unplugged(Mic):
        def __exit__(self, *exc):
            raise RuntimeError("device gone")

    mic = Unplugged([*speech(), *quiet(), *speech()])
    engine = record(mic=mic)
    engine.start()
    if how == "stream ends":
        until(lambda: lines(engine))
        mic.active = False
    else:
        engine.mic_silent_s = 0.2
    assert "stopped sending sound" in failed_with(engine, "mic")
    assert transcript(engine) == ["[00:00:00] one.", "[00:00:01] two."]
    assert states(engine) == [*ALL_STATES[:-1], "failed"]


def test_mic_stream_survives_a_device_that_fails():
    class Stream:
        closed = False

        @property
        def active(self):
            raise RuntimeError("PortAudio error")

        def stop(self):
            raise RuntimeError("PortAudio error")

        def close(self):
            self.closed = True

    mic = MicStream()
    assert not mic.active
    stream = mic._stream = Stream()
    assert not mic.active
    with pytest.raises(RuntimeError):
        mic.__exit__()
    assert stream.closed


def test_model_that_does_not_load(record):
    engine = record()

    def broken(config):
        raise OSError("not a model file")

    engine._transcriber_factory = broken
    engine.start()
    assert failed_with(engine, "model") == "not a model file"


def _fails(*calls):
    def fail():
        raise RuntimeError("out of memory")

    return dict.fromkeys(calls, fail)


def test_whisper_fails_once(record):
    """The sentence is tried again, but the recording ends: it may go on failing unseen."""
    whisper = Whisper(_fails(2))
    engine = record([*speech(), *quiet(), *speech(), *quiet(), *speech()], whisper=whisper)
    engine.start()
    assert failed_with(engine, "transcription") == "out of memory"
    assert transcript(engine) == ["[00:00:00] one.", "[00:00:01] three.", "[00:00:03] four."]


def test_whisper_keeps_failing_on_one_sentence(record):
    whisper = Whisper(_fails(1, 2))
    engine = record([*speech(), *quiet(), *speech(), *quiet(), *speech()], whisper=whisper)
    engine.start()
    failed_with(engine, "transcription")
    assert transcript(engine) == ["[00:00:01] three.", "[00:00:03] four."]


def test_a_partial_that_fails_is_only_a_preview(record):
    engine = record([*speech(), *quiet()])
    whisper, real = engine.whisper, engine.whisper.transcribe

    def transcribe(audio, prompt=None, partial=False):
        if partial:
            whisper.partials += 1
            raise RuntimeError("no")
        return real(audio, prompt)

    whisper.transcribe = transcribe
    engine._transcriber = whisper
    engine._seg = engine._segmenter()
    engine._audio.frames.extend(speech())
    engine._feed()
    engine._maybe_partial()
    assert whisper.partials == 1 and engine.error is None


def test_speech_detection_that_breaks_saves_what_was_said(record, monkeypatch):
    engine = record([*speech(), *quiet(), *speech()])
    real = RecordingEngine._segmenter

    def segmenter(self):
        seg = real(self)
        feed, count = seg.feed, itertools.count()

        def broken(frame):
            if next(count) > 75:  # in the second sentence
                raise ValueError("bad frame")
            return feed(frame)

        seg.feed = broken
        return seg

    monkeypatch.setattr(RecordingEngine, "_segmenter", segmenter)
    engine.start()
    failed_with(engine, "internal")
    assert transcript(engine) == ["[00:00:00] one.", "[00:00:01] two."]


def test_full_disk_does_not_end_the_recording(record, tmp_path):
    mic = Mic([*speech(), *quiet()])
    engine = record(mic=mic)
    engine.start()
    until(lambda: lines(engine))
    folder = engine.session_path.parent
    folder.rename(tmp_path / "away")  # writing fails from here, as on a full disk
    mic.say([*speech(), *quiet()])
    until(lambda: any(isinstance(e, Problem) for e in engine.events))
    assert engine.state == "recording" and lines(engine)[-1] == "two."
    (tmp_path / "away").rename(folder)
    mic.say([*speech(), *quiet()])
    until(lambda: len(lines(engine)) == 3)
    assert "two." in engine.session_path.read_text()
    finish(engine)
    assert engine.state == "done"
    assert [t[11:] for t in transcript(engine)] == ["one.", "two.", "three."]


def test_disk_full_at_the_end(record, monkeypatch):
    engine = record([*speech(), *quiet()])
    engine.start()
    until(lambda: lines(engine))

    def fail(*args):
        raise OSError("disk full")

    monkeypatch.setattr(engine.writer, "finalize", fail)
    engine.stop()
    assert failed_with(engine, "disk") == "disk full"
    assert "[00:00:00] one." in engine.session_path.read_text()


def test_silero_that_does_not_load_falls_back_to_the_energy_threshold(record, monkeypatch):
    from mic2md import vad

    assert record(vad="energy", threshold=None)._segmenter().detector is None
    assert record(threshold=0.02)._segmenter().threshold == 0.02
    assert isinstance(record(threshold=None)._segmenter().detector, vad.SileroDetector)

    def broken(*a, **k):
        raise OSError("no model")

    monkeypatch.setattr(vad, "SileroDetector", broken)
    engine = record(threshold=None)
    assert engine._segmenter().detector is None
    assert engine.events == [Problem("vad", "no model")]


# One recording per computer


HOLD = """
import sys
from mic2md.engine import recording_lock
with recording_lock():
    print("locked", flush=True)
    sys.stdin.read()
"""


def test_only_one_recording_per_computer_also_after_a_crash(record, tmp_path):
    other = subprocess.Popen(
        [sys.executable, "-c", HOLD], stdin=subprocess.PIPE, stdout=subprocess.PIPE
    )
    assert other.stdout.readline() == b"locked\n"
    engine = record(speech())
    for begin in (engine.start, engine.run):
        with pytest.raises(AlreadyRecording):
            begin()
    assert engine.events == [] and not (tmp_path / "transcripts").exists()
    other.kill()  # no chance to clean up
    other.wait()
    engine.start()  # the same engine can try again
    until(lambda: engine.state == "recording")

    with pytest.raises(AlreadyRecording):  # nor two in one process
        record().start()
    code = subprocess.run([sys.executable, "-c", HOLD], capture_output=True, input=b"")
    assert code.returncode != 0 and b"AlreadyRecording" in code.stderr
    finish(engine)
    with pytest.raises(RuntimeError, match="only once"):
        engine.start()


def test_the_next_recording_can_start_as_soon_as_done_is_reported(record):
    free = []

    def on_event(event):
        if isinstance(event, StateChanged) and event.state == "done":
            with recording_lock():
                free.append(True)

    engine = record(on_event=on_event)
    engine.stop()
    engine.run()
    assert free == [True]


@pytest.mark.parametrize("why", ["no fcntl", "config folder can't be written"])
def test_recording_works_without_a_lock_file(record, tmp_path, monkeypatch, why):
    from mic2md import locks

    if why == "no fcntl":
        monkeypatch.setattr(locks, "fcntl", None)
    else:
        (tmp_path / "file").write_text("")
        monkeypatch.setenv("MIC2MD_CONFIG_DIR", str(tmp_path / "file" / "x"))
    engine = record([*speech(), *quiet()])
    engine.start()
    with pytest.raises(AlreadyRecording):
        record().start()
    until(lambda: lines(engine))
    finish(engine)
    assert transcript(engine) == ["[00:00:00] one."]


def test_the_lock_file_stays_private(record):
    engine = record()
    engine.stop()
    engine.run()
    lock = settings.config_dir() / "recording.lock"
    assert lock.stat().st_mode & 0o777 == 0o600


def test_session_file_is_written_when_recording_begins(record, tmp_path):
    target = tmp_path / "session.txt"
    engine = record(speech(), session_file=target)
    engine.start()
    until(lambda: engine.state == "recording")
    assert target.read_text() == f"{engine.session_path.resolve()}\n"
    finish(engine)
    assert not list(tmp_path.glob("session.txt.*"))
