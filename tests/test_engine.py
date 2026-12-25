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

    def make(frames=(), whisper=None, on_event=None, mic=None, mics=None, **config):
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
            mic_factory=lambda device: next(mics) if mics else mic or Mic(frames),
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


GONE = "[00:00:02] (no sound from the microphone, 1 s)"


@pytest.fixture
def quick_retries(monkeypatch):
    monkeypatch.setattr(engine_module, "MIC_RETRY_S", (0.0, 0.05, 0.05))


def _unplugged(engine, how):
    """The microphone of a running recording disappears, in the middle of the second sentence."""
    until(lambda: lines(engine))
    if how == "stream ends":
        engine._mic.active = False
    else:
        engine.mic_silent_s = 0.2


class Broken(Mic):
    def __enter__(self):
        raise RuntimeError("no such device")

    def __exit__(self, *exc):
        raise RuntimeError("device gone")


@pytest.mark.parametrize("how", ["stream ends", "only silence, no frames"])
def test_microphone_unplugged_for_good(record, quick_retries, how):
    class Unplugged(Mic):
        def __exit__(self, *exc):
            raise RuntimeError("device gone")

    first = Unplugged([*speech(), *quiet(), *speech()])
    engine = record(mics=itertools.chain([first], itertools.repeat(Broken())))
    engine.start()
    _unplugged(engine, how)
    reason = failed_with(engine, "mic")
    assert "stopped sending sound" in reason and "no such device" in reason
    assert transcript(engine) == ["[00:00:00] one.", "[00:00:01] two.", GONE]
    assert states(engine) == [*ALL_STATES[:-1], "failed"]


def test_microphone_that_comes_back(record, quick_retries):
    silent, back = Mic(), Mic([*speech(), *quiet()])
    mics = [Mic([*speech(), *quiet(), *speech()]), Broken(), silent, back]
    engine = record(mics=iter(mics))
    engine.start()
    _unplugged(engine, "stream ends")
    engine._t0 -= 60  # it was away for a minute
    until(lambda: len(lines(engine)) == 3)
    engine.mic_silent_s = 10
    finish(engine)
    assert engine.error is None and mics[0].closed and silent.closed and back.closed
    one, two, gap, three = transcript(engine)
    assert (one, two) == ("[00:00:00] one.", "[00:00:01] two.")
    seconds = int(gap.removesuffix(" s)").rsplit(" ", 1)[1])
    assert gap.startswith("[00:00:02] (no sound from the microphone, ") and 58 <= seconds <= 70
    # Later sentences have the time of the clock, as the typed notes do.
    assert three.startswith("[00:01:0") and three.endswith("three.")
    assert [e.code for e in engine.events if isinstance(e, Problem)] == ["mic"]


def test_stop_while_the_microphone_is_away(record, monkeypatch):
    monkeypatch.setattr(engine_module, "MIC_RETRY_S", (0.0, 60.0))
    engine = record(mics=iter([Mic([*speech(), *quiet()]), Broken()]))
    engine.start()
    _unplugged(engine, "stream ends")
    until(lambda: any(isinstance(e, Problem) for e in engine.events))
    finish(engine)
    assert engine.state == "done" and transcript(engine)[0] == "[00:00:00] one."


def test_a_suspended_program_does_not_lose_its_microphone(record, monkeypatch):
    """Ctrl+Z, or the computer swapping: the clock runs on, but there is no lack of sound."""
    engine = record([*speech(), *quiet()])
    engine.start()
    until(lambda: lines(engine))
    until(lambda: engine._empty_reads)
    real = time.monotonic
    monkeypatch.setattr(engine_module.time, "monotonic", lambda: real() + 3600)
    reads = engine._empty_reads
    until(lambda: engine._empty_reads > reads + 1)
    finish(engine)
    assert engine.state == "done"


def test_the_same_microphone_is_opened_again(monkeypatch):
    """Not whatever has its number now."""
    from types import SimpleNamespace

    devices = [
        {"name": "Built-in", "max_input_channels": 1},
        {"name": "USB", "max_input_channels": 1},
    ]
    calls = []

    class Stream:
        def __init__(self, device, **kwargs):
            self.device = 0 if device is None else device

        def start(self):
            pass

        stop = close = start

    fake = SimpleNamespace(
        InputStream=Stream,
        default=SimpleNamespace(device=(0, 0)),
        query_devices=lambda i=None: devices if i is None else devices[i],
        _terminate=lambda: calls.append("end"),
        _initialize=lambda: calls.append("begin"),
    )
    monkeypatch.setitem(sys.modules, "sounddevice", fake)
    with MicStream(1) as mic:
        assert mic.name == "USB"
    devices.insert(0, {"name": "Headset", "max_input_channels": 1})
    assert mic.again().device == 2 and calls == ["end", "begin"]
    del devices[2]
    with pytest.raises(RuntimeError, match="USB is not connected"):
        mic.again()
    with MicStream() as mic:
        pass
    assert mic.again().device is None  # the default, whatever that is now


