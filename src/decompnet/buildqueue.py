"""One queue for compiler runs, whoever asks (agents, the permuters, autopilot), and their priority.

Builds of different files run side by side, so many agents could start dozens of compilers at once and leave the
computer unusable. A run waits for its turn before its time limit starts."""

from __future__ import annotations

import contextlib
import os
import subprocess
import threading

from .hostenv import NO_WINDOW

_free = threading.Condition()
_running = 0
_limit = 0  # 0: no limit
_low_priority = False


def suggested_limit() -> int:
    return max(2, (os.cpu_count() or 4) // 2)


def configure(limit: int, low_priority: bool) -> None:
    global _limit, _low_priority
    with _free:
        _limit, _low_priority = limit, low_priority
        _free.notify_all()


def creation_flags() -> int:
    """For a compiler's (or ninja's) process. What a below-normal process starts is below normal too (Windows)."""
    return NO_WINDOW | (getattr(subprocess, "BELOW_NORMAL_PRIORITY_CLASS", 0) if _low_priority else 0)


@contextlib.contextmanager
def slot(check=None):
    """A turn to run. `check` is called while waiting, and may raise to give up (a cancelled job)."""
    global _running
    with _free:
        while _limit and _running >= _limit:
            if check:
                check()
            _free.wait(0.1)
        _running += 1
    try:
        yield
    finally:
        with _free:
            _running -= 1
            _free.notify()
