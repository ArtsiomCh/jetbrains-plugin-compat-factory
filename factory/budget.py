"""The CI job's time: GitHub kills a job at its timeout-minutes, and with it the runner's commits, so the
factory doesn't start a phase it can't finish and parks the work instead (nodes: out_of_time, routes:
pause). The workflow's first step sets FACTORY_JOB_DEADLINE; unset (local runs), nothing is limited."""
from __future__ import annotations

import os
import time

DEADLINE_ENV = "FACTORY_JOB_DEADLINE"
# What must be left after a phase. PUBLISH: push, PR, label, the notify step and the artifact upload.
PUBLISH = 10 * 60
VERIFY = 15 * 60   # a later verify took 2-12 min (2026-11-29); the first one, 10
# The review round: its reviewers run in parallel, each with this timeout (agents.REVIEW_TIMEOUT). Only
# attempts before the round leave room for it; the answer and the repairs after it don't.
REVIEW = 30 * 60
MIN_ATTEMPT = 25 * 60  # less isn't worth starting: attempts took 12-16 min (2026-11-28/29), some longer
MIN_VERIFY = 5 * 60


def left() -> float | None:
    """Seconds until the deadline; None without one."""
    value = os.environ.get(DEADLINE_ENV, "")
    return float(value) - time.time() if value.isdigit() else None


def enough(seconds: float) -> bool:
    remaining = left()
    return remaining is None or remaining >= seconds


def cap(timeout: int, reserve: int) -> int:
    """A phase's timeout, leaving `reserve` for what follows it."""
    remaining = left()
    return timeout if remaining is None else int(max(0, min(timeout, remaining - reserve)))


REASON = "the job ran out of time (GitHub's 6-hour cap)"