def test_microphone_that_cannot_be_closed_yet_is_not_heard_after_stop(record, monkeypatch):
    """With the real source: the callback drops what comes after stop(), also from a signal."""
    working, go_on = threading.Event(), threading.Event()

    def slow():
        working.set()
        assert go_on.wait(20)

    class Mic30(MicStream):
        def __enter__(self):
            return self

        def __exit__(self, *exc):
            assert go_on.wait(20)

        def hear(self, frames):
            for frame in frames:
                self._callback(frame[:, None], len(frame), None, None)

    mic = Mic30()
    engine = record(mic=mic, whisper=Whisper({1: slow}))
    engine.start()

    until(lambda: engine.state == "recording")
    mic.hear([*speech(), *quiet()])
    assert working.wait(20)
    engine.stop()
    mic.hear([*quiet(), *speech(1.5), *quiet()])
    assert mic.frames.empty()
    go_on.set()
    assert engine.wait(20)
    assert transcript(engine) == ["[00:00:00] one."]


@pytest.mark.parametrize("where", ["close", "open"])
@pytest.mark.parametrize("stopped", [False, True])
def test_a_sound_system_that_hangs_does_not_hold_up_the_text(record, monkeypatch, where, stopped):
    monkeypatch.setattr(engine_module, "MIC_HANGS_S", 0.5)
    monkeypatch.setattr(engine_module, "MIC_RETRY_S", (0.0, 0.0, 0.0))
    never, hanging = threading.Event(), threading.Event()
    late = []

    def hang():
        hanging.set()
        never.wait(30)

    class Hangs(Mic):
        def __exit__(self, *exc):
            if where == "close" and self is first:
                hang()
            super().__exit__()

        def __enter__(self):
            if self is not first:
                late.append(self)
                hang()
            return super().__enter__()

    first = Hangs(SENTENCES)
    engine = record(mics=itertools.chain([first], (Hangs() for _ in itertools.count())))
    engine.start()
    _unplugged(engine, "stream ends")
    assert hanging.wait(20)
    start = time.monotonic()
    if stopped:
        engine.stop()
    assert engine.wait(10) and time.monotonic() - start < 5
    assert transcript(engine)[0] == "[00:00:00] one." and len(late) <= 1
    assert engine.state == ("done" if stopped else "failed")
    never.set()
    if late:
        until(lambda: late[0].closed)  # opened after all, when nobody wants it


def test_a_file_that_lost_lines_while_recording_is_reported(record):
    engine = record(SENTENCES)
    engine.start()
    until(lambda: lines(engine))
    path = engine.session_path
    path.write_text(path.read_text().replace("[00:00:00] one.", "mine"))
    finish(engine)
    (problem,) = [e for e in engine.events if isinstance(e, Problem)]
    assert problem.code == "edited" and ".raw.md" in problem.message
    assert engine.state == "done" and engine.error is None
    assert path.with_suffix(".raw.md").read_text() == "[00:00:00] one.\n"


def test_everyone_is_told_at_once_that_it_was_stopped(record):
    """Not when all that was waiting has been transcribed."""
    engine = record(4 * SENTENCES, whisper=Whisper({1: lambda: engine.stop()}))
    engine.start()
    assert engine.wait(20)
    kinds = [
        e.state if isinstance(e, StateChanged) else "line"
        for e in engine.events
        if isinstance(e, StateChanged | Line)
    ]
    assert kinds == ["loading", "recording", "line", "finishing", *3 * ["line"], "done"]


def test_nothing_said_after_stop_is_recorded(record):
    """Even though Whisper is still busy with what was said before."""
    working, go_on = threading.Event(), threading.Event()

    def slow():
        working.set()
        assert go_on.wait(20)

    mic = Mic([*speech(), *quiet()])
    engine = record(mic=mic, whisper=Whisper({1: slow}))
    engine.start()
    assert working.wait(20)
    mic.say([*speech(), *quiet()])
    engine.stop()
    mic.say([*speech(), *quiet()])
    until(lambda: mic.closed)  # at once, not when Whisper is done
    assert not go_on.is_set()
    go_on.set()
    assert engine.wait(20)
    assert transcript(engine) == ["[00:00:00] one.", "[00:00:01] two."]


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


SENTENCES = [*speech(), *quiet()]


def _all_heard(engine, count):
    until(lambda: engine.whisper.calls >= count and not engine._mic.frames.queue)


def test_whisper_that_fails_once_is_asked_again(record):
    engine = record(3 * SENTENCES, whisper=Whisper(_fails(2)))
    engine.start()
    _all_heard(engine, 4)
    finish(engine)
    assert engine.error is None and engine.missing == 0
    assert transcript(engine) == ["[00:00:00] one.", "[00:00:01] three.", "[00:00:03] four."]
    assert not any(isinstance(e, Problem) for e in engine.events)


