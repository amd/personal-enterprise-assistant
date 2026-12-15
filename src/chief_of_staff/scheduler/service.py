# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""The background scheduler.

APScheduler's ``BackgroundScheduler`` rather than the async one, because the
job it runs is ``collect`` -- several minutes of blocking HTTP and SQLite. On
the event loop that would stall every request for the duration, including the
SSE stream that exists to report progress on the very run doing the stalling.

A cron trigger alone is not enough on a laptop. APScheduler fires jobs while
the process runs; a machine asleep at 7am simply does not have a 7am. Three
things cover that between them:

* ``misfire_grace_time`` lets a job that was due during a short suspend still
  fire when the process resumes, instead of being dropped as too late;
* ``coalesce`` collapses a weekend's worth of missed firings into one, because
  three catch-up runs in a row would fetch the same window three times;
* the wake check below, which is what actually handles a lid closed overnight
  -- the interval job notices the clock jumped and asks whether today's
  briefing is owed.

The wake check is an interval job rather than a Windows power-event
subscription on purpose: it needs no elevation, no pywin32 message pump, and
it also covers the case where the process was simply not running.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field

from apscheduler.schedulers.background import BackgroundScheduler
from apscheduler.triggers.cron import CronTrigger
from apscheduler.triggers.interval import IntervalTrigger

from ..config import Settings, get_settings
from ..events import emit
from ..storage.db import get_connection
from ..time_utils import local_now
from .jobs import (
    REASON_FIRST_SYNC_PENDING,
    TRIGGER_CATCH_UP,
    TRIGGER_INDEX,
    TRIGGER_SCHEDULE,
    TRIGGER_TASK_REFRESH,
    SyncOutcome,
    catch_up,
    first_sync_started,
    run_sync,
)

# A job due while the machine slept is still worth running when it wakes.
# An hour is long enough for a lunchtime suspend and short enough that a
# briefing does not arrive at four in the afternoon claiming to be the morning.
MISFIRE_GRACE_S = 3600

# How often to ask "did we miss the briefing?". Cheap: one MAX() over `runs`.
WAKE_CHECK_MINUTES = 10


