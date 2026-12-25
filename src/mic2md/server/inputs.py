"""What the recording form is filled in with: microphones and the calendar."""

from __future__ import annotations

import asyncio
import contextlib
import logging
import threading
from collections.abc import Callable

from fastapi import APIRouter

from mic2md.meetings import CalendarError, Meeting
from mic2md.server.errors import public_text
from mic2md.server.lifecycle import Lifecycle
from mic2md.server.schemas import Calendar, CalendarEvent, DeviceList

# Longer than meetings.ACCESS_TIMEOUT_S: the first time, macOS asks whether we may.
CALENDAR_WAIT_S = 35.0
log = logging.getLogger("mic2md.server")


class CalendarLookup:
    """One look at a time, in a thread of its own, however many ask and however long it takes."""

    def __init__(self, find: Callable[[], list[Meeting]], wait: float = CALENDAR_WAIT_S) -> None:
        self._find, self._wait = find, wait
        self._running: asyncio.Future[Calendar] | None = None

    def _look(self) -> Calendar:
        try:
            return Calendar(items=[_event(m) for m in self._find()], error=None)
        except CalendarError as e:
            return Calendar(items=[], error=public_text(str(e)))
        except Exception as e:
            log.error("The calendar could not be read (%s)", type(e).__name__)
            return Calendar(items=[], error="The calendar could not be read.")

    async def get(self, stopping: Callable[[], bool]) -> Calendar:
        loop = asyncio.get_running_loop()
        if self._running is None:
            found = self._running = loop.create_future()

            def done(calendar: Calendar) -> None:
                self._running = None
                found.set_result(calendar)

            def run() -> None:
                calendar = self._look()
                with contextlib.suppress(RuntimeError):  # the server has stopped
                    loop.call_soon_threadsafe(done, calendar)

            threading.Thread(target=run, name="mic2md-calendar", daemon=True).start()
        running, end = self._running, loop.time() + self._wait
        while loop.time() < end and not stopping():
            if (await asyncio.wait({running}, timeout=min(0.25, self._wait)))[0]:
                return running.result()
        return Calendar(items=[], error="The calendar didn't answer in time.")


def _event(meeting: Meeting) -> CalendarEvent:
    return CalendarEvent(
        title=meeting.title,
        participants=meeting.participants,
        start=meeting.start.astimezone().isoformat() if meeting.start else None,
        end=meeting.end.astimezone().isoformat() if meeting.end else None,
    )


def create_router(
    devices: Callable[[], DeviceList], calendar: CalendarLookup, lifecycle: Lifecycle
) -> APIRouter:
    router = APIRouter(prefix="/api")

    @router.get("/devices")
    def list_devices() -> DeviceList:
        """The microphones. An `id` is only meant for `POST /api/recordings`."""
        return devices()

    @router.get("/calendar/current")
    async def current_events() -> Calendar:
        """Meetings in progress or about to start, the one that starts last first. `error` says why
        the calendar can't be read."""
        return await calendar.get(lambda: lifecycle.stopping)

    return router
