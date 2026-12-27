"""Judging GameCube functions a game built with other compilers than its project's, each compiled by itself.

A project opts in with a prodg.json in its folder: {"compiler": <ProDG folder>, "as": <powerpc-eabi-as>} for a game
built with ProDG (SN Systems' GCC), and "library": <mwcceppc.exe>, "library_flags": [...] for the SDK's libraries in
it, which came from Nintendo built with an older CodeWarrior (1.2.5n) than any game's. Its build stays as it is: such a
function is compiled alone (include/common.h plus what the agent sends), compared with the original by objdiff, and a
match is kept in src/prodg/<function>.c or src/library/<function>.c.
"""

from __future__ import annotations

import dataclasses
import json
import subprocess
from pathlib import Path

from .. import buildqueue
from ..forks import elfrefs, objdiff, onefunction
from ..forks.project import ForkError

FLAGS = ["-O2", "-mcpu=750", "-meabi", "-mhard-float", "-msdata=eabi", "-G8"]
PRODG, LIBRARY = "prodg", "library"  # who built a function; each one's folder in src/, and its name to agents:
NAMES = {PRODG: "ProDG", LIBRARY: "the SDK libraries' older CodeWarrior"}
WRITE = {PRODG: "ProDG, a GCC for GameCube: write C that GCC 2.95 accepts", LIBRARY: NAMES[LIBRARY]}
PROLOGUE = 12  # instructions a function sets its frame up in


