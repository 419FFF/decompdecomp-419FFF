"""Agents' past attempts, judged again when what judges them changed. No AI tokens.

Every attempt's C is kept, with the score it got then. When a function's compiler changes, a compiler version is
installed, or decompdecomp's own rules do (RULES), right answers stay rejected: with the wrong compiler the right C
often scored worse than something else, so the best attempt alone doesn't hold them. In one day of such fixes, 105
functions of three games had been solved already, some for weeks.

A function's attempts are judged again once for each change, one at a time, smallest functions first. Only a match is
recorded. The permuters' variants and autopilot's drafts are left out: those are many, and made again by themselves.
"""

from __future__ import annotations

import hashlib
import json
import logging
import threading
import time
from pathlib import Path

from .. import consoles
from ..network import MACHINE_AGENTS, NetworkError
from ..project import compiler_for

log = logging.getLogger("decompdecomp")
# Raise it with a change to how compiled code is judged or built that can turn a miss into a match: a rule of an
# assembler (consoles/ps2/snas.py), what tells a function's compiler (prodg.tells), what counts as the same constant
RULES = 1
AGENT = "re-judge"
START_DELAY = 120  # let the app come up and helpers claim first
CHECK_SECONDS = 300
SLICE_SECONDS = 600  # one project's turn: the others get theirs, and it goes on where it was
PAUSE = 0.05  # between two compiles: agents' own come first
MOST = 60  # attempts of one function, the best and then the newest


class Rejudge:
    def __init__(self, net, settings, path: Path):
        self.net, self.settings, self.path = net, settings, path
        try:
            self.state: dict[str, dict] = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            self.state = {}

    def on(self) -> bool:
        return bool(self.settings.data.get("auto_rejudge", True))

    def start(self) -> None:
        threading.Thread(target=self._loop, daemon=True, name="rejudge").start()

    def _loop(self) -> None:
        time.sleep(START_DELAY)
        while True:
            for proj in self.net.store.all("SELECT * FROM projects") if self.on() else ():
                try:
                    if found := self.step(proj):
                        log.info("past attempts on %s: %d functions matched", proj["slug"], found)
                except Exception:  # never ends with one bad project or a busy database
                    log.exception("judging past attempts of %s again", proj["slug"])
            time.sleep(CHECK_SECONDS)

    def step(self, proj, seconds: float = SLICE_SECONDS) -> int:
        """One project's turn; how many functions matched."""
        slug = proj["slug"]
        if self.net.links.get(slug) is not None:  # (a room's host judges)
            return 0
        known = self.state.setdefault(slug, {"since": time.time(), "functions": {}})
        judge = _Fork(self.net, proj) if self.net.fork_slug(slug) else _Rom(self.net, proj)
        if not judge.ready:
            return 0
        found, until, seen = 0, time.monotonic() + seconds, len(known["functions"])
        others = f"({', '.join('?' * len(MACHINE_AGENTS))})"
        rows = self.net.store.all(
            "SELECT DISTINCT f.* FROM functions f JOIN attempts t ON t.function_id=f.id JOIN agents a ON a.id=t.agent_id "
            f"WHERE f.project_id=? AND f.status='open' AND a.name NOT IN {others} ORDER BY f.n_insns, f.id",
            proj["id"], *MACHINE_AGENTS)
        changed = False
        for fn in rows:
            if time.monotonic() > until or not self.on():
                break
            now, was = judge.key(fn), known["functions"].get(str(fn["id"]))
            if now is None or was == now:
                continue
            if self.net.store.one("SELECT 1 FROM claims WHERE function_id=? AND expires_at>?", fn["id"], time.time()):
                continue  # an agent's: another time
            if not judge.builds(fn):
                continue  # its file doesn't build now, so nothing could match: another time
            # one not seen before: what was tried since this began was judged by today's rules
            before = known["since"] if was is None else time.time()
            sources = [r["source"] for r in self.net.store.all(
                "SELECT t.source, MIN(COALESCE(t.score, 1 << 30)) AS s, MAX(t.id) AS n FROM attempts t "
                f"JOIN agents a ON a.id=t.agent_id WHERE t.function_id=? AND t.created_at<? AND a.name NOT IN {others} "
                "AND t.source IS NOT NULL GROUP BY t.source ORDER BY s, n DESC LIMIT ?",
                fn["id"], before, *MACHINE_AGENTS, MOST)]
            found += self._function(judge, fn, sources, was, now)
            known["functions"][str(fn["id"])] = now
            changed = True
        if changed or not seen or not self.path.exists():
            self._keep()
        return found

    def _function(self, judge, fn, sources: list[str], was, now) -> bool:
        agent, _ = self.net.local_agent(AGENT)
        for source in sources:
            time.sleep(PAUSE)
            try:
                if judge.matches(agent, fn, source, was, now):
                    log.info("a past attempt at %s matches now", fn["name"])
                    return True
            except (NetworkError, OSError) as e:  # (C its file doesn't take any more, say)
                log.debug("past attempt at %s: %s", fn["name"], e)
            finally:
                with self.net.store.tx() as db:
                    db.execute("DELETE FROM claims WHERE agent_id=?", (agent.id,))
        return False

    def _keep(self) -> None:
        part = self.path.with_suffix(".part")
        part.write_text(json.dumps(self.state), encoding="utf-8")
        part.replace(self.path)


