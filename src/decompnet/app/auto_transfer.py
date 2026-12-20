"""The same game on another platform: each new match there is tried here by itself. No AI tokens.

A sweep tries every open function whose counterpart (app/crossref.py) is matched, one at a time, as app/transfer.py
drafts it: a catch-up over what matched before, then again whenever something new matches. What was tried as it is now
isn't tried again, also after a restart.
"""

from __future__ import annotations

import collections
import hashlib
import json
import logging
import threading
import time
from pathlib import Path

from ..network import NetworkError
from . import crossref, transfer

log = logging.getLogger("decompdecomp")
CHECK_SECONDS = 60
START_DELAY = 30  # let the app come up and helpers claim first
ALIKE_PAUSE = 1.0
ALIKE_AT_ONCE = 200  # matches looked at a turn, so new matches on other platforms don't wait for the whole catch-up
AGENT = "autopilot"
ROM_AGENT = "cross-platform"  # its own name: a ROM judge allows one claim an agent, and autopilot holds several


class AutoTransfer:
    def __init__(self, net, settings, tried: Path):
        self.net, self.settings, self.path = net, settings, tried
        self.swept: int | None = None  # how many functions were matched when the last sweep began
        try:
            self.tried = set(json.loads(tried.read_text(encoding="utf-8")))
        except (OSError, ValueError):
            self.tried = set()

    def on(self) -> bool:
        return bool(self.settings.data.get("auto_cross_platform", True))

    def start(self) -> None:
        threading.Thread(target=self._loop, daemon=True, name="auto-transfer").start()

    def _loop(self) -> None:
        time.sleep(START_DELAY)
        while True:
            try:
                self.step()
                self.step_alike()
            except Exception:  # never ends with one bad project or a busy database
                log.exception("automatic cross-platform tries")
            time.sleep(CHECK_SECONDS)

    def step(self) -> None:
        if not self.on():
            self.swept = None
            return
        matched = self.net.store.one("SELECT COUNT(*) AS n FROM functions WHERE status='matched'")["n"]
        matched = (matched, json.dumps(self.net.linked_projects(), sort_keys=True))
        if matched == self.swept:
            return
        self.swept = matched
        projects = [p for p in self.net.store.all("SELECT * FROM projects") if crossref._platform(p) in crossref._EXTRACT]
        if len({crossref._platform(p) for p in projects}) < 2:
            return
        for proj in projects:
            found = tried = 0
            for fn in transfer.candidates(self.net, proj):
                if not self.on():
                    return
                got = self.try_one(proj, fn["id"])
                tried += got is not None
                found += got == "match"
            if tried:
                log.info("cross-platform tries on %s: %d functions, %d matched", proj["slug"], tried, found)

    def on_alike(self) -> bool:
        return bool(self.settings.data.get("auto_lookalike", True))

    def step_alike(self) -> None:
        """Each match not looked at yet (all of them the first time): its open look-alikes get its C, once."""
        if not self.on_alike():
            return
        rows = self.net.store.all("SELECT * FROM functions WHERE status='matched' ORDER BY matched_at DESC, id")
        new = [r for r in rows if f"m:{r['id']}" not in self.tried]
        projects = {p["id"]: p for p in self.net.store.all("SELECT * FROM projects")}
        found = collections.Counter()
        for n, row in enumerate(new[:ALIKE_AT_ONCE]):
            if not self.on_alike():
                break
            proj = projects.get(row["project_id"])
            time.sleep(ALIKE_PAUSE)  # (a catch-up over thousands mustn't crowd out the agents' requests)
            try:
                for other, _sim in transfer.alike(self.net.forks, proj, row, matched=False, top=15) if proj else []:
                    got = self.try_one(proj, other["id"], transfer.lookalikes)
                    found[proj["slug"]] += got == "match"
            except Exception:  # a project that can't be read now doesn't stop the others
                log.debug("look-alikes of %s not tried", row["name"], exc_info=True)
            self.tried.add(f"m:{row['id']}")
            if n % 20 == 19:
                self._keep()
        if new:
            self._keep()
            if +found:
                log.info("look-alike tries: matched %s", dict(+found))

    def _keep(self) -> None:
        self.path.write_text(json.dumps(sorted(self.tried)), encoding="utf-8")

    def try_one(self, proj, fid: int, make=None) -> str | None:
        """One function's drafts, judged: "match", another outcome, or None when there was nothing new to try."""
        fn = self.net.store.one("SELECT * FROM functions WHERE id=?", fid)
        if fn is None or fn["status"] != "open" or \
                self.net.store.one("SELECT 1 FROM claims WHERE function_id=? AND expires_at>?", fid, time.time()):
            return None
        drafts = (make or transfer.drafts)(self.net.forks, proj, fn)
        if not drafts:
            return None
        rom = not self.net.fork_slug(proj["slug"])
        # ("r2": ROM tries marked before this were mostly never made, refused over another claim)
        mark = f"{'r2:' if rom else ''}{fid}:{hashlib.sha1(repr(drafts).encode()).hexdigest()[:16]}"
        if mark in self.tried:
            return None
        agent, _ = self.net.local_agent(ROM_AGENT if rom else AGENT)
        try:
            if not rom:
                got = self.net.forks.autopilot_one(agent, proj, fid, only=lambda *_: drafts)
            else:  # a ROM project judges a whole source: the declarations go before the definition
                got = "far"
                for prelude, code in drafts:
                    if self.net.attempt(agent, fn["name"], f"{prelude}\n{code}".strip(), proj["slug"])["matched"]:
                        got = "match"
                        break
        except (NetworkError, OSError) as e:
            log.info("cross-platform try: %s not tried: %s", fn["name"], str(e)[:300])
            got = "skip" if "claim" in str(e) else "fail"  # (claimed: another time)
        finally:
            if rom:  # judging claimed it: give it back, or nobody else gets it for half an hour
                with self.net.store.tx() as db:
                    db.execute("DELETE FROM claims WHERE agent_id=?", (agent.id,))
        if got != "skip":  # ("skip": claimed meanwhile, so another time)
            self.tried.add(mark)
            self.path.write_text(json.dumps(sorted(self.tried)), encoding="utf-8")
        return got