def settings(root: Path) -> dict | None:
    try:
        return json.loads((root / "prodg.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def kept(root: str | Path, symbol: str) -> bool:
    """Whether the function's match is one of these, kept in the project's src/prodg or src/library."""
    return keeper(root, symbol) is not None


def keeper(root: str | Path, symbol: str) -> str | None:
    """Which of these compilers the function's match is kept for."""
    return next((by for by in NAMES if symbol and (Path(root) / "src" / by / f"{symbol}.c").is_file()), None)


def wrong(root: Path, target: Path | None, symbol: str) -> list[str]:
    """What a match kept there refers to that the original doesn't (forks/elfrefs.py), by the object it was last
    compiled to. Nothing when that isn't there, or is of other C than what's kept."""
    for by in NAMES:
        kept, made = root / "src" / by / f"{symbol}.c", root / "build" / by / f"{symbol}.c"
        try:
            if _body(kept) == _body(made):
                return elfrefs.conflicts(root, target, made.with_suffix(".o"), symbol)
        except OSError:
            continue
    return []


def _body(path: Path) -> str:
    return path.read_text(encoding="utf-8").replace('#include "common.h"', "", 1).strip()


def tells(ops: list[str]) -> str | None:
    """Who built a function, by the mnemonics it starts with: GCC moves the stack pointer before it reads the link
    register, the libraries' CodeWarrior saves that first. None: it does neither, and could be from any."""
    start = ops[:PROLOGUE]
    if "stwu" not in start or "mflr" not in start:
        return None
    return PRODG if start.index("stwu") < start.index("mflr") or "stw" not in start[:start.index("stwu")] else LIBRARY


def areas(order: list[str], ops: dict[str, list[str]]) -> dict[str, tuple[str, ...]]:
    """Who may have built each function of a unit, in its address order: the one it tells, else the nearest on either
    side that tell (the linker keeps a library's objects together)."""
    told = [tells(ops.get(name, [])) for name in order]
    before, after = [], []
    for way, out in ((told, before), (told[::-1], after)):
        last = None
        for by in way:
            last = by or last
            out.append(last)
    return {name: (by,) if by else tuple(dict.fromkeys(x for x in (b, a) if x))
            for name, by, b, a in zip(order, told, before, after[::-1])}


_AREAS: dict[tuple[str, str], tuple[dict[str, tuple[str, ...]], set[str]]] = {}


def _of(fp, unit, symbol: str) -> tuple[tuple[str, ...], bool]:
    """(who may have built the function, whether it says so itself), looked up once for a unit: reading a large one
    takes seconds."""
    key = (str(fp.root), unit.name)
    if key not in _AREAS or symbol not in _AREAS[key][0]:
        d = fp.diff(unit, symbol)
        _AREAS[key] = areas(d.order, d.ops), {name for name, ops in d.ops.items() if tells(ops)}
    by, sure = _AREAS[key]
    return by.get(symbol, ()), symbol in sure


def makers(fp, unit, symbol: str) -> tuple[tuple[str, ...], bool]:
    """(the compilers to judge a function with, whether the project's own is out of the question)."""
    has = settings(fp.root) or {}
    by, sure = _of(fp, unit, symbol)
    by = tuple(b for b in by if has.get("compiler" if b == PRODG else "library"))
    return by, sure and bool(by)


def build(root: Path, cfg: dict, name: str, source: str, by: str = PRODG) -> tuple[Path | None, str]:
    """Compile one function's C into build/<by>/<name>.o; (None, the compiler's messages) when it fails."""
    out = root / "build" / by
    out.mkdir(parents=True, exist_ok=True)
    c, i, s, o = (out / f"{name}{ext}" for ext in (".c", ".i", ".s", ".o"))
    head = "" if "common.h" in source else '#include "common.h"\n'
    c.write_text(head + source, encoding="utf-8")
    o.unlink(missing_ok=True)
    if by == LIBRARY:
        commands = [[cfg["library"], *cfg.get("library_flags", ()), "-c", c, "-o", o]]
    else:
        cc = Path(cfg["compiler"])
        cpp = cc / "CPP.exe" if (cc / "CPP.exe").is_file() else cc / "cpp.exe"
        commands = [[cpp, "-nostdinc", "-I", root / "include", c, i],
                    [cc / "cc1.exe", i, "-quiet", *FLAGS, "-o", s],
                    [cfg["as"], "-mgekko", "-mregnames", s, "-o", o]]
    with buildqueue.slot():
        for command in commands:
            try:
                done = subprocess.run([str(a) for a in command], cwd=root, capture_output=True, text=True,
                                      errors="replace", timeout=60, creationflags=buildqueue.creation_flags())
            except (OSError, subprocess.TimeoutExpired) as e:
                return None, f"{NAMES[by]} didn't run: {e}"
            if done.returncode or not o.is_file() and command is commands[-1]:
                return None, (done.stdout + done.stderr)[-3000:]
    return o, ""


def attempt(forks, agent, proj, fp, fn, unit, symbol: str, source: str, quiet: int | None,
            below: int | None = None, by: str = PRODG) -> dict | None:
    """compile_and_diff for a function one of these compilers (`by`) built: nothing in the project's own files changes until it matches. With `below`
    (a function either compiler may have built), None and nothing recorded unless it scores under that."""
    from .forkengine import percent_text, scaled

    net, name = forks.net, fn["name"]
    with forks._build_locks[proj["id"]]:
        obj, log = build(fp.root, settings(fp.root), symbol, source, by)
        if obj is None:
            if below is not None:
                return None
            if quiet is None:
                net._record(fn, agent, None, source, 0)
            return {"text": f"❌ BUILD ERROR ({WRITE[by]})\n{log}",
                    "score": None, "matched": False}
        try:
            theirs = onefunction.target(unit.target, symbol, fp.root / "build" / by / "target")
            d = fp.diff(dataclasses.replace(unit, target=theirs, base=obj, mappings=None), symbol)
        except (objdiff.ObjdiffError, ForkError) as e:
            if below is not None:
                return None
            return {"text": f"❌ objdiff couldn't compare: {e}", "score": None, "matched": False}
    pct = d.match_percent if d.match_percent is not None else 0.0
    score = max(1, len(d.literals)) if d.literals else scaled(pct, fn["n_insns"])
    if below is not None and not (d.matched or score < below):
        return None
    if quiet is None:
        net.keep_diff(agent.id, fn["id"], d.rows, objdiff.LEGEND)
    if fn["status"] == "matched" and not d.matched:
        return {"text": f"❌ {name} already matches; the matching version was kept.", "score": score, "matched": False}
    if d.matched:  # in the project before it's recorded: a save that's refused must not leave a match without its file
        kept = fp.root / "src" / by / f"{symbol}.c"
        kept.parent.mkdir(parents=True, exist_ok=True)
        kept.write_text(source if "common.h" in source else f'#include "common.h"\n\n{source.strip()}\n', encoding="utf-8")
        forks._commit_paths(proj, fp, [kept.relative_to(fp.root).as_posix()], f"Match {symbol} ({NAMES[by]})\n\n"
                            f"Decompiled by {agent.name} with decompdecomp.")
    if quiet is None or score < quiet:
        net._record(fn, agent, score, source, 0, compiled=True, matched=d.matched)
    if not d.matched:
        return {"text": f"{percent_text(pct)} match (score {score}), compiled with {NAMES[by]}\n{d.render()}",
                "score": score, "matched": False, "percent": pct}
    return {"text": f"✅ MATCH! {name} is 100% identical to the original (compiled with {NAMES[by]}). Committed to git in "
                    "the project. Call claim_function for the next one.", "score": 0, "matched": True}
