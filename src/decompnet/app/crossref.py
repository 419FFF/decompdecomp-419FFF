"""The same game on another platform: pair its functions across projects, so an agent starts from matched C.

Machine code is never alike across processors, but a function's text strings, its unusual number constants and what
it calls survive. Functions are paired by the strings and constants they share, then outward along the calls (two
unpaired functions that sit in the same place between paired ones). A pair only puts the other platform's matched C
in a function's brief, as a reference: this platform's compiler judges every match, so a wrong pair costs a look and
nothing else. No tokens: it reads the projects' own files.
"""

from __future__ import annotations

import collections
import json
import logging
import math
import re
import struct
import threading
import time
from pathlib import Path

log = logging.getLogger("decompdecomp")

TTL = 30 * 60          # pairs are worked out again after this long (splits, renames)
FIRST_WAIT = 60        # longest a brief waits for the first pairing of a project
SAME_GAME_STRINGS = 300   # distinct strings two projects share, and this part of the smaller one's: the same game
SAME_GAME_SHARE = 0.25
SOURCE_CHARS = 3000    # of the other platform's C in a brief (local models' contexts are small)
_PLAIN = (0.5, 1, 2, 4, 3, 8, 10, 100, 0.25, 255, 16, 32, 64, 128)  # constants every game has

_cache: dict[tuple[int, int], dict] = {}
_lock = threading.Lock()


def _number(value: float) -> str | None:
    if value != value or not 1e-3 < abs(value) < 1e6 or abs(value) in _PLAIN:
        return None
    text = "%.6g" % value
    return "f:" + text if len(text.replace("-", "").replace(".", "").strip("0")) <= 6 else None


def _token(read, address: int, endian: str) -> str | None:
    """What the program holds at an address, as something another platform's build holds too."""
    data = read(address, 96)
    if not data:
        return None
    text = data.split(b"\0")[0]
    if 4 <= len(text) < 95 and all(32 <= c < 127 for c in text) and sum(chr(c).isalpha() for c in text) >= 3:
        return "s:" + text.decode().lower().replace("\\", "/")
    return _number(struct.unpack(endian + "f", data[:4])[0]) if len(data) >= 4 else None


# -------------------------------------------------------------------------------- each platform's functions

def _xbox(net, proj, rows) -> dict:
    from ..consoles.pc import scratch

    root = Path(proj["root"])
    manifest = json.loads((root / ".decomp.wtf.json").read_text(encoding="utf-8"))
    info = json.loads((root / "config" / manifest["version"] / "functions.json").read_text(encoding="utf-8"))
    entries = {f["name"]: f for unit in info["units"].values() for f in unit}
    programs: dict = {}

    def read(address: int, length: int):
        page = address >> 16
        if page not in programs:
            programs[page] = scratch._program_at(root, manifest, address)
        program = programs[page]
        return program and (program.read(address, length) or program.read(address, 4))

    out = {}
    for r in rows:
        entry = entries.get(r["name"])
        if not entry:
            continue
        tokens, calls = set(), []
        for reloc in entry.get("relocs") or ():
            symbol = reloc[2]
            if not isinstance(symbol, str):
                continue
            data = re.match(r"_{1,2}D_([0-9A-Fa-f]{8})", symbol)
            if data:
                if found := _token(read, int(data.group(1), 16), "<"):
                    tokens.add(found)
            elif symbol in entries:
                calls.append(symbol)
        out[r["name"]] = (tokens, calls)
    return out


def _gamecube(net, proj, rows) -> dict:
    root = Path(proj["root"])
    version = json.loads(proj["config"])["version"]
    dol = root / "orig" / version / "sys" / "main.dol"
    program = (dol if dol.is_file() else root / "build" / version / "main.dol").read_bytes()
    word = lambda at: struct.unpack(">I", program[at:at + 4])[0]
    sections = [(word(0x48 + 4 * i), word(4 * i), word(0x90 + 4 * i)) for i in range(18)]

    def read(address: int, length: int):
        for start, offset, size in sections:
            if size and start <= address < start + size:
                return program[offset + address - start:offset + min(address - start + length, size)]
        return None

    bodies: dict[str, list[str]] = {}
    name = None
    for path in (root / "build" / version / "asm").rglob("*.s"):
        for line in path.read_text(errors="replace", encoding="utf-8").splitlines():
            if line.startswith(".fn "):
                name = line.split()[1].rstrip(",")
                bodies[name] = []
            elif line.startswith(".endfn"):
                name = None
            elif name:
                bodies[name].append(line)
    out = {}
    for r in rows:
        if r["name"] not in bodies:
            continue
        text = "\n".join(bodies[r["name"]])
        tokens = {t for a in set(re.findall(r"(?:lbl|D)_([0-9A-F]{8})", text)) if (t := _token(read, int(a, 16), ">"))}
        out[r["name"]] = (tokens, re.findall(r"\bbl? +([A-Za-z_]\w*)", text))
    return out


