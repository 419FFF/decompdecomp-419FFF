"""Judging GameCube functions a game built with ProDG (SN Systems' GCC) needs, in a project built with CodeWarrior.

A project opts in with a prodg.json in its folder: {"compiler": <ProDG folder>, "as": <powerpc-eabi-as>}. Its
build stays as it is: a function ProDG compiled is compiled alone (include/common.h plus what the agent sends),
compared with the original by objdiff, and a match is kept in src/prodg/<function>.c.
"""

from __future__ import annotations

import dataclasses
import json
import re
import subprocess
from pathlib import Path

from .. import buildqueue
from ..forks import objdiff
from ..forks.project import ForkError

FLAGS = ["-O2", "-mcpu=750", "-meabi", "-mhard-float", "-msdata=eabi", "-G8"]
_FRAME = re.compile(r"^stwu r1, -0x[0-9a-f]+\(r1\)")


def settings(root: Path) -> dict | None:
    try:
        return json.loads((root / "prodg.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def kept(root: str | Path, symbol: str) -> bool:
    """Whether the function's match is a ProDG one, kept in the project's src/prodg."""
    return bool(symbol) and (Path(root) / "src" / "prodg" / f"{symbol}.c").is_file()


def wants(target_asm: list[str]) -> bool:
    """Whether the original was built with ProDG: it sets up a stack frame, and not the way the SDK's libraries
    (CodeWarrior 1.x) do, which save the link register before moving the stack pointer. A function without a frame
    can be from either (either())."""
    return _made_by(target_asm) == "prodg"


def _made_by(target_asm: list[str]) -> str:
    lines = [" ".join(line.split()) for line in target_asm]
    if not any(_FRAME.match(x) for x in lines):
        return "either"
    return "project" if any(x.startswith("stw r0, 0x4(r1)") for x in lines[:6]) else "prodg"


_MADE_BY: dict[tuple[str, str], str] = {}


def _of(fp, unit, symbol: str) -> str:
    """_made_by() of a function's original, looked up once: reading it from a large unit takes seconds."""
    key = (str(fp.root), symbol)
    if key not in _MADE_BY:
        _MADE_BY[key] = _made_by(fp.diff(unit, symbol).target_asm().splitlines())
    return _MADE_BY[key]


def needs(fp, unit, symbol: str) -> bool:
    return _of(fp, unit, symbol) == "prodg"


def either(fp, unit, symbol: str) -> bool:
    """Whether the original doesn't tell which compiler built it: it has no stack frame. Its C is tried with ProDG,
    then with the project's own. (Judged by CodeWarrior alone, 124 of 394 such drafts of one game never matched,
    though ProDG makes the original's very bytes of them.)"""
    return _of(fp, unit, symbol) == "either"


def build(root: Path, cfg: dict, name: str, source: str) -> tuple[Path | None, str]:
    """Compile one function's C into build/prodg/<name>.o; (None, the compiler's messages) when it fails."""
    cc = Path(cfg["compiler"])
    out = root / "build" / "prodg"
    out.mkdir(parents=True, exist_ok=True)
    c, i, s, o = (out / f"{name}{ext}" for ext in (".c", ".i", ".s", ".o"))
    head = "" if "common.h" in source else '#include "common.h"\n'
    c.write_text(head + source, encoding="utf-8")
    o.unlink(missing_ok=True)
    cpp = cc / "CPP.exe" if (cc / "CPP.exe").is_file() else cc / "cpp.exe"
    with buildqueue.slot():
        for command in ([cpp, "-nostdinc", "-I", root / "include", c, i],
                        [cc / "cc1.exe", i, "-quiet", *FLAGS, "-o", s],
                        [cfg["as"], "-mgekko", "-mregnames", s, "-o", o]):
            try:
                done = subprocess.run([str(a) for a in command], cwd=root, capture_output=True, text=True,
                                      errors="replace", timeout=60, creationflags=buildqueue.creation_flags())
            except (OSError, subprocess.TimeoutExpired) as e:
                return None, f"ProDG didn't run: {e}"
            if done.returncode:
                return None, (done.stdout + done.stderr)[-3000:]
    return o, ""


def attempt(forks, agent, proj, fp, fn, unit, symbol: str, source: str, quiet: int | None,
            below: int | None = None) -> dict | None:
    """compile_and_diff for a ProDG function: nothing in the project's own files changes until it matches. With `below`
    (a function either compiler may have built), None and nothing recorded unless it scores under that."""
    from .forkengine import percent_text, scaled

    net, name = forks.net, fn["name"]
    with forks._build_locks[proj["id"]]:
        obj, log = build(fp.root, settings(fp.root), symbol, source)
        if obj is None:
            if below is not None:
                return None
            if quiet is None:
                net._record(fn, agent, None, source, 0)
            return {"text": f"❌ BUILD ERROR (ProDG, a GCC for GameCube: write C that GCC 2.95 accepts)\n{log}",
                    "score": None, "matched": False}
        try:
            d = fp.diff(dataclasses.replace(unit, base=obj, mappings=None), symbol)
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
    if quiet is None or score < quiet:
        net._record(fn, agent, score, source, 0, compiled=True, matched=d.matched)
    if not d.matched:
        return {"text": f"{percent_text(pct)} match (score {score}), compiled with ProDG\n{d.render()}",
                "score": score, "matched": False, "percent": pct}
    kept = fp.root / "src" / "prodg" / f"{symbol}.c"
    kept.parent.mkdir(parents=True, exist_ok=True)
    kept.write_text(source if "common.h" in source else f'#include "common.h"\n\n{source.strip()}\n', encoding="utf-8")
    forks._commit_paths(proj, fp, [kept.relative_to(fp.root).as_posix()], f"Match {symbol} (ProDG)\n\n"
                        f"Decompiled by {agent.name} with decompdecomp.")
    return {"text": f"✅ MATCH! {name} is 100% identical to the original (compiled with ProDG). Committed to git in "
                    "the project. Call claim_function for the next one.", "score": 0, "matched": True}
