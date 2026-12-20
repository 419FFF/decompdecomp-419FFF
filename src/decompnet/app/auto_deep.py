"""Deep permute what an agent just gave back: every function released (or dropped by a stopped helper, or whose claim
ran out) that is still unmatched and has scored C gets one deep search, the closest ones first. No AI tokens.

Releases are read from the project's events, from the moment the setting is on: the backlog is Deep Autopilot's job.
"""

from __future__ import annotations

import hashlib
import logging
import threading
import time
from concurrent.futures import ThreadPoolExecutor

from ..network import MACHINE_AGENTS, NetworkError
from . import deep_permuter

log = logging.getLogger("decompdecomp")
POLL_SECONDS = 10
RELEASED = ("release", "freed", "expired")


class _Stopped(Exception):
    """The setting was turned off."""


class AutoDeep:
    def __init__(self, net, settings):
        self.net, self.settings = net, settings
        self.last: int | None = None                    # the last event read; None while the setting is off
        self.waiting: set[tuple[int, str]] = set()      # (project id, function name) released, not searched yet
        self.running: dict[tuple[int, str], object] = {}
        self.searched: set[tuple[int, str]] = set()     # (function id, its C): not searched twice as it was
        self.pool = ThreadPoolExecutor(deep_permuter.EXTRA_THREADS, thread_name_prefix="auto-deep")

    def on(self) -> bool:
        return bool(self.settings.data.get("auto_deep_permute"))

    def start(self) -> None:
        threading.Thread(target=self._loop, daemon=True, name="auto-deep").start()

    def _loop(self) -> None:
        while True:
            try:
                self.step()
            except Exception:  # never ends with one bad project or a busy database
                log.exception("automatic deep permuter")
            time.sleep(POLL_SECONDS)

    def step(self) -> None:
        if not self.on():
            self.last = None
            self.waiting.clear()
            return
        if self.last is None:
            self.last = self.net.store.one("SELECT COALESCE(MAX(id), 0) AS n FROM events")["n"]
            return
        for event in self.net.store.all(
                "SELECT e.id, e.kind, e.detail, e.project_id, a.name AS agent FROM events e "
                "LEFT JOIN agents a ON a.id=e.agent_id WHERE e.id>? ORDER BY e.id", self.last):
            self.last = event["id"]
            # (the workers' own tries release too: searching those again would never end)
            if event["kind"] in RELEASED and event["project_id"] and event["detail"] \
                    and event["agent"] not in MACHINE_AGENTS:
                self.waiting.add((event["project_id"], event["detail"]))
        self.running = {key: run for key, run in self.running.items() if not run.done()}
        lanes = self._lanes()
        if len(self.running) < lanes and self.waiting:
            self._fill(lanes)

    def _lanes(self) -> int:
        return self.settings.data.get("deep_autopilot_parallel", deep_permuter.DEFAULT_AUTOPILOT_PARALLEL)

    def _fill(self, lanes: int) -> None:
        ready = []
        for key in list(self.waiting):
            if key in self.running:
                continue
            project_id, name = key
            project = self.net.store.one("SELECT slug FROM projects WHERE id=?", project_id)
            fn = self.net.store.one("SELECT * FROM functions WHERE project_id=? AND name=?", project_id, name)
            if project is None or fn is None or fn["status"] != "open" or not fn["best_source"] \
                    or fn["best_score"] is None:
                self.waiting.discard(key)  # matched since, gone, or nothing to search from
                continue
            mark = (fn["id"], hashlib.sha256(fn["best_source"].encode()).hexdigest())
            if mark in self.searched:
                self.waiting.discard(key)
                continue
            if self.net.store.one("SELECT 1 FROM claims WHERE function_id=? AND expires_at>?", fn["id"], time.time()):
                continue  # claimed again: after its next release
            ready.append((fn["best_score"] / max(1, fn["n_insns"] or 1), key, project["slug"], mark))
        for _, key, slug, mark in sorted(ready)[:max(0, lanes - len(self.running))]:
            self.waiting.discard(key)
            self.searched.add(mark)
            self.running[key] = self.pool.submit(self._search, slug, key[1], mark)

    def _search(self, slug: str, name: str, mark: tuple[int, str]) -> None:
        def check() -> None:
            if not self.on():
                raise _Stopped()

        def quiet(_line) -> None:
            check()

        quiet.check_cancel = check
        quiet.progress = lambda _values: None
        minutes = self.settings.data.get("deep_autopilot_minutes", deep_permuter.DEFAULT_AUTOPILOT_MINUTES)
        log.info("automatic deep permuter: searching %s (%s) for up to %s min", name, slug, minutes)
        try:
            extra = {"extra": True} if self._lanes() > deep_permuter.suggested_parallel() else {}
            result = deep_permuter.run(self.net, slug, name, minutes, deep_permuter.MAX_VARIANTS, quiet, **extra)
        except _Stopped:
            log.info("automatic deep permuter: stopped %s", name)
        except NetworkError as error:
            self.searched.discard(mark)  # (claimed again before it began, say): after its next release
            log.info("automatic deep permuter: %s not searched: %s", name, error)
        except Exception:
            log.exception("automatic deep permuter: %s failed", name)
        else:
            log.info("automatic deep permuter: %s: %s, %d tried%s", name, result["reason"], result["tested"],
                     ", MATCHED" if result["matched"] else "")
