# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Progress and an early refusal for the tiled route.

A LAS, LAZ or E57 file over the memory budget is processed in tiles. The time a run takes grows with the
number of tiles, which follows the area the scan covers, not its point count: 46.5 million points in 9
tiles took minutes, the same count over about 1,200 tiles did not finish in the job's 2-hour attempt
duration. The upstream detector gives no progress and no refusal, so this module adds both without
changing it:

* ``PlanHook`` wraps the upstream tile planner. When the plan is known it logs the tile count and refuses a
  plan that cannot finish even at the fastest rate ever seen (``FLOOR_SECONDS_PER_TILE``).
* ``TileGuard.tile_done`` is called by the VAMS backend after each tile. It logs progress at a bounded rate
  and, once enough tiles have been timed, projects the finish time and refuses a run that cannot finish.

The rule: the time the job has is the Batch attempt duration, which the deployment passes in the
``PCL_ATTEMPT_TIMEOUT_SECONDS`` variable of the job definition. Elapsed time counts from the start of the
entry point. The time left for tiles is the limit, less the time elapsed, less ``RESERVE_SECONDS`` for
post-processing, the sidecar and the report. Tile 1 is not timed (it carries the model warm-up). From tile
``MIN_TIMED_TILES + 1`` on, the rate is the mean time of the tiles finished after the first, and the run is
refused when ``rate * tiles_left`` exceeds the time left. The check repeats after every tile, so a run that
slows down is refused too. When the variable is absent or not a positive number, there is no limit to
compare with: progress is logged and no run is refused.
"""

import logging
import os
import time

from .errors import TilePlanTooLongError, tile_plan_too_long_message

logger = logging.getLogger("vams_pointcloud_labeling")

ATTEMPT_SECONDS_ENV = "PCL_ATTEMPT_TIMEOUT_SECONDS"

# Time kept for the steps after the last tile: post-processing, the sidecar, the attributes and the report.
RESERVE_SECONDS = 300.0
# The least time one tile is assumed to take when only the plan is known. The sparse scan that timed out
# (about 1,200 tiles, 7,200 s) needed more than 6 s per tile, so 1 s never refuses a run that could finish.
FLOOR_SECONDS_PER_TILE = 1.0
# Timed tiles needed before the finish time is projected (tile 1 is not counted).
MIN_TIMED_TILES = 5
# A plan of up to this many tiles logs one line per tile; a larger plan logs at most one line per interval.
EVERY_TILE_MAX_PLAN = 50
PROGRESS_INTERVAL_SECONDS = 60.0


def parse_limit_seconds(environ):
    """The job's attempt duration in seconds from the environment, or None when it is absent or unusable."""
    raw = (environ or {}).get(ATTEMPT_SECONDS_ENV)
    try:
        value = float(raw)
    except (TypeError, ValueError):
        return None
    return value if value > 0 and value < float("inf") else None


class TileGuard:
    """Counts tiles, logs progress and refuses a run that cannot finish in the time the job has."""

    def __init__(self, limit_seconds, input_name=None, clock=time.monotonic, started_at=None):
        self.limit_seconds = limit_seconds
        self.input_name = input_name
        self._clock = clock
        self._started = clock() if started_at is None else started_at
        self.planned = None
        self.done = 0
        self._after_first = None
        self._last_logged = None

    def elapsed(self):
        return self._clock() - self._started

    def plan_known(self, planned):
        """Log the tile count and refuse a plan that cannot finish even at the floor rate."""
        self.planned = int(planned)
        if self.limit_seconds is None:
            logger.info("Tile plan: %d tiles. The job's time limit is unknown, so no run is refused for its length.",
                        self.planned)
            return
        available = self._available()
        logger.info("Tile plan: %d tiles. The job has about %d s left for them.", self.planned, max(0, int(available)))
        needed = self.planned * FLOOR_SECONDS_PER_TILE
        if needed > available:
            raise TilePlanTooLongError(
                tile_plan_too_long_message(self.input_name, self.planned, needed, available, at_least=True),
                error_name="TilePlanTooLong")

    def tile_done(self):
        """Record one finished tile: log progress at a bounded rate, then check the projection."""
        now = self._clock()
        self.done += 1
        if self.done == 1:
            self._after_first = now
        self._log_progress(now)
        self._check_projection(now)

    def _available(self):
        return self.limit_seconds - self.elapsed() - RESERVE_SECONDS

    def _log_progress(self, now):
        planned = self.planned
        last = planned is not None and self.done >= planned
        every = planned is not None and planned <= EVERY_TILE_MAX_PLAN
        due = self._last_logged is None or now - self._last_logged >= PROGRESS_INTERVAL_SECONDS
        if every or last or due:
            self._last_logged = now
            shown = planned if planned is not None else "unknown"
            logger.info("Tile progress: %d of %s tiles done, %d s elapsed.", self.done, shown, int(self.elapsed()))

    def _check_projection(self, now):
        if self.limit_seconds is None or self.planned is None:
            return
        timed = self.done - 1
        if timed < MIN_TIMED_TILES:
            return
        left = self.planned - self.done
        if left <= 0:
            return
        rate = (now - self._after_first) / timed
        needed = rate * left
        available = self._available()
        if needed > available:
            logger.error(
                "Tile projection: %d tiles left at %.1f s each need about %d s, and the job has about %d s left.",
                left, rate, int(needed), max(0, int(available)))
            raise TilePlanTooLongError(
                tile_plan_too_long_message(self.input_name, self.planned, needed, available),
                error_name="TilePlanTooLong")


class PlanHook:
    """Context manager: wraps ``plan_tile_extents`` on the upstream streaming module for a run.

    The wrapper calls the upstream planner, passes its result on unchanged and tells the guard how many
    tiles it planned.
    """

    ATTRIBUTE = "plan_tile_extents"

    def __init__(self, streaming_module, guard):
        self._module = streaming_module
        self._guard = guard
        self._original = None

    def __enter__(self):
        from .errors import UPSTREAM_MESSAGE, UpstreamContractError

        original = getattr(self._module, self.ATTRIBUTE, None)
        if original is None:
            logger.error("The upstream streaming module has no %s; the pinned source changed.", self.ATTRIBUTE)
            raise UpstreamContractError(UPSTREAM_MESSAGE)
        self._original = original
        guard = self._guard

        def planned(*args, **kwargs):
            leaves = original(*args, **kwargs)
            guard.plan_known(len(leaves))
            return leaves

        setattr(self._module, self.ATTRIBUTE, planned)
        return self

    def __exit__(self, *exc):
        setattr(self._module, self.ATTRIBUTE, self._original)
        return False