def _hash(*what) -> str:
    return hashlib.sha1(json.dumps(what, sort_keys=True).encode()).hexdigest()[:16]


class _Rom:
    """A ROM project: each function compiled alone."""

    def __init__(self, net, proj):
        self.net, self.proj, self.cfg = net, proj, net.cfg(proj)
        self.ready = bool(self.cfg.get("compiler"))

    def key(self, fn) -> list | None:
        own = compiler_for(self.cfg, fn["vram"])
        return [_hash(RULES, own.get("toolchain"), own.get("flags", []))]

    def builds(self, fn) -> bool:
        return True

    def matches(self, agent, fn, source: str, was, now) -> bool:
        own = compiler_for(self.cfg, fn["vram"])
        return bool(self.net._judge_with(self.proj, fn, own["toolchain"], list(own.get("flags", [])), source)[0]
                    and self.net.attempt(agent, fn["name"], source, self.proj["slug"])["matched"])


class _Fork:
    """A project with its own build. Its key also has the compiler versions a file could have (a DS game's): one that's
    installed later is tried on every attempt, and becomes the file's when one matches with it."""

    def __init__(self, net, proj):
        self.net, self.proj, self.slug = net, proj, proj["slug"]
        _, self.fp, self.cfg = net.forks.get(self.slug)
        self.ready = bool(self.cfg.get("ready"))
        self.console = consoles.get(self.cfg.get("platform"))
        try:
            self.beside = (self.fp.root / "prodg.json").read_text(encoding="utf-8")  # (app/prodg.py)
        except OSError:
            self.beside = ""
        self.files: dict[str, tuple[str | None, list[str]]] = {}

    def _file(self, name: str) -> tuple[str | None, list[str]]:
        if name not in self.files:
            source = self.fp.unit(name).source
            own = self.console.file_compiler(self.fp, source) if source else None
            self.files[name] = own, sorted(c.id for c in self.console.project_compilers(self.fp)) if own else []
        return self.files[name]

    def key(self, fn) -> list | None:
        try:
            own, versions = self._file(fn["unit"])
        except Exception:  # (a unit the build doesn't have now)
            return None
        return [_hash(RULES, self.beside, own), versions]

    def builds(self, fn) -> bool:
        forks, unit = self.net.forks, self.fp.unit(fn["unit"])
        with forks._tree(self.proj).shared(), forks._unit_lock(self.proj, unit.name):
            return forks._build_unit(self.proj, self.fp, unit)[0]

    def matches(self, agent, fn, source: str, was, now) -> bool:
        forks = self.net.forks
        if was is None or was[0] != now[0]:
            if forks.attempt(agent, self.slug, fn["name"], source, keep=False, quiet=1)["matched"]:
                return True
        for version in now[1] if was is not None else ():
            if version not in was[1]:
                forks.try_compiler(agent, self.slug, fn["name"], version, source=source, nearer=False)
                if self.net.store.one("SELECT status FROM functions WHERE id=?", fn["id"])["status"] == "matched":
                    return True
        return False
