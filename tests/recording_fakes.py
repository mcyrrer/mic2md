"""A microphone, a Whisper and an Ollama that do as they are told. For the tests, and for
tests/ui/real_server.py. Nothing in src/ knows about them."""

import contextlib
import json
import queue
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import numpy as np

from mic2md.audio import FRAME_MS, FRAME_SAMPLES, SAMPLE_RATE
from mic2md.engine import RecordingConfig
from mic2md.server.recordings import RecordingDeps

_RNG = np.random.default_rng(0)
_LOUD = _RNG.normal(0, 0.1, FRAME_SAMPLES).astype(np.float32)
_QUIET = _RNG.normal(0, 0.0001, FRAME_SAMPLES).astype(np.float32)


def _count(seconds):
    return round(seconds * SAMPLE_RATE / FRAME_SAMPLES)


class Studio:
    """The microphone and Whisper of every recording made with ``deps()``.

    ``say`` makes a sentence that Whisper hears as ``text``. With ``live=True`` the microphone also
    sends silence at the pace of a real one."""

    def __init__(self, live=False):
        self.live = live
        self.texts = queue.Queue()  # of the sentences said, in order
        self.heard = []
        self.mic = None
        self.opened = 0
        self.loaded = threading.Event()  # set: the model loads at once
        self.loaded.set()
        self.opening = threading.Event()  # clear: the microphone doesn't open until it is set
        self.opening.set()
        self.listening = threading.Event()  # clear: Whisper is busy until it is set
        self.listening.set()
        self.load_error = self.mic_error = self.whisper_error = None
        self.devices = [(0, "Built-in", True), (2, "USB mic", False)]
        self.refreshed = []
        self.said = []  # to the terminal
        self.rescued = []
        self.vocabulary = ""

    def deps(self, **config):
        """``model_path=None``: the server gets the model, as it does for a user."""
        fake = {"threshold": 0.01, "model_name": "fake", "model_path": Path("fake")}
        config = RecordingConfig(**{**fake, **config})
        return RecordingDeps(
            config=config,
            transcriber_factory=self._load,
            mic_factory=lambda device: _Mic(self, device),
            list_devices=self._list,
            say=self.said.append,
            rescue=lambda session_id, lines: self.rescued.extend(lines),
        )

    def _list(self, refresh=False):
        self.refreshed.append(refresh)
        if self.devices is None:
            raise OSError("PortAudio library not found in /usr/lib/secret")
        return self.devices

    def _load(self, config):
        self.config = config
        self.loaded.wait(20)
        if self.load_error:
            raise self.load_error
        return _Whisper(self)

    # What happens in the room

    def speak(self, text, seconds=1.0):
        """Begin a sentence; it goes on until ``pause``."""
        self.texts.put(text)
        self.mic.send([_LOUD] * _count(seconds))
        self.mic.speaking = True

    def pause(self, seconds=0.9):
        self.mic.speaking = False
        self.mic.send([_QUIET] * _count(seconds))

    def say(self, text):
        self.speak(text)
        self.pause()

    def unplug(self):
        self.mic.active = False


class _Mic:
    def __init__(self, studio, device):
        self.studio, self.device = studio, device
        self.frames = queue.Queue()
        self.active = True
        self.speaking = False
        self.closed = threading.Event()

    def send(self, frames):
        for frame in frames:
            self.frames.put(frame)

    def _hiss(self):
        while not self.closed.wait(FRAME_MS / 1000):
            if self.active:
                self.frames.put(_LOUD if self.speaking else _QUIET)

    def __enter__(self):
        self.studio.opening.wait(20)
        if self.studio.mic_error:
            raise self.studio.mic_error
        self.studio.mic = self
        self.studio.opened += 1
        if self.studio.live:
            threading.Thread(target=self._hiss, daemon=True).start()
        return self

    def __exit__(self, *exc):
        self.closed.set()


class _Whisper:
    def __init__(self, studio):
        self.studio = studio
        self.vocabulary = ""
        self.last_uncertain = set()

    def transcribe(self, audio, prompt=None, partial=False):
        if partial:
            with contextlib.suppress(IndexError):
                return " ".join(self.studio.texts.queue[0].split()[:3])
            return ""
        self.studio.listening.wait(20)
        if self.studio.whisper_error:
            raise self.studio.whisper_error
        text = self.studio.texts.get_nowait()
        self.studio.heard.append(text)
        self.last_uncertain = {"maybe"}
        return text

    def close(self):
        self.studio.vocabulary = self.vocabulary


class FakeOllama:
    """An Ollama server on a free port, with the model ``fake``."""

    def __init__(self):
        self.mode = "ok"  # or "fail", or "hang": the answer never ends
        self.remote_host = ""  # set: the model is a cloud model under another name
        self.prompts, self.systems = [], []
        self.context = 16_384  # tokens; a longer text comes in parts
        fake = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def _json(self, status, data):
                body = json.dumps(data).encode()
                self.send_response(status)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self):
                model = {"name": "fake:latest"}
                if fake.remote_host:
                    model["remote_host"] = fake.remote_host
                self._json(200, {"models": [model]})

            def do_POST(self):
                sent = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                if self.path == "/api/show":
                    size = {"general.architecture": "x", "x.context_length": fake.context}
                    return self._json(200, {"model_info": size})
                system, prompt = (m["content"] for m in sent["messages"])
                fake.systems.append(system)
                fake.prompts.append(prompt)
                if fake.mode == "fail":
                    return self._json(500, {"error": f"secret detail: {prompt}"})
                self.send_response(200)
                self.end_headers()
                with contextlib.suppress(OSError):
                    for token in fake.answer(system):
                        chunk = json.dumps({"message": {"content": token}}) + "\n"
                        self.wfile.write(chunk.encode())
                        self.wfile.flush()
                    end = time.monotonic() + 20
                    while fake.mode == "hang" and time.monotonic() < end:
                        time.sleep(0.02)
                    self.wfile.write(b'{"done": true}\n')

        self._server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self._server.daemon_threads = True
        self.url = f"http://127.0.0.1:{self._server.server_port}"
        threading.Thread(target=self._server.serve_forever, args=(0.02,), daemon=True).start()

    @staticmethod
    def answer(system):
        if system.startswith("You pick tags"):
            return ["budget, ", "planning"]
        if system.startswith("You read the transcript"):
            return ['{"actions": [{"text": "Call Bo", "owner": "Anna"}], ', '"decisions": []}']
        if system.startswith("You are an editor"):
            return ["# Polished\n\n", "The polished ", "text."]
        return ["## Summary\n\n", "- The summary."]

    def close(self):
        self.mode = "ok"
        self._server.shutdown()
        self._server.server_close()
