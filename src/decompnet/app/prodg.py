"""Judging GameCube functions a game built with other compilers than its project's, each compiled by itself.

A project opts in with a prodg.json in its folder: {"compiler": <ProDG folder>, "as": <powerpc-eabi-as>} for a game
built with ProDG (SN Systems' GCC), and "library": <mwcceppc.exe>, "library_flags": [...] for the SDK's libraries in
it, which came from Nintendo built with an older CodeWarrior (1.2.5n) than any game's. "own": <mwcceppc.exe>, the
project's own compiler, when its functions are to be compiled alone too: in a game that is one file, the #pragmas of the
functions before them reach them. Its build stays as it is: such a function is compiled alone (include/common.h plus what
the agent sends), compared with the original by objdiff, and a match is kept in src/prodg, src/library or
src/own/<function>.c.
"""

from __future__ import annotations

import dataclasses
import json
import re
import subprocess
from pathlib import Path

from .. import buildqueue
from ..forks import elfrefs, objdiff, onefunction
from ..forks.project import ForkError

FLAGS = ["-O2", "-mcpu=750", "-meabi", "-mhard-float", "-msdata=eabi", "-G8"]
PRODG, LIBRARY, OWN = "prodg", "library", "own"  # who built a function (OWN: the project's compiler); each one's folder
SETTING = {PRODG: "compiler", LIBRARY: "library", OWN: "own"}  # in src/, its setting in prodg.json, and its name to agents:
NAMES = {PRODG: "ProDG", LIBRARY: "the SDK libraries' older CodeWarrior", OWN: "the project's CodeWarrior, by itself"}
WRITE = {**NAMES, PRODG: "ProDG, a GCC for GameCube: write C that GCC 2.95 accepts"}
_SAVES, _RESTORES = {"stw", "stmw", "stfd", "psq_st"}, {"lwz", "lmw", "lfd", "psq_l"}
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
    """Who built a function, by the mnemonics it starts and ends with. The libraries' CodeWarrior saves the link register
    before it moves the stack pointer. GCC moves it first, and so does CodeWarrior from 1.3 on (a project's own): they
    differ in the order they put back what they saved, GCC the link register first. None: any could have built it."""
    start = ops[:PROLOGUE]
    if "stwu" not in start or "mflr" not in start:
        return None
    if start.index("stwu") > start.index("mflr") and "stw" in start[:start.index("stwu")]:
        return LIBRARY
    if "mtlr" not in ops:
        return PRODG
    end = len(ops) - ops[::-1].index("mtlr")  # what comes after the last one
    if any(op in _RESTORES for op in ops[end:]):
        return PRODG
    saves = start[start.index("mflr") + 1:]
    kept = next((i for i, op in enumerate(saves) if op not in _SAVES), len(saves))  # the link register, and what else
    return OWN if kept > 1 and all(op in _RESTORES for op in ops[end - 1 - kept:end - 1]) else None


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
    """(the compilers to judge a function with, whether the project's own is out of the question). None: the project's own
    alone."""
    has = settings(fp.root) or {}
    by, sure = _of(fp, unit, symbol)
    if by == (OWN,) and not has.get(OWN):
        return (), False
    others = tuple(b for b in by if has.get(SETTING[b]))
    return others, bool(others) and (sure or by == others and len(by) == 1)


def brief(fp, unit, symbol: str) -> list[str]:
    """What an agent is told of the compiler before its first try: it only read which one judged its C in the result,
    and wrote CodeWarrior's C for GCC, or tried other compilers' flags on a function that has none of them."""
    if settings(fp.root) is None:
        return []
    by, sure = makers(fp, unit, symbol)
    alone = ("It's compiled by itself, after include/common.h: send the whole definition with every declaration, struct "
             "and extern it needs. try_compiler and search_flags don't apply to it.")
    gcc = " For ProDG write C that GCC 2.95 accepts: no CodeWarrior #pragmas or asm." if PRODG in by else ""
    if sure:
        return [f"its compiler: {NAMES[by[0]]}, which compile_and_diff uses for it. {alone}{gcc}"]
    if by:
        return [f"its compiler isn't certain: compile_and_diff tries {', '.join(NAMES[b] for b in by)} and the project's own "
                f"build, and keeps the best. {alone}{gcc}"]
    return ["its compiler: the project's own CodeWarrior, in the source file's build"]


def build(root: Path, cfg: dict, name: str, source: str, by: str = PRODG) -> tuple[Path | None, str]:
    """Compile one function's C into build/<by>/<name>.o; (None, the compiler's messages) when it fails."""
    out = root / "build" / by
    out.mkdir(parents=True, exist_ok=True)
    c, i, s, o = (out / f"{name}{ext}" for ext in (".c", ".i", ".s", ".o"))
    head = "" if "common.h" in source else '#include "common.h"\n'
    c.write_text(head + source, encoding="utf-8")
    o.unlink(missing_ok=True)
    if by != PRODG:
        commands = [[cfg[by], *cfg.get(f"{by}_flags", cfg.get("library_flags", ())), "-c", c, "-o", o]]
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