def _ps2(net, proj, rows) -> dict:
    root = Path(proj["root"])
    images = list(root.glob("*.elf.rom"))
    base = next((r["vram"] - r["rom_offset"] for r in rows if r["vram"] and r["rom_offset"]), None)
    if not images or base is None:
        return {}
    image = images[0].read_bytes()

    def read(address: int, length: int):
        at = address - base
        return image[at:at + length] if 0 <= at < len(image) else None

    out = {}
    for r in rows:
        text = r["asm"] or ""
        tokens = {t for a in set(re.findall(r"%(?:hi|lo|gp_rel)\((?:D_)?([0-9A-F]{8})", text))
                  if (t := _token(read, int(a, 16), "<"))}
        for high, low in re.findall(r"\(0x([0-9A-F]{8}) >> 16\)[^\n]*\n[^\n]*?\(0x([0-9A-F]{8}) & 0xFFFF\)", text):
            if high == low and (found := _number(struct.unpack("<f", struct.pack("<I", int(high, 16)))[0])):
                tokens.add(found)
        out[r["name"]] = (tokens, re.findall(r"\bjal?\s+([A-Za-z_]\w*)", text))
    return out


_EXTRACT = {"xbox": ("Xbox", _xbox), "gc": ("GameCube", _gamecube), "wii": ("Wii", _gamecube), "ps2": ("PS2", _ps2)}


def _platform(proj) -> str:
    try:
        return json.loads(proj["config"]).get("platform") or ""
    except (ValueError, TypeError, KeyError):
        return ""


def _functions(net, proj) -> dict[str, tuple]:
    """name -> (instructions, tokens, calls to other functions here)."""
    rows = net.store.all("SELECT name, status, n_insns, asm, vram, rom_offset FROM functions WHERE project_id=? "
                         "AND status != 'asm'", proj["id"])
    found = _EXTRACT[_platform(proj)][1](net, proj, rows)
    sizes = {r["name"]: r["n_insns"] for r in rows}
    return {n: (sizes[n], tokens, [c for c in dict.fromkeys(calls) if c in found and c != n])
            for n, (tokens, calls) in found.items()}


# -------------------------------------------------------------------------------------------------- pairing

def _mutual(scores: dict, minimum: float, margin: float = 1.5) -> dict:
    """The pairs that are each other's clear best."""
    firsts, seconds = collections.defaultdict(list), collections.defaultdict(list)
    for (a, b), score in scores.items():
        firsts[a].append((score, b))
        seconds[b].append((score, a))

    def top(found):
        found.sort(reverse=True)
        return found[0][1] if len(found) == 1 or found[0][0] >= margin * found[1][0] else None

    best_b = {b: top(found) for b, found in seconds.items()}
    out = {}
    for a, found in firsts.items():
        b = top(found)
        if b and found[0][0] >= minimum and best_b[b] == a:
            out[a] = b
    return out


def _seeds(one: dict, two: dict) -> dict:
    index = [collections.defaultdict(set), collections.defaultdict(set)]
    for holders, functions in zip(index, (one, two)):
        for name, (_, tokens, _calls) in functions.items():
            for token in tokens:
                holders[token].add(name)
    scores: dict = collections.defaultdict(float)
    for token in index[0].keys() & index[1].keys():
        a_side, b_side = index[0][token], index[1][token]
        if len(a_side) > 4 or len(b_side) > 4:
            continue
        weight = (1.0 if token.startswith("s:") else 0.4) / (len(a_side) * len(b_side))
        for a in a_side:
            for b in b_side:
                scores[a, b] += weight
    return _mutual(scores, 0.8)


def _callers(functions: dict) -> dict:
    out = collections.defaultdict(list)
    for name, (_, _, calls) in functions.items():
        for called in calls:
            out[called].append(name)
    return out