def test_sentence_whisper_fails_on_is_marked_and_tried_again_at_the_end(record):
    engine = record(2 * SENTENCES, whisper=Whisper(_fails(1, 2)))
    engine.start()
    _all_heard(engine, 3)
    until(lambda: lines(engine))
    marker = "[00:00:00] (not transcribed, 2 s)"
    assert f"{marker}\n\n[00:00:01] three.\n\n" in engine.session_path.read_text()
    assert engine.state == "recording" and engine.missing == 1
    assert Problem("transcription", "out of memory") in engine.events
    assert engine.whisper.prompts == ["", "", ""]  # the marker is no context
    finish(engine)
    assert engine.error is None and engine.missing == 0
    assert transcript(engine) == ["[00:00:00] four.", "[00:00:01] three."]


def test_sentence_that_keeps_failing_stays_marked(record):
    engine = record(2 * SENTENCES, whisper=Whisper(_fails(1, 2, 4)))
    engine.start()
    _all_heard(engine, 3)
    finish(engine)
    assert engine.state == "done" and engine.missing == 1
    assert transcript(engine) == ["[00:00:00] (not transcribed, 2 s)", "[00:00:01] three."]
    assert engine.writer.has_speech


def test_only_three_failures_in_a_row_end_the_recording(record):
    # Two sentences, one that works, and then three.
    engine = record(6 * SENTENCES, whisper=Whisper(_fails(1, 2, 3, 4, *range(6, 40))))
    engine.whisper.transcribe = _forever(engine.whisper)
    engine.start()
    assert failed_with(engine, "transcription") == "out of memory"
    text = transcript(engine)
    assert [line[11:26] for line in text] == ["(not transcribe"] * 2 + ["text 5"] + [
        "(not transcribe"
    ] * 3
    assert engine.missing == 5


def _forever(whisper):
    def transcribe(audio, prompt=None, partial=False):
        if partial:
            return ""
        whisper.calls += 1
        whisper.during.get(whisper.calls, lambda: None)()
        return f"text {whisper.calls}"

    return transcribe


def test_file_is_kept_when_every_sentence_failed(record):
    engine = record(SENTENCES, whisper=Whisper(_fails(*range(1, 9))))
    engine.start()
    _all_heard(engine, 2)
    finish(engine)
    assert engine.missing == 1 and not engine.writer.has_speech
    assert transcript(engine) == ["[00:00:00] (not transcribed, 2 s)"]


def test_sound_kept_for_another_try_is_bounded_and_never_on_disk(record, monkeypatch, tmp_path):
    monkeypatch.setattr(engine_module, "MAX_KEPT_S", 3.0)
    engine = record(2 * SENTENCES, whisper=Whisper(_fails(1, 2, 3, 4)))
    engine.whisper.transcribe = _forever(engine.whisper)
    engine.start()
    _all_heard(engine, 4)
    until(lambda: engine.missing == 2)
    assert len(engine._missed) == 1
    assert [p.suffix for p in tmp_path.rglob("*") if p.is_file()] == [".md"]
    finish(engine)
    assert transcript(engine) == ["[00:00:00] text 5", "[00:00:01] (not transcribed, 2 s)"]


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


def test_speech_detection_that_breaks_saves_all_sound_that_is_left(record, monkeypatch):
    engine = record([*speech(), *quiet(), *speech(40)])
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

    heard = []
    transcribe = engine.whisper.transcribe

    def listen(audio, prompt=None, partial=False):
        if not partial:
            heard.append(audio.size / SAMPLE_RATE)
        return transcribe(audio, prompt, partial)

    engine.whisper.transcribe = listen
    monkeypatch.setattr(RecordingEngine, "_segmenter", segmenter)
    engine.start()
    failed_with(engine, "internal")
    assert transcript(engine) == ["[00:00:00] one.", "[00:00:01] two.", "[00:00:26] three."]
    assert heard[1] == 25.0 and sum(heard[1:]) == pytest.approx(40.3, abs=0.1)


def test_no_preview_once_it_has_been_stopped(record):
    engine = record(speech())
    engine._begin_recording()
    engine._transcriber = engine.whisper
    engine._seg = engine._segmenter()
    engine._feed = lambda: (engine._audio.frames.clear(), engine.stop())
    engine._maybe_partial = lambda: pytest.fail("a preview after stop()")
    engine._loop(None)
    engine._close_mic(engine._mic)


def test_a_mark_made_during_the_recording_is_kept(record):
    engine = record(SENTENCES)
    engine.start()
    until(lambda: lines(engine))
    path = engine.session_path
    path.write_text(path.read_text().replace("---\n", "---\nsensitive: true\n", 1))
    finish(engine)
    meta = split_front_matter(path.read_text())[0]
    assert meta["sensitive"] == "true" and meta["duration"]


def test_titles_lose_their_control_characters(record):
    engine = record(SENTENCES, meeting="A\x1b[2J\nB", participants="Ada\x07, Bo")
    engine.start()
    until(lambda: lines(engine))
    finish(engine)
    assert engine.config.meeting == "A[2J B" and engine.config.participants == "Ada, Bo"
    assert engine.whisper.vocabulary == "Meeting: A[2J B. Participants: Ada, Bo."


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