# ---- machine drafts (m2c) made to say what this compiler needs told
SMALL = (".sdata", ".sbss", ".sdata2", ".sbss2")
_SECTION = re.compile(r"^(\w+) = (\.\w+):", re.M)
_ONE = re.compile(r"^(\s*extern\s+(?:const\s+|volatile\s+)*(?:unsigned\s+|signed\s+)?\w+(?:\s+|\s*\*+\s*))(\w+)\s*;", re.M)


def far_data(root: Path) -> frozenset[str]:
    """The names of a project's data outside the small data areas."""
    return frozenset(name for path in sorted(root.glob("config/*/symbols.txt"))
                     for name, section in _SECTION.findall(path.read_text(encoding="utf-8", errors="replace"))
                     if section not in SMALL and section not in (".text", ".init"))


def tell(draft: str, name: str, far) -> str:
    """A machine draft with two things put right that m2c can't write for GCC here.

    Data of 8 bytes or less is taken to be in a small data area, and read with one instruction instead of two, so what
    isn't there is declared as an array without a size. And a function's first arguments, when it never reads them, are
    left out: every one after them would then come in the wrong register."""
    for m in list(_ONE.finditer(draft)):
        if m.group(2) not in far:
            continue
        var = re.escape(m.group(2))
        draft = draft.replace(m.group(0), f"{m.group(1)}{m.group(2)}@[];")
        draft = re.sub(rf"&{var}\b(?!@)", f"{m.group(2)}@", draft)
        draft = re.sub(rf"\b{var}\b(?!@)", f"{m.group(2)}@[0]", draft).replace(f"{m.group(2)}@", m.group(2))
    head = re.search(rf"\b{re.escape(name)}\s*\(([^)]*)\)\s*\{{", draft)
    if head and (first := re.search(r"\barg([1-9])\b", head.group(1))) and not re.search(r"\barg0\b", head.group(1)):
        unread = "".join(f"s32 arg{i}, " for i in range(int(first.group(1))))
        draft = draft[:head.start(1)] + unread + draft[head.start(1):]
    return draft


_PROTO = re.compile(r"^(\s*(?:extern\s+)?)(\w[\w ]*?[ *]+)(\w+)\(([^()]*)\);(\s*(?:/\*.*\*/)?\s*)$", re.M)
_CAST = re.compile(r"\s*(?:const\s+|volatile\s+)*(?:unsigned\s+|signed\s+)?\w+\s*\*+\s*\)")
_DEREF = re.compile(r"((?:^|[=(,;{!&|<>+\-~?:]|return)\s*)\*\((?!\*)", re.M)
_STACK = re.compile(r"\b(sp[0-9A-F]+|unksp[0-9A-F]+|saved_reg_\w+)\b")
_KEYWORDS = {"return", "typedef", "else", "goto"}
_STATEMENT = ("", ";", "{", "}", ")", "/", ":")  # what comes before a call whose result nobody uses


def _arguments(code: str, start: int) -> int:
    """How many arguments a call has, from just after its opening bracket."""
    depth, commas, i = 1, 0, start
    while depth and i < len(code):
        depth += (code[i] in "([{") - (code[i] in ")]}")
        commas += code[i] == "," and depth == 1
        i += 1
    return commas + 1 if code[start:i - 1].strip() else 0


def loosen(draft: str, name: str) -> str:
    """A machine draft made to compile where m2c's own doesn't, for GCC and CodeWarrior alike: a function it calls with
    another number of arguments than it declares takes any, one whose result it uses returns something, a number it
    reads through is an address, the stack it names is declared, and pointers convert as freely as m2c thinks they do.
    More than half the drafts that had never compiled do with this."""
    head = re.compile(rf"\b{re.escape(name)}\s*\([^;{{]*\)\s*\{{")
    if not head.search(draft):
        return draft
    out = draft
    for m in _PROTO.finditer(draft):
        pre, kind, called, args, tail = m.groups()
        if called == name or kind.split()[0] in _KEYWORDS:
            continue
        rest = draft[:m.start()] + " " * (m.end() - m.start()) + draft[m.end():]
        calls = list(re.finditer(rf"(\S?)\s*\b{called}\s*\(", rest))
        declared = 0 if args.strip() in ("", "void") else args.count(",") + 1
        if any(_arguments(rest, c.end()) != declared for c in calls):
            args = ""
        if kind.strip() == "void" and any(c.group(1) not in _STATEMENT for c in calls):
            kind = "s32 "
        out = out.replace(m.group(0), f"{pre}{kind}{called}({args});{tail}")
    at = head.search(out).end()
    body = out[at:].replace("*(void *)", "*(s32 *)")
    body = _DEREF.sub(lambda m: m.group(0) if _CAST.match(m.string, m.end()) else f"{m.group(1)}*(s32 *)(", body)
    unknown = [v for v in dict.fromkeys(_STACK.findall(body))
               if not re.search(rf"^\s*[\w ]+[ *]+{v}\s*(?:\[[^\]]*\])?;", out, re.M)]
    if unknown:
        body = "\n" + "".join(f"    s32 {v};\n" for v in unknown) + body.lstrip("\n")
    return "#pragma mpwc_relax on\n" + re.sub(r"\bvoid \*(?=\s*\w+\s*[;,)=(])", "s8 *", out[:at] + body)