def pair(one: dict, two: dict) -> tuple[dict, set]:
    """(a -> b for two projects' functions, the a's paired by what they hold rather than by the calls)."""
    seeds = _seeds(one, two)
    pairs = dict(seeds)
    callers_one, callers_two = _callers(one), _callers(two)
    while True:
        used = set(pairs.values())
        scores: dict = collections.defaultdict(float)
        for a, b in pairs.items():
            for near_a, near_b in ((one[a][2], two[b][2]), (callers_one[a], callers_two[b])):
                xs = [x for x in near_a if x not in pairs]
                ys = [y for y in near_b if y not in used]
                if not xs or not ys or len(xs) * len(ys) > 400:
                    continue
                for x in xs:
                    for y in ys:
                        if 0.33 < (one[x][0] or 1) / (two[y][0] or 1) < 3:
                            scores[x, y] += 1.0 / math.sqrt(len(xs) * len(ys)) + 0.25
        new = {a: b for a, b in _mutual(scores, 1.6).items() if b not in used}
        if not new:
            return pairs, set(seeds)
        pairs.update(new)


def _same_game(one: dict, two: dict) -> bool:
    strings = [{t for _, tokens, _ in f.values() for t in tokens if t.startswith("s:")} for f in (one, two)]
    shared = len(strings[0] & strings[1])
    return shared >= SAME_GAME_STRINGS and shared >= SAME_GAME_SHARE * min(map(len, strings))


def _build(net, proj, state: dict) -> None:
    try:
        mine = _functions(net, proj)
        refs: dict[str, list] = collections.defaultdict(list)
        for other in net.store.all("SELECT * FROM projects WHERE id != ?", proj["id"]):
            if _platform(other) not in _EXTRACT or _platform(other) == _platform(proj):
                continue
            try:
                theirs = _functions(net, other)
                if not _same_game(mine, theirs):
                    continue
                pairs, strong = pair(mine, theirs)
            except Exception:  # a project that can't be read now (moved, half set up) is never in the way
                log.exception("cross-platform pairs: %s can't be read", other["slug"])
                continue
            for a, b in pairs.items():
                refs[a].append((other["id"], b, a in strong))
            log.info("cross-platform pairs: %s with %s: %d (%d by strings and constants)",
                     proj["slug"], other["slug"], len(pairs), len(strong))
        state["refs"] = dict(refs)
    except Exception:
        log.exception("cross-platform pairs for %s failed", proj["slug"])
    finally:
        state["ready"].set()


def references(net, proj) -> dict[str, list]:
    """name -> [(other project's id, its function's name, paired by strings)] for a project's functions."""
    key = (id(net), proj["id"])
    with _lock:
        state = _cache.get(key)
        if state is None or (state["ready"].is_set() and time.time() - state["at"] > TTL):
            fresh = {"at": time.time(), "ready": threading.Event(), "refs": state["refs"] if state else {}}
            _cache[key] = state = fresh
            threading.Thread(target=_build, args=(net, proj, fresh), daemon=True, name="crossref").start()
    if not state["refs"]:
        state["ready"].wait(FIRST_WAIT)
    return state["refs"]


def lines(net, proj, fn) -> list[str]:
    """For a brief: the matched C of the same function in this game's other platforms."""
    try:
        if _platform(proj) not in _EXTRACT or fn["status"] == "matched":
            return []
        found = sorted(references(net, proj).get(fn["name"], ()), key=lambda r: not r[2])
        for other_id, name, strong in found:
            other = net.store.one("SELECT * FROM projects WHERE id=?", other_id)
            row = net.store.one("SELECT * FROM functions WHERE project_id=? AND name=? AND status='matched'",
                                other_id, name)
            if other is None or row is None:
                continue
            source = row["matched_source"]
            if net.fork_slug(other["slug"]):
                _, fp, _ = net.forks.get(other["slug"])
                source = net.forks._current_source(fp, row) or source
            if not source:
                continue
            how = "they share text or constants" if strong else "from the functions around it: check it is"
            return ["", f"### The same function on {_EXTRACT[_platform(other)][0]}, already matched: {name}",
                    f"Probably this function ({how}). Its logic is a better start than the machine draft. Names, "
                    "types, calling convention and platform code differ: use this project's names, and let the diff "
                    "decide.", "```c", source.strip()[:SOURCE_CHARS], "```"]
    except Exception:  # a reference is a help, never a reason a brief fails
        log.exception("cross-platform reference for %s failed", fn["name"])
    return []