@dataclass
class Scheduler:
    """Owns the background jobs for one running service."""

    settings: Settings = field(default_factory=get_settings)
    _scheduler: BackgroundScheduler | None = field(default=None, init=False)

    def start(self, *, catch_up_now: bool = True) -> None:
        scheduler = BackgroundScheduler(timezone=self.settings.timezone)
        scheduler.add_job(
            self._morning,
            CronTrigger(hour=self.settings.briefing_hour, minute=0, timezone=scheduler.timezone),
            id="morning-briefing",
            replace_existing=True,
            coalesce=True,
            max_instances=1,
            misfire_grace_time=MISFIRE_GRACE_S,
        )
        scheduler.add_job(
            self._wake_check,
            IntervalTrigger(minutes=WAKE_CHECK_MINUTES),
            id="wake-check",
            replace_existing=True,
            coalesce=True,
            max_instances=1,
        )
        # Opt-in, because it spends battery, network and model time on a
        # cadence nobody asked for. Off by default the index still keeps
        # itself current -- every sync tops it up -- just at the rate syncs
        # happen rather than faster than that.
        if self.settings.index_refresh_minutes > 0:
            scheduler.add_job(
                self._refresh_index,
                IntervalTrigger(minutes=self.settings.index_refresh_minutes),
                id="index-refresh",
                replace_existing=True,
                # Collapse a backlog: this job is idempotent and its whole
                # point is "make the index current", which one run does.
                coalesce=True,
                max_instances=1,
            )
        # On by default (unlike index-refresh above): a new task should not
        # sit invisible until tomorrow's 7am sync just because extraction only
        # ever ran there. Classify/extract run on the local model and
        # rank-refine is one short cloud call over at most 20 tasks, so the
        # cost of this is not the reason index-refresh stays opt-in -- set to
        # 0 to turn it off the same way.
        if self.settings.task_refresh_minutes > 0:
            scheduler.add_job(
                self._refresh_tasks,
                IntervalTrigger(minutes=self.settings.task_refresh_minutes),
                id="task-refresh",
                replace_existing=True,
                coalesce=True,
                max_instances=1,
            )
        scheduler.start()
        self._scheduler = scheduler
        emit(
            "scheduler.started",
            briefing_hour=self.settings.briefing_hour,
            timezone=self.settings.timezone,
        )
        if catch_up_now:
            # Startup is the most likely moment to be behind: the machine was
            # off, or the app was not running, at whatever hour was scheduled.
            #
            # Scheduled for "now" rather than called, because `start()` runs
            # inside the FastAPI lifespan and uvicorn binds the port only once
            # lifespan has yielded. Calling it here puts a full `collect` --
            # the several minutes of blocking HTTP and SQLite this module's
            # docstring picks `BackgroundScheduler` to keep off the event loop
            # -- in front of the socket. Measured on a first run against an
            # empty database: `cos serve` alive for over three minutes with
            # zero listeners on its port, while the desktop app showed
            # ERR_CONNECTION_REFUSED on every request. `is_briefing_due` is
            # true whenever `briefings` is empty and the hour has passed, so
            # this is the *normal* first start, not an edge case.
            #
            # It also stops a failing catch-up from killing the server. That is
            # not the same as swallowing a scheduler failure, which
            # `tests/test_api_security.py` requires stay fatal: the cron job is
            # registered and `scheduler.start()` has already returned above, so
            # the 7am briefing is live either way. What is no longer fatal is a
            # best-effort replay of a *missed* run -- which is how a missing
            # table in a fresh database took the whole API down with it.
            scheduler.add_job(
                self._wake_check,
                id="startup-catch-up",
                next_run_time=local_now(self.settings.timezone),
                max_instances=1,
            )

    def stop(self) -> None:
        if self._scheduler is not None:
            self._scheduler.shutdown(wait=False)
            self._scheduler = None
            emit("scheduler.stopped")

    @property
    def running(self) -> bool:
        return self._scheduler is not None and self._scheduler.running

    def next_run(self) -> str:
        if self._scheduler is None:
            return ""
        job = self._scheduler.get_job("morning-briefing")
        return str(job.next_run_time) if job and job.next_run_time else ""

    # -- jobs -------------------------------------------------------------
    #
    # Every job asks `first_sync_started` before it runs anything. On a fresh
    # install the first sync is the user's to start (`POST /sync`, `cos
    # sync`); until then each firing is skipped with one event, not an error,
    # and scheduled syncing begins on the first firing after they do.

    def _pending(self, trigger: str) -> SyncOutcome | None:
        self.settings.ensure_dirs()
        if first_sync_started(get_connection(self.settings.db_path)):
            return None
        emit("sync.skipped", trigger=trigger, reason=REASON_FIRST_SYNC_PENDING)
        return SyncOutcome(
            ran=False,
            trigger=trigger,
            reason="Waiting for the first sync to be started by the user.",
        )

    def _morning(self) -> SyncOutcome:
        if (skipped := self._pending(TRIGGER_SCHEDULE)) is not None:
            return skipped
        return run_sync(trigger=TRIGGER_SCHEDULE, settings=self.settings)

    def _wake_check(self) -> SyncOutcome:
        if (skipped := self._pending(TRIGGER_CATCH_UP)) is not None:
            return skipped
        return catch_up(self.settings)

    def _refresh_index(self) -> SyncOutcome:
        """Fetch and index, without producing a briefing.

        ``extract=False`` is the whole distinction: this keeps the store and
        the index current, and deliberately does not extract tasks, rank them
        or write a narrative. A briefing is a thing the user reads once a day;
        an index is a thing that should never be out of date. Running the
        model stages on this cadence would also spend cloud tokens hourly to
        produce a briefing nobody asked for.
        """
        if (skipped := self._pending(TRIGGER_INDEX)) is not None:
            return skipped
        return run_sync(trigger=TRIGGER_INDEX, extract=False, settings=self.settings)

    def _refresh_tasks(self) -> SyncOutcome:
        """Fetch, classify and extract, without producing a briefing.

        ``narrate=False`` is the whole distinction from the morning run: a
        task should get created and prioritized promptly -- a review request
        waiting on you at 9am should not sit invisible until tomorrow's 7am
        sync, which is the only place extraction used to run -- but the one
        daily narrative is not something a run every thirty minutes should
        silently rewrite under the user.
        """
        if (skipped := self._pending(TRIGGER_TASK_REFRESH)) is not None:
            return skipped
        return run_sync(trigger=TRIGGER_TASK_REFRESH, narrate=False, settings=self.settings)


def build_scheduler(settings: Settings | None = None) -> Scheduler:
    return Scheduler(settings=settings or get_settings())


# Exposed so a test can drive the jobs without a live scheduler.
JOBS: dict[str, Callable[[Scheduler], SyncOutcome]] = {
    "morning-briefing": lambda s: s._morning(),
    "wake-check": lambda s: s._wake_check(),
    "index-refresh": lambda s: s._refresh_index(),
    "task-refresh": lambda s: s._refresh_tasks(),
}
