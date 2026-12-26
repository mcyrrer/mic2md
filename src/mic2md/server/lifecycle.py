"""What happens when the server is told to stop, before it waits for open connections."""

from __future__ import annotations

import asyncio
import contextlib
import contextvars
import logging
import signal
import threading
from collections.abc import AsyncGenerator, Awaitable, Callable, Iterator
from typing import TypeVar

import uvicorn

T = TypeVar("T")
Hook = Callable[[], Awaitable[None]]
_END = object()
# For the request that is being answered: set when the key or cookie it came with stops working.
REVOKED: contextvars.ContextVar[asyncio.Event | None] = contextvars.ContextVar(
    "mic2md_revoked", default=None
)
log = logging.getLogger("mic2md.server")


class Lifecycle:
    """On the first Ctrl+C: ``stopping`` becomes true, the hooks run (streams are still open, so
    clients can follow along), then the streams end. A second Ctrl+C sets ``impatient`` and doesn't
    wait for the hooks, except the essential ones."""

    def __init__(self) -> None:
        self.stopping = False
        self.impatient = False
        self._start_hooks: list[Callable[[], None]] = []
        self._hooks: list[Hook] = []
        self._essential: list[Hook] = []
        self._streams_end = asyncio.Event()

    def on_start(self, hook: Callable[[], None]) -> None:
        """Run ``hook`` when the server starts, e.g. to start a thread. It must be quick."""
        self._start_hooks.append(hook)

    def start(self) -> None:
        for hook in self._start_hooks:
            try:
                hook()
            except Exception:  # the server works without it
                log.exception("Starting: a step failed")

    def on_stop(self, hook: Hook, *, essential: bool = False) -> None:
        """Run ``hook`` when the server stops. It runs in the event loop, so slow work belongs in a
        thread. ``essential``: the server never exits before it is done, e.g. saving a recording.
        """
        (self._essential if essential else self._hooks).append(hook)

    async def _run(self, hooks: list[Hook]) -> None:
        for hook in hooks:
            try:
                await hook()
            except Exception:  # the other hooks still have to run
                log.exception("Stopping: a step failed")

    async def stop(self, impatient: Callable[[], bool] = lambda: False) -> None:
        self.stopping = True
        others = asyncio.ensure_future(self._run(self._hooks))
        running = {others, asyncio.ensure_future(self._run(self._essential))}
        while running:
            running = (await asyncio.wait(running, timeout=0.1))[1]
            if impatient() and not self.impatient:
                self.impatient = True
                others.cancel()
        self._streams_end.set()

    async def stream(self, source: AsyncGenerator[T, None]) -> AsyncGenerator[T, None]:
        """``source`` for a ``StreamingResponse``, ending when the server stops or gets a new API
        key. Without this an open stream keeps the server from stopping."""
        revoked = REVOKED.get()
        ends = [self._streams_end, *([revoked] if revoked else [])]
        end = asyncio.ensure_future(_any(ends))
        item = None
        try:
            while True:
                item = asyncio.ensure_future(_next(source))
                await asyncio.wait({item, end}, return_when=asyncio.FIRST_COMPLETED)
                if not item.done() or (value := item.result()) is _END:
                    return
                yield value
        finally:
            end.cancel()
            if item is not None and not item.done():
                item.cancel()
                await asyncio.wait({item})
            await source.aclose()


async def _any(events: list[asyncio.Event]) -> None:
    waits = {asyncio.ensure_future(event.wait()) for event in events}
    try:
        await asyncio.wait(waits, return_when=asyncio.FIRST_COMPLETED)
    finally:
        for wait in waits:
            wait.cancel()


async def _next(source: AsyncGenerator[T, None]) -> T | object:
    return await anext(source, _END)


class Server(uvicorn.Server):
    """uvicorn, but with :class:`Lifecycle` between the signal and the wait for connections."""

    def __init__(self, config: uvicorn.Config, lifecycle: Lifecycle) -> None:
        super().__init__(config)
        self.lifecycle = lifecycle

    @contextlib.contextmanager
    def capture_signals(self) -> Iterator[None]:
        """Closing the terminal window (SIGHUP) stops the server like Ctrl+C does."""
        if (
            threading.current_thread() is not threading.main_thread()
            or signal.getsignal(signal.SIGHUP) is not signal.SIG_DFL  # e.g. nohup
        ):
            with super().capture_signals():
                yield
            return
        signal.signal(signal.SIGHUP, self.handle_exit)
        try:
            with super().capture_signals():
                yield
        finally:
            signal.signal(signal.SIGHUP, signal.SIG_DFL)

    def handle_exit(self, sig, frame) -> None:
        super().handle_exit(sig, frame)
        # uvicorn raises every signal again at the end; a second KeyboardInterrupt would come in
        # the middle of handling the first and print a traceback.
        del self._captured_signals[1:]

    async def startup(self, sockets=None) -> None:
        await super().startup(sockets)
        if self.started:
            self.lifecycle.start()

    async def shutdown(self, sockets=None) -> None:
        await self.lifecycle.stop(impatient=lambda: self.force_exit)
        await super().shutdown(sockets)
