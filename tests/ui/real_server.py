"""The real server and the real UI, with a microphone, a Whisper and an Ollama that do as they are
told. For real.test.js and tests/test_recordings.py; ``mic2md`` itself can't start this.

    python tests/ui/real_server.py --demo     # click around; it says something now and then

Without --demo it reads one JSON command per line on stdin and answers each with a line on stdout:
{"do": "say", "text": "Hello."}. The first line it writes is {"url", "login", "output_dir", "key"}.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import tempfile
import threading
import time
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from recording_fakes import FakeOllama, Studio  # noqa: E402

from mic2md import settings  # noqa: E402
from mic2md.meetings import Meeting  # noqa: E402
from mic2md.preferences import Fixed  # noqa: E402
from mic2md.server import app as server  # noqa: E402
from mic2md.server.auth import Auth  # noqa: E402
from mic2md.server.preferences import LiveSettings  # noqa: E402

DEMO = [
    "Then we can start. The first point is the plan for the release.",
    "Erik is done with the fix, and maybe it is tested.",
    "Good, then we send it to the pilot customers on Monday.",
]


def answer(line: dict[str, Any], studio: Studio, ollama: FakeOllama, auth: Auth) -> Any:
    match line["do"]:
        case "say" | "speak":
            getattr(studio, line["do"])(line["text"])
        case "pause":
            studio.pause()
        case "unplug":  # {"gone": true}: it can't be opened again either
            studio.mic_error = OSError("gone") if line.get("gone") else None
            studio.unplug()
        case "loaded" | "listening":  # {"on": false}: takes until it is on again
            event = getattr(studio, line["do"])
            (event.set if line["on"] else event.clear)()
        case "whisper":  # {"broken": true}: fails on every sentence
            studio.whisper_error = RuntimeError("broken") if line["broken"] else None
        case "ollama":  # {"mode": "fail"} or {"remote_host": "ollama.com"}
            for key in ("mode", "remote_host"):
                setattr(ollama, key, line.get(key, getattr(ollama, key)))
        case "prompts":
            return ollama.prompts
        case "login":
            return auth.new_code()
        case other:
            raise ValueError(f"Unknown command: {other}")
    return None


def obey(*fakes: Any) -> None:
    for line in sys.stdin:
        print(json.dumps({"answer": answer(json.loads(line), *fakes)}), flush=True)


def talk(studio: Studio) -> None:
    n = 0
    while True:
        time.sleep(1)
        if studio.mic is not None and not studio.mic.closed.is_set():
            studio.speak(DEMO[n % len(DEMO)])
            time.sleep(2)
            studio.pause()
            n += 1


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--demo", action="store_true", help="say something now and then")
    parser.add_argument("--output-dir", type=Path)
    args = parser.parse_args()
    folder = Path(tempfile.mkdtemp(prefix="mic2md-real-"))
    os.environ["MIC2MD_CONFIG_DIR"] = str(folder / "config")  # never the real lock and key
    os.environ["MIC2MD_CACHE_DIR"] = str(folder / "cache")
    output_dir = args.output_dir or folder / "out"
    output_dir.mkdir(exist_ok=True)

    studio, ollama, auth = Studio(live=True), FakeOllama(), Auth(settings.api_key())
    recording = studio.deps()
    recording.say = lambda message: print(message, file=sys.stderr, flush=True)
    now = datetime.now().replace(microsecond=0)
    meeting = Meeting("Planning 2.4", ["Anna Berg", "Lund, Erik"], now, now + timedelta(hours=1))
    sock = server.bind(0)
    port = sock.getsockname()[1]
    # As if these were given as options; the rest is read from settings.json.
    fixed = {"ollama_url": ollama.url, "llm_model_ollama": "fake", "threshold": 0.01}
    deps = server.Deps(
        auth,
        recording=recording,
        find_meetings=lambda: [meeting],
        settings=LiveSettings({name: Fixed(value, "flag") for name, value in fixed.items()}),
        new_key=settings.rotate_key,
    )
    web_app = server.create_app(output_dir, port=port, deps=deps)
    url = f"http://127.0.0.1:{port}"
    login = f"{url}/login?code={auth.new_code(300)}"
    hello = {"url": url, "login": login, "output_dir": str(output_dir), "key": auth.key}
    hello["config_dir"] = os.environ["MIC2MD_CONFIG_DIR"]
    print(login if args.demo else json.dumps(hello), flush=True)
    if args.demo:
        threading.Thread(target=talk, args=(studio,), daemon=True).start()
    else:
        threading.Thread(target=obey, args=(studio, ollama, auth), daemon=True).start()
    try:
        server.make_server(web_app).run(sockets=[sock])
    except KeyboardInterrupt:
        print("stopped", file=sys.stderr, flush=True)


if __name__ == "__main__":
    main()
