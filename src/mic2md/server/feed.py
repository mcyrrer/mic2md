"""The events of a recording, from the thread that makes them to any number of browsers."""

from __future__ import annotations

import asyncio
import contextlib
import threading
import time
from collections import deque
from collections.abc import AsyncGenerator, Callable, Iterator

from pydantic import BaseModel

HEARTBEAT_S = 15.0


class Feed:
    """Keeps the latest events, for listeners to fetch at their own pace.

    Change the state that the snapshot is made of and publish the event under one ``lock``: then a
    snapshot has exactly the events up to its id. Publishing never waits for a listener, and a
    slow one costs no memory: it reads from the same list, and starts over from a snapshot when
    what it missed is gone.
    """

    def __init__(self, size: int = 2000) -> None:
        self.lock = threading.RLock()
        self._size = size
        self._events: deque[tuple[int, str, str]] = deque()  # (id, name, JSON)
        # Ids go on from the time, so one from before a restart is never taken for one of ours.
        self._last = time.time_ns() // 1_000_000
        self._before = self._last  # every event after this id is in _events
        # What only the latest value matters of: name → (version, JSON).
        self._latest: dict[str, tuple[int, str]] = {}
        self._version = 0
        self._listeners: set[_Listener] = set()

    def publish(self, name: str, data: BaseModel) -> None:
        """An event that every listener gets."""
        with self.lock:
            self._last += 1
            self._events.append((self._last, name, data.model_dump_json()))
            while len(self._events) > self._size:
                self._before = self._events.popleft()[0]
            self._latest.pop(name, None)  # older than this event
            self._wake()

    def publish_latest(self, name: str, data: BaseModel) -> None:
        """An event that replaces the previous one of that name, for those who didn't get it yet."""
        with self.lock:
            self._version += 1
            self._latest[name] = (self._version, data.model_dump_json())
            self._wake()

    def drop(self, name: str) -> None:
        """Forget the latest value of ``name``: it is no longer true."""
        with self.lock:
            self._latest.pop(name, None)

    def restart(self) -> None:
        """Another recording begins: everyone starts over from a snapshot."""
        with self.lock:
            self._last += 1
            self._before = self._last
            self._events.clear()
            self._latest.clear()
            self._wake()

    def _wake(self) -> None:
        for listener in self._listeners:
            listener.wake()

    def _take(
        self, listener: _Listener, snapshot: Callable[[], BaseModel]
    ) -> list[tuple[int, str, str | BaseModel]]:
        """What the listener hasn't had yet, as (id, name, data)."""
        with self.lock:
            listener.news.clear()
            found: list[tuple[int, str, str | BaseModel]] = []
            if listener.last is None or not self._before <= listener.last <= self._last:
                found.append((self._last, "snapshot", snapshot()))
            else:
                missed = self._last - listener.last  # ids have no gaps after _before
                found += list(self._events)[len(self._events) - missed :]
                found += [
                    (self._last, name, data)
                    for name, (version, data) in sorted(self._latest.items(), key=lambda x: x[1][0])
                    if version > listener.version
                ]
            listener.last, listener.version = self._last, self._version
            return found

    @contextlib.contextmanager
    def _listening(self, last_id: int | None) -> Iterator[_Listener]:
        with self.lock:
            listener = _Listener(last_id)
            self._listeners.add(listener)
        try:
            yield listener
        finally:
            with self.lock:
                self._listeners.discard(listener)

    async def stream(
        self,
        snapshot: Callable[[], BaseModel],
        last_id: int | None = None,
        heartbeat: float = HEARTBEAT_S,
    ) -> AsyncGenerator[str, None]:
        """Server-sent events: a snapshot, or what came after ``last_id``, and then what happens."""
        with self._listening(last_id) as listener:
            yield "retry: 1000\n\n"
            while True:
                for number, name, data in self._take(listener, snapshot):
                    text = data if isinstance(data, str) else data.model_dump_json()
                    yield f"id: {number}\nevent: {name}\ndata: {text}\n\n"
                try:
                    async with asyncio.timeout(heartbeat):
                        await listener.news.wait()
                except TimeoutError:
                    yield ":\n\n"


class _Listener:
    """Belongs to an event loop; ``wake`` can be called in any thread, under the feed's lock."""

    def __init__(self, last_id: int | None) -> None:
        self.last = last_id
        self.version = 0
        self.news = asyncio.Event()
        self._loop = asyncio.get_running_loop()
        self._waking = False

    def wake(self) -> None:
        if not self._waking:
            self._waking = True
            with contextlib.suppress(RuntimeError):  # the loop has closed
                self._loop.call_soon_threadsafe(self._woken)

    def _woken(self) -> None:
        self._waking = False
        self.news.set()


def parse_id(value: str | None) -> int | None:
    """``Last-Event-ID``; None if it isn't one of ours."""
    return int(value) if value and len(value) < 20 and value.isascii() and value.isdigit() else None
